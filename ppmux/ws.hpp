#pragma once
// Minimal RFC 6455 WebSocket: the HTTP/1.1 upgrade handshake and a binary-frame
// codec. This layer is transport-agnostic — it knows nothing about TLS or the
// mux; it parses/produces bytes and reports complete messages via callbacks. The
// only dependency is mbedTLS, reused for SHA-1 and Base64 (so the handshake adds
// no library beyond the one we already pull in for TLS).
#include <string>
#include <string_view>
#include <cstdint>
#include <cstring>
#include <cctype>
#include <mbedtls/version.h>	// MBEDTLS_VERSION_NUMBER
#include <mbedtls/sha1.h>
#include <mbedtls/base64.h>

// mbedTLS 3.x renamed the one-shot SHA-1 back to mbedtls_sha1() (returning int);
// 2.x spells the non-deprecated form mbedtls_sha1_ret(). Support both so the
// stock distro package (Ubuntu ships 2.28) and a from-source 3.x both build.
inline int ws_sha1(const unsigned char* in, size_t ilen, unsigned char out[20]) {
#if MBEDTLS_VERSION_NUMBER >= 0x03000000
	return mbedtls_sha1(in, ilen, out);
#else
	return mbedtls_sha1_ret(in, ilen, out);
#endif
}

inline std::string ws_b64(const unsigned char* in, size_t n) {
	size_t olen = 0;
	std::string out;
	out.resize(((n + 2) / 3) * 4 + 1);
	mbedtls_base64_encode(reinterpret_cast<unsigned char*>(out.data()), out.size(), &olen, in, n);
	out.resize(olen);
	return out;
}

// Sec-WebSocket-Accept = base64(SHA1(key + magic GUID)), per RFC 6455 §4.2.2.
inline std::string ws_make_accept(const std::string& key) {
	static const char GUID[] = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
	std::string s = key + GUID;
	unsigned char sha[20];
	ws_sha1(reinterpret_cast<const unsigned char*>(s.data()), s.size(), sha);
	return ws_b64(sha, 20);
}

// Case-insensitive lookup of a single-line HTTP header value in a header block.
inline bool ws_get_header(const std::string& head, const std::string& name, std::string& val) {
	std::string lower = head;
	for (auto& c : lower) c = static_cast<char>(tolower((unsigned char)c));
	std::string key = name;
	for (auto& c : key) c = static_cast<char>(tolower((unsigned char)c));
	key += ":";

	size_t start;
	if (size_t pos = lower.find("\n" + key); pos != std::string::npos)
		start = pos + 1 + key.size();
	else if (lower.compare(0, key.size(), key) == 0)
		start = key.size();
	else
		return false;

	size_t end = head.find("\r\n", start);
	if (end == std::string::npos) end = head.size();
	val = head.substr(start, end - start);

	size_t a = val.find_first_not_of(" \t");
	if (a == std::string::npos) { val.clear(); return true; }
	size_t b = val.find_last_not_of(" \t\r\n");
	val = val.substr(a, b - a + 1);
	return true;
}

inline std::string ws_build_client_request(const std::string& key_b64) {
	return "GET / HTTP/1.1\r\n"
		"Host: ppmux\r\n"
		"Upgrade: websocket\r\n"
		"Connection: Upgrade\r\n"
		"Sec-WebSocket-Key: " + key_b64 + "\r\n"
		"Sec-WebSocket-Version: 13\r\n\r\n";
}

inline std::string ws_build_server_response(const std::string& accept) {
	return "HTTP/1.1 101 Switching Protocols\r\n"
		"Upgrade: websocket\r\n"
		"Connection: Upgrade\r\n"
		"Sec-WebSocket-Accept: " + accept + "\r\n\r\n";
}

inline bool ws_check_client_response(const std::string& head, const std::string& key_b64) {
	if (head.compare(0, 12, "HTTP/1.1 101") != 0) return false;
	std::string acc;
	if (!ws_get_header(head, "Sec-WebSocket-Accept", acc)) return false;
	return acc == ws_make_accept(key_b64);
}

// WebSocket opcodes we care about.
constexpr uint8_t WS_OP_CONT = 0x0;
constexpr uint8_t WS_OP_TEXT = 0x1;
constexpr uint8_t WS_OP_BIN = 0x2;
constexpr uint8_t WS_OP_CLOSE = 0x8;
constexpr uint8_t WS_OP_PING = 0x9;
constexpr uint8_t WS_OP_PONG = 0xA;

