# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

ppmux is a proof-of-concept TCP-over-**wss** tunnel: it multiplexes many
independent TCP connections over a single client↔server link that is a WebSocket
(RFC 6455) over TLS. Built on libuv (event loop + TCP) and mbedTLS (TLS + the
SHA-1/Base64 the WebSocket handshake needs). See [README.md](README.md) for the
full protocol diagram, frame format, and the rationale behind each correctness
detail — this file covers only what's needed to build, run, and not regress.

**Dependencies: libuv + mbedTLS only** (mbedTLS 2.x *or* 3.x — version differences
are bridged by guards in [tls.hpp](tls.hpp)/[ws.hpp](ws.hpp): `mbedtls_pk_parse_key`
arg count and `mbedtls_sha1` vs `mbedtls_sha1_ret`). No boost, no OpenSSL, no HTTP
library — the WebSocket handshake and frame codec are hand-rolled, and mbedTLS
supplies SHA-1/Base64/RNG. Verified on Windows (MSVC + mbedTLS 3.6 from source) and
Linux/WSL (GCC + mbedTLS 2.28 from apt).

## Build

This project lives in a multi-project repo (`shelf/`); the working dir is `ppmux/`.
The native deps (libuv, mbedTLS) are **not** checked in — they live under
`shelf/third_party/` (git-ignored at the shelf root) and are reproduced from pinned
upstream tags by `shelf/scripts/bootstrap-deps.{ps1,sh}`. Don't commit them.

### Windows (MSVC) — the primary path
Run `pwsh scripts\bootstrap-deps.ps1` (from the shelf root) once to clone+build
libuv + mbedTLS into `third_party\`, then build ppmux. The prop sheets resolve the
deps root as `$(DepsRoot)`: the `PPMUX_DEPS_ROOT` env var if set, else
`$(ProjectDir)..\third_party\`. **This deliberately does NOT use `$(SolutionDir)`**
so the build works the same in the VS IDE (open `ppmux.vcxproj`, press Build) and
on the command line. Under the deps root:
- libuv: `libuv\include` + `libuv\build\<Config>\libuv.lib` ([uvlib.props](uvlib.props)).
- mbedTLS: `mbedtls\include` + `mbedtls\build\library\<Config>\{mbedtls,mbedx509,mbedcrypto}.lib`
  plus `bcrypt.lib` (Windows entropy uses `BCryptGenRandom`) ([mbedtls.props](mbedtls.props)).

```powershell
& "C:\Program Files\Microsoft Visual Studio\2022\Professional\MSBuild\Current\Bin\MSBuild.exe" `
  ppmux.vcxproj /p:Configuration=Debug /p:Platform=x64
```
Output: `x64\Debug\ppmux.exe` under the project. (Build `third_party` in the same
Config you build ppmux — pass `-Config Release` to the bootstrap for Release.)

### Linux / WSL (CMake)
On Linux the deps come from the **system** (not `third_party/`): `bootstrap-deps.sh`
installs them via the distro package manager.
```bash
./scripts/bootstrap-deps.sh          # apt/dnf/pacman: libuv + mbedTLS + toolchain
cmake -S ppmux -B ppmux/build && cmake --build ppmux/build
```
Output: `build/ppmux`. [CMakeLists.txt](CMakeLists.txt) finds libuv and mbedTLS via
their CMake config packages, falling back to pkg-config / `find_library`.

## Test / run

There is **no automated test suite**. Verification is the manual four-terminal
scenario in [README.md](README.md): an upstream (`python -m http.server 8080`),
the server, the client, then `curl` through the local port. Start the **server
before the client** — the client exits if its initial connect fails. To confirm
multiplexing is real, fire concurrent requests and check that `:3390` (the tunnel)
has exactly one established connection while the app/upstream ports have many.

```
ppmux server <listen_port> <upstream_host> <upstream_port>
ppmux client <server_host>  <server_port>  <local_listen_port>
```

## Architecture

The two tunnel ends are mirror images, so nearly all logic is shared in
header-only files; the `.cpp` files are thin per-mode entry points. **Only the mux
link is wrapped in wss** — the proxied `Endpoint` sockets stay plain TCP. The byte
pipeline on the mux socket is:

```
uv_tcp_t  <->  mbedTLS  <->  WebSocket frames  <->  mux frames  <->  Streams/Endpoints
ciphertext     plaintext      binary messages       OPEN/DATA/CLOSE
```

