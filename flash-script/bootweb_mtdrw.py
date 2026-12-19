#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bootweb bootstrap 的 telnet/SSH + mtdrw 底层工具

机型差异由 boards.Board 提供；本模块只负责连接、传输、分区解析和读写。

它只做 telnet 能可靠做到的事：
  probe              查看分区 / 偏移 / 空间
  upload <本地> <远端> 单次 wget 上传文件
  erase  <off> <len>  擦除 whole flash 的绝对偏移范围
  write  <off> <远端> 写入 whole flash（需 --erase 先擦）
  read   <off> <len>  读回并打印 md5

MTD 节点按 /proc/mtd 的 label 解析，不再假设编号：
  * 绝对偏移操作需要 `whole flash`（0x10000000）节点可写；
  * 没有 whole flash 的旧 1.4.0 5 分区，改用 `bootweb_menu.py` 的 kexec
    诊断内核路径（`bootweb_kexec.py`），不要直接擦写 mtd0/mtd1。

它不会：
  * 改 U-Boot 环境变量（bootcmd / mtdparts）——用 bootweb_env.py；
  * 执行 sysupgrade / 建 UBI——日常刷机由用户在 bootweb 网页上传；
  * 自动备份——请先自行备份，或按评审文档用 dd+mtdrw 拉回。

所有写操作必须 --i-have-ttl 并输入 YES。失败后只能 TTL 救砖。

示例：
  python3 bootweb_mtdrw.py probe
  python3 bootweb_mtdrw.py upload ./f7005/bootweb-f7005-ubi.img /tmp/bootweb.img
  python3 bootweb_mtdrw.py erase 0x4C0000 0x40000 --i-have-ttl
