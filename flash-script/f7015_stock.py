"""F7015MV3 N19 stock bootstrap. Requires an existing authorized root session.
Preflight by default. Installation only touches the BootWeb slot and environment.
"""
import hashlib
import ipaddress
import re
import secrets
import threading
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from boards import F7015_N19
from bootweb_env import build_env, split_env, parse_hexdump

BLOCK = 131072
ENV = 20 * BLOCK
SLOT = 38 * BLOCK
END = 40 * BLOCK
IMAGE = "5ff34130feb511e60a677bc3214b4722f3e7a817b039a758ed209a2d0a6f3152"
WRITER = "bc556ea416ab638746c5c331279a64371e6efb5e417f2a4706622c0ff5d72f8b"
WRITER_PATH = Path(__file__).with_name("f7015mv3") / "bootweb-f7015mv3-write.img"
TOOL = "14de0b9c129f7df906b50a1935c22bd8f67a1e9d5ab5c98ee41a626ad6e1b88b"
BOOTCMD = (b"nand read 0x93000000 0x4c0000 0x40000; bootm 0x93000000; "
           b"bootm 0x88000000; nand read 0x88000000 0x1700000 0x1000000; "
           b"bootm 0x88000000; zxboot")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def plan(prefix, live, image):
    require(len(prefix) == END and sha(prefix[:BLOCK]) == F7015_N19, "N19 fingerprint")
    require(len(image) <= END - SLOT and sha(image) in (IMAGE, WRITER),
            "unverified BootWeb build")
    require(prefix[SLOT:] == b"\xff" * (2 * BLOCK), "occupied slot")
    original = prefix[ENV:ENV+BLOCK]
    require(len(live) == BLOCK, "short environment")
    old, current = [], []
    for blob, pairs in ((original, old), (live, current)):
        parsed, endian = split_env(blob)
        require(endian == "<" and build_env(parsed) == blob, "noncanonical environment")
        require(len(dict(parsed)) == len(parsed) and dict(parsed).get(b"bootcmd") == b"zxboot",
                "not a stock environment")
        pairs.extend(parsed)
    delta = set(dict(old).items()) ^ set(dict(current).items())
    require(all(k in (b"filesize", b"initrd_start", b"initrd_end") and
                re.fullmatch(rb"(?:0x)?[0-9a-fA-F]+", v) for k, v in delta), "unexpected env change")
    env = build_env([(k, BOOTCMD if k == b"bootcmd" else v) for k, v in current])
    before = prefix[:ENV] + live + prefix[ENV+BLOCK:]
    after_slot = before[:SLOT] + image.ljust(2 * BLOCK, b"\xff")
    after = after_slot[:ENV] + env + after_slot[ENV+BLOCK:]
    return before, after_slot, after


def probe(t, backup, expected, image):
    require(backup.stat().st_size == 256 * 1024**2, "whole NAND backup required")
    with backup.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == expected, "backup checksum")
        f.seek(0)
        prefix = f.read(END)
    require(t.run("uname -n").strip() == "F7015MV3", "model")
    live = parse_hexdump(t.run("dd if=/dev/mtd0 bs=131072 skip=20 count=1 2>/dev/null | hexdump -C"))
    stages = plan(prefix, live, image.read_bytes())
    digest = t.run("dd if=/dev/mtd0 bs=131072 count=40 2>/dev/null | sha256sum")
    require(digest.split()[:1] == [sha(stages[0])], "live NAND differs from backup")
    return stages


