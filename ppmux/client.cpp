#include "client.hpp"
#include "tunnel.hpp"
#include <iostream>

// Carried on the connect request, then reused as the local listener's context.
// Lives for the duration of the process (one mux per client), so it is never
// freed.
struct ClientCtx {
	Mux* mux;
	int local_port;
};

void on_local_accept(uv_stream_t* listener, int status) {
	if (status < 0) return;
	auto* mux = reinterpret_cast<ClientCtx*>(listener->data)->mux;

	auto* ep = new Endpoint;	// freed by endpoint_close
	uv_tcp_init(listener->loop, &ep->tcp);
	if (uv_accept(listener, (uv_stream_t*)&ep->tcp) != 0) {
		uv_close((uv_handle_t*)&ep->tcp,
			[](uv_handle_t* h) { delete reinterpret_cast<Endpoint*>(h->data); });
		return;
	}

	// The local connection is already established, so the endpoint is connected
	// and can start forwarding immediately.
	uint32_t id = mux->open_stream();
	bind_endpoint(mux, id, ep);
	endpoint_start_reading(ep);

	std::cout << "[CLIENT] local connection -> stream " << id << "\n";
}

void on_mux_connected(uv_connect_t* req, int status) {
	auto* ctx = static_cast<ClientCtx*>(req->data);
	delete req;

	if (status < 0) {
		std::cerr << "[CLIENT] connect to server failed\n";
		delete ctx;
		return;
	}

	Mux* mux = ctx->mux;

	// Read frames coming back from the server (DATA/CLOSE for our streams).
	uv_read_start((uv_stream_t*)&mux->socket, alloc_cb, mux_read_cb);

	auto* listener = new uv_tcp_t;
	uv_tcp_init(mux->socket.loop, listener);
	listener->data = ctx;

	sockaddr_in addr;
	uv_ip4_addr("0.0.0.0", ctx->local_port, &addr);
	uv_tcp_bind(listener, (sockaddr*)&addr, 0);
	uv_listen((uv_stream_t*)listener, 128, on_local_accept);

	std::cout << "[CLIENT] listening locally on " << ctx->local_port << "\n";
}

void run_client(const std::string& server_host, int server_port, int local_port) {
	uv_loop_t* loop = uv_default_loop();

	auto* mux = new Mux;
	uv_tcp_init(loop, &mux->socket);
	mux->socket.data = mux;

	sockaddr_in dest;
	uv_ip4_addr(server_host.c_str(), server_port, &dest);

	auto* req = new uv_connect_t;
	req->data = new ClientCtx{ mux, local_port };
	uv_tcp_connect(req, &mux->socket, (sockaddr*)&dest, on_mux_connected);

	uv_run(loop, UV_RUN_DEFAULT);
}
