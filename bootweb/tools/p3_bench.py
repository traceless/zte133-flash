#!/usr/bin/env python3
"""P3 台架校验（不刷机，立项文档 PARTITION-UBI-D840N-20261117 §7 P3）。

三项内容全部落在宿主侧，参照 F7005 的 P3 先例（host tests + 真实物料）：

  1. rootfs.ubi 头部解析   EC/VID/vtbl 全量核验 + 分区容量余量核算
  2. sysupgrade.bin 解包   tar 成员与 release 单文件逐字节比对（卷更新语义，
                           真机 sysupgrade 流程已在 F7005 台架验证）
  3. bootweb HTTP 全链路   真实 kernel.bin/dtb.bin/rootfs.ubi 走 C 服务
                           （MemoryHTTP）：迁移窗口 env marker 选 layout 5、
                           上传三段写表、confirm、回读 sha256、保护区域审计；
                           另验证真实 DTB 直接放 0xa00000 时 bootweb 能探测出
                           d840n-ubi（不依赖 env marker）

用法：

  python3 tools/p3_bench.py                    # 默认用 staging/release/20261118
  python3 tools/p3_bench.py --release <dir>    # 指定 release 物料目录

退出码 0 = 全部通过。物料缺失或校验失败立即停。
"""
import argparse
import hashlib
import io
import struct
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

WORKSPACE = ROOT.parents[1]         # 仓库根（zx133-build 的上一级）
DEFAULT_RELEASE = WORKSPACE / "staging" / "release" / "20261118"

PEB = 0x20000
PAGE = 0x800
VID_HDR_OFFSET = PAGE               # Makefile: VID_HDR_OFFSET := 2048
DATA_OFFSET = 2 * PAGE              # vid header 之后一页对齐

BOARD = "skyworth_sk-d840n"

FAILS = []


def check(label, ok, detail=""):
    print(f"  [{'OK' if ok else 'FAIL'}] {label}" + (f"（{detail}）" if detail else ""))
    if not ok:
        FAILS.append(label)
    return ok


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- 1. rootfs.ubi

def be(fmt, data, at):
    return struct.unpack_from(">" + fmt, data, at)


