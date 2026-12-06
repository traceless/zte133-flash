#!/usr/bin/env python3
"""Send U-Boot commands over ESP32 TCP23 without the empty-CR repeat."""
import os, socket, sys, time, urllib.request, http.cookiejar

IP = os.environ.get("ESP32_IP", "192.168.5.110"); BASE = f"http://{IP}"
cj = http.cookiejar.MozillaCookieJar("/tmp/bc_cookie")
cj.load(ignore_discard=True, ignore_expires=True)
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def send(raw):
    req = urllib.request.Request(BASE + "/api/uart?eol=none", data=raw + b"\r", method="POST")
    req.add_header("Content-Type", "application/octet-stream")
    op.open(req, timeout=8).read()


s = socket.create_connection((IP, 23), timeout=8)
s.settimeout(0.2)


def drain(sec):
    end = time.time() + sec; buf = b""
    while time.time() < end:
        try:
            d = s.recv(65536)
            if not d:
                break
            buf += d
        except socket.timeout:
            pass
    return buf


drain(2.5)  # discard the 32 KiB replay
wait = float(os.environ.get("P7_WAIT", "25"))
for cmd in sys.argv[1:]:
    send(cmd.encode())
    t0 = time.time(); out = b""
    while time.time() - t0 < wait:
        out += drain(0.3)
        text = out.decode(errors="replace").replace("\r", "")
        if text.rstrip().endswith("=>"):
            break
    print(f"=== {cmd}\n{out.decode(errors='replace')}\n")
