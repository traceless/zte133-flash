#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F7005MV3 免拆刷机交互菜单（telnet 侧）

按 0-9 顺序做，菜单会检查前置步骤，没做过的步骤会拦住。
写 NAND / 写 env 前必须输入 YES，失败只能 TTL 救砖。

initramfs 起来后的 7-9 步是引导式：菜单打印命令，你执行完回车继续。
"""

import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path

from f7005_env import (
    DEFAULT_BOOTCMD, ENV_OFF, Dev, build_env, read_env_block, write_env_block,
)
from f7005_mtdrw import WORK, md5, sha256, upload, write_range

BASE = Path(__file__).resolve().parent
FW_DIR = BASE.parent / "F7005MV3-openwrt"
KERNEL2_OFF = 0x3F00000
KERNEL2_LEN = 0x2800000


@dataclass
class State:
    probed: bool = False
    backed_up: bool = False
    uploaded: bool = False
    kernel2: bool = False
    env: bool = False
    initramfs: Path | None = None


S = State()


def find_one(pattern, default=None):
    hits = sorted(FW_DIR.glob(pattern))
    if hits:
        return hits[0]
    return Path(default) if default else None


def ask_path(title, default):
    print(f"\n{title}")
    print(f"  默认: {default}")
    s = input("  路径（回车用默认）: ").strip()
    p = Path(s).expanduser() if s else default
    if not p or not p.is_file():
        print(f"  !! 文件不存在: {p}")
        return None
    print(f"  {p}  {p.stat().st_size} B  sha256={sha256(p)[:16]}...")
    return p


def confirm(what):
    print("\n!! " + what)
    print("!! 写坏只能 TTL 救砖。")
    return input("输入大写 YES 继续: ").strip() == "YES"


def gate(*flags):
    names = {0: "probed", 1: "backed_up", 2: "uploaded", 3: "kernel2", 4: "env"}
    missing = [names[i] for i, f in enumerate(flags) if not f]
    if missing:
        print(f"!! 前置步骤未完成: {', '.join(missing)}")
        return False
    return True


def step1():
    print("\n== 1 自检 / 巡检 ==")
    ini = find_one("*initramfs.itb")
    sysimg = find_one("*sysupgrade.bin")
    for name, p in (("initramfs", ini), ("sysupgrade", sysimg)):
        if p and p.is_file():
            print(f"{name:10s} {p.name}  {p.stat().st_size} B  sha256={sha256(p)}")
        else:
            print(f"{name:10s} 未找到")
    d = Dev(need_http=False)
    try:
        out = d.t.run("cat /proc/mtd", 20)
        print(out)
        m0 = re.search(r"mtd0:\s+([0-9a-fA-F]+)", out)
        m8 = re.search(r"mtd8:\s+([0-9a-fA-F]+)", out)
        ok = (m0 and int(m0.group(1), 16) == 0x10000000 and
              m8 and int(m8.group(1), 16) == KERNEL2_LEN)
        print(f"mtd0=256MiB: {'OK' if m0 and int(m0.group(1), 16) == 0x10000000 else 'FAIL'}")
        print(f"mtd8=40MiB : {'OK' if m8 and int(m8.group(1), 16) == KERNEL2_LEN else 'FAIL'}")
        print(d.t.run("/tmp/mtdrw info /dev/mtd0; /tmp/mtdrw info /dev/mtd1", 20))
        print(d.t.run("df -k /tmp /upgtempfile", 20))
        S.probed = bool(ok)
    finally:
        d.close()


def step2():
    print("\n== 2 备份 ==")
    if not S.probed:
        print("!! 先做第 1 步")
        return
    d = Dev(need_http=False)
    try:
        blob, pairs, endian = read_env_block(d.t)
        bak = WORK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(blob)
        print(f"env 已备份: {bak}  md5={md5(bak)}")
        out = d.t.run(
            "/tmp/mtdrw read /dev/mtd0 0x0 0x300000 /upgtempfile/uboot.bin; "
            "md5sum /upgtempfile/uboot.bin; rm -f /upgtempfile/uboot.bin", 120)
        print("u-boot 3MiB 指纹:", out.strip().splitlines()[0] if out.strip() else "?")
    finally:
        d.close()
    print("\n注意：以上只是 env 备份 + u-boot 指纹，不是全片备份。")
    print("全片 256MiB 备份请用 TTL/编程器，或在刷机前另行完成。")
    if input("已确认有可用的原厂全片备份？输入 BACKUP-DONE: ").strip() == "BACKUP-DONE":
        S.backed_up = True


def step3():
    print("\n== 3 上传 initramfs ==")
    if not S.backed_up:
        print("!! 先做第 2 步并确认已有全片备份")
        return
    p = ask_path("initramfs.itb", find_one("*initramfs.itb"))
    if not p:
        return
    if p.stat().st_size > KERNEL2_LEN:
        print(f"!! 文件 {p.stat().st_size} B 超过 kernel2 槽 {KERNEL2_LEN} B")
        return
    d = Dev()
    try:
        upload(d.t, d.ip, d.port, p, "/upgtempfile/initramfs.bin")
        S.initramfs = p
        S.uploaded = True
    finally:
        d.close()


def step4():
    print("\n== 4 写 initramfs 到 kernel2 ==")
    if not gate(S.probed, S.backed_up, S.uploaded):
        return
    p = S.initramfs or find_one("*initramfs.itb")
    size = p.stat().st_size if p else 0
    if not size:
        print("!! 找不到本地 initramfs，无法比对 md5")
        return
    if not confirm(f"擦除 0x{KERNEL2_OFF:x} 起 40MiB，并写入 {size} B"):
        return
    d = Dev(need_http=False)
    try:
        out = write_range(d.t, KERNEL2_OFF, "/upgtempfile/initramfs.bin", size, True)
        if md5(p) not in out:
            print("!! 回读 md5 不一致")
            return
        print("kernel2 写入并回读校验成功")
        S.kernel2 = True
    finally:
        d.close()


def step5():
    print("\n== 5 写 bootcmd ==")
    if not gate(S.kernel2):
        return
    d = Dev()
    try:
        blob, pairs, endian = read_env_block(d.t)
        old = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        print("old bootcmd:", old)
        print("new bootcmd:", DEFAULT_BOOTCMD)
        if not confirm(f"写 U-Boot 环境块 {ENV_OFF:#x}（单副本）"):
            return
        pairs = [(k, DEFAULT_BOOTCMD.encode() if k == b"bootcmd" else v) for k, v in pairs]
        if not any(k == b"bootcmd" for k, _ in pairs):
            pairs.append((b"bootcmd", DEFAULT_BOOTCMD.encode()))
        patched = build_env(pairs, endian)
        bak = WORK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.write_bytes(blob)
        print(f"原 env 已备份: {bak}")
        write_env_block(d.t, d.ip, d.port, patched)
        _, after, _ = read_env_block(d.t)
        got = next(v.decode("latin1") for k, v in after if k == b"bootcmd")
        if got != DEFAULT_BOOTCMD:
            print("!! 回读 bootcmd 不一致")
            return
        print("env 写入并回读校验成功")
        S.env = True
    finally:
        d.close()


def wait_ports(ip="192.168.1.1", ports=(22, 80, 7681), timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        for p in ports:
            try:
                socket.create_connection((ip, p), 2).close()
                return p
            except OSError:
                pass
        time.sleep(3)
    return None


def step6():
    print("\n== 6 重启进 initramfs ==")
    if not gate(S.env):
        return
    if not confirm("重启设备，等待 initramfs（约 30-90 秒）"):
        return
    d = Dev(need_http=False)
    try:
        d.t.s.sendall(b"reboot\n")
        time.sleep(2)
    except Exception:
        pass
    finally:
        try:
            d.close()
        except Exception:
            pass
    print("等待 192.168.1.1 的 22/80/7681 ...")
    p = wait_ports()
    if p:
        print(f"端口 {p} 已开放。")
        if p == 22:
            print("SSH: ssh root@192.168.1.1（空密码）")
        if p in (80, 7681):
            print(f"浏览器: http://192.168.1.1:{p}")
    else:
        print("!! 超时，检查 TTL/串口输出")
    print("\n在浏览器里登录 initramfs，上传 sysupgrade 固件并刷机。")
    print("本菜单到此结束，后续不用再回来。")


ACTIONS = {
    "1": step1, "2": step2, "3": step3, "4": step4,
    "5": step5, "6": step6,
}


def mark(v):
    return "OK" if v else "--"


def menu():
    print("F7005MV3 免拆刷机菜单")
    print("目标 192.168.1.1  telnet root/Zte521")
    while True:
        print("\n" + "-" * 46)
        print(f" [1] 自检/巡检      [{mark(S.probed)}]")
        print(f" [2] 备份 env/指纹   [{mark(S.backed_up)}]")
        print(f" [3] 上传 initramfs  [{mark(S.uploaded)}]")
        print(f" [4] 写 kernel2      [{mark(S.kernel2)}]")
        print(f" [5] 写 bootcmd      [{mark(S.env)}]")
        print(" [6] 重启，浏览器刷固件")
        print(" [q] 退出")
        try:
            c = input("\n选择: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if c == "q":
            return
        if c in ACTIONS:
            try:
                ACTIONS[c]()
            except Exception as e:
                print(f"!! 出错: {e}")


if __name__ == "__main__":
    menu()