"""

import argparse
import functools
import getpass
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEV = "192.168.1.1"
PASS = "Zte521"
WORK = Path(__file__).resolve().parent / "work"
BACK = Path(__file__).resolve().parent / "back"
STAGE = WORK / "stage"
ENV_FILE = Path(__file__).resolve().parent / ".env"


def ensure_env_file():
    """首次运行时创建 .env 默认配置；不包含连接方式，菜单每次都会询问。"""
    if ENV_FILE.exists():
        return
    try:
        ENV_FILE.write_text(
            "# bootweb 刷机脚本本地配置（已被 .gitignore 忽略）\n"
            f"F7005_HOST={DEV}\n"
            "F7005_SSH_PORT=22\n"
            "F7005_SSH_USER=root\n"
            "F7005_SSH_PASS=\n", encoding="utf-8")
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass


def _read_env_text():
    try:
        return ENV_FILE.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # 兼容旧版在中文 Windows 上按 cp936 写出的 .env
        return ENV_FILE.read_text(encoding="gbk")


def load_env_file():
    """读取 flash-script/.env；真实环境变量优先。"""
    if not ENV_FILE.exists():
        return
    for line in _read_env_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k:
            os.environ.setdefault(k, v)


def save_env(key, value):
    """把密码等配置写回 .env，权限 0600；文件已被 gitignore。"""
    lines = _read_env_text().splitlines() if ENV_FILE.exists() else []
    out, found = [], False
    for line in lines:
        if line.strip().startswith(key + "="):
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.chmod(ENV_FILE, 0o600)


ensure_env_file()
load_env_file()
_SSH_PASS_CACHE = None
_LOCAL_MTDRW = Path(__file__).resolve().parent / "mtdrw"
MTDRW = _LOCAL_MTDRW if _LOCAL_MTDRW.is_file() else Path(
    os.environ.get("F7005_MTDRW", _LOCAL_MTDRW))

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class Telnet:
    name = "telnet"

    def __init__(self, host=DEV, port=23, board=None):
        self.s = socket.create_connection((host, port), timeout=10)
        self.s.settimeout(1.0)
        self.n = 0
        self.board = board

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

    def login(self, board=None):
        """按机型登录。SG350H 先用厂商账号登录，再 su root 才能写 MTD。"""
        board = board or self.board
        user = getattr(board, "telnet_user", None) or "root"
        password = getattr(board, "telnet_pass", None) or PASS
        su_pass = getattr(board, "telnet_su_pass", "") if board else ""
        self._read("ogin:", 6)
        self.s.sendall((user + "\n").encode())
        self._read("assword", 6)
        self.s.sendall((password + "\n").encode())
        if su_pass:
            self._read("#", 3)
            self.s.sendall(b"\nsu root\n")
            self._read("assword", 6)
            self.s.sendall((su_pass + "\n").encode())
        self._read("#", 4)
        uid = self.run("id -u", 20).strip().splitlines()[-1:]
        if uid and uid[0].strip() != "0":
            raise RuntimeError(f"登录后不是 root（id -u={uid[0].strip()!r}）")

    def run(self, cmd, timeout=60):
        self.n += 1
        a, b = f"__S{self.n}__", f"__E{self.n}__"
        self.s.sendall((f"echo {a}; {cmd}; echo {b} $?\n").encode())
        out = self._read(b, timeout, exact_line=True)
        i = out.rfind(a)
        return out[i + len(a):].rsplit(b, 1)[0].strip("\r\n") if i >= 0 else out

    def reboot(self):
        try:
            self.s.sendall(b"reboot\n")
            time.sleep(1)
        except OSError:
            pass

    def close(self):
        try:
            self.s.sendall(b"exit\n")
            self.s.close()
        except Exception:
            pass


class Ssh:
    """系统 ssh 客户端；密钥优先，失败后交互提示密码（sshpass 或 askpass）。"""

    name = "ssh"

    def __init__(self, host=DEV, port=22, user="root"):
        global _SSH_PASS_CACHE
        self.host = host
        self.port = port
        self.user = user
        self.passwd = os.environ.get("F7005_SSH_PASS") or _SSH_PASS_CACHE
        self.sshpass = shutil.which("sshpass")
        self.askpass = None
        self.askpass_capable = bool(shutil.which("setsid"))
        self.base = [
            "ssh", "-p", str(port),
            "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
        ]
        self.env = os.environ.copy()
        # Trae 注入的 LD_LIBRARY_PATH 会让系统 ssh 加载不兼容的 libselinux，
        # 向 stderr 打警告；Ssh.run 会把 stderr 一并返回，污染命令结果。
        self.env.pop("LD_LIBRARY_PATH", None)
        self.env.pop("LD_PRELOAD", None)
        if self.passwd:
            self._set_password(self.passwd)

    def _set_password(self, pw):
        self.passwd = pw
        self.env["SSHPASS"] = pw
        self.env["F7005_SSH_PASS"] = pw
        if self.sshpass:
            return
        if not self.askpass:
            WORK.mkdir(parents=True, exist_ok=True)
            p = WORK / "ssh-askpass.sh"
            p.write_text('#!/bin/sh\nprintf "%s\\n" "$F7005_SSH_PASS"\n')
            p.chmod(0o700)
            self.askpass = p
        self.env["SSH_ASKPASS"] = str(self.askpass)
        self.env["SSH_ASKPASS_REQUIRE"] = "force"
        self.env.setdefault("DISPLAY", ":0")

    def _argv(self, cmd):
        if self.passwd:
            if self.sshpass:
                head = [self.sshpass, "-e"] + self.base
            else:
                head = ["setsid", "-w"] + self.base
        else:
            head = self.base + ["-o", "BatchMode=yes"]
        return head + [f"{self.user}@{self.host}", cmd]

    def login(self, board=None):
        # 与 Telnet.login(board) 保持同一调用约定；SSH 不需要机型凭据。
        global _SSH_PASS_CACHE
        out = self.run("echo __SSH_OK__", 15)
        if "__SSH_OK__" in out:
            if self.passwd:
                _SSH_PASS_CACHE = self.passwd
            return
        if "__NO_SSH_CLIENT__" in out:
            sys.exit("找不到 ssh 客户端；请安装 OpenSSH")
        if (self.sshpass or self.askpass_capable) and sys.stdin.isatty() \
                and "Permission denied" in out:
            for _ in range(3):
                try:
                    pw = getpass.getpass(
                        f"{self.user}@{self.host} 密码（留空取消）: ")
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if not pw:
                    break
                self._set_password(pw)
                out = self.run("echo __SSH_OK__", 15)
                if "__SSH_OK__" in out:
                    _SSH_PASS_CACHE = pw
                    try:
                        save_env("F7005_SSH_PASS", pw)
                    except OSError as e:
                        print(f"!! 密码已缓存到内存，写入 .env 失败：{e}")
                    return
                if "Permission denied" not in out:
                    break
            self.passwd = None
        sys.exit(
            f"SSH {self.user}@{self.host}:{self.port} 连接失败：{out.strip()[:300]}\n"
            f"        配置密钥：ssh-copy-id -p {self.port} {self.user}@{self.host}\n"
            "        或安装 sshpass / setsid 后重新运行，菜单会提示输入密码\n"
            "        （也可 export F7005_SSH_PASS=... 非交互传入）")

    def run(self, cmd, timeout=60):
        try:
            p = subprocess.run(self._argv(cmd), capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=timeout, env=self.env)
        except FileNotFoundError:
            return "__NO_SSH_CLIENT__"
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"SSH 命令超时（{timeout}s）：{cmd[:80]}")
        return ((p.stdout or "") + (p.stderr or "")).strip("\r\n")

    def reboot(self):
        try:
            subprocess.run(self._argv("reboot"), capture_output=True, timeout=5, env=self.env)
        except subprocess.TimeoutExpired:
            pass

    def close(self):
        if self.askpass:
            try:
                self.askpass.unlink()
            except OSError:
                pass
            self.askpass = None


def connect(kind="telnet", host=DEV, ssh_port=None, ssh_user="root", board=None):
    if kind == "ssh":
        port = ssh_port or int(os.environ.get("F7005_SSH_PORT", "22"))
        return Ssh(host, port, ssh_user or os.environ.get("F7005_SSH_USER", "root"))
    return Telnet(host, int(os.environ.get("F7005_TELNET_PORT", "23")), board=board)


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


def host_ip(host=DEV, port=23):
    """本机连到设备时使用的源地址（自动检测，不是写死的）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def start_http(host=DEV):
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
    ip = host_ip(host)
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


