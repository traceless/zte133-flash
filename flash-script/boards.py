#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷机机型表。

bootweb bootstrap 脚本的机型差异全部收敛到这里：bootweb 位置、env 位置、
U-Boot 指纹、env 模板、登录凭据和写入方式。新增机型时只需要增加一条 Board，
并在 bootweb_menu.py 里复用对应的 write_mode / env_mode。

字段说明（偏移都是整片 NAND 的绝对字节偏移）：
  bootweb_off / bootweb_len   bootweb 在整片 NAND 中的范围
  bootweb_part / part_offset  bootweb 所在 MTD label 及其整片起始偏移
  env_off / env_size          U-Boot env 块
  fp_off / fp_size            U-Boot 指纹窗口（sha256 白名单）
  write_mode                  whole    -> 有 whole flash 时按绝对偏移写，否则 kexec
                              partition-> 通过所在分区节点按分区内偏移写
  env_mode                    linux    -> 脚本读写 env 二进制块
                              uboot    -> 生成 setenv/saveenv 命令；过渡固件可选 fw_setenv
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Board:
    key: str
    name: str

    # --- bootweb 在整片 NAND 中的位置 ---
    bootweb_off: int
    bootweb_len: int
    bootweb_part: str
    part_offset: int
    part_size: int

    # --- U-Boot env ---
    env_off: int
    env_size: int

    # --- U-Boot 指纹 ---
    fp_off: int
    fp_size: int

    # --- 镜像与指纹白名单 ---
    image_globs: tuple[str, ...]
    bases: tuple[str, ...]

    # --- env 模板 ---
    bootcmd: str
    bootweb_var: str
    bootkernel_var: str = ""

    # --- 连接凭据 ---
    host: str = "192.168.1.1"
    telnet_user: str = "root"
    telnet_pass: str = "Zte521"
    telnet_su_pass: str = ""
    ssh_user: str = "root"

    # --- 安装方式 ---
    write_mode: str = "whole"
    env_mode: str = "linux"
    # label 找不到时按设备号兜底（例如厂商 /proc/mtd 命名不一致）
    bootweb_dev_hint: str = ""

    # --- kexec 安装（OpenWrt 分区只读时使用）---
    kexec_image: str = ""
    kexec_root: str = ""
    kexec_env: bool = False       # True: 同时写 env；False: 只写 bootweb
    kexec_loader: str = "auto"  # auto=默认, legacy=kexec_load, file=kexec_file_load
    kexec_mem: str = ""           # legacy 模式的内存窗口

    # --- 提示 ---
    reset_help: str = ""

    @property
    def bootweb_rel(self) -> int:
        """bootweb 在所在分区内的偏移。"""
        return self.bootweb_off - self.part_offset

    def image_candidates(self):
        return self.image_globs

    def known_bases(self):
        """环境变量 F7005_BASE_SHA256 可追加本机指纹；其余来自机型表。"""
        extra = os.environ.get("F7005_BASE_SHA256", "").strip()
        return tuple(x for x in ((extra,) + self.bases) if x)


