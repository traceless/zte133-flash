#!/usr/bin/env python3
"""Print the last N serial log lines (authenticated)."""
import json, sys, urllib.request, http.cookiejar

lines = sys.argv[1] if len(sys.argv) > 1 else "40"
cj = http.cookiejar.MozillaCookieJar("/tmp/bc_cookie")
cj.load(ignore_discard=True, ignore_expires=True)
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
try:
    data = op.open(f"http://192.168.5.110/api/log?lines={lines}", timeout=8).read()
except Exception:
    req = urllib.request.Request("http://192.168.5.110/api/auth/login",
                                 data=json.dumps({"pass": "123456"}).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    op.open(req, timeout=8).read()
    data = op.open(f"http://192.168.5.110/api/log?lines={lines}", timeout=8).read()
print(data.decode(errors="replace"))
