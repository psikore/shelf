#pragma once
// The mux link's transport: TLS (mbedTLS) wrapping a WebSocket layer (ws.hpp),
// bridged to libuv's async sockets. Layout of one mux connection:
//
//   uv_tcp_t  <->  mbedTLS  <->  WebSocket frames  <->  mux frames (mux.hpp)
//   ciphertext     plaintext      binary messages       OPEN/DATA/CLOSE
//
// mbedTLS uses a blocking-style API (its read/write return WANT_READ/WANT_WRITE
// when they'd block); we drive it from libuv read callbacks via custom BIO
// callbacks backed by an inbound ciphertext queue and async uv_write for output.
//
// Only the mux link is wrapped. Endpoint sockets (the proxied app/upstream
// connections in tunnel.hpp) stay plain TCP.
#include "mux.hpp"
#include "ws.hpp"
#include <string>
#include <functional>
#include <algorithm>

#include <mbedtls/version.h>	// MBEDTLS_VERSION_NUMBER
#include <mbedtls/ssl.h>
#include <mbedtls/entropy.h>
#include <mbedtls/ctr_drbg.h>
#include <mbedtls/x509_crt.h>
#include <mbedtls/pk.h>
#if defined(MBEDTLS_USE_PSA_CRYPTO) || defined(MBEDTLS_PSA_CRYPTO_C)
#include <psa/crypto.h>
#endif

// POC-only self-signed cert/key (CN=ppmux-poc). This authenticates nothing — the
// client uses VERIFY_NONE — it exists so the tunnel is encrypted. NOT for
// production; real use needs a real cert plus client-side CA/pin verification.
static const char PPMUX_TEST_CERT[] = R"PEM(-----BEGIN CERTIFICATE-----
MIIDCTCCAfGgAwIBAgIUSuZ5yuHceSnG2ZqVWUY1iTcKoCswDQYJKoZIhvcNAQEL
BQAwFDESMBAGA1UEAwwJcHBtdXgtcG9jMB4XDTI2MDYyODA3MDMxNloXDTM2MDYy
NTA3MDMxNlowFDESMBAGA1UEAwwJcHBtdXgtcG9jMIIBIjANBgkqhkiG9w0BAQEF
AAOCAQ8AMIIBCgKCAQEArkHhzoTkPZynLssgqO2ZjiooLXH3zQxTzu5GD5TMypUt
A5635TjaCSP6vF2pmerfIjcHAMHdZ4tl2iW1MrzHXYupyvuVnXPaaylRu9QKcqTP
SbjQHfa584/zZtglLp2Zzy0waJp2K2rTPuSpAOwa7hLhTtod80jNpX8W4W4b3RUh
Es3TlEbjNNT6qhr6bNgddrJnHaa2D5J/nCByK99LIGynmsR5WNJETMcylUCIzbfe
6F6owZwyeaTjth7j+X/1DDvSnkUqfv0R+B5GwsooPWcsV0id175uABT8uQNTm6M2
RXXvusHOt5B4zNLffEEMnj0+mskJkKY0Jka2d8R+qQIDAQABo1MwUTAdBgNVHQ4E
FgQUx0HNH3weiyysMcBngvi0C9NhqmEwHwYDVR0jBBgwFoAUx0HNH3weiyysMcBn
gvi0C9NhqmEwDwYDVR0TAQH/BAUwAwEB/zANBgkqhkiG9w0BAQsFAAOCAQEAN2eB
h/NVWA2f/qAILJUGEwmtOKgy9hct5L3xe6MrEoBlotEHv+XBVtZHwx/xOV7r/cYE
6UB4jbbfZcHUamCAyt5iLImxrdYCorz+5M7QNdY0NLOf4PTq6UGRKmSTtYqEA+6O
gzR4bwrldUIR7CYvxRyQihkq5iBAIaPuZ4rbjU4hAOGM55sBPSfBoHLCCkfAyeMp
OdvTTqCliCzBbhOQOfs0dc/0yWiNSW66UfVaxhgzcUDPU3aX3rpjhfnU/krN6yGU
AL/oy9LDAy2hgvL+ZyDlFaTzr00njqL1j1PqlC3q2+1jT+CrkeJIO789lJAIFyVE
RnrjzWxjiVeV7vOuzA==
-----END CERTIFICATE-----
)PEM";

