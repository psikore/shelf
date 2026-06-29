# ppmux

A small proof-of-concept **TCP-over-wss tunnel** that multiplexes many
independent TCP connections over a **single** WebSocket-over-TLS link between a
client and a server, built on [libuv](https://libuv.org/) (event loop + TCP) and
[mbedTLS](https://www.trustedfirmware.org/projects/mbed-tls/) (TLS + the
SHA-1/Base64 the WebSocket handshake needs).

It behaves like a minimal, one-file cousin of
[chisel](https://github.com/jpillora/chisel): the **client** listens locally and
forwards every connection it accepts, through one shared link, to the
**server**, which opens a fresh connection to a fixed upstream service for each
one. All of those logical streams are framed and interleaved over the same
client↔server link — which is now an encrypted WebSocket, so it traverses HTTP
proxies / port 443 and looks like ordinary web traffic.

**Dependencies: libuv + mbedTLS only** (mbedTLS 2.x *or* 3.x — both are supported;
Ubuntu's stock `libmbedtls-dev` 2.28 works as-is). No boost, no OpenSSL, no HTTP
library — the WebSocket upgrade handshake and RFC 6455 frame codec are hand-rolled
([ws.hpp](ws.hpp)), and mbedTLS supplies the crypto primitives.

Verified building and running on both Windows (MSVC, mbedTLS 3.6 from source) and
Linux/WSL (GCC, mbedTLS 2.28 from apt).

```
ppmux client                                            ppmux server
  listens :3000                                           connects :8080
       │                                                        │
  curl ─┤                                                       ├─► python http.server
       │                                                        │
       ▼                                                        ▼
┌──────────────┐  one wss connection (the "mux")    ┌──────────────┐
│   :3000      │═══════════════════════════════════►│    :3390     │
│  (local in)  │◄═══════════════════════════════════│ (tunnel in)  │
└──────────────┘  OPEN/DATA/CLOSE frames, each a     └──────────────┘
                  WebSocket binary message over TLS
```

Each locally accepted connection becomes a **stream** identified by a 32-bit id;
streams are carried as framed messages over the single tunnel socket.

## How it multiplexes

Multiple application connections share one tunnel. Frames tagged with a stream
id keep them separate:

```
   curl #1 ─┐                                                 ┌─► upstream conn #1
   curl #2 ─┤        ┌───────────── one TCP socket ─────────┐ ├─► upstream conn #2
   curl #3 ─┼─►:3000 │  [id=1|DATA] [id=5|DATA] [id=3|OPEN]  │ ┼─► upstream conn #3
   curl #N ─┘        │  [id=1|DATA] [id=7|CLOSE] [id=5|DATA] │ └─► upstream conn #N
                     └──────────────────────────────────────┘
       client                  :3390 (tunnel)                     server → :8080
```

```mermaid
flowchart LR
    c1([curl #1]) --> L
    c2([curl #2]) --> L
    c3([curl #3]) --> L

    subgraph CLIENT["ppmux client"]
        L["local listener :3000"]
    end

    subgraph SERVER["ppmux server"]
        D["frame demux"]
    end

    L ==>|"single TCP connection :3390<br/>OPEN / DATA / CLOSE frames<br/>(streams interleaved by id)"| D

    D --> u1([upstream conn #1]):::up
    D --> u2([upstream conn #2]):::up
    D --> u3([upstream conn #3]):::up

    u1 --> S[("upstream service<br/>:8080")]
    u2 --> S
    u3 --> S

    classDef up fill:#eef;
```

## Quickstart

### 1. Build

The native dependencies (libuv, mbedTLS) are **not** checked in. They live under
`shelf\third_party\` (git-ignored) and are reproduced from pinned upstream tags by
the bootstrap scripts in `shelf\scripts\`. Run the bootstrap once, then build.

#### Windows (MSVC)

Requires Visual Studio 2022 (v143 toolset, C++20) plus git and cmake on PATH
(cmake ships with VS's "C++ CMake tools"). Build the deps, then ppmux:

```powershell
# from the shelf repo root — clones + builds libuv + mbedTLS into shelf\third_party\
pwsh scripts\bootstrap-deps.ps1            # add -Config Release for a release build
```

The prop sheets ([uvlib.props](uvlib.props), [mbedtls.props](mbedtls.props)) find
the deps via `$(DepsRoot)`, which defaults to `..\third_party\` relative to the
project — i.e. exactly what the bootstrap populates:

- **libuv** — `third_party\libuv\include`, lib `third_party\libuv\build\<Config>\libuv.lib`.
- **mbedTLS** — `third_party\mbedtls\include`, libs `mbedtls.lib` `mbedx509.lib`
  `mbedcrypto.lib` under `third_party\mbedtls\build\library\<Config>\` (plus
  `bcrypt.lib`, used by mbedTLS's Windows entropy source).

The build does **not** depend on `$(SolutionDir)`, so it works whether you **open
`ppmux.vcxproj` directly in the VS 2022 IDE** (just press Build) or use MSBuild:

```powershell
& "C:\Program Files\Microsoft Visual Studio\2022\Professional\MSBuild\Current\Bin\MSBuild.exe" `
  ppmux.vcxproj /p:Configuration=Debug /p:Platform=x64
```

If your libuv/mbedTLS live elsewhere, set the **`PPMUX_DEPS_ROOT`** environment
variable to the folder that contains `libuv\` and `mbedtls\` — the prop sheets
honour it over the default. The executable is produced at `x64\Debug\ppmux.exe`
under the project.

#### Linux / WSL (CMake)

On Linux the build consumes libuv + mbedTLS from the **system** (pkg-config /
`find_library`), so the dependency story is the distro package manager rather than
`third_party\`. The bootstrap script installs them:

```bash
# from the shelf repo root
./scripts/bootstrap-deps.sh                # apt / dnf / pacman
cmake -S ppmux -B ppmux/build && cmake --build ppmux/build
```

The executable is produced at `build/ppmux`. Either mbedTLS major version works —
Ubuntu's `libmbedtls-dev` (2.28) is fine; the version differences are handled by
guards in [tls.hpp](tls.hpp) / [ws.hpp](ws.hpp).

### 2. Run a test scenario

Four terminals (start the server **before** the client — the client exits if its
initial connect fails):

```powershell
# 1) An upstream service to tunnel to
python -m http.server 8080

# 2) ppmux server: accept tunnel on :3390, forward each stream to 127.0.0.1:8080
.\ppmux.exe server 3390 127.0.0.1 8080

# 3) ppmux client: connect to the server, listen locally on :3000
.\ppmux.exe client 127.0.0.1 3390 3000

# 4) Drive traffic through the tunnel
curl -v http://127.0.0.1:3000
```

`curl` talks to `:3000` on the client, the request rides the tunnel to the
server, the server relays it to `python` on `:8080`, and the response comes back
the same way.

On Linux/WSL the scenario is identical — use `python3 -m http.server 8080` and
`./build/ppmux ...` in place of `.\ppmux.exe ...`.

### 3. Prove it's really multiplexed

Fire many concurrent requests and watch the connection counts: there will be
many established connections on `:3000` (apps) and `:8080` (upstream), but
**exactly one** on `:3390` (the tunnel).

```powershell
# many concurrent requests through the one tunnel
1..20 | ForEach-Object -Parallel { curl.exe -s http://127.0.0.1:3000/ -o NUL }

# in another terminal, while load runs:
"3000(app) 3390(mux) 8080(upstream):"
3000,3390,8080 | ForEach-Object {
    "{0}: {1}" -f $_, (Get-NetTCPConnection -LocalPort $_ -State Established -EA SilentlyContinue).Count
}
```

### 4. Prove the link is really wss

With the server running, confirm `:3390` speaks TLS and does the WebSocket
upgrade:

```bash
# TLS handshake (self-signed cert; -k / VERIFY_NONE expected):
openssl s_client -connect 127.0.0.1:3390 </dev/null

# WebSocket upgrade over TLS -> "HTTP/1.1 101 Switching Protocols":
curl -k -i --http1.1 \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==" \
  https://127.0.0.1:3390/
```

### Command reference

```
ppmux server <listen_port> <upstream_host> <upstream_port>
ppmux client <server_host>  <server_port>  <local_listen_port>
```

### Debug the server in Visual Studio

To step through the server, run everything *else* from the harness and let VS own
the server process:

1. Set a breakpoint in [server.cpp](server.cpp) (e.g. `on_client_connect`,
   `on_remote_open`, `on_upstream_connect`) and press **F5**. The debug arguments
   are preset to `server 3390 127.0.0.1 8080` in `ppmux.vcxproj.user`.
2. Run the harness (from the shelf root). It starts the upstream, waits for your
   server's port to open, starts the client, and drives traffic:

   ```powershell
   pwsh scripts\run-harness.ps1
   ```

   Press **Enter** to send one request at a time (`curl → client → your server →
   upstream`), so breakpoints hit on demand; **Q** then Enter to quit (the harness
   stops the client + upstream it started, never the server). `-Batch N` fires N
   requests non-interactively; `-Path /foo`, `-Python <path>` as needed.

## Architecture

The two ends are mirror images, so most logic is shared. There are three small
headers and two thin mode entry points.

Only the **mux link** is wrapped in wss; the proxied `Endpoint` sockets stay plain
TCP. The byte pipeline on the mux socket is:

```
uv_tcp_t  <->  mbedTLS  <->  WebSocket frames  <->  mux frames  <->  Streams/Endpoints
ciphertext     plaintext      binary messages       OPEN/DATA/CLOSE
```

| File | Role |
|------|------|
| [main.cpp](main.cpp) | Argument parsing; dispatches to `run_server` / `run_client`. |
| [mux.hpp](mux.hpp) | The inner wire protocol: `Mux`, frame (de)serialization, stream map, write-buffer ownership, flow control. `send_frame` routes through `transport_send`; `mux_feed` consumes decrypted, de-WS-framed plaintext. |
| [tls.hpp](tls.hpp) | `MuxTransport` — the TLS+WebSocket transport: the mbedTLS↔libuv BIO bridge, the `TLS_HS → WS_HS → READY` handshake state machine, `transport_send`, and the single `tls_teardown` path. Holds the embedded POC cert/key. |
| [ws.hpp](ws.hpp) | Transport-agnostic RFC 6455: the HTTP upgrade handshake (`Sec-WebSocket-Accept` via mbedTLS SHA-1/Base64) and a stateful binary-frame codec (masking, control frames, reassembly). |
| [tunnel.hpp](tunnel.hpp) | `Endpoint` — a proxied **plain-TCP** socket bound to one stream. Shared forwarding, teardown, and backpressure used by both ends. Unchanged by the wss work. |
| [server.cpp](server.cpp) | Accepts a tunnel, `tls_init`s it; once the wss link is up, each `OPEN` dials the upstream and binds an `Endpoint`. |
| [client.cpp](client.cpp) | Dials the tunnel, `tls_init`s it; once the wss link is up, starts the local listener and, for each accepted connection, opens a stream and binds an `Endpoint`. |

### Frame format

Each mux frame is a packed 9-byte header followed by an optional payload. This is
the *inner* protocol: every frame is carried as the payload of one WebSocket
binary message, which in turn rides inside the TLS record stream. The framing
below is what `transport_send` hands to the WebSocket encoder and what `mux_feed`
receives back after decryption and WS-decoding.

```
 0        1                        5                        9
 +--------+------------------------+------------------------+-----------...
 |  type  |       stream_id        |        length          |  payload (length bytes)
 | uint8  |    uint32 (LE)         |    uint32 (LE)         |
 +--------+------------------------+------------------------+-----------...

 type:  OPEN(1)  — start of a new stream
        DATA(2)  — payload bytes for a stream
        CLOSE(3) — stream ended
```

Because the link is a byte stream, a WS message (and thus a frame) may arrive
partially, several at once, or split across TLS records / reads. `mux_feed`
accumulates bytes in a per-mux buffer and dispatches only **complete** frames,
keeping any remainder.

### Stream lifecycle

```
client accepts local conn ──► open_stream() ──► [OPEN id] ──► server dials upstream
        local bytes ─────────► [DATA id ...] ─────────────► upstream bytes
        upstream bytes ◄─────── [DATA id ...] ◄───────────── server reads upstream
        either side EOF ─────► [CLOSE id] ────────────────► other side torn down
```

Stream ids are allocated by the opening side (`alloc_stream_id`), which recycles
ids of closed streams and wraps rather than overflowing.

### Notable correctness details

- **Write-buffer ownership** — libuv does not copy buffers handed to `uv_write`,
  and on Windows/IOCP every write is asynchronous. `WriteReq` / `write_copy`
  own a copy of each outbound buffer until the write completes, so nothing
  points at freed or stack memory.
- **`nread == 0` is not EOF** — libuv may call a read callback with `nread == 0`
  to mean "no data right now" (EAGAIN), common on Linux/epoll and rare on
  Windows/IOCP. Only `nread < 0` is treated as end-of-stream; treating `0` as EOF
  would tear a stream down mid-transfer and truncate the response.
- **Graceful close** — `endpoint_close` shuts the write side down with
  `uv_shutdown` (which flushes queued writes, then sends FIN) and closes in the
  shutdown callback. A bare `uv_close` discards still-queued writes — invisible on
  Windows/IOCP but a real truncation on Linux.
- **Idempotent teardown** — a socket can be closed by a local EOF, a connect
  failure, a remote `CLOSE`, or a tunnel drop. `endpoint_close` guards with a
  `shutting` flag and `uv_is_closing` so a handle is never closed twice (which
  would abort under libuv's debug asserts).
- **Connect race** — on the server, `DATA` can arrive before the upstream
  connect finishes; those bytes are buffered in `Endpoint::pending` and flushed
  on connect.
- **Ingress flow control** — if a proxied socket fills the tunnel faster than the
  peer drains it, that socket's reads are paused above a 1 MiB high-water mark
  and resumed once the tunnel's write queue falls below 512 KiB, bounding memory
  use.
- **Lifetime** — the listener/config are heap-allocated to outlive setup, and a
  `Mux` and all its `Endpoint`s are freed when the tunnel connection drops.

### Transport security (POC)

The tunnel is encrypted (TLS, via mbedTLS) and the link is a real WebSocket, so it
traverses HTTP proxies / port 443. But the cert handling is **POC-grade**:

- The server uses an **embedded self-signed cert** ([tls.hpp](tls.hpp),
  `PPMUX_TEST_CERT`) and the client connects with `MBEDTLS_SSL_VERIFY_NONE`. That
  means the connection is encrypted but **not authenticated** — it stops passive
  eavesdropping but not an active MITM. Production use needs a real cert plus
  client-side CA verification or key pinning. The embedded key is public; do not
  reuse it for anything real.

### Limitations (it's a POC)

- Per-stream **egress** flow control is still not implemented: the ingress
  watermark bounds the producer side, but a slow application socket cannot pause
  just its own stream without head-of-line-blocking the shared tunnel. WebSocket
  does not add per-stream windowing — only an HTTP/2 transport would have.
- One upstream target per server, fixed at startup.
- IPv4 only; one tunnel client per server process is the tested path.
- The WebSocket layer assumes both ends are ppmux: it sends unfragmented binary
  messages and does a fixed `GET /` upgrade (no subprotocol negotiation, no path
  routing).