// Append one WebSocket frame to `out`. `mask4` is non-null on the client (RFC
// 6455 requires client→server frames to be masked; server→client must not be).
inline void ws_encode(std::string& out, uint8_t opcode, const char* data, size_t len,
	const unsigned char* mask4) {
	out.push_back(static_cast<char>(0x80 | opcode));	// FIN + opcode (unfragmented)

	uint8_t b1 = mask4 ? 0x80 : 0x00;
	if (len < 126) {
		out.push_back(static_cast<char>(b1 | len));
	} else if (len <= 0xFFFF) {
		out.push_back(static_cast<char>(b1 | 126));
		out.push_back(static_cast<char>((len >> 8) & 0xFF));
		out.push_back(static_cast<char>(len & 0xFF));
	} else {
		out.push_back(static_cast<char>(b1 | 127));
		for (int i = 7; i >= 0; --i)
			out.push_back(static_cast<char>((len >> (8 * i)) & 0xFF));
	}

	if (mask4) {
		out.append(reinterpret_cast<const char*>(mask4), 4);
		size_t base = out.size();
		out.resize(base + len);
		for (size_t i = 0; i < len; ++i)
			out[base + i] = static_cast<char>(data[i] ^ mask4[i & 3]);
	} else {
		out.append(data, len);
	}
}

// Stateful decoder: holds bytes that don't yet form a complete frame, plus any
// in-progress fragmented message.
struct WsDecoder {
	std::string buf;	// unparsed bytes carried across reads
	std::string msg;	// reassembled payload of a fragmented message
	uint8_t msg_opcode = 0;
};

// Decode as many complete frames as `buf` holds after appending [data,n).
// - on_msg(payload)  : a complete binary message (text is ignored)
// - on_ping(payload) : a ping; caller should reply with a pong
// - on_close()       : peer sent a close (or a protocol error) — caller tears down
// Returns false once a close/error frame has been seen (caller should stop).
template <class OnMsg, class OnPing, class OnClose>
inline bool ws_decode(WsDecoder& d, const char* data, size_t n,
	OnMsg on_msg, OnPing on_ping, OnClose on_close) {
	d.buf.append(data, n);

	size_t off = 0;
	for (;;) {
		if (d.buf.size() - off < 2) break;
		const unsigned char* p = reinterpret_cast<const unsigned char*>(d.buf.data()) + off;

		bool fin = (p[0] & 0x80) != 0;
		uint8_t opcode = p[0] & 0x0F;
		bool masked = (p[1] & 0x80) != 0;
		uint64_t len = p[1] & 0x7F;
		size_t hdr = 2;

		if (len == 126) {
			if (d.buf.size() - off < 4) break;
			len = (static_cast<uint64_t>(p[2]) << 8) | p[3];
			hdr = 4;
		} else if (len == 127) {
			if (d.buf.size() - off < 10) break;
			len = 0;
			for (int i = 0; i < 8; ++i) len = (len << 8) | p[2 + i];
			hdr = 10;
		}

		size_t maskoff = hdr;
		if (masked) {
			if (d.buf.size() - off < hdr + 4) break;
			hdr += 4;
		}
		if (d.buf.size() - off < hdr + len) break;	// full frame not here yet

		const unsigned char* payload = reinterpret_cast<const unsigned char*>(d.buf.data()) + off + hdr;
		std::string frame;
		frame.resize(len);
		if (masked) {
			const unsigned char* mk = reinterpret_cast<const unsigned char*>(d.buf.data()) + off + maskoff;
			for (uint64_t i = 0; i < len; ++i)
				frame[i] = static_cast<char>(payload[i] ^ mk[i & 3]);
		} else {
			memcpy(frame.data(), payload, len);
		}
		off += hdr + static_cast<size_t>(len);

		switch (opcode) {
		case WS_OP_CONT:
			d.msg.append(frame);
			if (fin) {
				if (d.msg_opcode == WS_OP_BIN) on_msg(std::string_view(d.msg));
				d.msg.clear();
			}
			break;
		case WS_OP_TEXT:
		case WS_OP_BIN:
			if (fin) {
				if (opcode == WS_OP_BIN) on_msg(std::string_view(frame));
			} else {
				d.msg = std::move(frame);
				d.msg_opcode = opcode;
			}
			break;
		case WS_OP_PING:
			on_ping(std::string_view(frame));
			break;
		case WS_OP_PONG:
			break;	// unsolicited pong: ignore
		case WS_OP_CLOSE:
		default:
			on_close();
			d.buf.erase(0, off);
			return false;
		}
	}

	d.buf.erase(0, off);
	return true;
}