# F7005 系列按具体型号分条（后续如 F7005TV3 单独增加一条），不要合并成
# 一个笼统的 "F7005"，否则分区/镜像混用会很难排查。
F7005MV3 = Board(
    key="f7005mv3",
    name="F7005MV3",
    bootweb_off=0x4C0000,
    bootweb_len=0x40000,
    bootweb_part="others",
    part_offset=0x300000,
    part_size=0x200000,
    env_off=0x280000,
    env_size=0x20000,
    fp_off=0x0,
    fp_size=0x20000,
    image_globs=("bootweb-f7005-ubi.img", "bootweb-f7005*.img"),
    bases=(
        "becab8d8baae720bfd80600863f9272bf2431632aa5245935bc27df861539ae0",  # N19
        "8b8a9c40d6a3834b01900cb551d4c5194e27b226f6a9fb6ed9dee474ae7b4940",  # N22
    ),
    # bootm 0x88000000 必须排在 nand read 之前：bootweb 返回后该 nand read 会用
    # kernel 分区整片覆盖 0x88000000，内存启动上传的 FIT 就没了。nand read 段保留
    # 作保底（FIT 缺失/启动失败后引导 kernel 分区），zxboot 是最后兜底。
    bootcmd=("nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; "
             "bootm 0x88000000; "
             "nand read 0x88000000 0x700000 0x1000000; bootm 0x88000000; "
             "zxboot"),
    bootweb_var=("nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000 serve; "
                 "bootm 0x88000000"),
    write_mode="whole",
    env_mode="linux",
    kexec_image="Image-diag",
    kexec_root="initramfs-5p-root",
    kexec_env=True,
    kexec_loader="auto",
    kexec_mem="--mem-min=0x88000000 --mem-max=0x8f700000",
    reset_help=("设备重启、LAN 灯闪烁时按住 Reset 3-4 秒，灯常亮后松开；"
                "电脑设为 192.168.9.2/24，打开 http://192.168.9.1"),
)

SG350H = Board(
    key="sg350h",
    name="SG350H",
    bootweb_off=0x47C0000,
    bootweb_len=0x40000,
    bootweb_part="others",
    part_offset=0x4200000,
    part_size=0x600000,
    env_off=0x180000,
    env_size=0x80000,
    fp_off=0x0,
    fp_size=0x20000,
    image_globs=("bootweb-sg350h-raw.img", "bootweb-sg350h*.img", "bootweb-sg350h*.bin"),
    bases=(
        "2ddcc300c1116a019e66a3cff88c836002dd6c26ed37f11cd2b26607c3656b39",
    ),
    bootcmd=("nand read 0x92FFFFC0 0x47C0000 0x40000; bootm 0x92FFFFC0; "
             "bootm 0x88000000; run bootkernel; zxboot"),
    bootweb_var=("nand read 0x92FFFFC0 0x47C0000 0x40000; bootm 0x92FFFFC0 serve; "
                 "bootm 0x88000000"),
    bootkernel_var=("nand read 0x90000000 0x2200000 0x2000000; "
                    "bootm 0x90000000; bootm 0x900001E0"),
    telnet_user="admin",
    telnet_pass="chzhdpl@246",
    telnet_su_pass="aDm8H%MdA",
    write_mode="partition",
    env_mode="uboot",
    bootweb_dev_hint="/dev/mtd7",  # 文档已实机验证 others 为 /dev/mtd7
    kexec_image="Image-diag-sg350h",
    kexec_root="initramfs-sg350h-root",
    kexec_env=False,
    kexec_loader="legacy",
    kexec_mem="--mem-min=0x88000000 --mem-max=0x8f700000",
    reset_help=("设备重启、LAN 灯闪烁时按住 Reset 3-4 秒，灯常亮后松开；"
                "电脑设为 192.168.9.2/24，打开 http://192.168.9.1"),
)

G7716V6 = Board(
    key="g7716v6",
    name="G7716V6",
    bootweb_off=0x4C0000,
    bootweb_len=0x40000,
    bootweb_part="others",
    part_offset=0x300000,
    part_size=0x200000,
    env_off=0x280000,
    env_size=0x20000,
    fp_off=0x0,
    fp_size=0x20000,
    image_globs=("bootweb-g7716.img", "bootweb-g7716*.img"),
    bases=(
        "ea4074838e79964e7e835bfefe48ada9599bb2d028f38faef33de3cf2e7708c7",
    ),
    # 最小 bootstrap：只挂 bootweb，失败直接回原厂 zxboot；不改 kernel 加载行。
    # bootm 0x88000000 是内存启动槽，bootweb 没上传 ITB 时会清掉 FIT 头后自然失败。
    bootcmd=("mtd read spi-nand0 0x93000000 0x4c0000 0x40000; "
             "bootm 0x93000000; bootm 0x88000000; zxboot"),
    bootweb_var=("mtd read spi-nand0 0x93000000 0x4c0000 0x40000; "
                 "bootm 0x93000000 serve; bootm 0x88000000"),
    write_mode="whole",
    env_mode="linux",
    reset_help=("设备重启时按住 Reset 3-4 秒，灯常亮后松开；"
                "电脑设为 192.168.9.2/24，打开 http://192.168.9.1"),
)

