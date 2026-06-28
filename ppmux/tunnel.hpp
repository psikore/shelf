#pragma once
#include "mux.hpp"
#include <string>

// A proxied TCP connection bound to exactly one mux stream. The two tunnel ends
// are mirror images, so they share this type: on the client it is the locally
// accepted application connection (e.g. curl); on the server it is the outbound
// connection to the upstream service. Bytes read here are framed onto the mux;
// DATA frames for this stream are written back out here.
struct Endpoint {
	uv_tcp_t tcp;
	Mux* mux = nullptr;
	uint32_t stream_id = 0;
	bool connected = true;	// server upstream sets this false until connect completes
	bool read_paused = false;
	bool shutting = false;	// graceful close in progress
	std::string pending;	// egress buffered while !connected
};

inline void endpoint_read_cb(uv_stream_t* s, ssize_t nread, const uv_buf_t* buf) {
	auto* ep = reinterpret_cast<Endpoint*>(s->data);

	if (nread == 0) {
		// NOT end-of-stream: libuv uses nread==0 to mean EAGAIN / no data right
		// now (common on Unix, rare on Windows). Treating it as EOF would tear
		// the stream down mid-transfer and truncate the response.
		delete[] buf->base;
		return;
	}
	if (nread < 0) {
		// Real EOF or error. close_stream tells the peer and runs our on_close
		// (which closes this socket), so we must not close it again here.
		ep->mux->close_stream(ep->stream_id);
		delete[] buf->base;
		return;
	}

	ep->mux->send_data(ep->stream_id, std::string_view(buf->base, nread));
	delete[] buf->base;

	// Ingress flow control: if the mux's outbound queue is backing up (slow
	// peer), stop reading this socket until resume_reads() restarts us.
	if (!ep->read_paused &&
		uv_stream_get_write_queue_size(reinterpret_cast<uv_stream_t*>(&ep->mux->socket)) > MUX_WRITE_HWM) {
		ep->read_paused = true;
		uv_read_stop(s);
	}
}

inline void endpoint_start_reading(Endpoint* ep) {
	ep->read_paused = false;
	uv_read_start(reinterpret_cast<uv_stream_t*>(&ep->tcp), alloc_cb, endpoint_read_cb);
}

inline void endpoint_resume(Endpoint* ep) {
	if (!ep->read_paused || uv_is_closing(reinterpret_cast<uv_handle_t*>(&ep->tcp)))
		return;
	endpoint_start_reading(ep);
}

inline void endpoint_delete_cb(uv_handle_t* h) {
	delete reinterpret_cast<Endpoint*>(h->data);
}

// Close the proxied socket. If it is connected we shut the write side down first
// (uv_shutdown flushes any queued DATA, then sends FIN) and close in the
// shutdown callback. Closing immediately would discard still-queued writes —
// libuv does not flush them on uv_close — truncating large responses. This is
// observable on Linux/epoll, where writes sit in userspace until drained.
// Idempotent across local EOF, connect failure, remote CLOSE, and mux drop.
inline void endpoint_close(Endpoint* ep) {
	auto* h = reinterpret_cast<uv_handle_t*>(&ep->tcp);
	if (ep->shutting || uv_is_closing(h)) return;
	uv_read_stop(reinterpret_cast<uv_stream_t*>(&ep->tcp));

	if (!ep->connected) {	// never established — nothing to flush
		uv_close(h, endpoint_delete_cb);
		return;
	}

	ep->shutting = true;
	auto* sr = new uv_shutdown_t;
	sr->data = ep;
	int r = uv_shutdown(sr, reinterpret_cast<uv_stream_t*>(&ep->tcp),
		[](uv_shutdown_t* s, int) {
			auto* ep = reinterpret_cast<Endpoint*>(s->data);
			delete s;
			uv_close(reinterpret_cast<uv_handle_t*>(&ep->tcp), endpoint_delete_cb);
		});
	if (r != 0) {	// couldn't queue shutdown — fall back to a hard close
		delete sr;
		uv_close(h, endpoint_delete_cb);
	}
}

// Wire an endpoint to mux stream `id`: deliver DATA to the socket (buffering
// until it is connected), tear it down on CLOSE, and resume ingress once the
// mux drains. Does NOT start reading — the caller does that once the socket is
// connected.
inline void bind_endpoint(Mux* mux, uint32_t id, Endpoint* ep) {
	ep->mux = mux;
	ep->stream_id = id;
	ep->tcp.data = ep;

	mux->streams[id] = Stream{
		id,
		[ep](std::string_view msg) {
			if (!ep->connected)
				ep->pending.append(msg.data(), msg.size());
			else
				write_copy(reinterpret_cast<uv_stream_t*>(&ep->tcp), msg);
		},
		[ep]() { endpoint_close(ep); },
		[ep]() { endpoint_resume(ep); }
	};
}