static const char PPMUX_TEST_KEY[] = R"PEM(-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCuQeHOhOQ9nKcu
yyCo7ZmOKigtcffNDFPO7kYPlMzKlS0DnrflONoJI/q8XamZ6t8iNwcAwd1ni2Xa
JbUyvMddi6nK+5Wdc9prKVG71ApypM9JuNAd9rnzj/Nm2CUunZnPLTBomnYratM+
5KkA7BruEuFO2h3zSM2lfxbhbhvdFSESzdOURuM01PqqGvps2B12smcdprYPkn+c
IHIr30sgbKeaxHlY0kRMxzKVQIjNt97oXqjBnDJ5pOO2HuP5f/UMO9KeRSp+/RH4
HkbCyig9ZyxXSJ3Xvm4AFPy5A1ObozZFde+6wc63kHjM0t98QQyePT6ayQmQpjQm
RrZ3xH6pAgMBAAECggEALGYI3I+rf688QYXryl7PcxN2rS2Oj6YGbID1RN8K1srv
by6veC3mD9Ik/n12ywq204blt+GtQcaYqt5Urpq+ySzelCNJ2ZY9HnSmqI68Ir2v
Ov9lt1y3wED7KUcFIj1xhQHkhaJlXWaYcDvee6esrOAOnAKjAuuXygT5lXJykv91
jDLjRN4by3GigUzW56Lyi6ggcfPM6VmFqd7llzEivRxQuGbO5EyBZe7apW6jc+e1
sjUh21MiwMtFOnRnPB801OLR6+6l0tc3UqLoa/UO7yS2ojC3pYJ19+VXCxvCh0dc
aZJnQzfa7M4b+MveMRn7GQwBZe2TjZmsFo0n7p0sAQKBgQDWGMK60IGjKL9kV6I4
VMinugYjHijXqpKk+x4fiqp2syI+8SgULaR5vc0dBHdU6m6gKjU/cY4zRoPBIC2u
kFjU1Kj6t6ylsL74rp5O2alwE7yc72zZYkYDUSV5rADN+LyoRYEQODB08zh9Y3zb
kCeonUAzLyYSuqCzFwUD9NMEwQKBgQDQXPvtUeZqrLuvmrENFjkQ4RboYLAE44lM
PgW8C6epT9axE3bvxrUjt8jcvmwo109aXvFEgskgxq0jmg5+9jFiFBJqwwykDvRx
/t06IMm3dFWg/fXsxsEvvq0NXKCvG0hfUUK2RmQfGYnbmcj0DhIHU5Nvx4RHdcDq
z4VsTFjr6QKBgQCk/J/T5yp/2b7kTMQuNOgMmUZxeaRvznsDuKEWHX4Pyyvw5VbF
dgbx6lpOqkprnd1ygBRYt+Glkgmmom2RwJs0KE2wKCtb5EDG04obqZDxVcRcDAYN
37WkiLwgb3SPRcfcxPMY1LRC68v0lN57NTPatJPs3cCxXjDI0kyDKAAWAQKBgQDN
qfpA1YZJ5RWcz2PTNww8zPB/jnAvYygySUX/xsFHLbcMMdpD8i75gn6Q5KR964g3
+17J8Q31fCWJ7pZAW2GDHazQFJZ1mQ1PN/HFXne8zOd4cTQ88jHdnqfReIxiStu0
udDPect5pwub5r+jpf/Fm4j73EOFBYXWP9/CddmPgQKBgBv+h1nNlFSa4erG8xGm
4XP5SmjntYZXJlHlMbH6lo6VMh/VykA8O+ypoy6nJPRIk7UlKsCSV72AAfVT3B1i
gGm/M4M3a3k5gSqrB98yPNhMEDJVUgOOq2rJfiqFYXoGy3I/wQX1GdWn4JJY3lXJ
NS0FeQzwJcMsafw73W4xKpR7
-----END PRIVATE KEY-----
)PEM";

