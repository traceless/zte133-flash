#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bootweb 一次性 bootstrap 菜单（多机型）

前提：原厂 telnet 可用，或 OpenWrt SSH 可用，设备处于原厂或 bootweb 缺失状态。
作用：自检 → 备份 env/指纹 → 写 bootweb → 写 env 引导参数 → 重启进 bootweb。

F7015MV3 N19 进入独立原厂菜单，需要 Python 3.11+。
其他机型的差异在 boards.py：
  f7005mv3  原厂 telnet / OpenWrt SSH；有 whole flash 时按绝对偏移写，
            无 whole flash（5 分区）时走 kexec 诊断内核；env 由 Linux 写。
  sg350h    原厂 telnet（admin 登录后 su root）直接写 others 尾部 0x5C0000；
            OpenWrt 下 others 只读时自动走 kexec 诊断内核；
            env 默认由 U-Boot 控制台 setenv/saveenv 写入（菜单生成命令）；
            刷了带 uboot-envtools 的过渡固件后，第 4 步也可选 fw_setenv。

日常刷机不再用本菜单：进入 bootweb 后，在浏览器打开
  http://192.168.9.1 上传刷机包即可。

写 bootweb 前弹 y/N 确认；写 env 前同样输入 y 确认，失败只能 TTL 救砖。

