#!/usr/bin/env python3
"""Build a D5 kernel+dtb system package from the T24 backups (no root)."""
import hashlib, json, sys
sys.path.insert(0, "/home/doctor/code/skd840n/zx133-build/bootweb")
sys.path.insert(0, "/home/doctor/code/skd840n/zx133-build/bootweb/tests")
from fixtures import system
from host.core import Core

BK = "/home/doctor/code/skd840n/backups/p7-20261104/"
kernel_raw = open(BK + "mtd2.bin", "rb").read()
dtb_raw = open(BK + "mtd3.bin", "rb").read()
ksize = int.from_bytes(kernel_raw[12:16], "big")
dlen = int.from_bytes(dtb_raw[4:8], "big")
kernel = kernel_raw[:64 + ksize]
dtb = dtb_raw[:dlen]
assert kernel[:4] == bytes.fromhex("27051956"), kernel[:4]
assert kernel_raw[64 + ksize:] == b"\xff" * (len(kernel_raw) - 64 - ksize), "kernel partition tail is not erased"
assert dtb_raw[dlen:] == b"\xff" * (len(dtb_raw) - dlen), "dtb partition tail is not erased"
parts = {"CONTROL": b"BOARD=skyworth_sk-d840n\n", "kernel": kernel, "dtb": dtb}
pkg = system(parts)
r = Core().validate(pkg)
print(json.dumps({"kernel_bytes": len(kernel), "dtb_bytes": len(dtb), "package_bytes": len(pkg),
                  "package_sha256": hashlib.sha256(pkg).hexdigest(),
                  "writes": [(s.name.decode(), hex(s.offset), s.length) for s in r.writes[:r.count]]}, indent=1))
open("/tmp/p7-kernel-dtb.pkg", "wb").write(pkg)
print("wrote /tmp/p7-kernel-dtb.pkg")
