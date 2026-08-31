#!/usr/bin/env python3
"""
sharkd TLS-decryption demo.

Drives `sharkd` (Wireshark's JSON-RPC engine) over stdio to:
  1. point the TLS dissector at a (pre)master-secret keylog file,
  2. load a capture,
  3. reveal the protocols hiding *inside* TLS (protocol hierarchy),
  4. list the decrypted application-layer frames, and
  5. dump the full dissection tree of one decrypted frame.

sharkd speaks JSON-RPC 2.0: one JSON object per line on stdin, one
response object per line on stdout. We keep the process open and talk
to it request/response, which is exactly how the Wireshark UI uses it.

Usage:
    python3 sharkd_decrypt_demo.py [capture.pcapng] [keylog.txt]

Defaults: dump.pcapng + premaster.txt in this directory.
"""

import json
import os
import subprocess
import sys


class Sharkd:
    """Minimal line-oriented JSON-RPC 2.0 client for `sharkd -`."""

    def __init__(self, sharkd_bin="sharkd"):
        self.proc = subprocess.Popen(
            [sharkd_bin, "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,   # sharkd chatters version info to stderr
            text=True,
            bufsize=1,
        )
        self._id = 0

    def call(self, method, params=None):
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError(f"sharkd closed the pipe during {method!r}")
        resp = json.loads(line)
        if "error" in resp:
            raise RuntimeError(f"{method} failed: {resp['error']}")
        return resp.get("result")

    def close(self):
        try:
            self.call("bye")
        except Exception:
            pass
        self.proc.stdin.close()
        self.proc.wait(timeout=5)


def print_hierarchy(node, depth=0):
    """Recursively print a sharkd `phs` (protocol hierarchy) tap tree."""
    for child in node.get("protos", []):
        print(f"    {'  ' * depth}{child['proto']:<20} "
              f"frames={child.get('frames')} bytes={child.get('bytes')}")
        print_hierarchy(child, depth + 1)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    capture = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 \
        else os.path.join(here, "dump.pcapng")
    keylog = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 \
        else os.path.join(here, "premaster.txt")

    print(f"capture : {capture}")
    print(f"keylog  : {keylog}\n")

    sd = Sharkd()
    try:
        # 1) Hand the TLS dissector the keylog file. This is the same setting
        #    as Wireshark's Preferences > Protocols > TLS > "(Pre)-Master-Secret
        #    log filename". Set it BEFORE load so first dissection is decrypted.
        sd.call("setconf", {"name": "tls.keylog_file", "value": keylog})

        # 2) Load the capture.
        sd.call("load", {"file": capture})

        # 3) Protocol hierarchy of the DECRYPTED capture. Anything nested under
        #    `tls` (http, http2, grpc, ...) only appears because decryption worked.
        print("=== Decrypted protocol hierarchy (sharkd 'phs' tap) ===")
        phs = sd.call("tap", {"tap0": "phs"})
        print_hierarchy(phs["taps"][0])

        # Which app protocols surfaced under TLS?
        def collect(node, out):
            for c in node.get("protos", []):
                out.add(c["proto"])
                collect(c, out)
        protos = set()
        collect(phs["taps"][0], protos)
        app = sorted(protos & {"http", "http2", "http3", "grpc",
                               "websocket", "data-text-lines"})
        print(f"\n  -> application protocol(s) revealed inside TLS: "
              f"{', '.join(app) or '(none)'}\n")

        # 4) List a few decrypted application-layer frames.
        #    Filter on whatever surfaced (http2 if present, else http).
        app_filter = "http2" if "http2" in protos else "http"
        print(f"=== Decrypted {app_filter.upper()} frames (first 8) ===")
        frames = sd.call("frames", {"filter": app_filter, "limit": 8})
        for fr in frames:
            num, _t, src, dst, proto, length, info = fr["c"]
            print(f"  #{num:<5} {src} -> {dst}  {proto:<6} {info.strip()}")

        # 5) Full dissection tree of the first decrypted frame — proves the
        #    plaintext (request line, headers, body) is really recovered.
        if frames:
            first = frames[0]["num"]
            print(f"\n=== Full dissection of frame #{first} ===")
            tree = sd.call("frame", {"frame": int(first), "proto": True})
            for node in tree.get("tree", []):
                label = node.get("l", "")
                # surface the TLS and HTTP layers plainly
                if any(k in label.lower() for k in
                       ("transport layer security", "hypertext", "http")):
                    print(f"  {label}")
                    for sub in node.get("n", [])[:8]:
                        print(f"      - {sub.get('l','')}")
    finally:
        sd.close()


if __name__ == "__main__":
    main()