运行环境：Python 3.8+（全平台）；主机侧 cpio 打包已内置，
5 分区 kexec 路径只需设备端可执行 ARM64 kexec，Windows 同样可用。
"""

from __future__ import annotations

import hashlib
import os
import shlex
import socket
import time
from dataclasses import dataclass
from pathlib import Path

import boards
from boards import Board, BOARDS, F7005MV3
from bootweb_env import build_env, read_env_block, write_env_block
from bootweb_mtdrw import (
    BACK, WORK, connect, ensure_mtdrw, find_mtd, md5, mtd_offset,
    mtd_flags, mtd_rows, mtd_writable, read_md5, read_sha256, require_whole, sha256,
    start_http, upload, whole_flash, write_partition, write_range,
)
from bootweb_kexec import install_kexec

BASE = Path(__file__).resolve().parent
FW_DIR = BASE.parent / "out"
UIMAGE_MAGIC = b"\x27\x05\x19\x56"


@dataclass
class State:
    probed: bool = False
    backed_up: bool = False
    blank: bool = False
    fp_ok: bool = False
    bootweb: bool = False
    env: bool = False
    kind: str = ""              # stock / openwrt6 / openwrt5 / openwrt / unknown
    writable: bool = False
    bootweb_same: bool = False
    bootweb_img: Path | None = None
    bootweb_sig: tuple | None = None
    kexec: bool = False
    part: dict | None = None


S = State()
CONN = "telnet"
BOARD: Board = F7005MV3


class Device:
    """一次会话：登录 + 本机 HTTP 服务 + 按需上传 mtdrw。"""

    def __init__(self, board: Board, transport: str | None = None):
        self.board = board
        host = (os.environ.get("BOOTWEB_HOST")
                or (os.environ.get("F7005_HOST") if board.key == "f7005mv3" else None)
                or board.host)
        kind = transport or CONN
        self.t = connect(kind, host, ssh_user=board.ssh_user, board=board)
        self.t.login(board)
        self.http, self.ip, self.port = start_http(host)
        # env 读写和 whole flash 写入都直接调用 /tmp/mtdrw，所以每次会话都要保证它
        # 就位：原厂固件即使带 /sbin/mtd_debug，也不能因此跳过上传。
        ensure_mtdrw(self.t, self.ip, self.port)

    def close(self):
        try:
            self.t.close()
        finally:
            if self.http:
                self.http.terminate()


def select_board() -> Board | None:
    print("\n机型：")
    items = list(BOARDS.values())
    for i, b in enumerate(items, 1):
        print(f" [{i}] {b.name}（{b.key}）")
    print(f" [{len(items)+1}] F7015MV3 移动版 N19（原厂专用菜单）")
    while True:
        c = input(f"选择 [1-{len(items)+1}]（回车={items[0].name}）: ").strip()
        if c == str(len(items)+1):
            return None
        if not c:
            return items[0]
        if c.isdigit() and 1 <= int(c) <= len(items):
            return items[int(c) - 1]


def select_connection(board: Board):
    global CONN
    print("\n连接方式：")
    print(f" [1] 原厂 telnet（{board.telnet_user}）")
    print(" [2] OpenWrt SSH（root）")
    while True:
        c = input("选择 [1/2]（回车=1）: ").strip() or "1"
        if c in ("1", "2"):
            CONN = "telnet" if c == "1" else "ssh"
            os.environ["F7005_TRANSPORT"] = CONN
            return


def find_one(patterns):
    """按 glob 顺序优先，每个模式取最新修改的镜像，避免误选其他机型。"""
    for pattern in patterns:
        hits = []
        for base in (FW_DIR, BASE, BASE / "350h", BASE / "f7005"):
            for p in base.glob(pattern):
                if p.is_file():
                    hits.append(p)
        if hits:
            return max(hits, key=lambda p: p.stat().st_mtime)
    return None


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
    return input("确认继续？[y/N]: ").strip().lower() in ("y", "yes")


def confirm_write(what):
    """写 bootweb 只动引导区，不影响原厂系统；弹一个确认框即可。"""
    print("\n!! " + what)
    print("!! bootweb 只写引导区，不动原厂系统；写坏仍可用 TTL 救砖。")
    return input("确认刷入？[y/N]: ").strip().lower() in ("y", "yes")


def wait_port(host, port, timeout):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection((host, port), 2).close()
            return True
        except OSError:
            time.sleep(2)
    return False


def model_hint(t) -> str:
    """取机型串：OpenWrt 有 compatible/model，原厂只有 hostname 带机型。

    F7015MV3 只用于拒绝安装，其余机型串只作提示。"""
    out = t.run(
        "cat /proc/device-tree/compatible 2>/dev/null | tr '\\0' ' '; echo; "
        "cat /proc/device-tree/model 2>/dev/null; echo; "
        "cat /tmp/sysinfo/model 2>/dev/null; echo; "
        "uname -n", 20)
    return " ".join(out.split())


def find_bootweb_part(t):
    row = find_mtd(t, BOARD.bootweb_part)
    if row:
        return row
    hint = BOARD.bootweb_dev_hint
    if hint:
        for row in mtd_rows(t):
            if row["dev"] == hint and row["size"] == BOARD.part_size:
                print(f"!! /proc/mtd 未找到 label {BOARD.bootweb_part!r}，"
                      f"按已验证设备号使用 {hint}（0x{row['size']:x}）")
                return row
    print(f"!! 找不到 MTD 分区 {BOARD.bootweb_part!r}"
          + (f" / {hint}" if hint else ""))
    return None


def find_boot_part(t):
    """U-Boot 所在分区：F7005 5 分区叫 u-boot，SG350H 叫 boot。"""
    for label in ("boot", "u-boot"):
        row = find_mtd(t, label)
        if row:
            return row
    for row in mtd_rows(t):
        if row["dev"] == "/dev/mtd0" and row["size"] >= 0x20000:
            return row
    return None


def require_installable():
    if BOARD.write_mode == "partition":
        if S.writable:
            return True
        if BOARD.kexec_image:
            return True  # 第 3 步会用诊断内核 kexec 写入
        print(f"!! {BOARD.name} 的 {BOARD.bootweb_part} 分区只读，且没有 kexec 安装内核。")
        print("   请在原厂 telnet 下安装，或改用 U-Boot 控制台 + TFTP。")
        return False
    if S.kind in ("stock", "openwrt6") and S.writable:
        return True
    if S.kind == "openwrt5":
        return True
    print("!! 当前环境不能安装 bootweb：请先执行第 1 步，"
          "或按提示自行升级到 6 分区固件")
    return False


def step1():
    global S
    S = State()  # 重查失败时不能保留上一次的写入资格。
    print(f"\n== 1 自检 / 巡检（{BOARD.name}） ==")
    img = find_one(BOARD.image_candidates())
    if img and img.is_file():
        print(f"bootweb  {img.name}  {img.stat().st_size} B  "
              f"sha256={sha256(img)[:16]}...")
    else:
        print("bootweb  未找到")
    S.bootweb_img = img if img and img.is_file() else None
    S.bootweb_sig = ((img.stat().st_size, img.stat().st_mtime_ns)
                     if S.bootweb_img else None)

    d = Device(BOARD)
    try:
        rows = mtd_rows(d.t)
        for row in rows:
            off = mtd_offset(d.t, row["dev"])
            off_s = f"0x{off:x}" if off is not None else "?"
            print(f"{row['dev']:<12} off={off_s:<12} size=0x{row['size']:x} "
                  f"erasesize=0x{row['erasesize']:x} \"{row['label']}\"")
        print(d.t.run("df -k /tmp", 20))

        release = d.t.run("cat /etc/openwrt_release 2>/dev/null", 10)
        is_openwrt = "DISTRIB_ID" in release or "OpenWrt" in release
        print(f"系统: {'OpenWrt' if is_openwrt else '原厂/未知'}")
        # OpenWrt 的 compatible/model 是板级串，原厂只有 hostname 带机型；仅作提示与兜底。
        hint = model_hint(d.t)
        print(f"机型串: {hint or '<空>'}")

        if boards.is_f7015(hint):
            print("!! F7015MV3 请使用 f7015_stock.py 预检，禁止按其他机型安装。")
            return
        detected = boards.detect(r["label"] for r in rows)
        if detected is None:
            detected = boards.detect_by_name(hint)
            if detected:
                print(f"!! /proc/mtd 标签无法判定，按机型串推断为 {detected.name}（仅供参考）")
        if detected is None:
            print(f"!! 无法从 /proc/mtd 唯一判定机型；请按分区偏移与 U-Boot 指纹"
                  f"确认当前选择 {BOARD.name} 是否为目标机")
        elif detected.key != BOARD.key:
            print(f"!! /proc/mtd 更像 {detected.name}，当前选择 {BOARD.name}；"
                  "请确认机型后再写")
        else:
            print(f"机型确认: {BOARD.name}")

        if BOARD.write_mode == "partition":
            part = find_bootweb_part(d.t)
            if not part:
                S.kind = "unknown"
                return
            base = mtd_offset(d.t, part["dev"])
            if base is not None and base != BOARD.part_offset:
                print(f"!! {part['dev']} 起始 0x{base:x} 与机型表 "
                      f"0x{BOARD.part_offset:x} 不一致，停止")
                S.kind = "unknown"
                return
            S.part = part
            S.kind = "openwrt" if is_openwrt else "stock"
            fl = mtd_flags(d.t, part["dev"])
            if fl is None:
                S.writable = True
                print("   无法读取只读标志，按可写尝试；写入失败会中止")
            else:
                S.writable = bool(fl & 0x400)
            fl_s = f"0x{fl:x}" if fl is not None else "?"
            print(f"{part['dev']} ({BOARD.bootweb_part}) flags={fl_s} "
                  f"可写={'yes' if S.writable else 'NO'}")
            print(f"bootweb 目标: 分区内 0x{BOARD.bootweb_rel:x} "
                  f"（整片 0x{BOARD.bootweb_off:x}）")
            region_md5 = read_md5(d.t, part["dev"], BOARD.bootweb_rel,
                                  BOARD.bootweb_len)
            fp_row = find_boot_part(d.t) or part
            fp = read_sha256(d.t, fp_row["dev"], 0, BOARD.fp_size)
            boot_dev, boot_off = part["dev"], BOARD.bootweb_rel
        else:
            whole = whole_flash(d.t)
            others = find_mtd(d.t, BOARD.bootweb_part)
            uboot = find_mtd(d.t, "u-boot")
            if not whole:
                if is_openwrt and others and uboot:
                    S.kind = "openwrt5"
                    S.kexec = True
                    S.writable = False
                    print("\n检测到 OpenWrt 5 分区（/proc/mtd 无 whole flash）。")
                    print("将使用 kexec 临时内核写入 bootweb/env，不需要升级到 6 分区。")
                    print(f"u-boot: {uboot['dev']}   others: {others['dev']}")
                    boot_dev, boot_off = others["dev"], BOARD.bootweb_rel
                    ub_dev, ub_off = uboot["dev"], 0
                else:
                    S.kind = "unknown"
                    print("\n!! 没有 `whole flash`，且不是 OpenWrt；请走 TTL/U-Boot 控制台。")
                    return
            else:
                S.kind = "openwrt6" if is_openwrt else "stock"
                S.writable = mtd_writable(d.t, whole["dev"])
                print(f"whole flash: {whole['dev']}  可写="
                      f"{'yes' if S.writable else 'NO'}")
                print(f"others     : {others['dev'] if others else '未找到'}")
                if not S.writable:
                    print("!! whole flash 不可写，无法从 Linux 写 bootweb/env；请走 U-Boot 控制台")
                    return
                boot_dev, boot_off = whole["dev"], BOARD.bootweb_off
                ub_dev, ub_off = whole["dev"], 0
            region_md5 = read_md5(d.t, boot_dev, boot_off, BOARD.bootweb_len)
            fp = read_sha256(d.t, ub_dev, ub_off, BOARD.fp_size)

        if boards.is_f7015(hint, fp):
            S = State()
            print("!! F7015MV3 N19 指纹，禁止按其他机型安装。")
            return
        expected_md5 = ""
        if S.bootweb_img:
            expected_md5 = hashlib.md5(
                S.bootweb_img.read_bytes().ljust(BOARD.bootweb_len, b"\xff")).hexdigest()
        blank_md5 = hashlib.md5(b"\xff" * BOARD.bootweb_len).hexdigest()
        S.blank = bool(region_md5 and region_md5 == blank_md5)
        S.bootweb_same = bool(expected_md5 and region_md5 == expected_md5)
        print(f"bootweb 区: {'已是当前镜像' if S.bootweb_same else ('全 0xFF' if S.blank else '其他数据')}")

        S.fp_ok = boards.is_known_base(BOARD, fp)
        print(f"U-Boot 指纹 0x{BOARD.fp_off:x}..0x{BOARD.fp_off + BOARD.fp_size:x}: {fp}")
        print(f"bootweb 已知指纹: {', '.join(x[:8] + '...' for x in BOARD.known_bases()) or '无'}  "
              f"{'OK' if S.fp_ok else 'UNKNOWN（bootweb 会放行并在页面显示 warn）'}")
        S.probed = True
    finally:
        d.close()


def stock_f7005():
    return BOARD.key == "f7005mv3" and S.kind == "stock"


def step2():
    S.backed_up = False
    if BOARD.key == "f7005mv3" and not S.probed:
        print("请先完成第 1 步自检。")
        return
    if stock_f7005():
        if CONN != "telnet":
            print("原厂整片备份需要选择 Telnet。")
            return
        print("将备份 256 MiB 原厂 NAND。请隔离直连，备份含设备私密信息，请勿公开。")
        default = Path.home() / "BootWeb-backups"
        root = input(f"备份保存目录 [回车使用 {default}]：").strip() or default
    print(f"\n== 2 备份（{BOARD.name}） ==")
    # 只读操作，OpenWrt 下即使 others 只读也应允许备份。
    d = Device(BOARD)
    try:
        if stock_f7005():
            from stock_backup import backup
            full, _ = backup(d.t, root, "F7005MV3")
        if BOARD.env_mode == "linux":
            blob, pairs, endian = read_env_block(d.t, BOARD)
            if stock_f7005():
                with full.open("rb") as f:
                    f.seek(BOARD.env_off)
                    if f.read(BOARD.env_size) != blob:
                        raise RuntimeError("整片备份与现场环境块不一致，已停止")
            cur = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
            print(f"当前 bootcmd: {cur}")
            if S.kind == "stock" and cur != "zxboot":
                print("!! 原厂机器的 bootcmd 已不是 zxboot；这份备份不是原厂值")
            bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
            bak.parent.mkdir(parents=True, exist_ok=True)
            bak.write_bytes(blob)
            print(f"env 已备份: {bak}  md5={md5(bak)}")
        else:
            # SG350H：env 默认由 U-Boot 写；过渡固件可选 fw_setenv。
            # Linux 侧只记录 env 区 md5 作为完整性参照，
            # 完整备份请在 U-Boot 里执行 printenv。
            bootpart = find_boot_part(d.t)
            if not bootpart:
                print("!! 找不到 U-Boot/boot MTD 节点")
                return
            base = mtd_offset(d.t, bootpart["dev"])
            base = 0 if base is None else base
            env_rel = BOARD.env_off - base
            if env_rel < 0 or env_rel + BOARD.env_size > bootpart["size"]:
                print(f"!! env 0x{BOARD.env_off:x} 不在 {bootpart['dev']} 内")
                return
            digest = read_md5(d.t, bootpart["dev"], env_rel, BOARD.env_size)
            bak = BACK / f"env.{BOARD.key}.{time.strftime('%Y%m%d-%H%M%S')}.md5.txt"
            bak.parent.mkdir(parents=True, exist_ok=True)
            bak.write_text(
                f"boot={bootpart['dev']} rel=0x{env_rel:x} "
                f"size=0x{BOARD.env_size:x} md5={digest}\n", encoding="utf-8")
            print(f"U-Boot env 区 md5 已记录: {bak}  md5={digest or '?'}")
            print("完整 env 请重启到 U-Boot 执行 printenv 保存；本流程不写 env 区。")

        if BOARD.write_mode == "partition" or S.kexec:
            uboot = find_boot_part(d.t)
            if not uboot:
                print("!! 找不到 u-boot/boot MTD 节点")
                return
            ub_dev, ub_len = uboot["dev"], min(uboot["size"], 0x300000)
        else:
            whole = require_whole(d.t)
            ub_dev, ub_len = whole["dev"], 0x300000
        uboot_md5 = read_md5(d.t, ub_dev, 0, ub_len)
        print("u-boot 3 MiB 指纹:", uboot_md5)
        if stock_f7005():
            with full.open("rb") as f:
                if hashlib.md5(f.read(ub_len)).hexdigest() != uboot_md5:
                    raise RuntimeError("U-Boot 回读与整片备份不符，已停止")
    finally:
        d.close()
    if stock_f7005():
        S.backed_up = True
        print("整片备份与环境块核对通过。只需备份可输入 q 退出。")
        return
    print("\n注意：以上只是 env 备份 + u-boot 指纹，不是全片备份。")
    print("  1 = 我已经有可用的全片备份")
    print("  2 = 没有全片备份，接受风险继续")
    ans = input("请选择 [1/2]: ").strip()
    if ans in ("1", "2"):
        S.backed_up = True
    else:
        print("!! 未选择，第 2 步未完成")


def _check_image(p):
    size = p.stat().st_size
    if size > BOARD.bootweb_len:
        print(f"!! 镜像 {size} B 超过 bootweb 区 {BOARD.bootweb_len} B")
        return None
    with open(p, "rb") as f:
        header = f.read(64)
        magic = header[:4]
        if boards.is_f7015(header[32:64].decode("ascii", "ignore")):
            print("!! F7015MV3 镜像禁止通过其他机型菜单安装。")
            return None
    if magic != UIMAGE_MAGIC:
        print(f"!! 不是 legacy uImage（magic={magic.hex()}）；"
              "请用 bootweb-*.img，不要用裸 .bin")
        return None
    return size


def step3():
    print(f"\n== 3 写 bootweb（{BOARD.name}） ==")
    if not require_installable():
        return
    if not S.backed_up:
        print("!! 请先完成第 2 步")
        return
    p = S.bootweb_img or ask_path("bootweb 镜像（uImage）", None)
    if not p:
        return
    sig = (p.stat().st_size, p.stat().st_mtime_ns)
    same_file = p == S.bootweb_img and sig == S.bootweb_sig
    use_kexec = (S.kind == "openwrt5"
                 or (S.kind == "openwrt" and bool(BOARD.kexec_image)
                     and not S.writable))
    if S.bootweb_same and same_file and not use_kexec:
        print("bootweb 区已是当前镜像，跳过写入。")
        S.bootweb = True
        return
    size = _check_image(p)
    if size is None:
        return
    if not S.blank:
        print("!! bootweb 区不是全 0xFF，可能已有其他数据；确认后会覆盖。")
    if not S.fp_ok:
        print("!! 设备 U-Boot 指纹不在机型白名单。")
        print("   bootweb 仍会放行，但页面会显示 warn；是否继续由你判断。")
        if input("确认继续请输入 UNKNOWN: ").strip() != "UNKNOWN":
            return
    if not confirm_write(f"擦除 0x{BOARD.bootweb_off:x} 起 "
                         f"{BOARD.bootweb_len // 1024} KiB，并写入 {p.name}"):
        return

    if not use_kexec and BOARD.write_mode == "partition" and not S.writable:
        print(f"!! {BOARD.name} 的 {BOARD.bootweb_part} 分区只读，且没有 kexec 安装内核。")
        print("   请在原厂 telnet 下安装，或改用 U-Boot 控制台 + TFTP。")
        return
    if use_kexec:
        if not BOARD.kexec_image:
            print("!! 当前分区只读，且该机型没有 kexec 安装内核。")
            return
        d = Device(BOARD)
        try:
            install_kexec(d, BOARD, p)
            S.bootweb = True
            S.kexec = True
            if BOARD.kexec_env:
                S.env = True
                print("kexec 安装流程已触发：initramfs 会写入 bootweb 和 env 并回读校验。")
                print("设备重启后请继续第 5 步进入 bootweb。")
            else:
                print("kexec 安装流程已触发：initramfs 会写入 bootweb 并回读校验。")
                print(f"设备重启后请继续第 {4 if BOARD.env_mode == 'uboot' else 5} 步。")
        finally:
            d.close()
        return

    d = Device(BOARD)
    try:
        if BOARD.write_mode == "partition":
            image = WORK / f"{BOARD.key}-bootweb.pad"
            image.write_bytes(p.read_bytes().ljust(BOARD.bootweb_len, b"\xff"))
            write_len = image.stat().st_size
        else:
            image = p
            write_len = size
        upload(d.t, d.ip, d.port, image, "/tmp/bootweb.img")
        info = d.t.run(
            "wc -c < /tmp/bootweb.img; "
            "md5sum /tmp/bootweb.img | cut -d' ' -f1", 30)
        print("设备端 /tmp/bootweb.img: "
              + info.strip().replace("\n", " / "))
        print(f"主机镜像: size={write_len} md5={md5(image)}")
        if BOARD.write_mode == "partition":
            out = write_partition(d.t, S.part["dev"], BOARD.bootweb_rel,
                                  write_len, "/tmp/bootweb.img", BOARD.bootweb_len,
                                  use_mtdrw=True)
            expected = md5(image)
        else:
            dev = require_whole(d.t, for_write=True)["dev"]
            out = write_range(d.t, BOARD.bootweb_off, "/tmp/bootweb.img",
                              write_len, True, dev, "/tmp")
            expected = md5(p)
        if expected not in out:
            print(f"!! 回读 md5 不一致（期望 {expected}）")
            for line in out.strip().splitlines()[-5:]:
                print("   " + line)
            return
        print("bootweb 写入并回读校验成功")
        S.bootweb = True
    finally:
        d.close()


def uboot_env_pairs(board: Board) -> list[tuple[str, str]]:
    pairs = [("bootweb", board.bootweb_var)]
    if board.bootkernel_var:
        pairs.append(("bootkernel", board.bootkernel_var))
    pairs.append(("bootcmd", board.bootcmd))
    return pairs


def uboot_env_commands(board: Board) -> list[str]:
    cmds = [f"setenv {key} '{value}'" for key, value in uboot_env_pairs(board)]
    cmds.append("saveenv")
    return cmds


def step4_fw_setenv() -> bool:
    """过渡固件内用 fw_setenv 写 env；先备份，失败返回 False 由调用方回退到 U-Boot 命令。"""
    d = Device(BOARD)
    try:
        probe = d.t.run(
            "command -v fw_setenv >/dev/null 2>&1 && "
            "test -f /etc/fw_env.config && echo FW_OK || echo FW_NO", 30)
        if "FW_OK" not in probe:
            print("!! 设备上没有 fw_setenv 或 /etc/fw_env.config。")
            print("   请先刷带 uboot-envtools 的过渡固件，或改用 U-Boot saveenv。")
            return False
        old = d.t.run(
            "fw_printenv 2>/dev/null | grep -E '^(bootcmd|bootweb)=' || true", 60)
        print("当前 env：")
        print(old.rstrip() or "  <空>")
        if not confirm(f"用 fw_setenv 写 env（{BOARD.env_off:#x}，单副本）"):
            return False
        out = d.t.run(
            "dd if=/dev/mtd0 of=/tmp/boot-env.bak bs=4096 skip=384 count=128 2>&1; "
            "fw_printenv > /tmp/fw_printenv.bak 2>&1; echo BACKUP_OK", 120)
        if "BACKUP_OK" not in out:
            print(out)
            print("!! env 备份失败，取消写入。")
            return False
        print("已备份 env 块到 /tmp/boot-env.bak，文本到 /tmp/fw_printenv.bak")
        for key, value in uboot_env_pairs(BOARD):
            q = shlex.quote(value)
            out = d.t.run(f"fw_setenv {key} {q} && echo SET_OK", 60)
            print(f"fw_setenv {key}: {'OK' if 'SET_OK' in out else out.strip()}")
            if "SET_OK" not in out:
                print("!! fw_setenv 失败，未完成写入。")
                return False
        got_cmd = d.t.run("fw_printenv -n bootcmd", 30).strip()
        got_web = d.t.run("fw_printenv -n bootweb", 30).strip()
        if got_cmd != BOARD.bootcmd or got_web != BOARD.bootweb_var:
            print("!! 回读与期望不一致：")
            print("   bootcmd:", got_cmd)
            print("   bootweb:", got_web)
            return False
        print("fw_setenv 写入并回读校验成功。")
        return True
    finally:
        d.close()


def step4():
    if stock_f7005() and not (S.backed_up and S.bootweb):
        print("请先完成第 2 步整片备份和第 3 步 BootWeb 安装。")
        return
    print(f"\n== 4 写 env 引导参数（{BOARD.name}） ==")
    # U-Boot 模式只生成命令，不依赖 Linux 侧分区可写。
    if BOARD.env_mode == "linux" and not require_installable():
        return
    if BOARD.env_mode != "linux":
        if not S.bootweb:
            print("!! 本会话未记录第 3 步完成；请确认 bootweb 已写入")
        cmds = uboot_env_commands(BOARD)
        text = "\n".join(cmds) + "\n"
        out = WORK / f"{BOARD.key}-uboot-env.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print("env 写入方式：")
        print("  1) U-Boot 控制台 setenv/saveenv（生成命令，最稳）")
        print("  2) 过渡固件内 fw_setenv（Linux 直写，先备份；单副本）")
        choice = input("选择 [1]: ").strip() or "1"
        if choice == "2":
            if step4_fw_setenv():
                S.env = True
                return
            print("!! fw_setenv 未完成，改为输出 U-Boot 命令。")
        print("请重启设备、在 U-Boot 提示符下执行以下命令（已保存到文件）：")
        print(f"  {out}\n")
        for c in cmds:
            print("  " + c)
        print("\n说明：%s 的 env 位于 0x%x。默认用 U-Boot saveenv；"
              "已刷带 uboot-envtools 的过渡固件可选 fw_setenv。"
              % (BOARD.name, BOARD.env_off))
        S.env = True
        return

    if not S.bootweb:
        print("!! 本会话未记录第 3 步完成；请确认 bootweb 已写入")
    d = Device(BOARD)
    try:
        blob, pairs, endian = read_env_block(d.t, BOARD)
        old = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
        old_web = next((v.decode("latin1") for k, v in pairs if k == b"bootweb"), "")
        want = BOARD.bootcmd
        print("old bootcmd:", old)
        print("new bootcmd:", want)
        print("bootweb   :", BOARD.bootweb_var)
        if old == want and old_web == BOARD.bootweb_var:
            print("bootcmd / bootweb 已一致，跳过写入。")
            S.env = True
            return
        if not confirm(f"写 U-Boot 环境块 {BOARD.env_off:#x}（单副本）"):
            return

        cmd = want.encode()
        web = BOARD.bootweb_var.encode()
        pairs = [(k, cmd if k == b"bootcmd" else v) for k, v in pairs]
        if not any(k == b"bootcmd" for k, _ in pairs):
            pairs.append((b"bootcmd", cmd))
        pairs = [(k, web if k == b"bootweb" else v) for k, v in pairs]
        if not any(k == b"bootweb" for k, _ in pairs):
            pairs.append((b"bootweb", web))

        patched = build_env(pairs, endian)
        bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.write_bytes(blob)
        print(f"原 env 已备份: {bak}")
        write_env_block(d.t, d.ip, d.port, patched, BOARD)

        _, after, _ = read_env_block(d.t, BOARD)
        got = next(v.decode("latin1") for k, v in after if k == b"bootcmd")
        got_web = next((v.decode("latin1") for k, v in after if k == b"bootweb"), "")
        if got != want or got_web != BOARD.bootweb_var:
            print("!! 回读校验不一致")
            return
        print("env 写入并回读校验成功")
        S.env = True
    finally:
        d.close()


def step5():
    print(f"\n== 5 重启进 bootweb（{BOARD.name}） ==")
    print(f"""
