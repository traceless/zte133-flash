#!/usr/bin/env python3
"""Pack .build/bootweb-write.bin into a legacy uImage for tftpboot+bootm."""
import struct, time, zlib

SRC = "/home/doctor/code/skd840n/zx133-build/bootweb/.build/bootweb-write.bin"
ELF = "/home/doctor/code/skd840n/zx133-build/bootweb/.build/bootweb-write.elf"
OUT = "/home/doctor/code/skd840n/staging/tftp-root/bootweb-write.img"

data = open(SRC, "rb").read()
entry = struct.unpack("<Q", open(ELF, "rb").read()[0x18:0x20])[0]
hdr = struct.pack(">IIIIIIIBBBB32s", 0x27051956, 0, int(time.time()), len(data),
                  0x98000000, entry, zlib.crc32(data) & 0xffffffff,
                  0x11, 0x16, 0x01, 0x00, b"bootweb-write")
hcrc = zlib.crc32(hdr) & 0xffffffff
hdr = hdr[:4] + struct.pack(">I", hcrc) + hdr[8:]
open(OUT, "wb").write(hdr + data)
print("wrote", OUT, "data", len(data), "entry", hex(entry), "load 0x98000000", "hcrc", hex(hcrc))
