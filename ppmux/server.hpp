#pragma once
#include <string>

void run_server(int listen_port, const std::string& upstream_host, int upstream_port);
