#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F7005MV3 U-Boot 环境变量小工具

只改 mtd1@0x280000 的 128KiB 环境块，格式已按实机确认：
  [0:4]   CRC32（小端）
  [4:]    key=value\\0 串，双 \\0 结束，其余补 0x00，共 0x1FFFC 字节

用法：
  python3 f7005_env.py show
  python3 f7005_env.py backup
  python3 f7005_env.py set-bootcmd                 # 只预览，不写
  python3 f7005_env.py set-bootcmd --write --i-have-ttl
  python3 f7005_env.py set-bootcmd --value '...' --write --i-have-ttl
  python3 f7005_env.py restore work/env.orig.bin --write --i-have-ttl

写操作会先备份原块到 work/env.orig.<时间>.bin，写完回读校验 md5 和 bootcmd。
"""

import argparse
import re
import struct
import sys
import time
import zlib
from pathlib import Path

from f7005_mtdrw import (
    STAGE, WORK, Telnet, ensure_mtdrw, md5, need_ttl, start_http, upload,
)

ENV_OFF = 0x280000
ENV_SIZE = 0x20000
DATA_SIZE = ENV_SIZE - 4

DEFAULT_BOOTCMD = (
    "mtd read spi-nand0 0x88000000 0x700000 0x1000000; "
    "bootm 0x88000000#config-1; "
    "mtd read spi-nand0 0x88000000 0x3f00000 0x2800000; "
    "bootm 0x88000000#config-1; zxboot"
)


def parse_hexdump(text):
    """把 busybox `hexdump -C` 输出还原成 0x20000 字节。"""
    buf = bytearray(ENV_SIZE)
    for ln in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{8})\s+(.*)$", ln)
        if not m:
            continue
        off = int(m.group(1), 16)
        rest = m.group(2)
        if rest.strip() == "*" or "|" not in rest:
            continue
        hexpart = rest.split("|", 1)[0]
        bs = re.findall(r"\b[0-9a-fA-F]{2}\b", hexpart)
        if not bs:
            continue
        chunk = bytes(int(x, 16) for x in bs)
        if off + len(chunk) <= ENV_SIZE:
            buf[off:off + len(chunk)] = chunk
    return bytes(buf)


def split_env(blob):
    """校验 CRC，返回 (pairs, endian)。"""
    data = blob[4:]
    calc = zlib.crc32(data) & 0xFFFFFFFF
    if struct.unpack("<I", blob[:4])[0] == calc:
        endian = "<"
    elif struct.unpack(">I", blob[:4])[0] == calc:
        endian = ">"
    else:
        raise ValueError(
            f"CRC 不匹配: header le={struct.unpack('<I', blob[:4])[0]:08x} "
            f"be={struct.unpack('>I', blob[:4])[0]:08x} calc={calc:08x}")
    end = data.find(b"\0\0")
    body = data if end < 0 else data[:end]
    pairs = []
    for item in body.split(b"\0"):
        if not item:
            continue
        if b"=" not in item:
            raise ValueError(f"非法环境项: {item!r}")
        k, v = item.split(b"=", 1)
        pairs.append((k, v))
    return pairs, endian


def build_env(pairs, endian="<"):
    data = b"".join(k + b"=" + v + b"\0" for k, v in pairs) + b"\0"
    if len(data) > DATA_SIZE:
        raise ValueError(f"环境变量过长: {len(data)} > {DATA_SIZE}")
    data += b"\x00" * (DATA_SIZE - len(data))
    crc = zlib.crc32(data) & 0xFFFFFFFF
    return struct.pack(endian + "I", crc) + data


def read_env_block(t):
    out = t.run(f"/tmp/mtdrw read /dev/mtd1 {ENV_OFF:#x} {ENV_SIZE:#x} /tmp/env.bin", 60)
    if "read" not in out.lower():
        raise RuntimeError(out)
    dump = t.run("hexdump -C /tmp/env.bin", 180)
    blob = parse_hexdump(dump)
    pairs, endian = split_env(blob)
    return blob, pairs, endian


def write_env_block(t, ip, port, blob):
    local = STAGE / "env.new"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(blob)
    upload(t, ip, port, local, "/tmp/env.new")
    out = t.run(
        f"/tmp/mtdrw erase /dev/mtd1 {ENV_OFF:#x} {ENV_SIZE:#x}; "
        f"/tmp/mtdrw write /dev/mtd1 {ENV_OFF:#x} {ENV_SIZE:#x} /tmp/env.new; "
        f"/tmp/mtdrw read /dev/mtd1 {ENV_OFF:#x} {ENV_SIZE:#x} /tmp/env.chk; "
        f"md5sum /tmp/env.new /tmp/env.chk", 180)
    h = md5(local)
    if out.count(h) < 2:
        raise RuntimeError("写后校验失败:\n" + out)


class Dev:
    def __init__(self, need_http=True):
        if need_http:
            self.http, self.ip, self.port = start_http()
        else:
            self.http = None
            self.ip = None
            self.port = None
        self.t = Telnet()
        self.t.login()
        ensure_mtdrw(self.t, self.ip, self.port)

    def close(self):
        self.t.close()
        if self.http:
            self.http.terminate()


def cmd_show(args):
    d = Dev(need_http=False)
    try:
        blob, pairs, endian = read_env_block(d.t)
        print(f"CRC ok, endian={endian}, size={len(blob)}")
        for k, v in pairs:
            print(f"{k.decode('latin1')} = {v.decode('latin1')}")
    finally:
        d.close()


def cmd_backup(args):
    d = Dev(need_http=False)
    try:
        blob, _, _ = read_env_block(d.t)
        out = Path(args.out) if args.out else WORK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)
        print(f"saved {out} ({len(blob)} B, md5={md5(out)})")
    finally:
        d.close()


def cmd_set_bootcmd(args):
    d = Dev(need_http=args.write)
    try:
        blob, pairs, endian = read_env_block(d.t)
        new = (args.value or DEFAULT_BOOTCMD).encode()
        old = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        pairs = [(k, new if k == b"bootcmd" else v) for k, v in pairs]
        if not any(k == b"bootcmd" for k, _ in pairs):
            pairs.append((b"bootcmd", new))
        if args.bootdelay is not None:
            bd = str(args.bootdelay).encode()
            pairs = [(k, bd if k == b"bootdelay" else v) for k, v in pairs]
            if not any(k == b"bootdelay" for k, _ in pairs):
                pairs.append((b"bootdelay", bd))
        patched = build_env(pairs, endian)
        print("old bootcmd:", old)
        print("new bootcmd:", new.decode())
        print(f"new md5={md5_bytes(patched)} crc={patched[:4].hex()} endian={endian}")
        if not args.write:
            print("预览模式，未写入。加 --write --i-have-ttl 才写。")
            return
        need_ttl(args, f"即将写 U-Boot 环境块 {ENV_OFF:#x}（单副本，写坏需 TTL）")
        bak = WORK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(blob)
        print(f"原块已备份: {bak} md5={md5(bak)}")
        write_env_block(d.t, d.ip, d.port, patched)
        _, after, _ = read_env_block(d.t)
        got = next(v.decode("latin1") for k, v in after if k == b"bootcmd")
        if got != new.decode():
            raise RuntimeError("回读 bootcmd 不一致")
        print("写入并回读校验成功")
    finally:
        d.close()


def cmd_restore(args):
    blob = Path(args.file).read_bytes()
    if len(blob) != ENV_SIZE:
        sys.exit(f"文件大小 {len(blob)} != {ENV_SIZE}")
    split_env(blob)  # 先校验
    d = Dev(need_http=args.write)
    try:
        if not args.write:
            print("预览模式，未写入。加 --write --i-have-ttl 才写。")
            return
        need_ttl(args, f"即将恢复 U-Boot 环境块 {ENV_OFF:#x}")
        write_env_block(d.t, d.ip, d.port, blob)
        print("恢复并回读校验成功")
    finally:
        d.close()


def md5_bytes(b):
    import hashlib
    return hashlib.md5(b).hexdigest()


def main():
    ap = argparse.ArgumentParser(description="F7005MV3 U-Boot 环境变量工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show").set_defaults(func=cmd_show)

    p = sub.add_parser("backup")
    p.add_argument("--out")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("set-bootcmd")
    p.add_argument("--value", help="自定义 bootcmd")
    p.add_argument("--bootdelay", type=int)
    p.add_argument("--write", action="store_true")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_set_bootcmd)

    p = sub.add_parser("restore")
    p.add_argument("file")
    p.add_argument("--write", action="store_true")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_restore)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