struct MuxTransport {
	enum Phase { TLS_HS, WS_HS, READY } phase = TLS_HS;

	mbedtls_ssl_context ssl;
	mbedtls_ssl_config conf;
	mbedtls_entropy_context entropy;
	mbedtls_ctr_drbg_context drbg;
	mbedtls_x509_crt cert;	// server only
	mbedtls_pk_context pkey;	// server only

	std::string inbuf;		// ciphertext from uv read, consumed by bio_recv
	std::string http_buf;	// plaintext accumulated during the WS handshake
	std::string ws_key_b64;	// client: the Sec-WebSocket-Key we sent
	WsDecoder ws;

	Mux* mux = nullptr;
	bool is_client = false;
	bool closing = false;
	std::function<void()> on_ready;	// fired once the link is fully up
};

// Forward declarations (definitions reference each other).
inline void tls_write_plain(MuxTransport* t, const char* data, size_t len);
inline void tls_teardown(Mux* mux);
inline void tls_pump(MuxTransport* t);

// --- mbedTLS BIO bridge --------------------------------------------------------

// Output: copy ciphertext into an owned buffer and queue an async uv_write. We
// always accept the bytes (they're buffered by libuv), so report the full length.
inline int bio_send(void* ctx, const unsigned char* buf, size_t len) {
	auto* t = static_cast<MuxTransport*>(ctx);
	if (t->closing || uv_is_closing(reinterpret_cast<uv_handle_t*>(&t->mux->socket)))
		return MBEDTLS_ERR_SSL_INTERNAL_ERROR;

	auto* wr = new WriteReq;
	wr->data = new char[len];
	memcpy(wr->data, buf, len);
	wr->mux = t->mux;	// so the completion can resume paused ingress reads
	wr->req.data = wr;

	uv_buf_t b = uv_buf_init(wr->data, static_cast<unsigned int>(len));
	int rc = uv_write(&wr->req, reinterpret_cast<uv_stream_t*>(&t->mux->socket), &b, 1,
		[](uv_write_t* r, int) {
			auto* wr = static_cast<WriteReq*>(r->data);
			Mux* mux = wr->mux;
			delete[] wr->data;
			delete wr;
			if (mux) mux->resume_reads();
		});
	if (rc != 0) {
		delete[] wr->data;
		delete wr;
		return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
	}
	return static_cast<int>(len);
}

// Input: hand mbedTLS whatever ciphertext we've buffered; WANT_READ when empty so
// it yields back to the libuv loop until the next read callback feeds more.
inline int bio_recv(void* ctx, unsigned char* buf, size_t len) {
	auto* t = static_cast<MuxTransport*>(ctx);
	if (t->inbuf.empty())
		return MBEDTLS_ERR_SSL_WANT_READ;
	// Note: avoid std::min — <windows.h> (via uv.h) defines a min() macro.
	size_t n = len < t->inbuf.size() ? len : t->inbuf.size();
	memcpy(buf, t->inbuf.data(), n);
	t->inbuf.erase(0, n);
	return static_cast<int>(n);
}

// --- plaintext write through TLS ----------------------------------------------