- [mux.hpp](mux.hpp) — `Mux`: the inner wire protocol. Frame (de)serialization,
  the stream-id map, owned write buffers, watermark flow control. `send_frame`
  routes through `transport_send` (in tls.hpp) instead of writing the socket
  directly; `mux_feed` reassembles frames from decrypted, de-WS-framed plaintext.
- [tls.hpp](tls.hpp) — `MuxTransport`: the TLS+WS transport. mbedTLS↔libuv BIO
  bridge (`bio_send`/`bio_recv`), the `CONNECTING→TLS_HS→WS_HS→READY` state
  machine (`tls_pump`), `transport_send`, `mux_socket_read_cb`, and the single
  `tls_teardown` path. Holds the embedded POC self-signed cert/key.
- [ws.hpp](ws.hpp) — transport-agnostic RFC 6455: the HTTP upgrade handshake
  (`ws_make_accept` via mbedTLS SHA-1/Base64) and a stateful binary-frame codec
  (`ws_encode` / `ws_decode`, masking, control frames).
- [tunnel.hpp](tunnel.hpp) — `Endpoint`: one proxied **plain-TCP** socket bound to
  one stream. `bind_endpoint` wires `on_data`/`on_close`/`on_mux_writable`;
  `endpoint_close` is the single idempotent teardown path. **Unchanged by the wss
  work.**
- [server.cpp](server.cpp) / [client.cpp](client.cpp) — accept/dial the mux,
  `tls_init` it, then on the `on_ready` callback do the old setup (server: wait for
  `OPEN`s → dial upstream; client: `start_local_listener`).
- [main.cpp](main.cpp) — arg parsing → `run_server` / `run_client` (CLI unchanged).

Data flow: app socket → `endpoint_read_cb` → `Mux::send_data` → `transport_send`
(WS-encode + TLS) → wss link → peer's `mux_socket_read_cb` → `tls_pump`
(TLS-decrypt + WS-decode) → `mux_feed` → stream `on_data` → `write_copy` to the
other app socket.

### Invariants — do not regress (each fix is load-bearing, see README)

- **Never hand `uv_write` a buffer you free before completion.** libuv does not
  copy; on Windows/IOCP every write is async. All outbound bytes go through
  `WriteReq`/`write_copy`/`send_frame`, which own a copy until the write callback.
- **`nread == 0` is not EOF** — it means EAGAIN. Only `nread < 0` tears a stream
  down. Treating `0` as EOF truncates transfers (common on Linux/epoll).
- **Close via `endpoint_close` only**, never a bare `uv_close` on a connected
  socket: it `uv_shutdown`s first to flush queued writes, and guards with
  `shutting` + `uv_is_closing` so a handle is never closed twice (a libuv abort).
- **Teardown is reached from four directions** (local EOF, connect failure, remote
  `CLOSE`, tunnel drop); keep all of them idempotent.
- **Flow control is ingress-only**: reads pause above `MUX_WRITE_HWM` (1 MiB) and
  resume below `MUX_WRITE_LWM` (512 KiB) via `resume_reads`. The queue measured is
  now the **ciphertext** queued on the mux socket — still the right thing to
  throttle on. There is still no per-stream egress windowing (WebSocket doesn't
  add it; only the HTTP/2 alternative would have), so a single slow app socket
  head-of-line-blocks the shared tunnel — a known POC limitation.
- **`FrameHeader` is `#pragma pack`ed** and serialized little-endian by raw
  `memcpy`; integrity/confidentiality now come from the TLS layer, but there is
  still no byte-order conversion (little-endian hosts assumed).
- **mbedTLS drives via WANT_READ/WANT_WRITE**, bridged to libuv in tls.hpp. Don't
  treat every negative `ssl_read`/`ssl_write` return as fatal — `WANT_*` and (TLS
  1.3) `MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET` are non-fatal and handled.
- **wss teardown is `tls_teardown`** (not the old raw `mux_read_cb` path): it frees
  the mbedTLS state, closes every stream, then `uv_close`s the mux and frees
  `Mux`+`MuxTransport` in the close callback. Guarded by `closing` for idempotency.
- **POC TLS is encrypt-only**: self-signed embedded cert + client `VERIFY_NONE`.
  It is not authenticated and not production-safe (see README caveats).
