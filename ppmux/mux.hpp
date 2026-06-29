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

// The mux link no longer rides raw TCP — its frames are carried as the payloads
// of WebSocket binary messages over TLS (see tls.hpp / ws.hpp). send_frame builds
// the same packed frame as before and hands it to transport_send, which WS-frames
// it, encrypts it, and writes the ciphertext. Defined in tls.hpp.
void transport_send(Mux* mux, const char* data, size_t len);

// Watermarks for the mux's outbound queue. When a proxied socket feeds the mux
// faster than the remote peer can drain it, we pause that socket's reads above
// the high mark and resume below the low mark — this bounds how much data we
// ever buffer in memory (see Endpoint flow control in tunnel.hpp). The queue we
// measure is now the ciphertext queued on the mux socket, which is still the
// right thing to throttle on.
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
// ciphertext writes (see tls.hpp bio_send) so the completion can resume paused
// reads once the queue drains.
struct WriteReq {
	uv_write_t req;
	char* data = nullptr;
	Mux* mux = nullptr;
};

// Write a copy of `payload` to `stream`. Used for the proxied-socket direction
// (plain TCP app/upstream sockets), where the source bytes live in a buffer that
// is freed as soon as we return. The mux link does NOT use this — it goes through
// transport_send.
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

struct MuxTransport;	// TLS + WebSocket state for the mux link (tls.hpp)

struct Mux {
	uv_tcp_t socket;
	uint32_t next_stream_id = 1;	// the opening side uses odd ids
	std::unordered_map<uint32_t, Stream> streams;
	std::string read_buf;	// reassembles frames split across WS messages / reads

	MuxTransport* transport = nullptr;	// owns TLS+WS; lifetime tied to the mux
	bool is_client = false;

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
		// Serialize header + payload into one contiguous buffer, then push it
		// through the WS+TLS transport. transport_send copies what it needs, so
		// the temporary is free to die when we return.
		std::string frame;
		frame.resize(sizeof(FrameHeader) + payload.size());

		FrameHeader fh{
			static_cast<uint8_t>(ft),
			id,
			static_cast<uint32_t>(payload.size())
		};
		memcpy(frame.data(), &fh, sizeof(fh));
		if (!payload.empty())
			memcpy(frame.data() + sizeof(fh), payload.data(), payload.size());

		transport_send(this, frame.data(), frame.size());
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

// Reassemble and dispatch as many *complete* mux frames as `read_buf` holds. The
// caller (the TLS+WS read path in tls.hpp) feeds us decrypted, de-WS-framed
// plaintext: each WebSocket binary message carries one mux frame, but we still
// accumulate and split on frame boundaries so nothing depends on message framing
// lining up with frame framing.
inline void mux_feed(Mux* mux, const char* data, size_t n) {
	mux->read_buf.append(data, n);

	size_t offset = 0;
	while (mux->read_buf.size() - offset >= sizeof(FrameHeader)) {
		FrameHeader hdr;
		memcpy(&hdr, mux->read_buf.data() + offset, sizeof(hdr));
		uint32_t len = hdr.length;

		if (mux->read_buf.size() - offset - sizeof(FrameHeader) < len)
			break;	// the rest of this frame hasn't arrived yet

		uint32_t id = hdr.stream_id;
		std::string_view data_sv(mux->read_buf.data() + offset + sizeof(FrameHeader), len);

		switch (static_cast<FrameType>(hdr.type)) {
		case FrameType::OPEN:
			if (mux->on_remote_open) mux->on_remote_open(id);
			break;
		case FrameType::DATA:
			if (auto it = mux->streams.find(id);
				it != mux->streams.end() && it->second.on_data)
				it->second.on_data(data_sv);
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
