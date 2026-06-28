# ppmux

A small proof-of-concept **TCP-over-TCP tunnel** that multiplexes many
independent TCP connections over a **single** TCP connection between a client
and a server, built on [libuv](https://libuv.org/).

It behaves like a minimal, one-file cousin of
[chisel](https://github.com/jpillora/chisel): the **client** listens locally and
forwards every connection it accepts, through one shared link, to the
**server**, which opens a fresh connection to a fixed upstream service for each
one. All of those logical streams are framed and interleaved over the same
client↔server socket.

```
ppmux client                                            ppmux server
  listens :3000                                           connects :8080
       │                                                        │
  curl ─┤                                                       ├─► python http.server
       │                                                        │
       ▼                                                        ▼
┌──────────────┐   one TCP connection (the "mux")   ┌──────────────┐
│   :3000      │═══════════════════════════════════►│    :3390     │
│  (local in)  │◄═══════════════════════════════════│ (tunnel in)  │
└──────────────┘     OPEN / DATA / CLOSE frames      └──────────────┘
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

#### Windows (MSVC)

Requires Visual Studio 2022 (v143 toolset, C++20) and a built libuv at
`..\libuv` (headers in `..\libuv\include`, lib referenced by
[uvlib.props](uvlib.props)). From a Developer prompt, or directly via MSBuild:

```powershell
& "C:\Program Files\Microsoft Visual Studio\2022\Professional\MSBuild\Current\Bin\MSBuild.exe" `
  ppmux.vcxproj /p:Configuration=Debug /p:Platform=x64 "/p:SolutionDir=D:\projects\cpp\\"
```

The executable is produced at `..\x64\Debug\ppmux.exe`.

#### Linux / WSL (CMake)

Install a toolchain and the system libuv, then build with CMake:

```bash
sudo apt-get install -y build-essential cmake pkg-config libuv1-dev   # Ubuntu/Debian/WSL
cmake -S . -B build
cmake --build build
```

The executable is produced at `build/ppmux`. CMake finds libuv via its CMake
config package if present, otherwise via pkg-config (`libuv.pc`, shipped by
`libuv1-dev`).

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

### Command reference

```
ppmux server <listen_port> <upstream_host> <upstream_port>
ppmux client <server_host>  <server_port>  <local_listen_port>
```

## Architecture

The two ends are mirror images, so most logic is shared. There are three small
headers and two thin mode entry points.

| File | Role |
|------|------|
| [main.cpp](main.cpp) | Argument parsing; dispatches to `run_server` / `run_client`. |
| [mux.hpp](mux.hpp) | The wire protocol: `Mux`, frame (de)serialization, stream map, write-buffer ownership, flow control. |
| [tunnel.hpp](tunnel.hpp) | `Endpoint` — a proxied TCP socket bound to one stream. Shared forwarding, teardown, and backpressure used by both ends. |
| [server.cpp](server.cpp) | Accepts a tunnel; on each `OPEN`, dials the upstream and binds an `Endpoint`. |
| [client.cpp](client.cpp) | Dials the tunnel; for each locally accepted connection, opens a stream and binds an `Endpoint`. |

### Frame format

Every message on the tunnel is a packed 9-byte header followed by an optional
payload:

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

Because TCP is a byte stream, a single read may contain a partial frame, several
frames, or a frame split across reads. `mux_read_cb` accumulates bytes in a
per-mux buffer and dispatches only **complete** frames, keeping any remainder.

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

### Limitations (it's a POC)

- No authentication, encryption, or framing integrity checks on the tunnel.
- Per-stream **egress** flow control is not implemented: the ingress watermark
  bounds the producer side, but a slow application socket cannot pause just its
  own stream without head-of-line-blocking the shared tunnel — that needs a
  windowing protocol (à la HTTP/2).
- One upstream target per server, fixed at startup.
- IPv4 only; one tunnel client per server process is the tested path.
