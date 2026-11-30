#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F7005MV3 telnet + mtdrw 简单工具

它只做 telnet 能可靠做到的事：
  probe              查看分区 / 环境变量 / 空间
  upload <本地> <远端> 单次 wget 上传文件
  erase  <off> <len>  mtdrw erase /dev/mtd0
  write  <off> <远端> mtdrw write /dev/mtd0（需 --erase 先擦）
  read   <off> <len>  读回并打印 md5
  write-initramfs <本地> 上传并写入 kernel2 槽 0x3F00000（40MiB）
  write-kernel    <本地> 上传并写入 kernel 槽 0x700000（16MiB）

它不会：
  * 改 U-Boot 环境变量（bootcmd / mtdparts）——需 U-Boot 控制台；
  * 执行 sysupgrade / 建 UBI——需 initramfs 里的 sysupgrade；
  * 自动备份——请先自行备份，或按评审文档用 dd+mtdrw 拉回。

所有写操作必须 --i-have-ttl 并输入 YES。失败后只能 TTL 救砖。

示例：
  python3 f7005_mtdrw.py probe
  python3 f7005_mtdrw.py upload ./initramfs.itb /upgtempfile/initramfs.bin
  python3 f7005_mtdrw.py write-initramfs ./initramfs.itb --i-have-ttl
  python3 f7005_mtdrw.py erase 0x3F00000 0x2800000 --i-have-ttl
"""

import argparse
import hashlib
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

DEV = "192.168.1.1"
PASS = "Zte521"
WORK = Path(__file__).resolve().parent / "work"
BACK = Path(__file__).resolve().parent / "back"
STAGE = WORK / "stage"
MTDRW = Path(os.environ.get("F7005_MTDRW", Path(__file__).resolve().parent.parent / "mtdrw" / "mtdrw"))

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class Telnet:
    def __init__(self, host=DEV, port=23):
        self.s = socket.create_connection((host, port), timeout=10)
        self.s.settimeout(1.0)
        self.n = 0

    def _neg(self, d):
        out = bytearray()
        i = 0
        while i < len(d):
            c = d[i]
            if c == IAC and i + 1 < len(d):
                cmd = d[i + 1]
                if cmd in (WILL, DO):
                    out += bytes([IAC, DONT if cmd == WILL else WONT, d[i + 2] if i + 2 < len(d) else 0])
                    i += 3
                    continue
                if cmd in (WONT, DONT):
                    out += bytes([IAC, DONT, d[i + 2] if i + 2 < len(d) else 0])
                    i += 3
                    continue
                if cmd == SB:
                    j = d.find(bytes([IAC, SE]), i)
                    i = (j + 2) if j >= 0 else len(d)
                    continue
                i += 2
                continue
            out.append(c)
            i += 1
        return bytes(out)

    def _read(self, end_marker, timeout=60, exact_line=False):
        end = time.time() + timeout
        text = ""
        while time.time() < end:
            try:
                d = self.s.recv(65536)
                if not d:
                    break
                text += self._neg(d).decode("utf-8", "replace")
            except socket.timeout:
                pass
            if exact_line:
                if re.search(rf"(?m)^{re.escape(end_marker)} \d+\s*$", text):
                    break
            elif end_marker in text:
                break
        return text

    def login(self):
        self._read("ogin:", 5)
        self.s.sendall(b"root\n")
        self._read("assword", 5)
        self.s.sendall((PASS + "\n").encode())
        self._read("#", 3)

    def run(self, cmd, timeout=60):
        self.n += 1
        a, b = f"__S{self.n}__", f"__E{self.n}__"
        self.s.sendall((f"echo {a}; {cmd}; echo {b} $?\n").encode())
        out = self._read(b, timeout, exact_line=True)
        i = out.rfind(a)
        return out[i + len(a):].rsplit(b, 1)[0].strip("\r\n") if i >= 0 else out

    def close(self):
        try:
            self.s.sendall(b"exit\n")
            self.s.close()
        except Exception:
            pass


def port_free(p):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", p))
        return True
    except OSError:
        return False
    finally:
        s.close()


def host_ip():
    """本机连到设备时使用的源地址（自动检测，不是写死的）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((DEV, 23))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def start_http():
    STAGE.mkdir(parents=True, exist_ok=True)
    port = next(p for p in range(8000, 8040) if port_free(p))
    p = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "0.0.0.0", "--directory", str(STAGE)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
            break
        except OSError:
            time.sleep(0.1)
    ip = host_ip()
    print(f"[http] 本机 {ip}:{port}（设备将回连这个地址）")
    return p, ip, port


