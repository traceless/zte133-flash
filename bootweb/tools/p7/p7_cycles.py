#!/usr/bin/env python3
"""P7 T32 driver: 8 more bootweb sessions = installs #3..#10.
Each cycle: power-cycle/interrupt -> tftp+bootm -> upload+confirm -> reboot -> Linux boot + hash check."""
import json, os, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "..", "..", "tools"))
from bench import HOST   # 工位 serverip，见 bench.env

BOARD = "192.168.9.1"
KERNEL_SHA = "db7c551531f4a15660519918444e55d3ee74d83b94bb047fd53c39f8e8bd05f1"
DTB_SHA = "4d1f3ace0bc3e5aae8223490cd5b63327961f534470398064fc800b790db3696"
PKG = "/tmp/p7-kernel-dtb.pkg"
LOG = open("/tmp/p7_cycles.log", "a", buffering=1)


def log(*a):
    msg = " ".join(str(x) for x in a)
    print(msg)
    LOG.write(msg + "\n")


def run(cmd, timeout):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def state():
    try:
        with urllib.request.urlopen(f"http://{BOARD}/api/state", timeout=8) as r:
            return json.load(r)
    except Exception:
        return None


def wait_state(pred, seconds, label):
    end = time.time() + seconds
    while time.time() < end:
        s = state()
        if s and pred(s):
            return s
        time.sleep(1.0)
    raise RuntimeError(f"{label}: timeout")


def uptime_ok():
    """Serial: fix lan1 mask and report uname; retry until OK."""
    for _ in range(5):
        rc, out = run("python3 /tmp/p7_sh.py 'ip addr del 192.168.9.1/32 dev lan1 2>/dev/null; "
                      "ip addr add 192.168.9.1/24 dev lan1; echo READY; uname -r'", 45)
        if "READY" in out and "6.18.38" in out:
            return True
        time.sleep(8)
    return False


def hashes():
    for _ in range(4):
        rc, out = run("timeout 20 ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
                      "-o BatchMode=yes -o ConnectTimeout=6 root@192.168.9.1 "
                      "'sha256sum /dev/mtd2 /dev/mtd3 /dev/mtd1 /dev/mtd7'", 40)
        if KERNEL_SHA in out and DTB_SHA in out:
            return out
        time.sleep(5)
    return None


def cycle(n):
    log(f"### cycle {n} start {time.strftime('%H:%M:%S')}")
    # 1. power cycle + interrupt
    for attempt in range(2):
        rc, out = run("python3 /home/doctor/code/skd840n/tools/uboot_interrupt.py", 120)
        if "PROMPT SEEN" in out:
            break
        log(f"cycle {n}: interrupt attempt {attempt+1} failed")
    else:
        raise RuntimeError("no U-Boot prompt")
    # 2. tftp + bootm
    rc, out = run('P7_WAIT=45 python3 /tmp/p7_ub.py "setenv ipaddr 192.168.5.200" '
                  f'"setenv serverip {HOST}" "ping 192.168.5.112" '
                  '"tftpboot 0x98000000 bootweb-write.img"', 240)
    if "Bytes transferred = 104384" not in out:
        rc2, tail = run("python3 /tmp/p7_log.py", 30)
        if "Bytes transferred = 104384" not in tail:
            raise RuntimeError("tftpboot failed: " + out[-400:])
    run('P7_WAIT=3 python3 /tmp/p7_ub.py "bootm 0x98000000"', 40)
    s = wait_state(lambda s: s["state"] == "idle" and s["id"] == "0", 60, "bootweb idle")
    # 3. install
    rc, out = run(f"python3 /tmp/p7_client.py install {PKG}", 300)
    log(out[-1200:])
    if rc != 0 or "final success" not in out:
        raise RuntimeError("install failed")
    # 4. reboot + boot check
    run("python3 /tmp/p7_client.py reboot", 40)
    time.sleep(50)
    if not uptime_ok():
        raise RuntimeError("Linux did not boot")
    h = hashes()
    if h is None:
        raise RuntimeError("partition hash mismatch after install")
    log(f"cycle {n}: install+boot+hash PASS")
    return True


if __name__ == "__main__":
    first, last = int(sys.argv[1]), int(sys.argv[2])
    ok = 0
    for n in range(first, last + 1):
        try:
            cycle(n)
            ok += 1
        except Exception as e:
            log(f"cycle {n}: FAIL {e}")
            sys.exit(1)
    log(f"ALL PASS {ok}/{last-first+1}")
