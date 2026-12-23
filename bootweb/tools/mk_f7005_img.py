#!/usr/bin/env python3
"""Pack the F7005 bootweb standalone binary into a legacy uImage.

The F7005 U-Boot loads bootweb with `nand read 0x93000000 0x4c0000 0x40000`
and `bootm 0x93000000`, so the uImage load address must be 0x93000000. The
entry point comes from the ELF header produced by tools/build.py.

Usage:
  python3 tools/mk_f7005_img.py                 # -> out/bootweb-f7005-ubi.img
  python3 tools/mk_f7005_img.py --timestamp 0   # reproducible, but a different hash

The default timestamp reproduces the reference image recorded in README.md
(153,976 B, whole-file CRC32 0xF5247015, sha256 e1e4604e...da2b51aa).
"""
import argparse
import os
import struct
import sys
import zlib

UIMAGE_MAGIC = 0x27051956
OS_UBOOT = 0x11
ARCH_ARM64 = 0x16
TYPE_STANDALONE = 0x01
COMP_NONE = 0x00
LOAD_ADDR = 0x93000000

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TS = 1796086139  # build epoch of the reference image


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=os.path.join(ROOT, ".build", "bootweb-write.bin"))
    ap.add_argument("--elf", default=os.path.join(ROOT, ".build", "bootweb-write.elf"))
    ap.add_argument("--out", default=os.path.join(ROOT, os.pardir, "out", "bootweb-f7005-ubi.img"))
    ap.add_argument("--load", type=lambda s: int(s, 0), default=LOAD_ADDR)
    ap.add_argument("--entry", type=lambda s: int(s, 0), default=None)
    ap.add_argument("--timestamp", type=int, default=DEFAULT_TS,
                    help="uImage header time field; default reproduces the reference image")
    ap.add_argument("--name", default="bootweb-f7005")
    a = ap.parse_args()

    with open(a.bin, "rb") as f:
        data = f.read()
    if len(data) > 256 * 1024:
        sys.exit("bootweb image exceeds the 256 KiB slot at 0x4c0000")

    if a.entry is None:
        with open(a.elf, "rb") as f:
            elf = f.read(0x20)
        if elf[:4] != b"\x7fELF":
            sys.exit("%s is not an ELF file" % a.elf)
        a.entry = struct.unpack("<Q", elf[0x18:0x20])[0]

    name = a.name.encode()[:32].ljust(32, b"\x00")
    hdr = struct.pack(">IIIIIIIBBBB32s", UIMAGE_MAGIC, 0, a.timestamp, len(data),
                      a.load, a.entry, zlib.crc32(data) & 0xffffffff,
                      OS_UBOOT, ARCH_ARM64, TYPE_STANDALONE, COMP_NONE, name)
    hdr = hdr[:4] + struct.pack(">I", zlib.crc32(hdr) & 0xffffffff) + hdr[8:]

    out = os.path.abspath(a.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(hdr + data)
    blob = hdr + data
    print("wrote %s (%d bytes) load=0x%08x entry=0x%08x data_crc=0x%08x whole_crc=0x%08x"
          % (out, len(blob), a.load, a.entry,
             zlib.crc32(data) & 0xffffffff, zlib.crc32(blob) & 0xffffffff))
    import hashlib
    print("sha256", hashlib.sha256(blob).hexdigest())


if __name__ == "__main__":
    main()