BOARDS = {b.key: b for b in (F7005MV3, SG350H, G7716V6)}

ALIASES = {
    "f7005": "f7005mv3",
    "f7005mv3": "f7005mv3",
    "f7005mv3-cmcc": "f7005mv3",
    "sg350h": "sg350h",
    "sg351": "sg350h",
    "sg350": "sg350h",
    "star_sg350h": "sg350h",
    "g7716": "g7716v6",
    "g7716v6": "g7716v6",
    "zte_g7716v6": "g7716v6",
}

# /proc/mtd label 特征：用于未显式指定机型时自动判断。
# F7015MV3 和部分 F7005MV3 原厂系统都有 whole flash 和 parameter tags。
# F7015MV3 由专用菜单处理，不注册为通用安装目标。
F7015_N19 = "44f51dc8b56efcce92a5c336bf302fd967be74a15186f88a26d51aa35f08cef6"


def is_f7015(hint: str, fingerprint: str = "") -> bool:
    return ("f7015mv3" in (hint or "").lower()
            or (fingerprint or "").lower() == F7015_N19)


DETECT = {
    "sg350h": ("boot", "kernel1", "ubiconcat0", "GN25L95_datas"),
    "g7716v6": ("whole flash", "u-boot", "others", "kernel1", "rootfs1"),
    "f7005mv3": ("u-boot", "others", "kernel/ubi 或 kernel1/rootfs1"),
}


def resolve(name: str | None, default: "Board" = F7005MV3) -> "Board":
    if not name:
        return default
    key = ALIASES.get(name.strip().lower())
    if not key:
        raise SystemExit(f"未知机型 {name!r}；可选: {', '.join(BOARDS)}")
    return BOARDS[key]


def detect(labels) -> "Board | None":
    """按 /proc/mtd label 猜测机型；无法唯一判定时返回 None。"""
    have = set(labels)
    # SG350H 独有 ubiconcat0/boot 节点，先排除，避免 kernel1/others 规则误命中。
    if {"boot", "ubiconcat0"} <= have:
        return SG350H
    if {"u-boot", "others", "parameter tags"} <= have and (
            "whole flash" in have or "middle" in have):
        return None
    if {"u-boot", "others", "parameter tags"} <= have:
        return F7005MV3
    # G7716V6：whole flash + kernel1/rootfs1，且没有 kernel/ubi 节点。
    # 注意原厂 F7005MV3 同样有 whole flash，所以本规则必须排在 F7005 之后。
    if ("whole flash" in have
            and {"kernel1", "rootfs1"} <= have
            and not ({"kernel", "ubi"} & have)):
        return G7716V6
    return None


# 机型串关键字：compatible/model/hostname 在不同固件里写法不同，按子串匹配。
NAME_HINTS = (
    ("f7005", F7005MV3),
    ("g7716", G7716V6),
    ("sg350", SG350H),
    ("sg351", SG350H),
)


def detect_by_name(text: str) -> "Board | None":
    """按机型串关键字兜底。

    OpenWrt 的 /proc/device-tree/compatible 是板级串（如 zte,f7005mv3），
    原厂固件只有 hostname 带机型（如 F7005MV3）；两者都含机型关键字。
    仅在 /proc/mtd 标签判不出时使用，结果只作提示。"""
    low = (text or "").lower()
    for key, board in NAME_HINTS:
        if key in low:
            return board
    return None


def is_known_base(board: "Board", sha: str) -> bool:
    return sha.lower() in {x.lower() for x in board.known_bases() if x}
