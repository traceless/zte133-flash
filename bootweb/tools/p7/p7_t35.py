#!/usr/bin/env python3
"""P7 T35: final soak item (1 install + 1 reboot) then 3 pure power-cycle boots with hash check."""
import sys, time
sys.path.insert(0, "/tmp")
import p7_loss as L

LOG = open("/tmp/p7_t35.log", "a", buffering=1)


def log(*a):
    m = " ".join(str(x) for x in a)
    print(m)
    LOG.write(m + "\n")


def wait_linux(tries=6):
    for _ in range(tries):
        rc, out = L.run("python3 /tmp/p7_sh.py 'ip addr del 192.168.9.1/32 dev lan1 2>/dev/null; "
                        "ip addr add 192.168.9.1/24 dev lan1; echo READY; uname -r'", 45)
        if "READY" in out and "6.18.38" in out:
            return True
        time.sleep(8)
    return False


def check_hashes(tag):
    rc, out = L.run("timeout 20 ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
                    "-o BatchMode=yes root@192.168.9.1 "
                    "'sha256sum /dev/mtd2 /dev/mtd3 /dev/mtd1 /dev/mtd7'", 40)
    ok = L.KERNEL_SHA in out and L.DTB_SHA in out and "db4e1c42" in out and "86eef137" in out
    log(f"{tag}: hash {'PASS' if ok else 'FAIL'}")
    return ok


if __name__ == "__main__":
    L.esp_login()
    log(f"### T35 start {time.strftime('%H:%M:%S')} (soak started 17:30:42)")
    # 1 install with the rebuilt image (new attach log wording)
    L.enter_bootweb()
    rc, out = L.run("python3 /tmp/p7_client.py install /tmp/p7-kernel-dtb.pkg", 300)
    log(out[-500:])
    assert rc == 0 and "final success" in out, "install failed"
    L.run("python3 /tmp/p7_client.py reboot", 40)
    time.sleep(50)
    assert wait_linux(), "no Linux after install reboot"
    assert check_hashes("after install+reboot"), "hash mismatch"
    # 2 three pure power-cycle boots (autoboot to Linux, no interrupt)
    for i in range(1, 4):
        log(f"power cycle {i} {time.strftime('%H:%M:%S')}")
        L.esp_post("/api/power", {"action": "cycle", "holdMs": 2000})
        time.sleep(50)
        assert wait_linux(), f"boot {i}: no Linux"
        assert check_hashes(f"boot {i}"), f"boot {i}: hash mismatch"
    log(f"### T35 PASS {time.strftime('%H:%M:%S')}")