def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def need_ttl(args, what):
    if not getattr(args, "i_have_ttl", False):
        sys.exit("缺少 --i-have-ttl：该操作会写 NAND，失败后需要 TTL 救砖")
    print("!! " + what)
    if input("输入大写 YES 继续: ").strip() != "YES":
        sys.exit("已取消")


def ensure_mtdrw(t, ip=None, port=None):
    dev = "/tmp/mtdrw"
    out = t.run(f"md5sum {dev} 2>/dev/null", 20)
    m = re.search(r"[0-9a-f]{32}", out)
    if m and m.group(0) == md5(MTDRW):
        return
    if not ip:
        sys.exit("mtdrw 不在 /tmp；当前步骤不启动 HTTP，无法自动上传，请先做上传步骤")
    upload(t, ip, port, MTDRW, dev)
    t.run(f"chmod +x {dev}", 20)
    out = t.run(f"md5sum {dev}", 20)
    m = re.search(r"[0-9a-f]{32}", out)
    if not m or m.group(0) != md5(MTDRW):
        sys.exit(f"mtdrw 校验失败: {out!r}")
    print("[ok] mtdrw 就绪")


def upload(t, ip, port, local, remote):
    """单次 wget 上传；实测 39MiB 约 8 秒。"""
    local = Path(local)
    size = local.stat().st_size
    if not size:
        raise RuntimeError(f"空文件: {local}")
    STAGE.mkdir(parents=True, exist_ok=True)
    link = STAGE / local.name
    created = False
    try:
        if local.resolve().parent != STAGE.resolve():
            if link.exists() or link.is_symlink():
                link.unlink()
            os.symlink(local.resolve(), link)
            created = True
        print(f"[upload] {local.name}  {size / 1048576:.2f} MiB ...")
        t.run(f"rm -f {remote} /tmp/up.rc; "
              f"(wget -T 60 -O {remote} http://{ip}:{port}/{local.name}; "
              f"echo RC=$? > /tmp/up.rc) & echo STARTED", 30)
        rc = None
        last_pct = -1
        deadline = time.time() + 300
        while True:
            out = t.run(f"cat /tmp/up.rc 2>/dev/null; wc -c < {remote} 2>/dev/null", 30)
            m = re.search(r"RC=(\d+)", out)
            nums = re.findall(r"(?m)^\s*(\d+)\s*$", out)
            cur = int(nums[-1]) if nums else 0
            pct = min(cur * 100 // size, 100)
            if pct >= last_pct + 5 or m:
                filled = pct * 20 // 100
                print(f"  [{'#' * filled}{'-' * (20 - filled)}] {pct:3d}%  "
                      f"{cur / 1048576:.1f}/{size / 1048576:.1f} MiB")
                last_pct = pct
            if m:
                rc = int(m.group(1))
                break
            if time.time() > deadline:
                raise RuntimeError("上传超时")
            time.sleep(0.5)
        t.run("rm -f /tmp/up.rc", 30)
        if rc != 0:
            raise RuntimeError(f"wget 失败 rc={rc}")
        got = t.run(f"sha256sum {remote}", 120)
        if sha256(local) not in got:
            raise RuntimeError("上传 sha256 不一致")
    finally:
        if created:
            link.unlink(missing_ok=True)
    print(f"[ok] 已上传 {local} -> {remote} ({size} B)")


def write_range(t, off, remote, length, erase_first):
    if erase_first:
        step = 8 * 1024 * 1024
        total = (length + step - 1) // step
        i = 0
        while i * step < length:
            ln = min(step, length - i * step)
            out = t.run(f"/tmp/mtdrw erase /dev/mtd0 {off + i * step} {ln}", 300)
            if "error" in out.lower():
                raise RuntimeError(f"erase 失败 @0x{off + i * step:x}: {out}")
            i += 1
            print(f"  擦除 {i}/{total}")
    wchunk = 2 * 1024 * 1024
    n = (length + wchunk - 1) // wchunk
    try:
        t.run("rm -f /upgtempfile/k2.* /upgtempfile/up_*", 30)
        out = t.run(
            f"i=0; while [ $i -lt {n} ]; do "
            f"dd if={remote} of=/upgtempfile/k2.$i bs=1048576 skip=$((i*2)) count=2 "
            f"2>/dev/null || echo DDFAIL; i=$((i+1)); done; echo OK", 600)
        if "DDFAIL" in out:
            raise RuntimeError("设备侧分块失败")
        for i in range(n):
            clen = min(wchunk, length - i * wchunk)
            out = t.run(f"/tmp/mtdrw write /dev/mtd0 {off + i * wchunk} {clen} "
                        f"/upgtempfile/k2.{i}", 300)
            if "error" in out.lower():
                raise RuntimeError(f"write 失败 @0x{off + i * wchunk:x}: {out}")
            pct = (i + 1) * 100 // n
            cur = min((i + 1) * wchunk, length)
            filled = pct * 20 // 100
            print(f"  [{'#' * filled}{'-' * (20 - filled)}] {pct:3d}%  "
                  f"{cur / 1048576:.1f}/{length / 1048576:.1f} MiB")
    finally:
        t.run("rm -f /upgtempfile/k2.*", 60)
    print("  回读校验中...")
    got = t.run(f"/tmp/mtdrw read /dev/mtd0 {off} {length} /upgtempfile/verify.bin; "
                f"md5sum /upgtempfile/verify.bin | cut -d' ' -f1; rm -f /upgtempfile/verify.bin", 1200)
    print(f"[verify] {got.splitlines()[0] if got else '?'}")
    return got


def main():
    ap = argparse.ArgumentParser(description="F7005MV3 telnet + mtdrw 简单工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe").set_defaults(func=cmd_probe)

    p = sub.add_parser("upload")
    p.add_argument("local")
    p.add_argument("remote")
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("erase")
    p.add_argument("off")
    p.add_argument("len")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_erase)

    p = sub.add_parser("write")
    p.add_argument("off")
    p.add_argument("remote")
    p.add_argument("--len", required=True)
    p.add_argument("--erase", action="store_true")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_write)

    p = sub.add_parser("read")
    p.add_argument("off")
    p.add_argument("len")
    p.set_defaults(func=cmd_read)

    p = sub.add_parser("write-initramfs")
    p.add_argument("local")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_write_initramfs)

    p = sub.add_parser("write-kernel")
    p.add_argument("local")
    p.add_argument("--i-have-ttl", action="store_true")
    p.set_defaults(func=cmd_write_kernel)

    args = ap.parse_args()
    args.func(args)


