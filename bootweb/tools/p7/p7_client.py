#!/usr/bin/env python3
"""Minimal bootweb HTTP client for the P7 write campaign (host 192.168.9.2)."""
import hashlib, http.client, json, sys, time

BOARD = "192.168.9.1"


def req(method, path, *, body=None, token=None, timeout=30):
    c = http.client.HTTPConnection(BOARD, 80, timeout=timeout)
    h = {"Host": BOARD}
    if token:
        h["X-Bootweb-Token"] = token
    if body is not None:
        h["Content-Length"] = str(len(body))
        h["Content-Type"] = "application/octet-stream"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def state():
    st, body = req("GET", "/api/state")
    return st, json.loads(body)


def install(path, do_confirm=True):
    pkg = open(path, "rb").read()
    sha = hashlib.sha256(pkg).hexdigest()
    print("package", len(pkg), "bytes", sha)
    print("local sha256", hashlib.sha256(pkg).hexdigest())
    st, s = state()
    print("state before", st, s["state"], "can_confirm", s["can_confirm"], "token", s["token"][:8])
    if not s["can_confirm"]:
        raise SystemExit("confirm gate locked")
    st, body = req("POST", "/api/upload", body=pkg, token=s["token"], timeout=300)
    print("upload", st, body.decode(errors="replace")[:200])
    s2 = json.loads(body)
    print("upload state", s2["state"], "result sha", s2.get("result", {}).get("sha256"))
    print("writes", json.dumps(s2.get("result", {}).get("writes"), ensure_ascii=False))
    if s2["state"] != "ready":
        raise SystemExit("upload not ready: " + s2.get("error", ""))
    if s2["result"]["sha256"] != sha:
        raise SystemExit("package hash mismatch between host and board")
    if not do_confirm:
        return
    confirm = f"{s2['id']}\n{sha}\n".encode()
    st, body = req("POST", "/api/confirm", body=confirm, token=s["token"])
    print("confirm", st, body.decode(errors="replace")[:200])
    deadline = time.time() + 420
    last = None
    while time.time() < deadline:
        st, s3 = state()
        cur = (s3["state"], s3["phase"], s3["done"], s3["total"], s3["error"])
        if cur != last:
            print("...", cur)
            last = cur
        if s3["state"] in ("success", "failed", "idle", "ready"):
            print("final", s3["state"], "error=", s3["error"])
            return 0 if s3["state"] == "success" else 1
        time.sleep(2)
    print("timeout waiting for completion")
    return 2


def confirm_only():
    st, s = state()
    print("state", st, s["state"], "id", s["id"], "can_confirm", s["can_confirm"])
    if s["state"] != "ready":
        raise SystemExit("board not ready: " + s["state"])
    sha = s["result"]["sha256"]
    print("confirming id", s["id"], "sha", sha)
    st, body = req("POST", "/api/confirm", body=f"{s['id']}\n{sha}\n".encode(), token=s["token"])
    print("confirm", st, body.decode(errors="replace")[:200])
    if st != 202:
        raise SystemExit("confirm rejected")
    deadline = time.time() + 420
    last = None
    while time.time() < deadline:
        st, s3 = state()
        cur = (s3["state"], s3["phase"], s3["done"], s3["total"], s3["error"])
        if cur != last:
            print("...", cur)
            last = cur
        if s3["state"] in ("success", "failed", "idle", "ready"):
            print("final", s3["state"], "error=", s3["error"])
            return 0 if s3["state"] == "success" else 1
        time.sleep(2)
    print("timeout waiting for completion")
    return 2


def reboot():
    st, s = state()
    print("state", s["state"], "can_reboot", s["can_reboot"])
    st, body = req("POST", "/api/reboot", body=b"", token=s["token"])
    print("reboot", st, body.decode(errors="replace")[:120])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "state":
        print(json.dumps(state()[1], indent=1, ensure_ascii=False))
    elif cmd == "install":
        sys.exit(install(sys.argv[2], do_confirm="--no-write" not in sys.argv))
    elif cmd == "upload":
        install(sys.argv[2], do_confirm=False)
    elif cmd == "confirm-only":
        sys.exit(confirm_only())
    elif cmd == "reboot":
        reboot()
