#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bootweb U-Boot 环境变量小工具（多机型）

只改整片偏移 0x280000 的 128KiB 环境块（优先 whole flash，其次 u-boot 节点），格式已按实机确认：
  [0:4]   CRC32（小端）
  [4:]    key=value\\0 串，双 \\0 结束，其余补 0x00，共 0x1FFFC 字节

用法（--board 可选 f7005mv3 / sg350h，默认 f7005mv3）：
  python3 bootweb_env.py show
  python3 bootweb_env.py backup
  python3 bootweb_env.py set-bootcmd                 # 只预览，不写
  python3 bootweb_env.py set-bootcmd --write --i-have-ttl
  python3 bootweb_env.py set-bootcmd --bootstrap --write --i-have-ttl   # 带 zxboot 兜底
  python3 bootweb_env.py set-bootcmd --value '...' --write --i-have-ttl
  python3 bootweb_env.py restore back/env.orig.bin --write --i-have-ttl

SG350H 的 env 默认由 U-Boot setenv/saveenv 写入；刷了带 uboot-envtools
的过渡固件后，菜单第 4 步可用 fw_setenv；
写 env 请用 bootweb_menu.py 生成命令。

写操作会先备份原块到 back/env.orig.<时间>.bin，写完回读校验 md5 和 bootcmd。
"""

import argparse
import os
import re
import struct
import sys
import time
import zlib
from pathlib import Path

from bootweb_mtdrw import (
    DEV, STAGE, BACK, connect, ensure_mtdrw, find_mtd, md5, mtd_offset,
    mtd_writable, need_ttl, start_http, upload, whole_flash,
)
from boards import F7005MV3, BOARDS, resolve

ENV_OFF = 0x280000      # F7005 默认值，保留给 bootweb_kexec 等旧调用
ENV_SIZE = 0x20000
DATA_SIZE = ENV_SIZE - 4

DEFAULT_BOOTCMD = (
    "nand read 0x93000000 0x4c0000 0x40000; "
    "bootm 0x93000000; "
    "nand read 0x88000000 0x700000 0x1000000; "
    "bootm 0x88000000"
)
# bootstrap 阶段 kernel/ubi 还没写，bootweb 再失败时必须能回原厂
BOOTCMD_BOOTSTRAP = DEFAULT_BOOTCMD + "; zxboot"
# 串口下可直接 `run bootweb` 进入网页刷机
BOOTWEB_VAR = "nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve"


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


def parse_od(text):
    """把 busybox `od -v -An -tx1` 输出还原成字节串。"""
    try:
        return bytes(int(x, 16) for x in text.split())
    except ValueError:
        return b""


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


def resolve_env_dev(t, board=F7005MV3, for_write=False):
    """env 位于整片偏移 board.env_off：优先 whole flash，其次 u-boot 节点。"""
    if board.env_mode != "linux":
        sys.exit(
            f"{board.name} 的 env 默认由 U-Boot setenv/saveenv 写入；"
            "过渡固件请在菜单第 4 步选 fw_setenv，本 CLI 不直接写")
    whole = whole_flash(t)
    if whole:
        if for_write and not mtd_writable(t, whole["dev"]):
            sys.exit(f"{whole['dev']} 不可写：写 env 需要 whole flash 有 MTD_WRITEABLE")
        return whole["dev"], board.env_off
    ub = find_mtd(t, "u-boot")
    if not ub:
        sys.exit("找不到 whole flash 或 u-boot MTD 节点，无法定位 env")
    base = mtd_offset(t, ub["dev"])
    if base is None or not (base <= board.env_off and
                            board.env_off + board.env_size <= base + ub["size"]):
        sys.exit(f"u-boot 节点不覆盖 env 偏移 0x{board.env_off:x}")
    if for_write and not mtd_writable(t, ub["dev"]):
        sys.exit(f"{ub['dev']} 不可写：u-boot 分区只读，写 env 请用 U-Boot 控制台")
    return ub["dev"], board.env_off - base


def read_env_block(t, board=F7005MV3):
    dev, off = resolve_env_dev(t, board)
    size = board.env_size
    out = t.run(f"/tmp/mtdrw read {dev} {off:#x} {size:#x} /tmp/env.bin", 60)
    if "read" not in out.lower():
        raise RuntimeError(out)
    dump = t.run("hexdump -C /tmp/env.bin", 180)
    blob = parse_hexdump(dump)
    if len(blob) != size or "|" not in dump:
        dump = t.run("od -v -An -tx1 /tmp/env.bin", 180)
        blob = parse_od(dump)
    if len(blob) != size:
        raise RuntimeError(f"env 读取不完整（{len(blob)}/{size} 字节）")
    pairs, endian = split_env(blob)
    return blob, pairs, endian


def write_env_block(t, ip, port, blob, board=F7005MV3):
    dev, off = resolve_env_dev(t, board, for_write=True)
    size = board.env_size
    local = STAGE / "env.new"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(blob)
    upload(t, ip, port, local, "/tmp/env.new")
    out = t.run(
        f"/tmp/mtdrw erase {dev} {off:#x} {size:#x}; "
        f"/tmp/mtdrw write {dev} {off:#x} {size:#x} /tmp/env.new; "
        f"/tmp/mtdrw read {dev} {off:#x} {size:#x} /tmp/env.chk; "
        f"md5sum /tmp/env.new /tmp/env.chk", 180)
    h = md5(local)
    if out.count(h) < 2:
        raise RuntimeError("写后校验失败:\n" + out)


class Dev:
    def __init__(self, need_http=True, transport=None, host=None,
                 ssh_port=None, ssh_user=None, board=F7005MV3):
        kind = transport or os.environ.get("F7005_TRANSPORT", "telnet")
        host = (host or os.environ.get("BOOTWEB_HOST")
                or (os.environ.get("F7005_HOST") if board.key == "f7005mv3" else None)
                or board.host)
        self.board = board
        self.t = connect(kind, host, ssh_port, ssh_user, board=board)
        self.t.login(board)
        if need_http:
            self.http, self.ip, self.port = start_http(host)
        else:
            self.http = None
            self.ip = None
            self.port = None
        ensure_mtdrw(self.t, self.ip, self.port)

    def close(self):
        self.t.close()
        if self.http:
            self.http.terminate()


def open_dev(args, need_http):
    return Dev(need_http=need_http,
               transport=getattr(args, "transport", None),
               host=getattr(args, "host", None),
               ssh_port=getattr(args, "ssh_port", None),
               ssh_user=getattr(args, "ssh_user", "root"),
               board=resolve(getattr(args, "board", None), F7005MV3))


def cmd_show(args):
    d = open_dev(args, True)
    try:
        blob, pairs, endian = read_env_block(d.t, d.board)
        print(f"CRC ok, endian={endian}, size={len(blob)}")
        for k, v in pairs:
            print(f"{k.decode('latin1')} = {v.decode('latin1')}")
    finally:
        d.close()


def cmd_backup(args):
    d = open_dev(args, True)
    try:
        blob, _, _ = read_env_block(d.t, d.board)
        out = Path(args.out) if args.out else BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)
        print(f"saved {out} ({len(blob)} B, md5={md5(out)})")
    finally:
        d.close()


def cmd_set_bootcmd(args):
    d = open_dev(args, True)
    try:
        blob, pairs, endian = read_env_block(d.t, d.board)
        base = (args.value or d.board.bootcmd).rstrip().rstrip(";")
        if args.bootstrap and not base.endswith("zxboot"):
            base += "; zxboot"
        new = base.encode()
        old = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        pairs = [(k, new if k == b"bootcmd" else v) for k, v in pairs]
        if not any(k == b"bootcmd" for k, _ in pairs):
            pairs.append((b"bootcmd", new))
        web = d.board.bootweb_var.encode()
        pairs = [(k, web if k == b"bootweb" else v) for k, v in pairs]
        if not any(k == b"bootweb" for k, _ in pairs):
            pairs.append((b"bootweb", web))
        if args.bootdelay is not None:
            bd = str(args.bootdelay).encode()
            pairs = [(k, bd if k == b"bootdelay" else v) for k, v in pairs]
            if not any(k == b"bootdelay" for k, _ in pairs):
                pairs.append((b"bootdelay", bd))
        patched = build_env(pairs, endian)
        print("old bootcmd:", old)
        print("new bootcmd:", new.decode())
        print("bootweb   :", d.board.bootweb_var)
        print(f"new md5={md5_bytes(patched)} crc={patched[:4].hex()} endian={endian}")
        if not args.write:
            print("预览模式，未写入。加 --write --i-have-ttl 才写。")
            return
        need_ttl(args, f"即将写 U-Boot 环境块 {d.board.env_off:#x}（单副本，写坏需 TTL）")
        bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(blob)
        print(f"原块已备份: {bak} md5={md5(bak)}")
        write_env_block(d.t, d.ip, d.port, patched, d.board)
        _, after, _ = read_env_block(d.t, d.board)
        got = next(v.decode("latin1") for k, v in after if k == b"bootcmd")
        if got != new.decode():
            raise RuntimeError("回读 bootcmd 不一致")
        print("写入并回读校验成功")
    finally:
        d.close()


def cmd_restore(args):
    blob = Path(args.file).read_bytes()
    size = resolve(getattr(args, "board", None), F7005MV3).env_size
    if len(blob) != size:
        sys.exit(f"文件大小 {len(blob)} != {size}")
    split_env(blob)  # 先校验
    d = open_dev(args, True)
    try:
        if not args.write:
            print("预览模式，未写入。加 --write --i-have-ttl 才写。")
            return
        need_ttl(args, f"即将恢复 U-Boot 环境块 {d.board.env_off:#x}")
        write_env_block(d.t, d.ip, d.port, blob, d.board)
        print("恢复并回读校验成功")
    finally:
        d.close()


def md5_bytes(b):
    import hashlib
    return hashlib.md5(b).hexdigest()


def main():
    ap = argparse.ArgumentParser(description="bootweb U-Boot 环境变量工具")
    ap.add_argument("--board", default=os.environ.get("BOOTWEB_BOARD", "f7005mv3"),
                    help=f"机型: {', '.join(BOARDS)}（默认 f7005mv3）")
    ap.add_argument("--transport", choices=["telnet", "ssh"],
                    default=os.environ.get("F7005_TRANSPORT", "telnet"))
    ap.add_argument("--host", default=os.environ.get("F7005_HOST", DEV))
    ap.add_argument("--ssh-port", type=int,
                    default=int(os.environ.get("F7005_SSH_PORT", "22")))
    ap.add_argument("--ssh-user", default=os.environ.get("F7005_SSH_USER", "root"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show").set_defaults(func=cmd_show)

    p = sub.add_parser("backup")
    p.add_argument("--out")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("set-bootcmd")
    p.add_argument("--value", help="自定义 bootcmd")
    p.add_argument("--bootstrap", action="store_true",
                   help="bootstrap 模式：bootcmd 末尾追加 ; zxboot，保留原厂回退")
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