// Encrypt and queue [data,len). bio_send never blocks, so ssl_write makes full
// progress; the loop only guards partial writes.
inline void tls_write_plain(MuxTransport* t, const char* data, size_t len) {
	size_t off = 0;
	while (off < len) {
		int n = mbedtls_ssl_write(&t->ssl,
			reinterpret_cast<const unsigned char*>(data) + off, len - off);
		if (n == MBEDTLS_ERR_SSL_WANT_READ || n == MBEDTLS_ERR_SSL_WANT_WRITE)
			continue;
		if (n < 0) { tls_teardown(t->mux); return; }
		off += static_cast<size_t>(n);
	}
}

// mux.hpp's send_frame routes here: WS-frame the mux frame (masked on the client)
// and write it through TLS. Only valid once the link is READY.
inline void transport_send(Mux* mux, const char* data, size_t len) {
	auto* t = mux->transport;
	if (!t || t->closing || t->phase != MuxTransport::READY) return;

	unsigned char mask[4];
	const unsigned char* mp = nullptr;
	if (t->is_client) { mbedtls_ctr_drbg_random(&t->drbg, mask, 4); mp = mask; }

	std::string wsf;
	ws_encode(wsf, WS_OP_BIN, data, len, mp);
	tls_write_plain(t, wsf.data(), wsf.size());
}

// Feed decrypted application bytes through the WebSocket decoder, dispatching
// complete messages into the mux, answering pings, and tearing down on close.
inline void tls_feed_ws(MuxTransport* t, const char* data, size_t n) {
	Mux* mux = t->mux;
	ws_decode(t->ws, data, n,
		[mux](std::string_view m) { mux_feed(mux, m.data(), m.size()); },
		[t](std::string_view ping) {
			unsigned char mask[4];
			const unsigned char* mp = nullptr;
			if (t->is_client) { mbedtls_ctr_drbg_random(&t->drbg, mask, 4); mp = mask; }
			std::string pong;
			ws_encode(pong, WS_OP_PONG, ping.data(), ping.size(), mp);
			tls_write_plain(t, pong.data(), pong.size());
		},
		[mux]() { tls_teardown(mux); });
}

// --- the handshake/read state machine -----------------------------------------

// Drive whatever phase we're in as far as it'll go with the ciphertext buffered
// so far. Called once on the client to kick the handshake, and again on every mux
// read. Phases fall through, so a single call can complete TLS, do the WS upgrade,
// and start delivering application data if all the bytes are already present.
inline void tls_pump(MuxTransport* t) {
	if (t->closing) return;
	Mux* mux = t->mux;

	if (t->phase == MuxTransport::TLS_HS) {
		int r = mbedtls_ssl_handshake(&t->ssl);
		if (r == MBEDTLS_ERR_SSL_WANT_READ || r == MBEDTLS_ERR_SSL_WANT_WRITE) return;
		if (r != 0) { std::cerr << "[TLS] handshake failed: " << r << "\n"; tls_teardown(mux); return; }
		t->phase = MuxTransport::WS_HS;
		if (t->is_client) {
			std::string req = ws_build_client_request(t->ws_key_b64);
			tls_write_plain(t, req.data(), req.size());
			if (t->closing) return;
		}
	}

	if (t->phase == MuxTransport::WS_HS) {
		char tmp[4096];
		for (;;) {
			int n = mbedtls_ssl_read(&t->ssl, reinterpret_cast<unsigned char*>(tmp), sizeof(tmp));
			if (n == MBEDTLS_ERR_SSL_WANT_READ || n == MBEDTLS_ERR_SSL_WANT_WRITE) break;
#ifdef MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET
			if (n == MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET) continue;	// TLS 1.3 post-handshake ticket
#endif
			if (n <= 0) { tls_teardown(mux); return; }
			t->http_buf.append(tmp, n);
			if (t->http_buf.size() > 64 * 1024) { tls_teardown(mux); return; }	// header flood guard
		}

		size_t hdr_end = t->http_buf.find("\r\n\r\n");
		if (hdr_end == std::string::npos) return;	// upgrade not complete yet

		std::string head = t->http_buf.substr(0, hdr_end);
		std::string rest = t->http_buf.substr(hdr_end + 4);	// app bytes after the header
		t->http_buf.clear();

		if (t->is_client) {
			if (!ws_check_client_response(head, t->ws_key_b64)) {
				std::cerr << "[WS] bad server upgrade response\n";
				tls_teardown(mux);
				return;
			}
		} else {
			std::string key;
			if (!ws_get_header(head, "Sec-WebSocket-Key", key)) {
				std::cerr << "[WS] client upgrade missing key\n";
				tls_teardown(mux);
				return;
			}
			std::string resp = ws_build_server_response(ws_make_accept(key));
			tls_write_plain(t, resp.data(), resp.size());
			if (t->closing) return;
		}

		t->phase = MuxTransport::READY;
		if (t->on_ready) t->on_ready();
		if (!rest.empty()) { tls_feed_ws(t, rest.data(), rest.size()); if (t->closing) return; }
	}

	if (t->phase == MuxTransport::READY) {
		char tmp[16384];
		for (;;) {
			int n = mbedtls_ssl_read(&t->ssl, reinterpret_cast<unsigned char*>(tmp), sizeof(tmp));
			if (n == MBEDTLS_ERR_SSL_WANT_READ || n == MBEDTLS_ERR_SSL_WANT_WRITE) break;
#ifdef MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET
			if (n == MBEDTLS_ERR_SSL_RECEIVED_NEW_SESSION_TICKET) continue;	// TLS 1.3 post-handshake ticket
#endif
			if (n <= 0) { tls_teardown(mux); return; }	// close_notify or error
			tls_feed_ws(t, tmp, n);
			if (t->closing) return;
		}
	}
}

