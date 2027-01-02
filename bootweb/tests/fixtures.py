"""Synthetic images only; contains no proprietary firmware or device identifiers."""
import gzip
import hashlib
import io
import json
import struct
import tarfile
import zlib


BOARD = "zte_f7005mv3"
PREFIX = "sysupgrade-" + BOARD
F7005_BOARD = "zte_f7005mv3"
F7005_PREFIX = "sysupgrade-" + F7005_BOARD
SG350H_BOARD = "star_sg350h"
SG350H_PREFIX = "sysupgrade-" + SG350H_BOARD
G7716_BOARD = "zte_g7716v6"
G7716_PREFIX = "sysupgrade-" + G7716_BOARD
SG350H_MAGIC = bytes.fromhex("999999994444444455555555aaaaaaaa")
# whole-flash child first, then the third-party 5-partition table; DT order is
# the /dev/mtdN numbering, exactly as zx279133-zte-f7005mv3.dts declares it.
# The env stays at 0x280000 but is not a node; bootweb lives in the last
# 256 KiB of the read-only "others" window (0x4C0000) and is not a node either.
F7005_PARTS = [("whole flash", 0x0, 0x10000000, False),
               ("u-boot", 0x0, 0x300000, True),
               ("others", 0x300000, 0x200000, True),
               ("parameter tags", 0x500000, 0x200000, True),
               ("kernel", 0x700000, 0x1000000, False),
               ("ubi", 0x1700000, 0xe900000, False)]


def uimage(payload=None, **overrides):
    if payload is None:
        payload = gzip.compress(b"synthetic arm64 kernel" * 128, mtime=0)
    values = dict(magic=0x27051956, hcrc=0, time=0, size=len(payload),
                  load=0x80200000, entry=0x80200000, dcrc=zlib.crc32(payload),
                  os=5, arch=22, kind=2, comp=1)
    values.update(overrides)
    head = struct.pack(">7I4B32s", *values.values(), b"bootweb synthetic kernel")
    return head[:4] + struct.pack(">I", zlib.crc32(head)) + head[8:] + payload


