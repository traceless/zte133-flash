#!/usr/bin/env python3
"""P7 T33: cut power during erase / write 25-50-75% / verify, then recover via R1.
Usage: p7_loss.py erase|write25|write50|write75|verify"""
import hashlib, http.client, json, os, subprocess, sys, time, urllib.request
import http.cookiejar

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "..", "..", "tools"))
from bench import HOST   # 工位 serverip，见 bench.env

BOARD = "192.168.9.1"
ESP = "192.168.5.110"
PKG = "/tmp/p7-kernel-dtb.pkg"
KERNEL_SHA = "db7c551531f4a15660519918444e55d3ee74d83b94bb047fd53c39f8e8bd05f1"
DTB_SHA = "4d1f3ace0bc3e5aae8223490cd5b63327961f534470398064fc800b790db3696"
KERNEL_LEN = 6868012
KERNEL_CAP = 8388608
OUT = open("/tmp/p7_loss.log", "a", buffering=1)


def log(*a):
    m = " ".join(str(x) for x in a)
    print(m)
    OUT.write(m + "\n")


def req(method, path, body=None, token=None, timeout=10, board=True):
    host = BOARD if board else ESP
    c = http.client.HTTPConnection(host, 80, timeout=timeout)
    h = {"Host": host}
    if token:
        h["X-Bootweb-Token"] = token
    if body is not None:
        h["Content-Length"] = str(len(body))
        h["Content-Type"] = "application/octet-stream"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    d = r.read()
    c.close()
    return r.status, d


def state():
    try:
        return json.loads(req("GET", "/api/state")[1])
    except Exception:
        return None


def esp_login():
    cj = http.cookiejar.MozillaCookieJar("/tmp/bc_cookie")
    cj.load(ignore_discard=True, ignore_expires=True)
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    r = urllib.request.Request(f"http://{ESP}/api/auth/login",
                               data=json.dumps({"pass": "123456"}).encode(), method="POST")
    r.add_header("Content-Type", "application/json")
    op.open(r, timeout=8).read()


def esp_post(path, obj):
    cj = http.cookiejar.MozillaCookieJar("/tmp/bc_cookie")
    cj.load(ignore_discard=True, ignore_expires=True)
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    r = urllib.request.Request(f"http://{ESP}{path}", data=json.dumps(obj).encode(), method="POST")
    r.add_header("Content-Type", "application/json")
    return op.open(r, timeout=8).read().decode(errors="replace")


def run(cmd, timeout):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def wait_state(pred, seconds, label):
    end = time.time() + seconds
    while time.time() < end:
        s = state()
        if s and pred(s):
            return s
        time.sleep(0.2)
    raise RuntimeError(label + ": timeout")


def enter_bootweb():
    for a in range(2):
        rc, out = run("python3 /home/doctor/code/skd840n/tools/uboot_interrupt.py", 120)
        if "PROMPT SEEN" in out:
            break
    else:
        raise RuntimeError("no U-Boot prompt")
    rc, out = run('P7_WAIT=45 python3 /tmp/p7_ub.py "setenv ipaddr 192.168.5.200" '
                  f'"setenv serverip {HOST}" "ping 192.168.5.112" '
                  '"tftpboot 0x98000000 bootweb-write.img"', 240)
    if "Bytes transferred = 104" not in out:
        rc, tail = run("python3 /tmp/p7_log.py 40", 30)
        if "Bytes transferred = 104" not in tail:
            raise RuntimeError("tftpboot failed")
    run('P7_WAIT=3 python3 /tmp/p7_ub.py "bootm 0x98000000"', 40)
    wait_state(lambda s: s["state"] == "idle" and s["id"] == "0", 60, "bootweb idle")


def cut_condition(kind):
    if kind == "erase":
        return lambda s: s["phase"] == "erase" and s["total"] == KERNEL_CAP and s["done"] >= 4194304
    if kind.startswith("write"):
        pct = int(kind[5:]) / 100.0
        return lambda s: s["phase"] == "write" and s["total"] == KERNEL_LEN and s["done"] >= KERNEL_LEN * pct
    return lambda s: s["phase"] == "verify" and s["total"] == KERNEL_LEN and s["done"] >= KERNEL_LEN * 0.5


def inject(kind):
    log(f"### injection {kind} {time.strftime('%H:%M:%S')}")
    enter_bootweb()
    pkg = open(PKG, "rb").read()
    s = state()
    st, body = req("POST", "/api/upload", body=pkg, token=s["token"], timeout=60)
    up = json.loads(body)
    if up["state"] != "ready":
        raise RuntimeError("upload not ready")
    st, body = req("POST", "/api/confirm", body=f"{up['id']}\n{up['result']['sha256']}\n".encode(),
                   token=s["token"], timeout=20)
    if st != 202:
        raise RuntimeError("confirm rejected")
    cond = cut_condition(kind)
    deadline = time.time() + 60
    seen = None
    while time.time() < deadline:
        s = state()
        if s and s["state"] in ("success", "failed"):
            raise RuntimeError("task finished before cut: " + s["state"])
        if s and cond(s):
            seen = (s["phase"], s["done"], s["total"])
            try:
                esp_post("/api/power", {"action": "cycle", "holdMs": 1000})
            except Exception:
                pass
            break
        time.sleep(0.015)
    if not seen:
        raise RuntimeError("condition never observed")
    log(f"cut at phase={seen[0]} done={seen[1]} total={seen[2]}")
    time.sleep(3)
    # recovery (R1): power cycle -> U-Boot -> bootweb -> reinstall -> reboot -> hash check
    enter_bootweb()
    s = state()
    log("after cut board state:", (s or {}).get("state"), (s or {}).get("error"))
    rc, out = run(f"python3 /tmp/p7_client.py install {PKG}", 300)
    log(out[-600:])
    if rc != 0 or "final success" not in out:
        raise RuntimeError("recovery install failed")
    run("python3 /tmp/p7_client.py reboot", 40)
    time.sleep(50)
    ok = False
    for _ in range(5):
        rc, out = run("python3 /tmp/p7_sh.py 'ip addr del 192.168.9.1/32 dev lan1 2>/dev/null; "
                      "ip addr add 192.168.9.1/24 dev lan1; echo READY; uname -r'", 45)
        if "READY" in out and "6.18.38" in out:
            ok = True
            break
        time.sleep(8)
    if not ok:
        raise RuntimeError("Linux did not boot after recovery")
    rc, out = run("timeout 20 ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
                  "-o BatchMode=yes root@192.168.9.1 'sha256sum /dev/mtd2 /dev/mtd3'", 40)
    if KERNEL_SHA not in out or DTB_SHA not in out:
        raise RuntimeError("hash mismatch after recovery")
    log(f"### injection {kind}: RECOVERED")
    return True


if __name__ == "__main__":
    esp_login()
    ok = 0
    for k in sys.argv[1:]:
        try:
            inject(k)
            ok += 1
        except Exception as e:
            log(f"### injection {k}: FAIL {e}")
            sys.exit(1)
    log(f"ALL RECOVERED {ok}/{len(sys.argv)-1}")