def script(stages, write=False):
    before, middle, after = stages
    body = """#!/bin/sh
set -eu
umask 077
[ "$(uname -n)" = F7015MV3 ]
[ "$(uname -m)" = aarch64 ]
grep -q '^mtd0: 10000000 00020000 "whole flash"$' /proc/mtd
grep -q '^mtd1: 00300000 00020000 "u-boot"$' /proc/mtd
grep -q '^mtd2: 00200000 00020000 "others"$' /proc/mtd
grep -q '^mtd6: 00600000 00020000 "middle"$' /proc/mtd
[ "$(cat /sys/class/mtd/mtd0/flags)" = 0x400 ]
[ "$(cat /sys/class/mtd/mtd0/writesize)" = 2048 ]
for n in 0 1 2; do [ "$(cat /sys/class/mtd/mtd$n/bad_blocks)" = 0 ]; done
df -Pk /tmp | awk 'NR==2 && $4+0>=8192 {ok=1} END {exit !ok}'
check() {
  digest=$(sha256sum "$1")
  [ "${digest%% *}" = "$2" ]
}
verify() {
  rm -f verify.bin
  ./mtdrw read /dev/mtd0 0 5242880 verify.bin
  check verify.bin "$1"
  [ "$(cat /sys/class/mtd/mtd0/ecc_failures)" = 0 ]
}
"""
    body += f"""check mtdrw {TOOL}
chmod 700 mtdrw
check web {sha(after[SLOT:])}
check env {sha(after[ENV:ENV+BLOCK])}
verify {sha(before)}
echo PRECHECK_OK
"""
    if write:
        body += f"""trap '' HUP INT TERM
./mtdrw erase /dev/mtd0 0x4c0000 0x40000
./mtdrw write /dev/mtd0 0x4c0000 0x40000 web
verify {sha(middle)}
echo SLOT_OK
check env {sha(after[ENV:ENV+BLOCK])}
./mtdrw erase /dev/mtd0 0x280000 0x20000
./mtdrw write /dev/mtd0 0x280000 0x20000 env
verify {sha(after)}
echo ENV_OK
"""
    return body.encode()