// libuv read callback for the mux socket: route ciphertext into mbedTLS and pump.
inline void mux_socket_read_cb(uv_stream_t* s, ssize_t nread, const uv_buf_t* buf) {
	auto* mux = reinterpret_cast<Mux*>(s->data);
	if (nread < 0) { delete[] buf->base; tls_teardown(mux); return; }
	if (nread == 0) { delete[] buf->base; return; }	// EAGAIN, not EOF

	mux->transport->inbuf.append(buf->base, nread);
	delete[] buf->base;
	tls_pump(mux->transport);
}

// --- lifecycle ----------------------------------------------------------------

// Free mbedTLS state and tear down the whole mux: every proxied connection on it
// dies, then the socket closes and the Mux + transport are freed in the close
// callback. Idempotent (mux drop, TLS/WS error, and remote close all land here).
inline void tls_teardown(Mux* mux) {
	auto* t = mux->transport;
	if (!t || t->closing) return;
	t->closing = true;

	for (auto& [id, st] : mux->streams)
		if (st.on_close) st.on_close();
	mux->streams.clear();

	mbedtls_ssl_free(&t->ssl);
	mbedtls_ssl_config_free(&t->conf);
	mbedtls_ctr_drbg_free(&t->drbg);
	mbedtls_entropy_free(&t->entropy);
	mbedtls_x509_crt_free(&t->cert);
	mbedtls_pk_free(&t->pkey);

	uv_close(reinterpret_cast<uv_handle_t*>(&mux->socket), [](uv_handle_t* h) {
		Mux* m = reinterpret_cast<Mux*>(h->data);
		delete m->transport;
		delete m;
	});
}

