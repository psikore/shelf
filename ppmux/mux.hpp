#pragma once
#include <uv.h>
#include <cstring>
#include <unordered_map>
#include <functional>
#include <string>
#include <iostream>

enum class FrameType : uint8_t {
	OPEN = 1,
	DATA = 2,
	CLOSE = 3
};

#pragma pack(push, 1)
struct FrameHeader {
	uint8_t  type;
	uint32_t stream_id;
	uint32_t length;
};
#pragma pack(pop)

struct Mux;	// forward declaration for WriteReq

// Watermarks for the mux's outbound queue. When a proxied socket feeds the mux
// faster than the remote peer can drain it, we pause that socket's reads above
// the high mark and resume below the low mark — this bounds how much data we
// ever buffer in memory (see Endpoint flow control in tunnel.hpp).
constexpr size_t MUX_WRITE_HWM = 1u << 20;	// 1 MiB
constexpr size_t MUX_WRITE_LWM = MUX_WRITE_HWM / 2;

struct Stream {
	uint32_t id = 0;
	std::function<void(std::string_view)> on_data;
	std::function<void()> on_close;
	std::function<void()> on_mux_writable;	// resume ingress once the mux drains
};

// libuv does NOT copy the buffer handed to uv_write; it must stay alive until
// the write completes (on Windows/IOCP every write is queued asynchronously).
// WriteReq owns that buffer for the lifetime of the write. `mux` is set for
// frame writes so the completion can resume paused reads once the queue drains.
struct WriteReq {
	uv_write_t req;
	char* data = nullptr;
	Mux* mux = nullptr;
};

// Write a copy of `payload` to `stream`. Used for the proxied-socket direction,
// where the source bytes live in a buffer that is freed as soon as we return.
inline void write_copy(uv_stream_t* stream, std::string_view payload) {
	auto* wr = new WriteReq;
	wr->data = new char[payload.size()];
	memcpy(wr->data, payload.data(), payload.size());
	wr->req.data = wr;

	uv_buf_t b = uv_buf_init(wr->data, static_cast<unsigned int>(payload.size()));
	uv_write(&wr->req, stream, &b, 1, [](uv_write_t* r, int) {
		auto* wr = static_cast<WriteReq*>(r->data);
		delete[] wr->data;
		delete wr;
	});
}

struct Mux {
	uv_tcp_t socket;
	uint32_t next_stream_id = 1;	// the opening side uses odd ids
	std::unordered_map<uint32_t, Stream> streams;
	std::string read_buf;	// reassembles frames split across TCP reads

	std::function<void(uint32_t)> on_remote_open;

	// Next free odd id. Skips ids still in use and wraps instead of overflowing,
	// so a long-lived mux recycles ids of streams that have since closed.
	uint32_t alloc_stream_id() {
		for (;;) {
			uint32_t id = next_stream_id;
			next_stream_id += 2;
			if (next_stream_id < id) next_stream_id = 1;	// overflowed -> wrap
			if (id != 0 && streams.find(id) == streams.end()) return id;
		}
	}

	void send_frame(FrameType ft, uint32_t id, std::string_view payload = {}) {
		// Serialize header + payload into one owned buffer so it stays valid for
		// the async write (see WriteReq).
		size_t total = sizeof(FrameHeader) + payload.size();
		auto* wr = new WriteReq;
		wr->data = new char[total];
		wr->mux = this;

		FrameHeader fh{
			static_cast<uint8_t>(ft),
			id,
			static_cast<uint32_t>(payload.size())
		};
		memcpy(wr->data, &fh, sizeof(fh));
		if (!payload.empty())
			memcpy(wr->data + sizeof(fh), payload.data(), payload.size());

		wr->req.data = wr;
		uv_buf_t b = uv_buf_init(wr->data, static_cast<unsigned int>(total));
		uv_write(&wr->req, reinterpret_cast<uv_stream_t*>(&socket), &b, 1,
			[](uv_write_t* r, int) {
				auto* wr = static_cast<WriteReq*>(r->data);
				Mux* mux = wr->mux;
				delete[] wr->data;
				delete wr;
				if (mux) mux->resume_reads();
			});
	}