def parse_mtd(text):
    """解析 /proc/mtd，返回 [{dev,name,size,erasesize,label}]。"""
    rows = []
    for ln in text.splitlines():
        m = re.match(r'(mtd\d+):\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+"(.*)"', ln)
        if not m:
            continue
        rows.append({
            "dev": "/dev/" + m.group(1),
            "name": m.group(1),
            "size": int(m.group(2), 16),
            "erasesize": int(m.group(3), 16),
            "label": m.group(4),
        })
    return rows


def mtd_rows(t):
    return parse_mtd(t.run("cat /proc/mtd", 20))


def find_mtd(t, label):
    for row in mtd_rows(t):
        if row["label"] == label:
            return row
    return None


def mtd_offset(t, dev):
    """从 sysfs 取节点在整片 NAND 上的起始偏移。"""
    name = Path(dev).name
    out = t.run(f"cat /sys/class/mtd/{name}/offset 2>/dev/null", 20)
    m = re.search(r"(?m)^\s*(\d+)\s*$", out)
    return int(m.group(1)) if m else None


def mtd_flags(t, dev):
    """返回 MTD flags；优先 sysfs，其次 mtdrw info，读不到返回 None。"""
    name = Path(dev).name
    out = t.run(f"cat /sys/class/mtd/{name}/flags 2>/dev/null", 20)
    m = re.search(r"(?m)^\s*(0x[0-9a-fA-F]+|\d+)\s*$", out)
    if m:
        return int(m.group(1), 0)
    info = t.run(f"/tmp/mtdrw info {dev} 2>/dev/null", 20)
    m = re.search(r"flags=(0x[0-9a-fA-F]+)", info)
    return int(m.group(1), 16) if m else None