// Initialize TLS for a mux that has just connected/accepted. `on_ready` fires once
// the TLS + WebSocket handshakes both complete. Returns false on setup failure.
inline bool tls_init(Mux* mux, bool is_client, std::function<void()> on_ready) {
#if defined(MBEDTLS_USE_PSA_CRYPTO) || defined(MBEDTLS_PSA_CRYPTO_C)
	// mbedTLS 3.6+ requires the PSA crypto subsystem to be up before any handshake
	// (TLS 1.3 and USE_PSA paths). Idempotent; do it once.
	static bool psa_ready = false;
	if (!psa_ready) { psa_crypto_init(); psa_ready = true; }
#endif

	auto* t = new MuxTransport;
	mux->transport = t;
	mux->is_client = is_client;
	t->mux = mux;
	t->is_client = is_client;
	t->on_ready = std::move(on_ready);

	mbedtls_ssl_init(&t->ssl);
	mbedtls_ssl_config_init(&t->conf);
	mbedtls_ctr_drbg_init(&t->drbg);
	mbedtls_entropy_init(&t->entropy);
	mbedtls_x509_crt_init(&t->cert);
	mbedtls_pk_init(&t->pkey);

	auto fail = [&](const char* what) {
		std::cerr << "[TLS] init failed: " << what << "\n";
		mbedtls_ssl_free(&t->ssl);
		mbedtls_ssl_config_free(&t->conf);
		mbedtls_ctr_drbg_free(&t->drbg);
		mbedtls_entropy_free(&t->entropy);
		mbedtls_x509_crt_free(&t->cert);
		mbedtls_pk_free(&t->pkey);
		delete t;
		mux->transport = nullptr;
		return false;
	};

	const char* pers = "ppmux";
	if (mbedtls_ctr_drbg_seed(&t->drbg, mbedtls_entropy_func, &t->entropy,
		reinterpret_cast<const unsigned char*>(pers), strlen(pers)) != 0)
		return fail("drbg seed");

	int endpoint = is_client ? MBEDTLS_SSL_IS_CLIENT : MBEDTLS_SSL_IS_SERVER;
	if (mbedtls_ssl_config_defaults(&t->conf, endpoint,
		MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT) != 0)
		return fail("config defaults");

	mbedtls_ssl_conf_rng(&t->conf, mbedtls_ctr_drbg_random, &t->drbg);

	if (is_client) {
		// POC: self-signed server cert, so don't verify it (encrypt-only).
		mbedtls_ssl_conf_authmode(&t->conf, MBEDTLS_SSL_VERIFY_NONE);
	} else {
		// sizeof includes the terminating NUL, which mbedTLS PEM parsing requires.
		if (mbedtls_x509_crt_parse(&t->cert,
			reinterpret_cast<const unsigned char*>(PPMUX_TEST_CERT), sizeof(PPMUX_TEST_CERT)) != 0)
			return fail("parse cert");
		// mbedTLS 3.x added an RNG to pk_parse_key (for blinding); 2.x has neither.
#if MBEDTLS_VERSION_NUMBER >= 0x03000000
		if (mbedtls_pk_parse_key(&t->pkey,
			reinterpret_cast<const unsigned char*>(PPMUX_TEST_KEY), sizeof(PPMUX_TEST_KEY),
			nullptr, 0, mbedtls_ctr_drbg_random, &t->drbg) != 0)
			return fail("parse key");
#else
		if (mbedtls_pk_parse_key(&t->pkey,
			reinterpret_cast<const unsigned char*>(PPMUX_TEST_KEY), sizeof(PPMUX_TEST_KEY),
			nullptr, 0) != 0)
			return fail("parse key");
#endif
		if (mbedtls_ssl_conf_own_cert(&t->conf, &t->cert, &t->pkey) != 0)
			return fail("own cert");
	}

	if (mbedtls_ssl_setup(&t->ssl, &t->conf) != 0)
		return fail("ssl setup");

	if (is_client) {
		mbedtls_ssl_set_hostname(&t->ssl, "ppmux-poc");	// SNI; harmless with VERIFY_NONE
		unsigned char raw[16];
		mbedtls_ctr_drbg_random(&t->drbg, raw, sizeof(raw));
		t->ws_key_b64 = ws_b64(raw, sizeof(raw));
	}

	mbedtls_ssl_set_bio(&t->ssl, t, bio_send, bio_recv, nullptr);
	return true;
}
