# -*- coding: utf-8 -*-
"""OpenWrt 下分区只读时的 kexec 安装路径。

OpenWrt 的 DTS 常把 boot/others 标成 read-only，运行时写入会 EROFS。这里用
一个只用于安装流程的诊断内核：它忽略 DTB 的 read-only，使目标分区在临时
initramfs 中可写，然后由 initramfs 写 bootweb（F7005 还写 env），最后重启
回原系统。

机型差异全部来自 boards.Board：
  kexec_image   诊断内核镜像（kexec-kit 下）
  kexec_root    initramfs 模板目录
  kexec_env     True 时同时写 env（F7005），False 只写 bootweb（SG350H）
  kexec_loader  legacy -> kexec_load（-c，SG350H 重建内核后）
                file   -> kexec_file_load（-s）
                auto   -> 工具默认 syscall（-l，F7005 vendor 内核）
  kexec_mem     legacy 模式的内存窗口参数

注意：Image-diag* 只用于安装，绝对不能作为日常固件发布。
"""

import os
import shutil
import time
from pathlib import Path

from bootweb_env import build_env, read_env_block
from bootweb_mtdrw import BACK, STAGE, WORK, upload

BASE = Path(__file__).resolve().parent
KIT = BASE / "kexec-kit"
KEXEC = KIT / "kexec"
KEXEC_LIBS = ("lib/libz.so.1", "lib/liblzma.so.5")


def _patch_env(pairs, endian, board):
    """用机型的 bootcmd/bootweb_var 覆盖。

    这里曾经写死 BOOTCMD_BOOTSTRAP（= DEFAULT_BOOTCMD + "; zxboot"），
    它停在 "bootm 0x93000000; nand read 0x88000000 ..." 的旧顺序上，
    会把 bootweb 内存启动那段顶掉，所以必须以 boards.py 为准。"""
    cmd = board.bootcmd.encode()
    web = board.bootweb_var.encode()
    pairs = [(k, cmd if k == b"bootcmd" else web if k == b"bootweb" else v)
             for k, v in pairs]
    if not any(k == b"bootcmd" for k, _ in pairs):
        pairs.append((b"bootcmd", cmd))
    if not any(k == b"bootweb" for k, _ in pairs):
        pairs.append((b"bootweb", web))
    return build_env(pairs, endian)


_EXEC_NAMES = ("init", "mtdrw")


def _newc_entry(name, mode, data, ino, mtime):
    """生成一条 SVR4 newc cpio 记录（不依赖系统 cpio）。"""
    name_b = name.encode() + b"\0"
    nlink = 2 if mode & 0o040000 else 1
    header = "".join((
        "070701",
        f"{ino:08x}", f"{mode:08x}",
        "00000000", "00000000", f"{nlink:08x}", f"{int(mtime):08x}",
        f"{len(data):08x}",
        "00000000", "00000000", "00000000", "00000000",
        f"{len(name_b):08x}", "00000000",
    )).encode()
    entry = header + name_b
    entry += b"\0" * ((4 - len(entry) % 4) % 4)
    entry += data
    entry += b"\0" * ((4 - len(entry) % 4) % 4)
    return entry


def _write_newc(root, out_path):
    """把目录树打成 initramfs 可用的 newc cpio。"""
    ino = 0
    with open(out_path, "wb") as f:
        def emit(name, path):
            nonlocal ino
            st = path.stat()
            if path.is_dir():
                mode, data = 0o040755, b""
            else:
                executable = bool(st.st_mode & 0o111) or path.name in _EXEC_NAMES
                mode = 0o100755 if executable else 0o100644
                data = path.read_bytes()
            f.write(_newc_entry(name, mode, data, ino, st.st_mtime))
            ino += 1

        emit(".", root)
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            filenames.sort()
            base = Path(dirpath)
            rel = base.relative_to(root)
            prefix = "" if str(rel) == "." else rel.as_posix() + "/"
            for d in dirnames:
                emit(prefix + d, base / d)
            for name in filenames:
                emit(prefix + name, base / name)
        f.write(_newc_entry("TRAILER!!!", 0, b"", 0, 0))