def mtd_writable(t, dev):
    flags = mtd_flags(t, dev)
    return flags is not None and bool(flags & 0x400)


def mtd_writesize(t, dev):
    name = Path(dev).name
    out = t.run(f"cat /sys/class/mtd/{name}/writesize 2>/dev/null", 20)
    m = re.search(r"(?m)^\s*(\d+)\s*$", out)
    if m and int(m.group(1)) > 0:
        return int(m.group(1))
    info = t.run(f"/tmp/mtdrw info {dev} 2>/dev/null", 20)
    m = re.search(r"\bwritesize=(0x[0-9a-fA-F]+)\b", info)
    if m and int(m.group(1), 16) > 0:
        return int(m.group(1), 16)
    raise RuntimeError(f"无法确认 {dev} 的 NAND 写入页大小")


def mtd_erasesize(t, dev):
    info = t.run(f"/tmp/mtdrw info {dev}", 20)
    m = re.search(r"erasesize=(0x[0-9a-fA-F]+)", info)
    return int(m.group(1), 16) if m else 0x20000


def whole_flash(t):
    for row in mtd_rows(t):
        if row["label"] == "whole flash" and row["size"] == 0x10000000:
            return row
    return None


def require_whole(t, for_write=False):
    """返回可用的 whole flash 节点；缺失或不可写时直接退出。"""
    row = whole_flash(t)
    if not row:
        sys.exit("找不到 `whole flash`（0x10000000）MTD 节点：无法按绝对偏移操作；"
                 "请确认 DTB 含 whole flash，或改用 U-Boot 控制台")
    if for_write and not mtd_writable(t, row["dev"]):
        sys.exit(f"{row['dev']} 不可写：绝对偏移写入需要 whole flash 有 MTD_WRITEABLE")
    return row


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


