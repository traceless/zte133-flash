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
from f7005_mtdrw import BACK, host_ip, md5, sha256, upload, write_range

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
    risk: bool = False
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
    d = Dev(need_http=False)
    try:
        blob, pairs, endian = read_env_block(d.t)
        cur = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        if cur != "zxboot":
            print(f"!! 当前 bootcmd 已是: {cur}")
            print("!! 这份备份是修改后的 env，不是原厂值；原厂备份见 back/env.orig.*")
        bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(blob)
        print(f"env 已备份: {bak}  md5={md5(bak)}")
        out = d.t.run(
            "/tmp/mtdrw read /dev/mtd0 0x0 0x300000 /upgtempfile/uboot.bin; "
            "md5sum /upgtempfile/uboot.bin; rm -f /upgtempfile/uboot.bin", 120)
        m = re.search(r"[0-9a-f]{32}", out)
        print("u-boot 3MiB 指纹:", m.group(0) if m else "?")
    finally:
        d.close()
    print("\n注意：以上只是 env 备份 + u-boot 指纹，不是全片备份。")
    print("全片 256MiB 备份请用 TTL/编程器，或在刷机前另行完成。")
    print("  1 = 我已经有可用的全片备份")
    print("  2 = 没有全片备份，接受风险继续；")
    print("      之后必须在 initramfs 里先拉全片备份，再 sysupgrade")
    ans = input("请选择 [1/2]: ").strip()
    if ans == "1":
        S.backed_up = True
        S.risk = False
    elif ans == "2":
        S.backed_up = True
        S.risk = True
    else:
        print("!! 未选择，第 2 步未完成")


def step3():
    print("\n== 3 上传 initramfs ==")
    if not S.backed_up:
        print("提示：本会话未做第 2 步/未确认全片备份；上传只写 tmpfs，不碰 flash。")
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
    p = S.initramfs or ask_path("initramfs.itb", find_one("*initramfs.itb"))
    size = p.stat().st_size if p else 0
    if not size:
        print("!! 找不到本地 initramfs，无法比对 md5")
        return
    d = Dev(need_http=False)
    try:
        out = d.t.run("sha256sum /upgtempfile/initramfs.bin", 60)
        if sha256(p) not in out:
            print("!! 远端 /upgtempfile/initramfs.bin 不存在或校验不符，请先执行第 3 步")
            return
        if not S.backed_up:
            print("提示：本会话未确认全片备份；写 kernel2 不动 kernel1，可回退。")
        if not confirm(f"擦除 0x{KERNEL2_OFF:x} 起 40MiB，并写入 {size} B"):
            return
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
    if not S.kernel2:
        print("!! 本会话未记录第 4 步完成；请确认 kernel2 已写入，否则重启后 initramfs 起不来。")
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
        bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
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
    d = Dev(need_http=False)
    try:
        _, pairs, _ = read_env_block(d.t)
        cmd = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        print("当前 bootcmd:", cmd)
        if "0x3f00000" not in cmd.lower():
            print("!! 当前 bootcmd 不含 kernel2 回退段；重启后可能进不了 initramfs")
        if not confirm("重启设备，等待 initramfs（约 30-90 秒）"):
            return
        d.t.s.sendall(b"reboot\n")
        time.sleep(2)
    except Exception as e:
        print("!! 重启前读取 env 失败:", e)
        return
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
    if S.risk:
        print("\n!! 你没有全片备份。刷机前先在主机执行：")
        print("   ssh root@192.168.1.1 'dd if=/dev/mtd0 bs=64k' > back/mtd0.orig.bin")
        print("   ls -l back/mtd0.orig.bin    # 应为 268435456")
        print("   确认备份完成后再在浏览器上传 sysupgrade。")
    print("本菜单到此结束，后续不用再回来。")


ACTIONS = {
    "1": step1, "2": step2, "3": step3, "4": step4,
    "5": step5, "6": step6,
}


def mark(v):
    return "OK" if v else "--"


def menu():
    print("F7005MV3 免拆刷机菜单")
    print(f"目标 192.168.1.1  telnet root/Zte521")
    print(f"本机 IP: {host_ip()}（自动检测，设备上传时会回连这个地址）")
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
            except KeyboardInterrupt:
                print("\n已取消。")
            except Exception as e:
                print(f"!! 出错: {e}")


if __name__ == "__main__":
    menu()
