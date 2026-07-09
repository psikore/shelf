#!/usr/bin/env python3
"""wsl-server.py -- run this INSIDE WSL.

Emulates a mesh component that:
  1. listens on 0.0.0.0:9000  (health endpoint the Windows sidecar dials into)
  2. pings the Windows sidecar to verify the WSL -> Windows direction

Bind is 0.0.0.0 (NOT 127.0.0.1) so WSL localhostForwarding exposes it to Windows.
The Windows host is reached via the default gateway (WSL2 NAT mode).
"""
import argparse
import socket
import threading
import time

LISTEN_HOST = "0.0.0.0"   # must be wildcard so Windows can reach us
LISTEN_PORT = 9000        # our health endpoint
PEER_PORT   = 9001        # the Windows sidecar's health endpoint
CHECK_EVERY = 3           # seconds between pings


def windows_host():
    """The Windows host IP == the default route in WSL2 NAT mode."""
    with open("/proc/net/route") as f:
        for line in f.read().splitlines()[1:]:
            fields = line.split()
            if fields[1] == "00000000":               # destination 0.0.0.0
                gw = int(fields[2], 16)               # gateway, little-endian hex
                return socket.inet_ntoa(gw.to_bytes(4, "little"))
    return "127.0.0.1"


def responder():
    """Answer PING -> PONG. This is the health endpoint Windows connects to."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((LISTEN_HOST, LISTEN_PORT))
    srv.listen(5)
    print(f"[server]  listening on {LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    while True:
        conn, addr = srv.accept()
        with conn:
            if conn.recv(64).strip() == b"PING":
                conn.sendall(b"PONG")
                print(f"[server]  <- PING from {addr[0]}  -> PONG", flush=True)


def ping(host, port):
    try:
        with socket.create_connection((host, port), timeout=2) as s:
            s.sendall(b"PING")
            return s.recv(64).strip() == b"PONG"
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description="WSL mesh health-check server.")
    parser.add_argument(
        "windows_host",
        nargs="?",
        help="Windows host IP to ping (default: auto-detected gateway)",
    )
    args = parser.parse_args()

    threading.Thread(target=responder, daemon=True).start()

    if args.windows_host:
        peer = args.windows_host
        print(f"[client]  Windows host (from argument): {peer}", flush=True)
    else:
        peer = windows_host()
        print(f"[client]  Windows host (auto-detected gateway): {peer}", flush=True)

    print(f"[client]  pinging Windows sidecar at {peer}:{PEER_PORT} "
          f"every {CHECK_EVERY}s", flush=True)
    while True:
        ok = ping(peer, PEER_PORT)
        print(f"[client]  WSL -> Windows {peer}:{PEER_PORT}  "
              f"{'OK' if ok else 'DOWN'}", flush=True)
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