def fit(payload=None, *, image="kernel-1", config="conf-1", kernel=None,
        empty_data=False, drop_config=False, dtb=None):
    """Minimal FIT (.itb): one inline kernel image plus the configuration that
    selects it, mirroring `kernel-bin | gzip | fit gzip <dtb>` for the
    container gate (hashes/signatures intentionally absent)."""
    data = (gzip.compress(b"synthetic arm64 kernel" * 128, mtime=0)
            if payload is None else payload)
    strings = bytearray()
    offsets = {}

    def prop(name, value):
        if name not in offsets:
            offsets[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        return struct.pack(">III", 3, len(value), offsets[name]) + value + bytes(-len(value) % 4)

    def node(name, properties, children=()):
        text = name.encode() + b"\0"
        return (struct.pack(">I", 1) + text + bytes(-len(text) % 4) +
                b"".join(prop(*p) for p in properties.items()) +
                b"".join(children) + struct.pack(">I", 2))

    images = node("images", {}, [node(image, {
        "data": b"" if empty_data else data,
        "type": b"kernel\0",
        "os": b"linux\0",
        "arch": b"arm64\0",
        "compression": b"gzip\0",
        "load": struct.pack(">I", 0x80200000),
        "entry": struct.pack(">I", 0x80200000)})] + ([node("fdt-1", {
            "data": dtb, "type": b"flat_dt\0", "arch": b"arm64\0",
            "compression": b"none\0"})] if dtb else []))
    selected = {"kernel": (kernel or image).encode() + b"\0"}
    if dtb:
        selected["fdt"] = b"fdt-1\0"
    configs = node("configurations", {"default": (config + "\0").encode()},
                   [] if drop_config else [node(config, selected)])
    tree = node("", {"description": b"bootweb synthetic FIT\0",
                     "#address-cells": struct.pack(">I", 1)},
                [images, configs])
    tree += struct.pack(">I", 9)
    return (struct.pack(">10I", 0xd00dfeed, 56 + len(tree) + len(strings), 56,
                        56 + len(tree), 40, 17, 16, 0, len(strings), len(tree)) +
            bytes(16) + tree + strings)


def root(length=12):
    head = struct.pack("<HHI", 0x1985, 0x2003, 12)
    return head + struct.pack("<I", zlib.crc32(head, 0xffffffff) ^ 0xffffffff) + b"R" * (length - 12)


def fdt_f7015mv3(**kwargs):
    # Sizes and offsets in MiB, matching ZWRT zte_f7015mv3.
    parts = (("u-boot", 0, 3, True), ("others", 3, 2, True),
             ("parameter tags", 5, 2, True), ("wlan", 7, 2, True),
             ("usercfg", 9, 8, True), ("middle", 17, 6, True),
             ("kernel", 23, 16, False), ("ubi", 39, 216, False),
             ("bbt_reserved", 255, 1, True))
    partitions = [(name, start << 20, size << 20, ro)
                  for name, start, size, ro in parts]
    return _nand_dtb("zte,f7015mv3", partitions, **kwargs)


def fdt_f7005(*, board="zte,f7005mv3", **kwargs):
    """Rebuilt F7005 DTB: the five real partitions plus an optional leading
    "whole flash" view, no mtd aliases and no /chosen bootargs; the U-Boot
    environment supplies the cmdline."""
    return _nand_dtb(board, F7005_PARTS, **kwargs)


def _nand_dtb(board, partitions, *, bootargs=None, changes=None, readonly=True,
              mtd_alias=None, labels=None, whole=True):
    parts = []
    for index, (label, off, size, ro) in enumerate(partitions):
        if label == "whole flash" and not whole:
            continue
        off, size = (changes or {}).get(label, (off, size))
        label = (labels or {}).get(label, label)
        props = {"label": label.encode() + b"\0", "reg": struct.pack(">II", off, size)}
        if ro and readonly:
            props["read-only"] = b""
        # whole flash and u-boot share 0x0, so the node names need a unique prefix
        # (the real DTS uses whole-flash@0 / u-boot@0 as well).
        parts.append(("partition%d@" % index + format(off, "x"), props))
    strings = bytearray()
    offsets = {}

    def prop(name, value):
        if name not in offsets:
            offsets[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        return struct.pack(">III", 3, len(value), offsets[name]) + value + bytes(-len(value) % 4)

    def node(name, properties, children=()):
        text = name.encode() + b"\0"
        return (struct.pack(">I", 1) + text + bytes(-len(text) % 4) +
                b"".join(prop(*p) for p in properties.items()) + b"".join(children) + struct.pack(">I", 2))

    aliases = {"mtd0": b"/flash/partitions/partition@0\0"} if mtd_alias else {}
    chosen = {} if bootargs is None else {"bootargs": bootargs.encode() + b"\0"}
    table = node("partitions", {"compatible": b"fixed-partitions\0",
                                "#address-cells": struct.pack(">I", 1),
                                "#size-cells": struct.pack(">I", 1)},
                 [node(name, props) for name, props in parts])
    tree = node("", {"compatible": board.encode() + b"\0zte,zx279133\0"},
                [node("aliases", aliases), node("chosen", chosen),
                 node("flash", {}, [table])])
    tree += struct.pack(">I", 9)
    return (struct.pack(">10I", 0xd00dfeed, 56 + len(tree) + len(strings), 56,
                        56 + len(tree), 40, 17, 16, 0, len(strings), len(tree)) + bytes(16) + tree + strings)


UBI_BOOTARGS = ("root=/dev/ubiblock0_0 ubi.mtd=ubi ubi.block=0,rootfs "
                "rootfstype=squashfs ro rootwait console=ttyAMA0,115200n8")


def ubi(length=0x20000):
    """One PEB-aligned UBI stream: EC header magic followed by erased pages."""
    data = bytearray(b"\xff" * length)
    data[0:4] = b"UBI#"
    return bytes(data)


def squashfs(length=300000):
    """Synthetic raw squashfs root, as carried by a stock sysupgrade.bin."""
    data = bytearray(b"\xff" * length)
    data[0:4] = b"hsqs"
    struct.pack_into("<I", data, 4, length)
    if length >= 96:
        struct.pack_into("<HH", data, 28, 4, 0)
        struct.pack_into("<Q", data, 40, length)
    return bytes(data)


def tar(items, *, directory=None, format=tarfile.USTAR_FORMAT):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=format) as archive:
        if directory:
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, data in items:
            if isinstance(data, tarfile.TarInfo):
                archive.addfile(data)
            else:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


def meta(board=BOARD, devices=("zte,f7005mv3",)):
    return {"metadata_version": "1.1", "compat_version": "1.0",
            "supported_devices": list(devices),
            "version": {"board": board, "target": "zte/zx279133"}}


def meta_f7005():
    return meta()


def trailer(data, payload, kind=1):
    body = data + payload
    return body + struct.pack(">IIB3xI", 0x46577830, zlib.crc32(body) ^ 0xffffffff, kind, len(payload) + 16)


def sys_parts_f7005():
    return {"CONTROL": ("BOARD=" + F7005_BOARD + "\n").encode(), "kernel": uimage(),
            "dtb": fdt_f7005(), "rootfs.ubi": ubi()}


def system(parts=None, *, metadata=None, metadata_raw=None,
           extras=(), directory=None, prefix=PREFIX, format=tarfile.USTAR_FORMAT):
    parts = sys_parts_f7005() if parts is None else parts
    # Metadata must match the CONTROL board of the package (bootweb checks it
    # against the runtime layout, not a compile-time board).
    if metadata is None and metadata_raw is None:
        metadata = meta()
    data = tar([(prefix + "/" + name, value) for name, value in parts.items()] + list(extras),
               directory=prefix + "/" if directory is None else directory, format=format)
    payload = json.dumps(metadata).encode() if metadata_raw is None else metadata_raw
    return trailer(data, bytes(8) + payload)


def boot_parts(base, payload=None, *, changes=None):
    payload = b"C" * 0x160000 if payload is None else payload
    digest = hashlib.sha256(payload).hexdigest()
    control = ("FORMAT=f7005-uboot-v1\nBOARD=" + BOARD + "\nBASE_SHA256=" + base +
               "\nPAYLOAD_SHA256=" + digest + "\nPAYLOAD_BYTES=1441792\n").encode()
    parts = {"CONTROL": control, "uboot.bin": payload,
             "sha256sums": (hashlib.sha256(control).hexdigest() + "  CONTROL\n" + digest + "  uboot.bin\n").encode()}
    parts.update(changes or {})
    return parts


def boot(base, **kwargs):
    return tar(boot_parts(base, **kwargs).items())


def nand_seed():
    """First erase block is the fingerprint window and must hash to the test
    base (sha256 of b"B"*0x20000, see tools/build.py --test-*)."""
    return b"B" * 0x20000 + b"E" * 0x1e0000


def nand_seed_f7005():
    return nand_seed()


def nand_seed_sg350h():
    return b"S" * 0x20000 + b"E" * 0x1e0000


def nand_seed_g7716():
    return b"G" * 0x20000 + b"E" * 0x1e0000


def sg350h_initramfs(*, payload=None, dtb_board="star,sg350h", config="conf@00080002"):
    """Raw OpenWrt initramfs FIT, written at kernel1 offset 0 (no slot)."""
    if payload is None:
        payload = b"K" * 4096
    return fit(payload=payload, dtb=fdt_f7005(board=dtb_board), config=config)


def sg350h_slot(*, fit_data=None, magic=None, flag=1, fit_size=None,
                fit_crc=None, fit_offset=0x1e0, rootfs_offset=0,
                rootfs_size=0, fit_total=None, header_crc=None, extra=b""):
    """Exact build-artifact shape: 480-byte vendor header + FIT, no rootfs."""
    if fit_data is None:
        fit_data = fit(dtb=fdt_f7005(board="star,sg350h"), config="conf@00080002")
    header = bytearray(0x1e0)
    header[0:16] = SG350H_MAGIC if magic is None else magic
    struct.pack_into("<I", header, 0x50, flag)
    total = 0x1e0 + ((len(fit_data) + 15) & ~15) if fit_total is None else fit_total
    struct.pack_into("<I", header, 0x54, total)
    struct.pack_into("<I", header, 0x58, len(fit_data) if fit_size is None else fit_size)
    struct.pack_into("<I", header, 0x5c, fit_offset)
    struct.pack_into("<I", header, 0x60,
                     zlib.crc32(fit_data) & 0xffffffff if fit_crc is None else fit_crc)
    struct.pack_into("<I", header, 0x64, rootfs_offset)
    struct.pack_into("<I", header, 0x68, total)
    struct.pack_into("<I", header, 0x6c, rootfs_size)
    product = b"STAR SG350H/SG350 Ver1.1"
    header[0x90:0x90 + len(product)] = product
    crc = zlib.crc32(bytes(header[0x14:0x110])) & 0xffffffff
    struct.pack_into("<I", header, 0x110, crc if header_crc is None else header_crc)
    pad = bytes(-len(fit_data) % 16)
    return bytes(header) + fit_data + pad + extra