def _build_initramfs(board, env_blob, bootweb_img, out):
    """按机型把 env/bootweb 放进 writer 模板，生成未压缩 cpio。"""
    root = WORK / f"kexec-root-{board.key}"
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(KIT / board.kexec_root, root)
    shutil.copyfile(bootweb_img, root / "bootweb.img")
    (root / "do-write").touch()
    (root / "do-env-test").unlink(missing_ok=True)
    if board.kexec_env:
        (root / "env.bin").write_bytes(env_blob)
    else:
        (root / "env.bin").unlink(missing_ok=True)

    STAGE.mkdir(parents=True, exist_ok=True)
    _write_newc(root, out)
    return out


def _load_command(board):
    if board.kexec_loader == "file":
        # 只有 kexec_file_load 的内核：用 file syscall。
        return ("./kit/kexec -s -l --initrd=initramfs.cpio "
                "--command-line=\"earlycon console=ttyAMA0,115200n8\" Image")
    if board.kexec_loader == "legacy":
        # SG350H 重建内核后启用 CONFIG_KEXEC，显式走 kexec_load + 固定窗口。
        return (f"./kit/kexec -c -l --initrd=initramfs.cpio "
                f"{board.kexec_mem} Image").replace("  ", " ").strip()
    # F7005：沿用原来的默认 syscall + 内存窗口。
    return (f"./kit/kexec -l --initrd=initramfs.cpio "
            f"{board.kexec_mem} Image").replace("  ", " ").strip()


def install_kexec(d, board, bootweb_img, execute=True):
    """在 OpenWrt 上通过 kexec 写入 bootweb（F7005 同时写 env）。

    execute=False 只加载并检查 kexec_loaded，不跳转，用于试运行验证。
    """
    image = KIT / board.kexec_image
    root = KIT / board.kexec_root
    for p in (image, KEXEC, root, bootweb_img):
        if not Path(p).exists():
            raise RuntimeError(f"缺少 kexec 安装文件: {p}")

    env_blob = b""
    if board.kexec_env:
        env_blob, pairs, endian = read_env_block(d.t)
        bak = BACK / f"env.orig.{time.strftime('%Y%m%d-%H%M%S')}.bin"
        bak.parent.mkdir(parents=True, exist_ok=True)
        bak.write_bytes(env_blob)
        print(f"env 已备份: {bak}")
        env_blob = _patch_env(pairs, endian, board)

    cpio = _build_initramfs(board, env_blob, bootweb_img,
                            STAGE / f"initramfs-{board.key}.cpio")

    remote = f"/tmp/{board.key}-kexec"
    print("上传 kexec 工具和诊断内核（约 18 MiB）...")
    d.t.run(f"rm -rf {remote}; mkdir -p {remote}/kit/lib", 30)
    for name in KEXEC_LIBS:
        upload(d.t, d.ip, d.port, KIT / name, f"{remote}/kit/{name}")
    upload(d.t, d.ip, d.port, KEXEC, f"{remote}/kit/kexec")
    upload(d.t, d.ip, d.port, image, f"{remote}/Image")
    upload(d.t, d.ip, d.port, cpio, f"{remote}/initramfs.cpio")
    d.t.run(f"chmod +x {remote}/kit/kexec", 20)

    load = d.t.run(
        f"cd {remote} && export LD_LIBRARY_PATH=$PWD/kit/lib && "
        f"{_load_command(board)}; echo RC=$?; cat /sys/kernel/kexec_loaded", 300)
    print(load.strip())
    if "RC=0" not in load:
        raise RuntimeError("kexec 加载失败")
    after = [ln.strip() for ln in load.rsplit("RC=0", 1)[-1].splitlines()]
    if "1" not in after:
        raise RuntimeError("kexec_loaded 不是 1")

    if not execute:
        print("仅加载验证通过（未跳转）。")
        return load

    print("触发 kexec，设备将重启并用 initramfs 写入 bootweb...")
    try:
        d.t.run(
            f"cd {remote} && export LD_LIBRARY_PATH=$PWD/kit/lib && "
            "./kit/kexec -f -e", 15)
    except Exception:
        pass
    print("已触发。initramfs 会回读校验；设备重启后请继续第 4/5 步。")
