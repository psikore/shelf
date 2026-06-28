#include <iostream>
#include <string>
#include "client.hpp"
#include "server.hpp"

int main(int argc, char** argv) {
	if (argc < 2) {
		std::cerr << "Usage:\n"
			<< " ppmux server <listen port> <upstream_host> <upstream_port>\n"
			<< " ppmux client <server_host> <server_port> <local_listen_port>\n";
		return 1;
	}

	std::string mode = argv[1];
	if (mode == "server") {
		if (argc != 5) {
			std::cerr << "Usage: ppmux server <listen port> <upstream_host> <upstream_port>\n";
			return 1;
		}
		int listen_port = std::stoi(argv[2]);
		std::string upstream_host = argv[3];
		int upstream_port = std::stoi(argv[4]);

		run_server(listen_port, upstream_host, upstream_port);
		return 0;
	}

	if (mode == "client") {
		if (argc != 5) {
			std::cerr << "Usage: mux client <server_host> <server_port> <local_listen_port>\n";
			return 1;
		}
		std::string server_host = argv[2];
		int server_port = std::stoi(argv[3]);
		int local_port = std::stoi(argv[4]);

		run_client(server_host, server_port, local_port);
		return 0;
	}

	std::cerr << "Unknown mode: " << mode << "\n";
	return 1;
}