	void send_data(uint32_t id, std::string_view payload) {
		send_frame(FrameType::DATA, id, payload);
	}

	// Allocate a new outbound stream and announce it. The caller wires up the
	// Stream entry (see bind_endpoint).
	uint32_t open_stream() {
		uint32_t id = alloc_stream_id();
		send_frame(FrameType::OPEN, id);
		return id;
	}

	void close_stream(uint32_t id) {
		send_frame(FrameType::CLOSE, id);
		if (auto it = streams.find(id); it != streams.end()) {
			if (it->second.on_close) it->second.on_close();
			streams.erase(it);
		}
	}

	// Once the outbound queue has drained below the low mark, let every paused
	// source resume reading.
	void resume_reads() {
		if (uv_stream_get_write_queue_size(reinterpret_cast<uv_stream_t*>(&socket)) > MUX_WRITE_LWM)
			return;
		for (auto& [id, st] : streams)
			if (st.on_mux_writable) st.on_mux_writable();
	}
};

inline void alloc_cb(uv_handle_t*, size_t suggested, uv_buf_t* buf) {
	buf->base = new char[suggested];
	// uv_buf_t::len is ULONG on Windows but size_t on Unix — cast to whatever it is.
	buf->len = static_cast<decltype(buf->len)>(suggested);
}

inline void mux_read_cb(uv_stream_t* s, ssize_t nread, const uv_buf_t* buf) {
	auto* mux = reinterpret_cast<Mux*>(s->data);

	if (nread < 0) {
		// Mux connection dropped: tear down every proxied connection, then free
		// the mux itself in the close callback.
		delete[] buf->base;
		for (auto& [id, st] : mux->streams)
			if (st.on_close) st.on_close();
		mux->streams.clear();
		uv_close(reinterpret_cast<uv_handle_t*>(s), [](uv_handle_t* h) {
			delete reinterpret_cast<Mux*>(h->data);
		});
		return;
	}
	if (nread == 0) {
		delete[] buf->base;
		return;
	}

	// Accumulate, then dispatch as many *complete* frames as we have. A single
	// TCP read may hold a partial frame, several frames, or a frame split across
	// reads — none of which line up with frame boundaries.
	mux->read_buf.append(buf->base, nread);
	delete[] buf->base;

	size_t offset = 0;
	while (mux->read_buf.size() - offset >= sizeof(FrameHeader)) {
		FrameHeader hdr;
		memcpy(&hdr, mux->read_buf.data() + offset, sizeof(hdr));
		uint32_t len = hdr.length;

		if (mux->read_buf.size() - offset - sizeof(FrameHeader) < len)
			break;	// the rest of this frame hasn't arrived yet

		uint32_t id = hdr.stream_id;
		std::string_view data(mux->read_buf.data() + offset + sizeof(FrameHeader), len);

		switch (static_cast<FrameType>(hdr.type)) {
		case FrameType::OPEN:
			if (mux->on_remote_open) mux->on_remote_open(id);
			break;
		case FrameType::DATA:
			if (auto it = mux->streams.find(id);
				it != mux->streams.end() && it->second.on_data)
				it->second.on_data(data);
			break;
		case FrameType::CLOSE:
			if (auto it = mux->streams.find(id); it != mux->streams.end()) {
				if (it->second.on_close) it->second.on_close();
				mux->streams.erase(it);
			}
			break;
		default:
			std::cerr << "Unknown frame type\n";
			break;
		}

		offset += sizeof(FrameHeader) + len;
	}

	// Drop the bytes we fully consumed; keep any partial-frame remainder.
	mux->read_buf.erase(0, offset);
}
