#!/usr/bin/env python3
"""Board shell over ESP32 TCP23 + HTTP uart. No empty CR trick."""
import json,sys,time,socket,urllib.request,http.cookiejar
IP="192.168.5.110";BASE=f"http://{IP}"
cj=http.cookiejar.MozillaCookieJar("/tmp/bc_cookie")
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
r=urllib.request.Request(BASE+"/api/auth/login",data=json.dumps({"pass":"123456"}).encode(),method="POST")
r.add_header("Content-Type","application/json");op.open(r,timeout=8).read()
def send(s):
    req=urllib.request.Request(BASE+"/api/uart?eol=none",data=s.encode(),method="POST")
    req.add_header("Content-Type","application/octet-stream")
    op.open(req,timeout=8).read()
sock=socket.create_connection((IP,23),timeout=8);sock.settimeout(0.3)
buf=b""
def drain(t):
    global buf
    end=time.time()+t
    while time.time()<end:
        try:
            d=sock.recv(65536)
            if not d: break
            buf+=d
        except socket.timeout: pass
drain(2.0);buf=b""
for cmd in sys.argv[1:]:
    send(cmd+"\r")
    drain(1.5)
time.sleep(1.0);drain(1.0)
print(buf.decode(errors="replace")[-4000:])
