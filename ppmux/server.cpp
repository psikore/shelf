#include "server.hpp"
#include "tunnel.hpp"
#include "tls.hpp"
#include <string>
#include <iostream>

struct ServerConfig {
	std::string upstream_host;
	int upstream_port;
};

// Heap-allocated so the listener handle and its config outlive run_server's
// stack frame (uv_run blocks, but the handle must not dangle if it ever
// returns). Lives for the duration of the process.
struct Listener {
	uv_tcp_t tcp;
	ServerConfig cfg;
};

void on_upstream_connect(uv_connect_t* req, int status) {
	auto* ep = reinterpret_cast<Endpoint*>(req->data);
	delete req;

	if (status < 0) {
		// The stream is in the map with an on_close that closes this socket.
		ep->mux->close_stream(ep->stream_id);
		return;
	}

	ep->connected = true;
	// Flush any DATA that arrived before the connect completed.
	if (!ep->pending.empty()) {
		write_copy((uv_stream_t*)&ep->tcp, ep->pending);
		ep->pending.clear();
	}
	endpoint_start_reading(ep);
}

void on_client_connect(uv_stream_t* server, int status) {
	if (status < 0) return;

	auto* cfg = reinterpret_cast<ServerConfig*>(server->data);
	auto* mux = new Mux;	// freed when the mux connection drops (tls_teardown)
	uv_tcp_init(server->loop, &mux->socket);
	uv_accept(server, (uv_stream_t*)&mux->socket);
	mux->socket.data = mux;

	// Each stream the client opens (once the wss link is up) becomes an outbound
	// connection to upstream.
	mux->on_remote_open = [mux, cfg](uint32_t id) {
		auto* ep = new Endpoint;	// freed by endpoint_close
		ep->connected = false;		// not connected to upstream yet
		uv_tcp_init(mux->socket.loop, &ep->tcp);
		bind_endpoint(mux, id, ep);

		sockaddr_in dest;
		uv_ip4_addr(cfg->upstream_host.c_str(), cfg->upstream_port, &dest);

		auto* req = new uv_connect_t;
		req->data = ep;
		uv_tcp_connect(req, &ep->tcp, (sockaddr*)&dest, on_upstream_connect);
	};

	// Wrap the link in TLS + WebSocket. The server side waits for the client's
	// ClientHello, so nothing to kick — the first read drives tls_pump.
	if (!tls_init(mux, /*is_client=*/false, [] {})) {
		uv_close((uv_handle_t*)&mux->socket, [](uv_handle_t* h) { delete reinterpret_cast<Mux*>(h->data); });
		return;
	}

	uv_read_start((uv_stream_t*)&mux->socket, alloc_cb, mux_socket_read_cb);
}

void run_server(int listen_port, const std::string& upstream_host, int upstream_port) {
	uv_loop_t* loop = uv_default_loop();

	auto* l = new Listener{ {}, { upstream_host, upstream_port } };
	uv_tcp_init(loop, &l->tcp);
	l->tcp.data = &l->cfg;

	sockaddr_in addr;
	uv_ip4_addr("0.0.0.0", listen_port, &addr);
	uv_tcp_bind(&l->tcp, (sockaddr*)&addr, 0);
	uv_listen((uv_stream_t*)&l->tcp, 128, on_client_connect);

	std::cout << "[SERVER] listening on " << listen_port
		<< " (wss) -> upstream " << upstream_host << ":" << upstream_port << "\n";

	uv_run(loop, UV_RUN_DEFAULT);
}
