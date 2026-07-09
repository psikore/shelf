#!/usr/bin/env python3
r"""win-client.py -- run this ON WINDOWS, from D:\playground.

Emulates the sidecar that:
  1. connects into the WSL relay (localhost:9000, via WSL localhostForwarding)
     and pings it to verify the Windows -> WSL direction
  2. listens on 0.0.0.0:9001 so the WSL server can ping us back

Run:  python win-client.py
"""
import socket
import threading
import time

LISTEN_HOST = "0.0.0.0"    # so the WSL server (via gateway) can reach us
LISTEN_PORT = 9001         # our health endpoint
PEER_HOST   = "localhost"  # the WSL relay -- localhostForwarding routes this into WSL
PEER_PORT   = 9000
CHECK_EVERY = 3            # seconds between pings


def responder():
    """Answer PING -> PONG. This is the health endpoint the WSL server dials."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((LISTEN_HOST, LISTEN_PORT))
    srv.listen(5)
    print(f"[sidecar] listening on {LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    while True:
        conn, addr = srv.accept()
        with conn:
            if conn.recv(64).strip() == b"PING":
                conn.sendall(b"PONG")
                print(f"[sidecar] <- PING from {addr[0]}  -> PONG", flush=True)


def ping(host, port):
    try:
        with socket.create_connection((host, port), timeout=2) as s:
            s.sendall(b"PING")
            return s.recv(64).strip() == b"PONG"
    except OSError:
        return False


def main():
    threading.Thread(target=responder, daemon=True).start()
    print(f"[client]  pinging WSL relay at {PEER_HOST}:{PEER_PORT} "
          f"every {CHECK_EVERY}s", flush=True)
    while True:
        ok = ping(PEER_HOST, PEER_PORT)
        print(f"[client]  Windows -> WSL {PEER_HOST}:{PEER_PORT}  "
              f"{'OK' if ok else 'DOWN'}", flush=True)
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