def parse_rootfs_ubi(path):
    data = path.read_bytes()
    size = len(data)
    print(f"[1] rootfs.ubi：{path.name} {size:,} B")

    check("镜像 PEB 对齐", size % PEB == 0, f"{size} % {PEB}")
    pebs = size // PEB
    print(f"      实际写入 {pebs} PEB；ubi 分区容量 0xec00000 = {0xec00000 // PEB} PEB")

    ec = data[0:64]
    check("EC header magic UBI#", ec[0:4] == b"UBI#")
    (ec_num,) = struct.unpack_from(">Q", data, 8)
    (vid_off,) = struct.unpack_from(">I", data, 16)
    (dat_off,) = struct.unpack_from(">I", data, 20)
    (image_seq,) = struct.unpack_from(">I", data, 24)
    check("vid_hdr_offset == 2048", vid_off == VID_HDR_OFFSET, hex(vid_off))
    check("data_offset == 4096", dat_off == DATA_OFFSET, hex(dat_off))
    print(f"      erase counter={ec_num} image_seq={image_seq:#x}")

    # vtbl 在 PEB0/PEB1 的 data 区，128 条记录、每条 172 B
    # （UBI_VOL_NAME_MAX=127 的 name 字段，CRC 在 +168）。
    VTBL_RECORD = 172
    records = []
    for i in range(128):
        at = DATA_OFFSET + i * VTBL_RECORD
        rec = data[at:at + VTBL_RECORD]
        (reserved_pebs,) = struct.unpack_from(">I", rec, 0)
        if reserved_pebs == 0 or reserved_pebs == 0xFFFFFFFF:
            continue
        (vol_type,) = struct.unpack_from(">B", rec, 12)
        (name_len,) = struct.unpack_from(">H", rec, 14)
        name = rec[16:16 + name_len]
        records.append((i, reserved_pebs, vol_type, name))
    check("卷表恰 1 条记录（仅 rootfs）", len(records) == 1, str(len(records)))
    idx, rpebs, vtype, name = records[0]
    check("卷名 rootfs", name == b"rootfs", name.decode())
    check("静态卷（vol_type=2）", vtype == 2)
    check("reserved_pebs == 264（236 MiB 分区 264 LEB 预留）", rpebs == 264, str(rpebs))
    print(f"      vtbl rec{idx}: reserved_pebs={rpebs} vol_type={vtype} name={name.decode()}")
    usable = 0xEC00000 // PEB - 2  # vtbl 占 2 PEB
    print(f"      分区 {0xEC00000 // PEB} PEB，rootfs 卷预留 {rpebs}，"
          f"rootfs_data 可用 {usable - rpebs} PEB ≈ {(usable - rpebs) * PEB // (1024 * 1024)} MiB")

    # 卷数据从 PEB2 起（PEB0/PEB1 是 vtbl），data 区应是 squashfs 头
    sq = path.parent / "rootfs.squashfs"
    if sq.exists():
        sq_bytes = sq.read_bytes()
        leb_data = PEB - DATA_OFFSET
        leb_count = -(-len(sq_bytes) // leb_data)
        check("镜像 PEB 数 == vtbl 2 + rootfs 卷 LEB 数",
              pebs == 2 + leb_count, f"{pebs} vs {2 + leb_count}")
        first = data[2 * PEB + DATA_OFFSET:2 * PEB + DATA_OFFSET + leb_data]
        check("PEB2 数据区 == rootfs.squashfs 头", first == sq_bytes[:leb_data])
        print(f"      卷内 squashfs {len(sq_bytes):,} B = {leb_count} LEB × {leb_data} B data")


# ------------------------------------------------------------- 2. sysupgrade.bin

def parse_sysupgrade(path):
    data = path.read_bytes()
    print(f"[2] sysupgrade.bin：{path.name} {len(data):,} B")
    rel = path.parent
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        members = {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}
    for name in sorted(members):
        print(f"      成员 {name} {len(members[name]):,} B")
    prefix = f"sysupgrade-{BOARD}"
    check("CONTROL 成员存在", f"{prefix}/CONTROL" in members)
    control = members.get(f"{prefix}/CONTROL", b"")
    check("CONTROL 含 BOARD=skyworth_sk-d840n", b"BOARD=skyworth_sk-d840n" in control,
          control[:80].decode(errors="replace").strip())
    for member, fname, exact in (("kernel", "kernel.bin", True), ("dtb", "dtb.bin", True),
                                 ("root", "rootfs.squashfs", False)):
        key = f"{prefix}/{member}"
        src = rel / fname
        if not (key in members and src.exists()):
            check(f"{member} 成员与 release/{fname} 一致", False, "成员或文件缺失")
            continue
        member_bytes = members[key]
        if exact:
            check(f"{member} 成员与 release/{fname} 逐字节一致", member_bytes == src.read_bytes())
        else:
            # openwrt append-rootfs 是 `dd bs=1024 conv=sync`：squashfs 补齐到
            # 1 KiB、尾部 0x00（root 成员走 ubiupdatevol 卷更新，pad 无害）。
            sq = src.read_bytes()
            tail = member_bytes[len(sq):]
            check(f"{member} 成员 == release/{fname} + 1 KiB sync pad",
                  member_bytes[:len(sq)] == sq and len(member_bytes) == (len(sq) + 1023) // 1024 * 1024
                  and (tail == b"\x00" * len(tail) or tail == b"\xff" * len(tail)),
                  f"{len(member_bytes):,} B，pad {len(tail)} B")


# ------------------------------------------------------------ 3. HTTP 全链路

def service_lib():
    suffix = ".dll" if sys.platform == "win32" else ".so"
    lib = ROOT / ".build" / f"bootweb-service-test{suffix}"
    if not lib.is_file():
        print("[3] service 测试 DLL 不存在，先构建（--test-service --host-only）")
        subprocess.run([sys.executable, str(ROOT / "tools" / "build.py"),
                        "--host-only", "--test-service"], check=True)
    return lib


def bench_http(release, lib):
    import ctypes as C
    from test_native_service import MemoryHTTP
    from fixtures import nand_seed, system

    kernel = (release / "kernel.bin").read_bytes()
    dtb = (release / "dtb.bin").read_bytes()
    rootubi = (release / "rootfs.ubi").read_bytes()
    parts = {"CONTROL": f"BOARD={BOARD}\n".encode(), "kernel": kernel,
             "dtb": dtb, "rootfs.ubi": rootubi}
    package = system(parts)
    print(f"[3] 真实物料 HTTP 全链路：包 {len(package):,} B")

    # 场景 B：迁移前的现役机器没有 env marker，但只要把新表 DTB 放进 probe 窗口
    # （真机上由 stage 2 写入 0xa00000），bootweb 就必须探测出 d840n-ubi。
    transport = MemoryHTTP(C.CDLL(str(lib)))
    transport.nand.place(0xA00000, dtb)
    transport.add("GET", "/api/state")
    check("run() 正常", transport.run() == 0)
    layout = transport.responses[0]["body"].get("layout")
    check("真实 DTB probe → layout d840n-ubi", layout == "d840n-ubi", str(layout))

    # 场景 A：P4 stage 1 迁移窗口——env 0x180000 带 "(bootweb)" 标记，V13 bootcmd
    # 生效，bootweb 在旧 DTB 仍在位时就按 layout 5 接受三段上传。
    transport = MemoryHTTP(C.CDLL(str(lib)), capabilities=0x1ff)
    # 测试 harness 的 upload buffer 只有 2 MiB；真实包 ~15 MB，扩到 32 MiB。
    buf = C.create_string_buffer(32 * 1024 * 1024)
    transport.platform.upload = C.cast(buf, C.c_void_p).value
    transport.platform.upload_capacity = 32 * 1024 * 1024
    transport.bigbuf = buf  # 保持存活
    env = bytearray(b"\xff" * 0x20000)
    env[0x100:0x109] = b"(bootweb)"
    transport.nand.place(0x180000, bytes(env))
    confirm = "1\n" + hashlib.sha256(package).hexdigest() + "\n"
    transport.add("GET", "/api/state")
    transport.add("POST", "/api/upload", package)
    transport.add("POST", "/api/confirm", confirm)

    def progress(phase, done, total):
        if phase == "complete":
            transport.add("GET", "/api/state")

    def closed(response):
        body = response.get("body", {})
        if (response["path"] == "/api/state" and body.get("phase") == "complete"
                and body.get("state") == "writing"):
            transport.add("GET", "/api/state")

    transport.on_progress, transport.on_close = progress, closed
    check("run() 正常", transport.run() == 0)
    state0 = transport.responses[0]["body"]
    check("迁移窗口 /api/state → d840n-ubi", state0.get("layout") == "d840n-ubi",
          str(state0.get("layout")))
    check("env 标记被识别（known）", state0.get("env", {}).get("known") is True)
    final = transport.responses[-1]["body"]
    check("最终 state == success", final.get("state") == "success", str(final.get("state")))

    erases = [off for op, off in transport.nand.events if op == "erase"]
    below = [off for off in erases if off < 0x300000]
    check("kernel 地板以下只擦 env 块", below == [0x180000], str(below))
    check("bootweb 分区（0x200000..0x300000）未被触碰",
          not any(0x200000 <= off < 0x300000 for off in erases)
          and transport.nand.read(0x200000, 0x100000) == b"\xff" * 0x100000)
    check("boot 分区前 1.5 MiB（layer2）未被触碰",
          transport.nand.read(0, 0x180000) == nand_seed()[:0x180000])

    got_kernel = transport.nand.read(0x300000, len(kernel))
    got_dtb = transport.nand.read(0x1300000, len(dtb))
    got_root = transport.nand.read(0x1400000, len(rootubi))
    check("kernel 回读 sha256 一致",
          hashlib.sha256(got_kernel).hexdigest() == sha256_file(release / "kernel.bin"))
    check("dtb 回读 sha256 一致",
          hashlib.sha256(got_dtb).hexdigest() == sha256_file(release / "dtb.bin"))
    check("rootfs.ubi 回读 sha256 一致（整 8.26 MiB）",
          hashlib.sha256(got_root).hexdigest() == sha256_file(release / "rootfs.ubi"))
    check("rootfs.ubi 首字节 UBI#", got_root[:4] == b"UBI#")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", type=Path, default=DEFAULT_RELEASE,
                    help="release 物料目录（默认 staging/release/20261118）")
    args = ap.parse_args()
    rel = args.release
    for name in ("kernel.bin", "dtb.bin", "rootfs.ubi", "sysupgrade.bin", "rootfs.squashfs"):
        if not (rel / name).is_file():
            sys.exit(f"缺少物料 {rel / name}（先跑 make-release.sh）")

    parse_rootfs_ubi(rel / "rootfs.ubi")
    parse_sysupgrade(rel / "sysupgrade.bin")
    bench_http(rel, service_lib())

    print()
    if FAILS:
        print(f"P3 台架校验 FAIL（{len(FAILS)} 项）：{'；'.join(FAILS)}")
        return 1
    print("P3 台架校验全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