def stage(t, stages, write=False):
    ip, peer = (str(ipaddress.IPv4Address(addr[0])) for addr in
                (t.s.getsockname(), t.s.getpeername()))
    require((ip, peer) == ("192.168.1.100", "192.168.1.1"), "direct LAN required")
    token = secrets.token_hex(12)
    files = {"mtdrw": Path(__file__).with_name("mtdrw").read_bytes(),
             "web": stages[2][SLOT:], "env": stages[2][ENV:ENV+BLOCK],
             "run": script(stages, write)}
    require(sha(files["mtdrw"]) == TOOL, "unexpected mtdrw")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            item = self.path.split("/")
            if self.client_address[0] != peer or len(item) != 3 or item[1] != token or item[2] not in files:
                return self.send_error(403)
            data = files[item[2]]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    folder = "/tmp/bw-" + token
    with HTTPServer((ip, 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            require(t.run(f"umask 077 && mkdir {folder} && echo CREATED").strip() == "CREATED", "mkdir")
            for name, data in files.items():
                url = f"http://{ip}:{server.server_port}/{token}/{name}"
                reply = t.run(f"cd {folder} && curl -fsS -m 30 {url} -o {name} && sha256sum {name}")
                require(reply.split()[-2:] == [sha(data), name], "transfer: " + name)
        finally:
            server.shutdown()
    reply = t.run(f"cd {folder} && sh run && echo COMPLETE", 300)
    require(reply.strip().endswith("COMPLETE") and ("ENV_OK" if write else "PRECHECK_OK") in reply,
            "incomplete, keep power on and inspect " + folder)
    t.run(f"cd {folder} && rm -f verify.bin mtdrw web env run && rmdir {folder}")
    return reply


def run(args, automatic=None, only_backup=False):
    import getpass
    from types import SimpleNamespace
    from bootweb_mtdrw import Telnet
    from stock_backup import backup

    digest = sha(args.image.read_bytes())
    require(digest in (IMAGE, WRITER), "unverified BootWeb build")
    if args.install_experimental:
        require(digest == WRITER, "installation requires the experimental N19 writer")
    password = getpass.getpass("原厂 root 密码: ")
    require(bool(password), "password required")
    t = Telnet("192.168.1.1")
    try:
        require(t.s.getsockname()[0] == "192.168.1.100", "check direct LAN address")
        t.login(SimpleNamespace(telnet_user="root", telnet_pass=password))
        if automatic is not None:
            args.backup, args.checksum = backup(t, automatic)
            if only_backup:
                return
        stages = probe(t, args.backup, args.checksum, args.image)
        stage(t, stages)
        print("预检通过。未擦写 NAND，未重启。")
        if not args.install_experimental:
            return
        writer = WRITER_PATH.read_bytes()
        require(sha(writer) == WRITER and stages[2][SLOT:] == writer.ljust(END-SLOT, b"\xff"),
                "writer changed")
        print("从原厂首次安装直刷版尚未实测。将擦写 256 KiB BootWeb 槽和 128 KiB 单副本环境。")
        print("请确认有本机备份及救援条件。写入失败可能无法启动，不要断电。")
        if input("输入 INSTALL F7015MV3 N19 继续，其他输入取消：") != "INSTALL F7015MV3 N19":
            print("已取消，未写入。")
            return
        # Recheck the saved copy and the connected device after the prompt.
        require(probe(t, args.backup, args.checksum, args.image) == stages,
                "备份或现场已变化，已停止")
        try:
            stage(t, stages, write=True)
        except (Exception, KeyboardInterrupt):
            print("写入结果不明。保持通电，不要重试或重启，请先检查现场。")
            raise
        print("BootWeb 和环境回读通过。尚未刷系统，请先验证不按键启动和 Reset 恢复页。")
        print("确认正常启动后再断电重开，LAN 灯连续闪烁时按住 Reset 约 4 秒后松开。")
        print("电脑切到 192.168.9.2/24，打开 http://192.168.9.1/ 上传 F7015MV3 专用 sysupgrade.bin。")
    finally:
        t.close()


def menu():
    from types import SimpleNamespace
    if sys.version_info < (3, 11):
        print("F7015MV3 菜单需要 Python 3.11 或更高版本。")
        return
    print("""
F7015MV3 移动版 N19 · 原厂专用（实验）
断开光纤，电脑 192.168.1.100/24 直连 LAN1。需要已授权的 root Telnet。
备份含设备私密信息，明文传输，仅在隔离网络操作。不要公开备份。
 [1] 仅自动备份整片 NAND
 [2] 自动备份并预检（不写入）
 [3] 自动备份、预检并安装 BootWeb（需再次确认，不刷系统）
 [q] 退出""")
    try:
        while True:
            choice = input("选择 [回车退出]：").strip().lower()
            if choice in ("", "q"):
                return
            if choice in ("1", "2", "3"):
                break
            print("请输入 1、2、3 或 q。")
        default = Path.home() / "BootWeb-backups"
        root = input(f"备份保存目录 [回车使用 {default}]：").strip() or default
        args = SimpleNamespace(image=WRITER_PATH, install_experimental=choice == "3")
        run(args, root, only_backup=choice == "1")
    except (EOFError, KeyboardInterrupt):
        print("\n操作中断。")
    except (OSError, ValueError, RuntimeError) as exc:
        print("操作停止：", exc)
        sys.exit(1)


def main():
    """Installation is opt-in and only available on unmodified stock N19."""
    import argparse
    if len(sys.argv) == 1:
        return menu()

    parser = argparse.ArgumentParser(description="F7015MV3 N19 原厂安装器，默认仅预检，临时文件放在 /tmp")
    parser.add_argument("backup", type=Path)
    parser.add_argument("checksum", help="制作原厂整片备份时记录的 SHA256")
    parser.add_argument("image", type=Path, nargs="?", default=WRITER_PATH)
    parser.add_argument("--install-experimental", action="store_true",
                        help="安装实验版 BootWeb 和启动环境，原厂首次安装直刷版尚未实测，存在变砖风险")
    args = parser.parse_args()
    run(args)


if __name__ == "__main__":
    main()