进入 bootweb 的操作：
  1. 电脑网线接设备 LAN；
  2. {BOARD.reset_help}；
  3. 浏览器打开 http://192.168.9.1。
""")
    if BOARD.env_mode != "linux":
        print("若尚未在 U-Boot 写入 env，请先重启打断 autoboot：")
        for c in uboot_env_commands(BOARD):
            print("  " + c)
        print()
    d = Device(BOARD)
    try:
        if BOARD.env_mode == "linux":
            _, pairs, _ = read_env_block(d.t, BOARD)
            cmd = next((v.decode("latin1") for k, v in pairs if k == b"bootcmd"), "<none>")
            print("当前 bootcmd:", cmd)
            if f"0x{BOARD.bootweb_off:x}" not in cmd.lower():
                print(f"!! 当前 bootcmd 不含 0x{BOARD.bootweb_off:x}，"
                      "重启后不会执行 bootweb；请先完成第 4 步")
                if not confirm("仍要重启？"):
                    return
        if not confirm("现在重启设备，并按上面步骤进入 bootweb"):
            return
        d.t.reboot()
        time.sleep(1)
    except Exception as e:
        print("!! 重启前读取 env 失败:", e)
        return
    finally:
        try:
            d.close()
        except Exception:
            pass

    try:
        input("设备重启、LAN 灯重新亮起/闪烁后，按提示按住 Reset；"
              "完成后按回车开始检测 ...")
    except (EOFError, KeyboardInterrupt):
        print()
    print("检测 192.168.9.1:80，请先把电脑设为 192.168.9.2/24 ...")
    if wait_port("192.168.9.1", 80, 120):
        print("bootweb 已就绪: http://192.168.9.1")
    else:
        print("未检测到 192.168.9.1:80。请检查：")
        print("  - 电脑地址是否为 192.168.9.2/24")
        print("  - 是否在设备启动、LAN 灯亮起时按住 Reset 3-4 秒")
        print("  - 仍不行就断电重上电，再按住 Reset 3-4 秒")
    print("\n下一步（电脑设为 192.168.9.2/24）：")
    print("  1. 浏览器打开 http://192.168.9.1")
    print("  2. 选择 out/ 里的刷机包上传并确认")
    print("  3. 等待写入完成并重启")
    print("本菜单到此结束。")


ACTIONS = {"1": step1, "2": step2, "3": step3, "4": step4, "5": step5}


def mark(v):
    return "OK" if v else "--"


def menu():
    global BOARD
    print("bootweb bootstrap 菜单")
    try:
        selected = select_board()
        if selected is None:
            from f7015_stock import menu as stock_menu
            return stock_menu()
        BOARD = selected
        select_connection(BOARD)
    except (EOFError, KeyboardInterrupt):
        print()
        return
    host = (os.environ.get("BOOTWEB_HOST")
            or (os.environ.get("F7005_HOST") if BOARD.key == "f7005mv3" else None)
            or BOARD.host)
    print(f"机型: {BOARD.name}  连接: {CONN}  {host}")
    while True:
        print("\n" + "-" * 48)
        kexec_mode = (S.kexec or (BOARD.kexec_image and not S.writable
                                  and S.kind in ("openwrt", "openwrt5")))
        mode = ("kexec 写入" if kexec_mode
                else "分区写入" if BOARD.write_mode == "partition"
                else "whole flash: " + ("可写" if S.writable else "不可写/无"))
        print(f"环境: {S.kind or '未检测'}  {mode}")
        print(f" [1] 自检/巡检        [{mark(S.probed)}]")
        label = "自动整片备份 + env/指纹" if stock_f7005() else "备份 env/指纹"
        print(f" [2] {label}     [{mark(S.backed_up)}]")
        print(f" [3] 写 bootweb        [{mark(S.bootweb)}]")
        print(f" [4] 写 env 引导参数   [{mark(S.env)}]")
        print(" [5] 重启进 bootweb")
        print(" [q] 退出")
        try:
            c = input("\n选择: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if c == "q":
            return
        if c in ("3", "4", "5") and not S.probed:
            print("!! 请先成功完成第 1 步自检。")
            continue
        if c in ACTIONS:
            try:
                ACTIONS[c]()
            except KeyboardInterrupt:
                print("\n已取消。")
            except Exception as e:
                if os.environ.get("F7005_DEBUG"):
                    raise
                print(f"!! 出错: {e}")


def main():
    menu()


if __name__ == "__main__":
    main()