def with_dev(fn):
    def inner(args):
        http_proc, ip, port = start_http()
        t = Telnet()
        t.login()
        try:
            ensure_mtdrw(t, ip, port)
            return fn(args, t, ip, port)
        finally:
            t.close()
            http_proc.terminate()
    return inner


@with_dev
def cmd_probe(args, t, ip, port):
    print(t.run("cat /proc/mtd", 20))
    print("\n--- offsets/sizes ---")
    print(t.run("for i in 0 1 2 3 7 8 9 10 11; do echo -n \"mtd$i \"; "
                "cat /sys/class/mtd/mtd$i/offset; echo -n ' '; cat /sys/class/mtd/mtd$i/size; done", 30))
    print("\n--- space ---")
    print(t.run("df -k /tmp /upgtempfile", 20))


@with_dev
def cmd_upload(args, t, ip, port):
    upload(t, ip, port, args.local, args.remote)


@with_dev
def cmd_erase(args, t, ip, port):
    need_ttl(args, f"即将擦除 /dev/mtd0 off={args.off} len={args.len}")
    print(t.run(f"/tmp/mtdrw erase /dev/mtd0 {int(args.off, 0)} {int(args.len, 0)}", 600))


@with_dev
def cmd_write(args, t, ip, port):
    need_ttl(args, f"即将写 /dev/mtd0 off={args.off} len={args.len} <- {args.remote}")
    write_range(t, int(args.off, 0), args.remote, int(args.len, 0), args.erase)


@with_dev
def cmd_read(args, t, ip, port):
    print(t.run(f"/tmp/mtdrw read /dev/mtd0 {int(args.off, 0)} {int(args.len, 0)} /upgtempfile/read.bin; "
                f"md5sum /upgtempfile/read.bin; rm -f /upgtempfile/read.bin", 600))


@with_dev
def cmd_write_initramfs(args, t, ip, port):
    need_ttl(args, "即将把 initramfs 写入 kernel2 槽 0x3F00000（40MiB）")
    upload(t, ip, port, args.local, "/upgtempfile/initramfs.bin")
    write_range(t, 0x3F00000, "/upgtempfile/initramfs.bin", Path(args.local).stat().st_size, True)
    print("[next] 重启前还需在 U-Boot 里把 bootcmd 指到 kernel2，或按评审方案继续 initramfs")


@with_dev
def cmd_write_kernel(args, t, ip, port):
    need_ttl(args, "即将把 kernel 写入 0x700000（16MiB）")
    upload(t, ip, port, args.local, "/upgtempfile/kernel.bin")
    write_range(t, 0x700000, "/upgtempfile/kernel.bin", Path(args.local).stat().st_size, True)


if __name__ == "__main__":
    main()