def _serve_dir(directory):
    """为一次上传启动临时 HTTP 服务，直接服务文件所在目录。"""
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = functools.partial(Quiet, directory=str(directory))
    srv = ThreadingHTTPServer(("0.0.0.0", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def upload(t, ip, port, local, remote):
    """单次 wget 上传；实测 39MiB 约 8 秒。"""
    local = Path(local).resolve()
    size = local.stat().st_size
    if not size:
        raise RuntimeError(f"空文件: {local}")
    srv, port = _serve_dir(local.parent)
    try:
        print(f"[upload] {local.name}  {size / 1048576:.2f} MiB ...")
        url = f"http://{ip}:{port}/{local.name}"
        # 老 busybox 的 `command -v` 可能不可用，直接试 wget，再回退 uclient-fetch
        fetch = f"wget -O {remote} {url} || uclient-fetch -O {remote} {url}"
        if getattr(t, "name", "") == "ssh":
            # SSH 单命令会话：前台下载，避免后台进程随会话退出
            out = t.run(f"{fetch}; echo RC=$?", 600)
            m = re.search(r"RC=(\d+)", out)
            rc = int(m.group(1)) if m else -1
            print(f"  [{'#' * 20}] 100%  {size / 1048576:.1f}/{size / 1048576:.1f} MiB")
        else:
            # telnet 交互 shell 常驻，后台下载并轮询进度
            t.run(f"rm -f {remote} /tmp/up.rc; "
                  f"({fetch}; echo RC=$? > /tmp/up.rc) >/dev/null 2>&1 & echo STARTED", 30)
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
            raise RuntimeError(f"wget 失败 rc={rc}（{url}）")
        got = t.run(f"sha256sum {remote}", 120)
        if sha256(local) not in got:
            raise RuntimeError("上传 sha256 不一致")
    finally:
        srv.shutdown()
        srv.server_close()
    print(f"[ok] 已上传 {local} -> {remote} ({size} B)")


def write_range(t, off, remote, length, erase_first, dev="/dev/mtd0", workdir="/tmp"):
    if erase_first:
        step = 8 * 1024 * 1024
        esz = mtd_erasesize(t, dev)
        erase_len = (length + esz - 1) // esz * esz
        total = (erase_len + step - 1) // step
        i = 0
        while i * step < erase_len:
            ln = min(step, erase_len - i * step)
            out = t.run(f"/tmp/mtdrw erase {dev} {off + i * step} {ln}", 300)
            if "error" in out.lower():
                raise RuntimeError(f"erase 失败 @0x{off + i * step:x}: {out}")
            i += 1
            print(f"  擦除 {i}/{total}")
    wchunk = 2 * 1024 * 1024
    n = (length + wchunk - 1) // wchunk
    try:
        t.run(f"rm -f {workdir}/chunk.* {workdir}/up_*", 30)
        out = t.run(
            f"i=0; while [ $i -lt {n} ]; do "
            f"dd if={remote} of={workdir}/chunk.$i bs=1048576 skip=$((i*2)) count=2 "
            f"2>/dev/null || echo DDFAIL; i=$((i+1)); done; echo OK", 600)
        if "DDFAIL" in out:
            raise RuntimeError("设备侧分块失败")
        for i in range(n):
            clen = min(wchunk, length - i * wchunk)
            out = t.run(f"/tmp/mtdrw write {dev} {off + i * wchunk} {clen} "
                        f"{workdir}/chunk.{i}", 300)
            if "error" in out.lower():
                raise RuntimeError(f"write 失败 @0x{off + i * wchunk:x}: {out}")
            pct = (i + 1) * 100 // n
            cur = min((i + 1) * wchunk, length)
            filled = pct * 20 // 100
            print(f"  [{'#' * filled}{'-' * (20 - filled)}] {pct:3d}%  "
                  f"{cur / 1048576:.1f}/{length / 1048576:.1f} MiB")
    finally:
        t.run(f"rm -f {workdir}/chunk.*", 60)
    print("  回读校验中...")
    got = t.run(f"/tmp/mtdrw read {dev} {off} {length} {workdir}/verify.bin; "
                f"md5sum {workdir}/verify.bin | cut -d' ' -f1; rm -f {workdir}/verify.bin", 1200)
    print(f"[verify] {got.splitlines()[0] if got else '?'}")
    return got


def have_cmd(t, name):
    out = t.run(f"command -v {name} 2>/dev/null || which {name} 2>/dev/null", 20)
    # 只认绝对路径行，避免 SSH 客户端警告或其他 stderr 文本造成误判。
    return any(re.match(r"^/\S+$", ln.strip()) for ln in out.splitlines())


def write_partition(t, dev, rel, length, remote, erase_len, workdir="/tmp",
                    use_mtdrw=False):
    """擦除目标区，写入镜像并回读整个擦除范围。"""
    if use_mtdrw:
        erase = f"/tmp/mtdrw erase {dev} {rel:#x} {erase_len:#x}"
        write = f"/tmp/mtdrw write {dev} {rel:#x} {length} {remote}"
        read = f"/tmp/mtdrw read {dev} {rel:#x} {erase_len:#x} {workdir}/bw.chk"
    elif have_cmd(t, "mtd_debug"):
        erase = f"mtd_debug erase {dev} {rel:#x} {erase_len:#x}"
        write = f"mtd_debug write {dev} {rel:#x} {length} {remote}"
        read = f"mtd_debug read {dev} {rel:#x} {erase_len:#x} {workdir}/bw.chk"
    else:
        erase = f"/tmp/mtdrw erase {dev} {rel:#x} {erase_len:#x}"
        write = f"/tmp/mtdrw write {dev} {rel:#x} {length} {remote}"
        read = f"/tmp/mtdrw read {dev} {rel:#x} {erase_len:#x} {workdir}/bw.chk"
    out = t.run(f"{erase} && {write} && {read} && "
                f"md5sum {workdir}/bw.chk && echo BOOTWEB_WRITE_OK; "
                f"rm -f {workdir}/bw.chk", 600)
    if "BOOTWEB_WRITE_OK" not in out.splitlines():
        raise RuntimeError(out)
    return out


def _read_file_cmd(t, dev, off, length, remote):
    if have_cmd(t, "mtd_debug"):
        return f"mtd_debug read {dev} {off:#x} {length:#x} {remote}"
    return f"/tmp/mtdrw read {dev} {off:#x} {length:#x} {remote}"


def read_md5(t, dev, off, length, workdir="/tmp"):
    out = t.run(f"{_read_file_cmd(t, dev, off, length, workdir + '/rd.bin')}; "
                f"md5sum {workdir}/rd.bin; rm -f {workdir}/rd.bin", 180)
    m = re.search(r"(?m)^([0-9a-f]{32})\s", out)
    return m.group(1) if m else ""


def read_sha256(t, dev, off, length, workdir="/tmp"):
    out = t.run(f"{_read_file_cmd(t, dev, off, length, workdir + '/rd.bin')}; "
                f"sha256sum {workdir}/rd.bin; rm -f {workdir}/rd.bin", 180)
    m = re.search(r"(?m)^([0-9a-f]{64})\s", out)
    return m.group(1) if m else ""


def main():
    ap = argparse.ArgumentParser(description="bootweb bootstrap telnet/ssh + mtdrw 工具")
    ap.add_argument("--transport", choices=["telnet", "ssh"],
                    default=os.environ.get("F7005_TRANSPORT", "telnet"))
    ap.add_argument("--host", default=os.environ.get("F7005_HOST", DEV))
    ap.add_argument("--ssh-port", type=int,
                    default=int(os.environ.get("F7005_SSH_PORT", "22")))
    ap.add_argument("--ssh-user", default=os.environ.get("F7005_SSH_USER", "root"))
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

    args = ap.parse_args()
    args.func(args)


def with_dev(fn):
    def inner(args):
        host = getattr(args, "host", DEV)
        http_proc, ip, port = start_http(host)
        t = connect(getattr(args, "transport", "telnet"), host,
                    getattr(args, "ssh_port", None), getattr(args, "ssh_user", "root"))
        try:
            t.login()
            ensure_mtdrw(t, ip, port)
            return fn(args, t, ip, port)
        finally:
            t.close()
            http_proc.terminate()
    return inner


@with_dev
def cmd_probe(args, t, ip, port):
    rows = mtd_rows(t)
    for row in rows:
        off = mtd_offset(t, row["dev"])
        off = f"0x{off:x}" if off is not None else "?"
        print(f"{row['dev']:<12} off={off:<12} size=0x{row['size']:x} "
              f"erasesize=0x{row['erasesize']:x} \"{row['label']}\"")
    print("\n--- space ---")
    print(t.run("df -k /tmp", 20))


@with_dev
def cmd_upload(args, t, ip, port):
    upload(t, ip, port, args.local, args.remote)


@with_dev
def cmd_erase(args, t, ip, port):
    dev = require_whole(t, for_write=True)["dev"]
    need_ttl(args, f"即将擦除 {dev} off={args.off} len={args.len}")
    print(t.run(f"/tmp/mtdrw erase {dev} {int(args.off, 0)} {int(args.len, 0)}", 600))


@with_dev
def cmd_write(args, t, ip, port):
    dev = require_whole(t, for_write=True)["dev"]
    need_ttl(args, f"即将写 {dev} off={args.off} len={args.len} <- {args.remote}")
    write_range(t, int(args.off, 0), args.remote, int(args.len, 0), args.erase, dev)


@with_dev
def cmd_read(args, t, ip, port):
    dev = require_whole(t)["dev"]
    print(t.run(f"/tmp/mtdrw read {dev} {int(args.off, 0)} {int(args.len, 0)} /tmp/read.bin; "
                f"md5sum /tmp/read.bin; rm -f /tmp/read.bin", 600))


if __name__ == "__main__":
    main()
