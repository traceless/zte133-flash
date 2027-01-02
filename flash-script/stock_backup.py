"""Read stock F7005MV3 / F7015MV3 NAND in bounded chunks over a private, direct LAN."""
import hashlib
import os
import secrets
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from boards import F7005MV3, F7015_N19

TOTAL = 256 << 20
CHUNK = 4 << 20
LAN = ("192.168.1.100", "192.168.1.1")


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def identify(t, model):
    check(model in ("F7015MV3", "F7005MV3"), "不支持的机型")
    allowed = (F7015_N19,) if model == "F7015MV3" else F7005MV3.bases
    addresses = t.s.getsockname()[0], t.s.getpeername()[0]
    check(addresses == LAN, "请用 192.168.1.100 直连 192.168.1.1")
    check(t.run("id -u").strip() == "0", "需要已授权的 root 终端")
    check(t.run("uname -n").strip().upper() == model and t.run("uname -m").strip() == "aarch64",
          "型号或架构不符")
    check('mtd0: 10000000 00020000 "whole flash"' in t.run("cat /proc/mtd").splitlines(),
          "没有匹配的原厂整片分区")
    for field, value in (("writesize", "2048"), ("bad_blocks", "0"), ("ecc_failures", "0")):
        check(t.run(f"cat /sys/class/mtd/mtd0/{field}").strip() == value, "检查失败 " + field)
    digest = t.run("dd if=/dev/mtd0 bs=131072 count=1 2>/dev/null | sha256sum")
    check(digest.split() and digest.split()[0] in allowed, f"不匹配已知 {model} 指纹")
    check(t.run("df -Pk /tmp | awk 'NR==2 && $4+0>=8192 {print 1}'").strip() == "1",
          "设备 /tmp 可用空间不足 8 MiB")
    return digest.split()[0]


class Receiver(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def log_message(self, *args):
        pass

    def do_PUT(self):
        s = self.server
        if self.client_address[0] != s.peer or self.path != s.target:
            return self.send_error(403)
        if self.headers.get("Content-Length") != str(CHUNK) or "Transfer-Encoding" in self.headers:
            return self.send_error(400)
        data = self.rfile.read(CHUNK)
        if len(data) != CHUNK or s.data is not None:
            return self.send_error(400)
        s.data = data
        self.send_response(204)
        self.end_headers()


def receive(t, out, ip, peer, folder, fingerprint):
    digest = hashlib.sha256()
    with HTTPServer((ip, 0), Receiver) as s:
        s.peer, s.target, s.data = peer, None, None
        worker = threading.Thread(target=s.serve_forever, daemon=True)
        worker.start()
        try:
            for offset in range(0, TOTAL, CHUNK):
                s.target, s.data = "/" + secrets.token_hex(16), None
                url = f"http://{ip}:{s.server_port}{s.target}"
                cmd = (f"cd {folder} && dd if=/dev/mtd0 of=part bs=131072 "
                       f"skip={offset // 131072} count={CHUNK // 131072} 2>/dev/null && "
                       "sha256sum part && curl -fsS --noproxy '*' -m 90 -H 'Expect:' -T part "
                       f"{url} && echo SENT")
                reply = t.run(cmd, 120).split()
                data = s.data
                check(data is not None and reply == [hashlib.sha256(data).hexdigest(), "part", "SENT"],
                      f"分块传输或校验失败，偏移 {offset}，请检查防火墙和网线")
                if not offset:
                    check(hashlib.sha256(data[:131072]).hexdigest() == fingerprint, "备份指纹不符")
                out.write(data)
                digest.update(data)
                print(f"\r已校验 {(offset + CHUNK) >> 20}/{TOTAL >> 20} MiB", end="", flush=True)
        finally:
            s.shutdown()
            worker.join()
    print()
    return digest.hexdigest()


def backup(t, root, model="F7015MV3"):
    fingerprint = identify(t, model)
    version = "N19" if model == "F7015MV3" or fingerprint == F7005MV3.bases[0] else "N22"
    root = Path(root).expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(shutil.disk_usage(root).free >= TOTAL + (8 << 20), "电脑剩余空间不足 264 MiB")
    dest = Path(tempfile.mkdtemp(prefix=f"{model}-{version}-", dir=root))
    partial = dest / "flash.bin.partial"
    final = dest / "flash.bin"
    folder = "/tmp/bw-" + secrets.token_hex(12)
    print("备份目录", dest)
    check(t.run(f"umask 077 && mkdir {folder} && echo OK").strip() == "OK", "设备临时目录创建失败")
    try:
        with partial.open("xb") as out:
            expected = receive(t, out, *LAN, folder, fingerprint)
            out.flush()
            os.fsync(out.fileno())
        check(t.run("cat /sys/class/mtd/mtd0/ecc_failures").strip() == "0", "读取发生 ECC 错误")
    finally:
        t.run(f"rm -f {folder}/part && rmdir {folder}")
    check(partial.stat().st_size == TOTAL, "备份长度错误")
    with partial.open("rb") as f:
        on_disk = hashlib.sha256()
        for chunk in iter(lambda: f.read(CHUNK), b""):
            on_disk.update(chunk)
        check(on_disk.hexdigest() == expected, "磁盘回读不匹配")
    (dest / "SHA256SUMS").write_text(f"{expected}  flash.bin\n", encoding="ascii")
    partial.rename(final)
    print("已保存", final, "\n请另行保存 SHA256 和备份，不要公开", expected)
    return final, expected
