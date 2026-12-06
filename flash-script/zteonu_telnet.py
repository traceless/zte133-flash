#!/usr/bin/env python3
"""zteonu.py - ZTE ONU factory-mode telnet opener (Python port of zteOnu-adapt).

Protocol reverse-engineered from fac_open_gui / Zte_Telnet_open1009.exe and
verified live on a F7005MV3 (CMCC edition, 2024-10+ firmware); see
docs/STAGE1-FINDINGS.md and docs/LIVE-F7005MV3.md of the Go project.

Verified live behavior this port reproduces:
  * v2 handshake (newrand=), pool-A session keys with idx = ((0x1000193*r)&0x3F ^ newrand) % 60
  * plain-text AES-ECB payloads (zero padding), NOT hex-expanded
  * User-Agent must contain "python" (firmware httpd check)
  * SendInfo required before CheckLoginAuth on v2 handshakes
  * command format "CheckLoginAuth.gch?&version61&user=..&pass=.."
  * solidify: sendcmd DB set TelnetCfg ... + DB save + restart telnetd via `pc`

Dependencies: Python standard library only (AES-ECB is implemented locally in
aes_ecb.py). HTTP via urllib, telnet via raw socket, web UI via http.server.

Usage:
  zteonu.py --ip 192.168.1.1 --user CMCCAdmin --pass 'aDm8H%MdA' --adapt --mac 00:e0:4c:2e:7a:28
  zteonu.py ... --solidify restart          # + write permanent telnet (root/Zte521)
  zteonu.py ... --temp-user X --temp-pass Y  # gate-state escape: reuse a live temp session
  zteonu.py                                # web UI, default 0.0.0.0:8088
  zteonu.py serve [--listen host:port]     # web UI explicitly
  zteonu.py telnet                         # try temp telnet with default params
  zteonu.py --self-test                     # cross-check vectors from the live Go runs
"""

import argparse
import binascii
import http.client
import json
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --------------------------------------------------------------------------
# log sink: CLI prints to stdout; serve mode also broadcasts to SSE clients
# --------------------------------------------------------------------------
_LOG_LOCK = threading.Lock()
_LOG_SINKS = set()  # queue.Queue per SSE client


def log(msg=""):
    line = msg if isinstance(msg, str) else str(msg)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    with _LOG_LOCK:
        for q in list(_LOG_SINKS):
            try:
                q.put_nowait(line + "\n")
            except Exception:
                pass


# --------------------------------------------------------------------------
# AES helpers - pure Python AES-ECB (see aes_ecb.py); zero padding, byte-for-byte
# identical to the Go original (pads with 0x00, trims trailing 0x00 on decrypt)
# --------------------------------------------------------------------------
from aes_ecb import AES, ecb_encrypt, ecb_decrypt  # noqa: E402


# --------------------------------------------------------------------------
# key pools - extracted from the exe (file offset 0x3215eb, 768 hex chars
# decoding to 4x96 bytes; pool C was re-extracted after a transcription slip)
# --------------------------------------------------------------------------
POOL_TABLE_HEX = {
    "A": "8c2365d1fc324537112871630720691473e7d453132436c2b5e1fccf8a9a41893c49cf5c728c9eeb750d3fd1fecc57657a35213e68537e970248747195345384b4c3e2d6273de65d729cbc3d03fd76c19c25a89247e4180f243f4f67ec97f499",
    "B": "7b56b0f7da0e6852c819f32b849079e562f8ead2649387df73d7fbccaafe75431c29df4c522c6e7b453d1ff1debc27858a4591be3813de673208541175f4d3b4a4b312866723994c617fb1d230df47f17693a38c95d359bf878ef3b3e4764988",
    "C": "b25e207bb8834c67df90e3a658bcd2bcad4000470d5b3c29e59a74e9b05627570f7e1c6f1c975580fb003f8eb37b2bf43ce9014dda553395a934f18c78eb9c5bda927c7a7bf8b5d1b1e7771e53a97696ceca9acf7520f7dd1909ffbcdaf4f6ee",
    "D": "9c3375d11c424537184891731745794443d7d573335476d2c5f12c4f7aba61d95c69df8cd21cde3b352d2fe1de4c77f51a65d1fe18438ea742080478d5e4f334a4d3f236476d869d42651342dc429948dc679f9edc46375f849f6f76ce794f49",
}
POOL_TABLE = {k: binascii.unhexlify(v) for k, v in POOL_TABLE_HEX.items()}
SEED_MAX = 71
SEED_MODES = ["A", "C", "B"]


def get_key_pool_new(name, seed):
    """pool[seed:seed+24] XOR 0xA5 - mirrors exe getKeyPool exactly."""
    if seed < 0:
        raise ValueError("seed=%d negative" % seed)
    if seed > SEED_MAX:
        raise ValueError("seed=%d > SEED_MAX=%d" % (seed, SEED_MAX))
    pool = POOL_TABLE.get(name)
    if pool is None:
        raise ValueError("unknown key pool %r" % name)
    if seed + 24 > len(pool):
        raise ValueError("seed=%d+24 exceeds pool %r" % (seed, name))
    return bytes(b ^ 0xA5 for b in pool[seed:seed + 24])


def v2_index(r, newrand):
    """v2 key index; the exe's CalcNewRand reduces the device value mod 60 first."""
    return ((0x1000193 * r) & 0x3F ^ (newrand % 60)) % 60


# --------------------------------------------------------------------------
# SendInfo magic: w^1271 mod 2537 preimages of the client MAC (device VM)
# --------------------------------------------------------------------------
MOD, EXP = 2537, 1271


def _power(w):
    w %= MOD
    acc = 1
    e = EXP
    while e:
        if e & 1:
            acc = acc * w % MOD
        w = w * w % MOD
        e >>= 1
    return acc & 0xFF


_REV = {}
for _v in range(MOD):
    _REV.setdefault(_power(_v), []).append(_v)
for _b in range(256):
    if _b not in _REV:
        raise RuntimeError("no preimage for byte %02x" % _b)


def mac_to_magic(mac):
    """46-byte SendInfo payload: 12 LE uint16 values (6 preimages + 6 filler)."""
    vals = [min(_REV[b]) for b in mac[:6]] + [0] * 6
    out = b""
    for i in range(11):
        out += bytes((vals[i] & 0xFF, (vals[i] >> 8) & 0xFF, 0, 0))
    out += bytes((vals[11] & 0xFF, (vals[11] >> 8) & 0xFF))
    return out


# --------------------------------------------------------------------------
# SendInfo mode-C payload (re_rand handshakes only): 34 x uint32 LE, reversed
# from protocol.BuildRSAMACArrayFor (exe VA 0x627e20) and the fixed device VM
# it feeds (httpd 0x2d368, program at VA 0xa7aae).  newrand firmware predates
# this and uses the legacy mode-A magic instead (see mac_to_magic).
#
#   values[0..3] = [0, d^103 mod N, 0, m^103 mod N]   (N = 30049)
#   values[4..]  = the encoded 30-byte buffer, one byte per value
#
# The VM recomputes E = u1^5767 (+ arg3*u0^5767) and M = u3^5767 (+ arg3*u2^5767)
# then decodes u[4+i]^E mod M and keeps the low byte.  With u0 = u2 = 0 the
# unknown arg3 cancels; d = 1 (u1 = 1) makes E = 1, so the payload values are
# just the buffer bytes and any m in 256..30048 with gcd(m, N) = 1 works.
# The VM then requires buffer[0:6] == ONU MAC and one aligned 6-byte block from
# buffer[6:12] on == client MAC (the device derives it from the ARP entry).
# --------------------------------------------------------------------------
SENDINFO_N = 30049
SENDINFO_PUB = 103       # exponent the exe applies to hide m and d
SENDINFO_PRIV = 5767     # its inverse mod phi(N), applied by the device VM
SENDINFO_M = 257         # > 255 so every payload byte is a fixed point
# Trailing filler exactly as the exe builds it (00 ff 72 46 34 11 twice); it is
# never compared, but keeps the plaintext from ending in 0x00 so the device's
# zero-padding trim cannot shorten the buffer the VM reads.
SENDINFO_FILL = bytes.fromhex("00ff72463411")


def build_sendinfo_body(server_mac, client_mac):
    """Whole plaintext body: "SendInfo.gch?info=34|" + 34 little-endian u32."""
    head = [0, 1, 0, pow(SENDINFO_M, SENDINFO_PUB, SENDINFO_N)]
    buf = (bytes(server_mac)[:6] + bytes(client_mac)[:6] * 2 +
           SENDINFO_FILL + SENDINFO_FILL)
    values = head + list(buf)
    return b"SendInfo.gch?info=34|" + struct.pack("<34I", *values)


def sendinfo_vm_accept(values, server_mac, client_mac, arg3=0):
    """Mirror of the device VM check (used by --self-test)."""
    def mp(a, e, mod):
        return pow(a, e, mod) if mod else 0
    exp = (mp(values[1], SENDINFO_PRIV, SENDINFO_N) +
           arg3 * mp(values[0], SENDINFO_PRIV, SENDINFO_N)) & 0xFFFFFFFF
    mod = (mp(values[3], SENDINFO_PRIV, SENDINFO_N) +
           arg3 * mp(values[2], SENDINFO_PRIV, SENDINFO_N)) & 0xFFFFFFFF
    if mod == 0:
        return False
    buf = bytes(mp(values[4 + i], exp, mod) & 0xFF for i in range(len(values) - 4))
    if buf[:6] != bytes(server_mac)[:6]:
        return False
    return any(buf[6 + 6 * k:12 + 6 * k] == bytes(client_mac)[:6]
               for k in range((len(buf) - 6) // 6))


def parse_mac(text):
    m = re.sub(r"[.:\- ]", "", text.strip().lower())
    if len(m) != 12 or any(c not in "0123456789abcdef" for c in m):
        raise ValueError("invalid MAC %r" % text)
    b = binascii.unhexlify(m)
    return b


def detect_client_mac(dst_ip):
    """Route-based auto-detection (macOS `route get` / Linux `ip route get`)."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["route", "-n", "get", dst_ip],
                                 capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"interface:\s*(\S+)", out)
            if not m:
                raise RuntimeError("route get gave no interface")
            ifc = subprocess.run(["ifconfig", m.group(1)],
                                 capture_output=True, text=True, timeout=5).stdout
            e = re.search(r"ether\s+([0-9a-fA-F:]{17})", ifc)
            if not e:
                raise RuntimeError("ifconfig gave no ether for %s" % m.group(1))
            return e.group(1).lower()
        out = subprocess.run(["ip", "route", "get", dst_ip],
                              capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"dev\s+(\S+)", out)
        if not m:
            raise RuntimeError("ip route get gave no dev")
        link = subprocess.run(["ip", "link", "show", m.group(1)],
                               capture_output=True, text=True, timeout=5).stdout
        e = re.search(r"link/ether\s+([0-9a-fA-F:]{17})", link)
        if not e:
            raise RuntimeError("ip link gave no ether for %s" % m.group(1))
        return e.group(1).lower()
    except Exception as ex:
        raise RuntimeError("客户端 MAC 自动探测失败（走隧道请用 --mac 显式指定）: %s" % ex)


# --------------------------------------------------------------------------
# HTTP client: exe fingerprint (VA 0x6256e0) - POST + UA/Referer/Accept headers
# --------------------------------------------------------------------------
class TransportEOF(Exception):
    """Device closed the connection mid-request (its way of rejecting)."""


class AuthRejected(Exception):
    """Device rejected the account; retrying other formats would only burn the
    one-shot factory gate state, so the rotation stops here."""


class AdaptFatal(Exception):
    """The adapt flow cannot continue, e.g. a v2 handshake that requires
    SendInfo but got no usable client MAC or a rejected SendInfo."""


class HttpClient:
    def __init__(self, ip, port, ua, timeout=10):
        self.base = "http://%s:%d" % (ip, port)
        self.ip = ip
        self.ua = ua
        self.timeout = timeout

    def get(self, path):
        req = urllib.request.Request(self.base + "/" + path, method="GET")
        req.add_header("User-Agent", self.ua)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                ConnectionError, BrokenPipeError) as ex:
            raise TransportEOF("GET %s: %s" % (path, type(ex).__name__))

    def post(self, path, body):
        req = urllib.request.Request(self.base + "/" + path,
                                      data=body, method="POST")
        req.add_header("User-Agent", self.ua)
        req.add_header("Referer", "http://%s/login.html" % self.ip)
        req.add_header("Accept-Language", "zh-cn")
        req.add_header("Accept", "*/*")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                ConnectionError, BrokenPipeError) as ex:
            raise TransportEOF("POST %s: %s" % (path, type(ex).__name__))


# --------------------------------------------------------------------------
# webFac flow (branch A) - 1:1 port of app/factory/adapt.go
# --------------------------------------------------------------------------
ADAPT_UAS = ["python-requests/2.31.0", "ZTE"]


class Adapt:
    def __init__(self, ip, http_port, user, passwd, mode, payload_hex, ua):
        self.user = user
        self.passwd = passwd
        self.mode = mode
        self.payload_hex = payload_hex
        self.cli = HttpClient(ip, http_port, ua)
        self.ip = ip
        self.seed = 0
        self.rand = 0
        self.branch = None
        self.key = None
        self.version = "61"
        self.newrand = 0
        self.srv_mac = b"\x00" * 6

    # -- payload formats ----------------------------------------------------
    def encrypt_cmd(self, cmd):
        plain = cmd.encode("ascii")
        for c in plain:
            if c < 0x20 or c > 0x7E:
                raise ValueError("payload contains non-printable bytes")
        if self.payload_hex:
            plain = binascii.hexlify(plain)  # each byte -> two lowercase hex chars
        return ecb_encrypt(plain, self.key)

    def decrypt_body(self, body):
        s = ecb_decrypt(body, self.key).decode("latin-1")
        if not self.payload_hex:
            return s
        if len(s) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]*", s):
            try:
                raw = binascii.unhexlify(s)
                if all(0x20 <= c <= 0x7E for c in raw):
                    return raw.decode("ascii")
            except (binascii.Error, ValueError):
                pass
        return s

    # -- steps ---------------------------------------------------------------
    def run_branch_a(self, client_mac=None, dev_mac=None):
        try:
            self.cli.get("/")  # warm up the ONU web service (same as Go reset())
        except Exception as ex:
            log("  [warmup] GET / failed: %s (continue)" % ex)
        try:
            self.cli.post("webFac", b"SendSq.gch")  # step0 reset
        except TransportEOF as ex:
            log("  step0 reset: EOF (%s)" % ex)
        try:
            self.cli.post("webFac", b"RequestFactoryMode.gch")  # step1
        except TransportEOF:
            pass  # expected: the device answers by closing the connection
        branch = self.run_send_sq()  # step2
        self.branch = branch
        if branch in ("newrand", "re_rand"):
            # v2 handshakes only honor CheckLoginAuth after SendInfo, so a
            # missing MAC or a rejected SendInfo is fatal - retrying the other
            # format/UA/pool combinations cannot fix it. re_rand shares the v2
            # "kind 10" shape with newrand in the exe (legacy is kind 12), so
            # it needs the same SendInfo pre-step.
            if branch == "newrand" and client_mac is None:
                raise AdaptFatal("newrand handshake needs the client MAC for SendInfo (use --mac)")
            self.send_info(client_mac, dev_mac)
        self.check_login_auth()  # step3
        return self.factory_mode()  # step4

    def run_send_sq(self):
        r = int(time.time()) % 60  # match the live-verified Go time.Now().Second()
        self.rand = r
        status, body = self.cli.post("webFac", ("SendSq.gch?rand=%d\r\n" % r).encode())
        text = body.decode("latin-1").strip()
        log("  [sendSq] status=%d body=%r" % (status, body[:80]))
        if b"re_rand=" in body:
            # re_rand=<seedA>&<newrand>&<6 raw bytes server MAC>: the MAC is
            # binary, so split the raw body instead of the stripped text
            parts = body.split(b"re_rand=", 1)[1].split(b"&", 2)
            if len(parts) < 3:
                raise RuntimeError("re_rand has fewer than 3 segments: %r" % body[:80])
            if len(parts[2]) < 6:
                raise RuntimeError("re_rand promises a server MAC but only %d bytes arrived" % len(parts[2]))
            self.seed = _atoi(parts[0].decode("latin-1"))
            self.newrand = _atoi(parts[1].decode("latin-1"))
            self.srv_mac = parts[2][:6]
            # re_rand (SeedMode C) uses pool "D": exe name "kgA" -> VA 0x722a2b
            # (0x9c3375d1...), the fourth 96-byte table. The key index is NOT
            # seedA itself: the exe calls CalcNewRand(rand, seedA) (VA 0x628f60),
            # the same formula as newrand with newrand replaced by seedA:
            #   idx = ((rand * 0x1000193) & 0x3F ^ (seedA % 60)) % 60
            # Live capture: rand=34, seedA=4 -> idx=2, the exact key that
            # decrypted SendInfo/CheckLoginAuth.
            idx = v2_index(r, self.seed)
            self.key = get_key_pool_new("D", idx)
            # Hardcoded in the exe (VA 0x62cf89): "50" for legacy mode A,
            # "76" for everything else.
            self.version = "76"
            log("  [sendSq] re_rand branch: seedA=%d seedB=%d mac=%s idx=%d" %
                (self.seed, self.newrand, self.srv_mac.hex(), idx))
            return "re_rand"
        if "newrand=" in text:
            nr = _atoi(text.split("newrand=")[1])
            self.newrand = nr
            self.seed = r
            idx = v2_index(r, nr)
            # newrand (SeedMode B) is pool "A": exe name "ksB" -> VA 0x7227eb.
            self.key = get_key_pool_new("A", idx)
            log("  [sendSq] newrand branch: r=%d newrand=%d -> pool A idx=%d key=%s.." %
                (r, nr, idx, self.key[:4].hex()))
            return "newrand"
        if text == "":
            self.seed = r
            self.key = get_key_pool_new("B", r % 72)
            log("  [sendSq] legacy v1 branch: r=%d pool B" % r)
            return "legacy"
        raise RuntimeError("unknown SendSq response: %r" % text)

    def send_info(self, mac_bytes, dev_mac=None):
        if mac_bytes is None:
            raise AdaptFatal("SendInfo needs the client MAC (use --mac)")
        if self.branch == "re_rand":
            # mode-C: 34-value array validated by the device VM.  The first
            # block must equal the 6 bytes the re_rand response returns after
            # "re_rand=<a>&<b>&".  --dev-mac only overrides that token (useful
            # if the handshake parse ever fails); it is not a LAN MAC guess.
            server_mac = self.srv_mac if any(self.srv_mac) else dev_mac
            if server_mac is None or not any(server_mac):
                raise AdaptFatal("re_rand SendInfo needs the handshake token; "
                                 "pass --dev-mac to supply it explicitly")
            cmd = build_sendinfo_body(server_mac, mac_bytes)
            log("  [sendInfo] mode-C info=34| token=%s client=%s" %
                (":".join("%02x" % b for b in server_mac),
                 ":".join("%02x" % b for b in mac_bytes)))
        else:
            # newrand firmware predates mode-C.  Its SendInfo is the legacy
            # mode-A 46-byte magic (mod=2537, exp=1271, preimage per MAC byte),
            # which needs only the client MAC - there is no ONU token to echo.
            cmd = b"SendInfo.gch?info=12|" + mac_to_magic(mac_bytes)
            log("  [sendInfo] mode-A info=12| client=%s" %
                ":".join("%02x" % b for b in mac_bytes))
        try:
            status, body = self.cli.post("webFacEntry", ecb_encrypt(cmd, self.key))
        except TransportEOF as ex:
            raise AdaptFatal("SendInfo EOF: %s" % ex)
        if status == 200:
            log("  [sendInfo] 200 OK")
            return
        raise AdaptFatal("SendInfo failed: status=%d body=%r" % (status, body[:120]))

    def check_login_auth(self):
        commands = [
            # legacy v2 format - the leading & and literal 61 are load-bearing
            "CheckLoginAuth.gch?&version61&user=%s&pass=%s" % (self.user, self.passwd),
            "CheckLoginAuth.gch?version%s&user=%s&pass=%s" % (self.version, self.user, self.passwd),
            "CheckLoginAuth.gch?LoginUser=%s&LoginUserPassword=%s" % (self.user, self.passwd),
            # The "time<unix-seconds>" variant is intentionally omitted: a
            # 10-digit Unix second overflows the firmware's 8-byte SafeStrncpy
            # and the httpd drops the connection (live evidence 2026-11-11).
        ]
        last = None
        for i, cmd in enumerate(commands):
            try:
                status, body = self.cli.post("webFacEntry", self.encrypt_cmd(cmd))
            except TransportEOF:
                log("  [checkLoginAuth] variant %d: EOF" % i)
                last = RuntimeError("variant %d: EOF" % i)
                continue
            if status == 200:
                self.decrypt_body(body)
                log("  [checkLoginAuth] variant %d: 200 OK" % i)
                return
            if status == 401:
                # same account for every variant: an auth/gate-state problem,
                # not a format problem
                log("  [checkLoginAuth] variant %d: 401 (bad user/pass or remote-mac check)" % i)
                raise AuthRejected("variant %d: 401" % i)
            reason = {400: "400 (format or key-pool mismatch)"}.get(status, "%d" % status)
            log("  [checkLoginAuth] variant %d: %s" % (i, reason))
            last = RuntimeError("variant %d: status %d" % (i, status))
        raise last

    def factory_mode(self):
        commands = [
            "FactoryMode.gch?time%d&mode=2&user=notused" % int(time.time()),
            "FactoryMode.gch?mode=2&user=notused",
            "FactoryMode.gch?FacMode=2&FacUser=notused",
        ]
        last = None
        for i, cmd in enumerate(commands):
            try:
                status, body = self.cli.post("webFacEntry", self.encrypt_cmd(cmd))
            except TransportEOF:
                log("  [factoryMode] variant %d: EOF" % i)
                last = RuntimeError("variant %d: EOF" % i)
                continue
            if status != 200:
                log("  [factoryMode] variant %d: status %d" % (i, status))
                last = RuntimeError("variant %d: status %d" % (i, status))
                continue
            dec = self.decrypt_body(body)
            log("  [factoryMode] variant %d decrypted: %r" % (i, dec[:120]))
            q = urllib.parse.parse_qs(urllib.parse.urlparse(dec).query)
            user = (q.get("user") or q.get("FacUser") or [""])[0]
            pw = (q.get("pass") or q.get("FacPass") or [""])[0]
            if not user or not pw:
                last = RuntimeError("variant %d: no credentials in %r" % (i, dec[:120]))
                continue
            return user, pw
        raise last


def run_adapt(ip, http_port, user, passwd, mac_bytes=None, dev_mac=None):
    """Rotation axes, outermost first: payload format, UA, seed pool.

    Returns (temp_user, temp_pass). Raises the last attempt's error on failure.
    Live-verified winner (F7005MV3): plain / python-requests / pool A.
    """
    last = None
    for payload_hex in (False, True):
        for ua in ADAPT_UAS:
            for mode in SEED_MODES:
                log("=== adapt attempt: payload=%s ua=%s pool=%s ===" %
                    ("hex" if payload_hex else "plain", ua, mode))
                a = Adapt(ip, http_port, user, passwd, mode, payload_hex, ua)
                try:
                    u, p = a.run_branch_a(mac_bytes, dev_mac)
                    return u, p
                except (AuthRejected, AdaptFatal):
                    # cannot be fixed by another format/UA/pool combination,
                    # and every extra attempt burns the one-shot factory state
                    raise
                except Exception as ex:
                    log("=== attempt failed: %s" % ex)
                    last = ex
    raise last


# --------------------------------------------------------------------------
# legacy (non-adapt) flow, single MAC - port of app/factory/flow.go handle()
# --------------------------------------------------------------------------
def run_legacy(ip, http_port, user, passwd, mac_bytes):
    cli = HttpClient(ip, http_port, "curl/8.8.0-DEV")
    try:
        urllib.request.urlopen("http://%s:%d/" % (ip, http_port), timeout=10).read()
    except Exception:
        pass  # activate only
    status, body = cli.post("webFac", b"SendSq.gch")
    log("  [reset] status=%d body=%r" % (status, body[:80]))
    try:
        cli.post("webFac", b"RequestFactoryMode.gch")
    except TransportEOF:
        pass
    r = int(time.time()) % 100
    status, body = cli.post("webFac", ("SendSq.gch?rand=%d\r\n" % r).encode())
    text = body.decode("latin-1").strip()
    log("  [sendSq] status=%d body=%r" % (status, text))
    if "newrand=" in text:
        nr = _atoi(text.split("newrand=")[1])
        key = get_key_pool_new("A", v2_index(r, nr))
        ver = 2
    elif text == "":
        key = get_key_pool_new("B", r % 72)
        ver = 1
    else:
        raise RuntimeError("unknown SendSq response: %r" % text)
    if ver == 2 and mac_bytes is not None:
        cmd = b"SendInfo.gch?info=12|" + mac_to_magic(mac_bytes)
        status, _ = cli.post("webFacEntry", ecb_encrypt(cmd, key))
        log("  [sendInfo] status=%d" % status)
    cmd = "CheckLoginAuth.gch?&version61&user=%s&pass=%s" % (user, passwd)
    status, _ = cli.post("webFacEntry", ecb_encrypt(cmd.encode(), key))
    log("  [checkLoginAuth] status=%d" % status)
    if status != 200:
        raise RuntimeError("checkLoginAuth status %d" % status)
    status, body = cli.post("webFacEntry", ecb_encrypt(
        b"FactoryMode.gch?mode=2&user=notused", key))
    dec = ecb_decrypt(body, key).decode("latin-1")
    log("  [factoryMode] status=%d decrypted=%r" % (status, dec[:120]))
    q = urllib.parse.parse_qs(urllib.parse.urlparse(dec).query)
    return (q.get("user") or [""])[0], (q.get("pass") or [""])[0]


def _atoi(s):
    n = 0
    for c in s.strip():
        if not c.isdigit():
            return n
        n = n * 10 + int(c)
    return n


# --------------------------------------------------------------------------
# telnet client - raw socket, RFC854 IAC filtering, BusyBox ash prompt
# --------------------------------------------------------------------------
def _filter_iac(data):
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        if data[i] != 0xFF:
            out.append(data[i])
            i += 1
            continue
        if i + 1 >= n:
            break
        b = data[i + 1]
        if b == 0xFF:
            out.append(0xFF)
            i += 2
        elif b == 0xFA:
            j = i + 2
            while j + 1 < n and not (data[j] == 0xFF and data[j + 1] == 0xF0):
                j += 1
            i = j + 2
        elif 0xFB <= b <= 0xFE:
            i += 3
        else:
            i += 2
    return bytes(out)


class TelnetClient:
    def __init__(self, host, port, user, passwd, connect_timeout=3, attempts=5, interval=1.0):
        self.host, self.port = host, port
        self.user, self.passwd = user, passwd
        self.buf = b""
        self.sock = None
        for _ in range(attempts):
            try:
                self.sock = socket.create_connection((host, port), timeout=connect_timeout)
                self.sock.settimeout(2)
                return
            except OSError:
                time.sleep(interval)
        raise RuntimeError("telnet service did not come up at %s:%d" % (host, port))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _pump(self, t=0.4):
        end = time.time() + t
        while time.time() < end:
            try:
                d = self.sock.recv(4096)
                if not d:
                    raise ConnectionError("closed")
                self.buf += d
            except socket.timeout:
                pass

    def wait(self, patterns, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            s = _filter_iac(self.buf)
            if any(p.encode("latin-1") in s for p in patterns):
                return s
            self._pump()
        raise TimeoutError("waiting %s, got %r" % (patterns, _filter_iac(self.buf)[:150]))

    def send(self, line):
        self.buf = b""
        self.sock.sendall(line.encode("latin-1") + b"\r\n")

    def run(self, cmd, timeout=10):
        self.send(cmd)
        out = self.wait(["#", "$"], timeout)
        return out.decode("latin-1", "replace")

    def login(self):
        self.wait(["ogin:", "sername:"])
        self.send(self.user)
        self.wait(["assword:"])
        self.send(self.passwd)
        self.wait(["#", "$"])
        return True


# --------------------------------------------------------------------------
# solidify - permanent telnet (root/Zte521); Max_Con_Num=99 as done live
# --------------------------------------------------------------------------
SOLIDIFY_CMDS = [
    "sendcmd 1 DB set TelnetCfg 0 Lan_Enable 1",
    "sendcmd 1 DB set TelnetCfg 0 TS_UName root",
    "sendcmd 1 DB set TelnetCfg 0 TS_UPwd Zte521",
    "sendcmd 1 DB set TelnetCfg 0 TSLan_UName root",
    "sendcmd 1 DB set TelnetCfg 0 TSLan_UPwd Zte521",
    "sendcmd 1 DB set TelnetCfg 0 Max_Con_Num 99",
    "sendcmd 1 DB set TelnetCfg 0 InitSecLvl 3",
]


def solidify(t, ip, telnet_port, reboot=False):
    # Record the current values first: the permanent settings below overwrite
    # them, so this output is the only rollback reference.
    log("  sendcmd 1 DB get TelnetCfg (backup reference)")
    try:
        out = t.run("sendcmd 1 DB get TelnetCfg")
        for line in out.splitlines():
            if line.strip():
                log("    " + line.rstrip())
    except Exception as ex:
        log("  could not read current TelnetCfg: %s (continue)" % ex)
    for c in SOLIDIFY_CMDS:
        log("  " + c)
        t.run(c)
    log("  sendcmd 1 DB save (flash write..)")
    t.run("sendcmd 1 DB save", timeout=20)
    log("Permanent Telnet saved  user: root, pass: Zte521")
    if reboot:
        log("wait reboot..")
        t.send("reboot")
        _wait_close(t.sock, 12)
        log("device is rebooting")
        return
    log("restarting telnetd in place (no reboot)..")
    out = t.run("sendcmd -pc show")
    pid = None
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 3 and f[0] == "telnetd":
            pid = f[2]
            break
    if pid is None:
        raise RuntimeError("telnetd not found in `sendcmd -pc show`:\n%s" % out)
    log("  killing telnetd pid %s (pc will respawn it with the new DB)" % pid)
    t.send("sendcmd -pc kill %s" % pid)
    _wait_close(t.sock, 12)
    log("telnetd restarted, verifying permanent telnet..")
    for i in range(15):
        time.sleep(2)
        try:
            v = TelnetClient(ip, telnet_port, "root", "Zte521",
                             connect_timeout=2, attempts=1)
            v.login()
            v.run("echo verify_ok")
            v.close()
            log("permanent telnet verified after in-place restart")
            return
        except Exception as ex:
            log("  verify attempt %d: %s" % (i + 1, str(ex)[:90]))
    raise RuntimeError("telnetd did not come back up after restart")


def _wait_close(sock, timeout):
    sock.settimeout(timeout)
    try:
        while True:
            d = sock.recv(4096)
            if not d:
                return
    except socket.timeout:
        raise RuntimeError("device did not close the connection within %ds" % timeout)
    except OSError:
        return


# --------------------------------------------------------------------------
# task runner shared by CLI and web
# --------------------------------------------------------------------------
def open_temp_telnet(opts):
    mac_bytes = None
    if opts.get("mac"):
        mac_bytes = parse_mac(opts["mac"])
    elif opts.get("adapt") and opts.get("ip") not in ("127.0.0.1", "localhost"):
        try:
            opts["mac"] = detect_client_mac(opts["ip"])
            log("[mac] auto-detected client MAC: %s" % opts["mac"])
            mac_bytes = parse_mac(opts["mac"])
        except Exception as ex:
            log("[mac] %s" % ex)
    if opts.get("adapt") and mac_bytes is None:
        log("[mac] 未提供客户端 MAC：SendInfo 需要它做校验（--mac 指定，"
            "或保证 ARP 能看到本机接口）")
    # --dev-mac only overrides the re_rand handshake token; newrand (mode-A)
    # has no token, so never guess one from the ARP table.
    dev_mac = parse_mac(opts["dev_mac"]) if opts.get("dev_mac") else None
    if opts.get("adapt"):
        u, p = run_adapt(opts["ip"], opts["port"], opts["user"], opts["pass"],
                         mac_bytes, dev_mac)
    else:
        u, p = run_legacy(opts["ip"], opts["port"], opts["user"], opts["pass"], mac_bytes)
    log("[webFac] temp user: %s, pass: %s" % (u, p))
    t = TelnetClient(opts["ip"], opts["telnet_port"], u, p)
    t.login()
    log("[telnet] login verified with temp credentials")
    return t, u, p


def run_task(opts):
    """Full task: temp telnet and optional solidify / escape-hatch solidify."""
    action = opts.get("action", "temp")
    if action == "solidify-login":
        t = TelnetClient(opts["ip"], opts["telnet_port"],
                         opts.get("temp_user", ""), opts.get("temp_pass", ""))
        t.login()
        log("[telnet] logged in with the provided temp account")
        try:
            solidify(t, opts["ip"], opts["telnet_port"],
                     reboot=(opts.get("mode") == "reboot"))
        finally:
            t.close()
        return
    t, u, p = open_temp_telnet(opts)
    try:
        if action == "solidify":
            solidify(t, opts["ip"], opts["telnet_port"],
                     reboot=(opts.get("mode") == "reboot"))
    finally:
        t.close()


# --------------------------------------------------------------------------
# web UI - same /api contract as the Go version, so the page is unchanged
# --------------------------------------------------------------------------
HTML_PAGE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ZteONU Web</title>
<style>
:root{--blue:#3b82c4;--blue-dark:#2d6ba3;--blue-light:#eaf3fb;--blue-border:#cfe2f3;
  --text:#233242;--muted:#6b7a89;--bg:#fff;--log-bg:#f7fafd;--danger:#c0392b}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
header{background:linear-gradient(180deg,#f4f9fe,#eaf3fb);border-bottom:1px solid var(--blue-border);
  padding:14px 20px;display:flex;align-items:baseline;gap:12px}
header h1{font-size:17px;margin:0;color:var(--blue-dark);font-weight:600}
header span{color:var(--muted);font-size:12px}
main{display:grid;grid-template-columns:380px 1fr;gap:14px;padding:14px 20px;max-width:1100px}
@media (max-width:860px){main{grid-template-columns:1fr}}
.card{background:var(--bg);border:1px solid var(--blue-border);border-radius:6px;padding:14px}
.card h2{font-size:13px;margin:0 0 10px;color:var(--blue-dark);font-weight:600;
  padding-bottom:6px;border-bottom:1px solid var(--blue-light)}
label{display:block;margin-bottom:8px;color:var(--muted);font-size:12px}
input[type=text],input[type=password],input[type=number]{
  width:100%;margin-top:2px;padding:6px 8px;border:1px solid #cdd9e5;border-radius:4px;
  font:inherit;color:var(--text);background:#fff;outline:none}
input:focus{border-color:var(--blue);box-shadow:0 0 0 2px var(--blue-light)}
.row{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.check{display:flex;align-items:center;gap:6px;margin:4px 0 10px;color:var(--text);cursor:pointer}
.check input{accent-color:var(--blue)}
.btns{display:flex;flex-direction:column;gap:8px}
button{border:1px solid var(--blue);background:var(--blue);color:#fff;border-radius:4px;
  padding:8px 10px;font:inherit;cursor:pointer;transition:background .15s}
button:hover{background:var(--blue-dark)}
button.ghost{background:#fff;color:var(--blue-dark)}
button.ghost:hover{background:var(--blue-light)}
button.danger{border-color:#e5b6b0;background:#fff;color:var(--danger)}
button.danger:hover{background:#fdf1ef}
button:disabled{opacity:.45;cursor:not-allowed}
details{margin-top:12px;border-top:1px dashed var(--blue-border);padding-top:10px}
summary{cursor:pointer;color:var(--blue-dark);font-size:12px}
details .btns{margin-top:8px}
#status{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted);padding:8px 0 0}
.dot{width:8px;height:8px;border-radius:50%;background:#9fb2c3}
.dot.run{background:var(--blue);animation:pulse 1s infinite}
@keyframes pulse{50%{opacity:.35}}
#log{background:var(--log-bg);border:1px solid var(--blue-border);border-radius:6px;
  padding:10px 12px;height:calc(100vh - 210px);min-height:320px;overflow:auto;
  font:12px/1.55 SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;
  word-break:break-all;color:#35485c}
#log .err{color:var(--danger)}
.hint{color:var(--muted);font-size:11px;margin-top:-4px}
</style>
</head>
<body>
<header><h1>ZteONU Web (python)</h1><span>中兴光猫工厂模式 · 临时/永久 telnet</span></header>
<main>
<section class="card">
<h2>连接</h2>
<label>光猫地址<input id="ip" type="text" value="192.168.1.1"></label>
<div class="row">
  <label>HTTP 端口<input id="port" type="number" value="80"></label>
  <label>telnet 端口<input id="tp" type="number" value="23"></label>
</div>
<label>超级管理员账号<input id="user" type="text" value="CMCCAdmin"></label>
<label>密码<input id="pass" type="password" value="aDm8H%MdA"></label>
<label>客户端 MAC（SendInfo 用）
  <input id="mac" type="text" placeholder="留空自动探测；走隧道/跨网段时填隧道出口网卡 MAC"></label>
<label>设备 MAC（newrand 用，re_rand 留空）
  <input id="devMac" type="text" placeholder="如 54:2b:76:8b:0b:ea；仅 newrand 握手需要"></label>
<label class="check"><input id="adapt" type="checkbox" checked>新固件适配模式（4 步流程）</label>
<div class="btns">
  <button id="btnTemp" onclick="run('temp')">① 开临时 telnet（拿临时账号）</button>
  <button id="btnSolid" class="ghost" onclick="run('solidify')">② 常驻化（原地重启 telnetd，不重启设备）</button>
  <p class="hint">② 会先重跑完整 webFac；门状态机已被占用时请用下方“用临时账号固化”，不要反复重试。</p>
  <button id="btnReboot" class="danger" onclick="run('solidify','reboot')">③ 常驻化并重启设备</button>
</div>
<details>
  <summary>门状态机拒绝时：用已有临时账号直接固化</summary>
  <label style="margin-top:8px">临时账号<input id="tmpUser" type="text" placeholder="如 Z446BqsJ"></label>
  <label>临时密码<input id="tmpPass" type="password" placeholder="如 632Fc53J"></label>
  <div class="btns"><button class="ghost" onclick="run('solidify-login')">用临时账号固化（不重跑 webFac）</button></div>
  <p class="hint">webFac 二次跑被拒（SendInfo 401 / 全 EOF）时，若上次的临时会话还活着，走这个入口。</p>
</details>
<div id="status"><span class="dot" id="dot"></span><span id="statusText">空闲</span></div>
</section>
<section class="card"><h2>日志</h2><pre id="log" aria-live="polite"></pre></section>
</main>
<script>
const $=id=>document.getElementById(id);
const logEl=$('log'),dot=$('dot'),statusText=$('statusText');
let busy=false,startedAt=0,timer=null;
function append(text){
  const atBottom=logEl.scrollTop+logEl.clientHeight>=logEl.scrollHeight-30;
  const span=document.createElement('span');span.textContent=text;
  if(/failed|panic|拒绝|error/i.test(text))span.className='err';
  logEl.appendChild(span);
  if(atBottom)logEl.scrollTop=logEl.scrollHeight;
}
function setBusy(v){
  busy=v;['btnTemp','btnSolid','btnReboot'].forEach(id=>$(id).disabled=v);
  dot.classList.toggle('run',v);
  if(v){startedAt=Date.now();clearInterval(timer);
    timer=setInterval(()=>{statusText.textContent='运行中 '+Math.floor((Date.now()-startedAt)/1000)+'s'},500);
    statusText.textContent='运行中 0s';
  }else{clearInterval(timer);statusText.textContent='空闲'}
}
const es=new EventSource('/api/logs');
es.onmessage=e=>{try{append(JSON.parse(e.data))}catch(_){append(e.data)}};
es.onerror=()=>{};
async function run(action,mode){
  if(busy)return;
  if(action==='solidify'&&mode==='reboot'&&!confirm('将重启光猫设备，业务会短暂中断。确认继续？'))return;
  const body={action,ip:$('ip').value.trim(),port:parseInt($('port').value,10)||80,
    user:$('user').value,pass:$('pass').value,telnetPort:parseInt($('tp').value,10)||23,
    mac:$('mac').value.trim(),devMac:$('devMac').value.trim(),
    adapt:$('adapt').checked,mode:mode||'restart',
    tempUser:$('tmpUser').value.trim(),tempPass:$('tmpPass').value};
  append('\n>>> '+action+(mode?' ('+mode+')':'')+' -> '+body.ip+':'+body.port+'\n');
  try{
    const res=await fetch('/api/run',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!res.ok){append('[web] 任务拒绝：'+(await res.text())+'\n');return}
    setBusy(true);
    const iv=setInterval(async()=>{
      try{const s=await fetch('/api/status');const j=await s.json();
        if(!j.running){clearInterval(iv);setBusy(false)}}
      catch(_){}
    },1000);
  }catch(err){append('[web] 请求失败：'+err+'\n')}
}
</script>
</body>
</html>'''


class _State:
    lock = threading.Lock()
    running = False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "zteonu-py/1.0"

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            body = HTML_PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/status":
            with _State.lock:
                self._json({"running": _State.running})
        elif self.path == "/api/logs":
            import queue
            q = queue.Queue(maxsize=1000)
            with _LOG_LOCK:
                _LOG_SINKS.add(q)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                while True:
                    try:
                        chunk = q.get(timeout=15)
                        self.wfile.write(b"data: " +
                                         json.dumps(chunk).encode() + b"\n\n")
                    except Exception:  # queue.Empty -> keepalive comment
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionError):
                pass
            finally:
                with _LOG_LOCK:
                    _LOG_SINKS.discard(q)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api/run":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as ex:
            self._json({"ok": False, "error": str(ex)}, 400)
            return
        req.setdefault("action", "temp")
        req.setdefault("port", 80)
        req.setdefault("telnetPort", 23)
        with _State.lock:
            if _State.running:
                self._json({"ok": False, "error": "已有任务在运行"}, 409)
                return
            _State.running = True
        threading.Thread(target=_web_task, args=(req,), daemon=True).start()
        self._json({"ok": True})

    def log_message(self, fmt, *args):
        pass  # keep the console clean; task output already goes through log()


def _web_task(req):
    try:
        opts = {
            "action": req["action"],
            "ip": req.get("ip", "192.168.1.1"),
            "port": int(req.get("port", 80)),
            "user": req.get("user", ""),
            "pass": req.get("pass", ""),
            "telnet_port": int(req.get("telnetPort", 23)),
            "mac": req.get("mac", ""),
            "dev_mac": req.get("devMac", ""),
            "adapt": bool(req.get("adapt", False)),
            "mode": req.get("mode", "restart"),
            "temp_user": req.get("tempUser", ""),
            "temp_pass": req.get("tempPass", ""),
        }
        log("[web] task started: action=%s ip=%s:%d adapt=%v mode=%s".replace(
            "%v", "%s") % (opts["action"], opts["ip"], opts["port"], opts["adapt"], opts["mode"]))
        try:
            run_task(opts)
        except Exception as ex:
            log("[web] failed: %s" % ex)
    finally:
        with _State.lock:
            _State.running = False
        log("[web] task finished")


def web_serve(listen):
    host, _, port = listen.partition(":")
    srv = ThreadingHTTPServer((host, int(port or 8088)), _Handler)
    log("[web] listening on http://%s" % listen)
    if host in ("127.0.0.1", "localhost", "::1"):
        log("[web] 仅本机可访问；需要局域网访问时去掉该参数，默认监听 0.0.0.0:8088")
    else:
        log("[web] 警告：监听 %s 且无任何鉴权，同网段任何人都能开 telnet；仅在可信网络使用" % host)
    log("[web] 提示：任务进行中请勿刷新光猫管理页面；失败 12 轮全灭时先给光猫断电重启")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("[web] stopped")


# --------------------------------------------------------------------------
# self-test - cross-checks against vectors from the live Go runs on 2026-11-11
# --------------------------------------------------------------------------
def self_test():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("  PASS " if cond else "  FAIL ") + name)
        ok = ok and bool(cond)

    for name in "ABCD":
        check("pool %s decodes to 96 bytes" % name, len(POOL_TABLE[name]) == 96)
    check("pool A == zteOnu AesKeyPoolNew head",
          POOL_TABLE["A"][:8].hex() == "8c2365d1fc324537")
    # v2 index + key vectors lifted verbatim from the live Go run logs:
    #   [sendSq] newrand branch: r=39 newrand=6 -> pool A idx=35 key=f9d7293b..
    check("v2 index vector (r=39, nr=6) -> 35", v2_index(39, 6) == 35)
    check("key vector (idx=35) -> f9d7293b",
          get_key_pool_new("A", 35)[:4].hex() == "f9d7293b")
    #   [sendSq] newrand branch: r=51 newrand=12 -> pool A idx=5 key=97e092b4..
    check("v2 index vector (r=51, nr=12) -> 5", v2_index(51, 12) == 5)
    check("key vector (idx=5) -> 97e092b4",
          get_key_pool_new("A", 5)[:4].hex() == "97e092b4")
    # boundary
    try:
        get_key_pool_new("A", SEED_MAX)
        check("seed %d valid" % SEED_MAX, True)
    except ValueError:
        check("seed %d valid" % SEED_MAX, False)
    try:
        get_key_pool_new("A", SEED_MAX + 1)
        check("seed %d rejected" % (SEED_MAX + 1), False)
    except ValueError:
        check("seed %d rejected" % (SEED_MAX + 1), True)
    # AES round trip with zero padding
    key = get_key_pool_new("A", 3)
    cmd = b"CheckLoginAuth.gch?&version61&user=CMCCAdmin&pass=aDm8H%5m"
    enc = ecb_encrypt(cmd, key)
    check("AES-ECB round trip", ecb_decrypt(enc, key) == cmd)
    # FIPS-197 AES-192 known-answer test, catching a broken pure-Python AES
    kat_key = bytes.fromhex("000102030405060708090a0b0c0d0e0f"
                            "1011121314151617")
    kat_pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    kat_ct = bytes.fromhex("dda97ca4864cdfe06eaf70a0ec0d7191")
    cipher = AES(kat_key)
    check("AES-192 FIPS-197 encrypt", cipher.encrypt_block(kat_pt) == kat_ct)
    check("AES-192 FIPS-197 decrypt", cipher.decrypt_block(kat_ct) == kat_pt)
    check("ciphertext is 16-byte aligned", len(enc) % 16 == 0)
    # hex-expand layer
    check("hex expand", binascii.hexlify(b"\x31\x41").decode() == "3141")
    # SendInfo magic payload structure: 46 bytes, decodes back to the MAC
    mac = bytes.fromhex("00e04c2e7a28")
    magic = mac_to_magic(mac)
    check("magic payload is 46 bytes", len(magic) == 46)
    bb = []
    for k in range(12):
        w = int.from_bytes(magic[4 * k:4 * k + 4], "little")
        bb.append(_power(w))
    check("magic payload round trip -> MAC", bytes(bb[:6]) == mac)
    # mode-C SendInfo: 34 LE u32 validated by the device VM (httpd 0x2d368)
    srv = bytes.fromhex("7c60db5fa0f0")
    cli = bytes.fromhex("bc241106877c")
    body = build_sendinfo_body(srv, cli)
    check("mode-C body shape", body[:21] == b"SendInfo.gch?info=34|"
          and len(body) == 21 + 34 * 4)
    vals = list(struct.unpack("<34I", body[21:]))
    check("mode-C device VM accepts payload", sendinfo_vm_accept(vals, srv, cli))
    check("mode-C VM ignores its hidden arg3", sendinfo_vm_accept(vals, srv, cli, 424242))
    # decoded vector from a real unlocked F7005MV3 session (m=11659, d=2179)
    ref = [0, 3731, 0, 12112, 4127, 8128, 3234, 7628, 4379, 9584, 3194, 4948,
           7726, 4691, 3776, 4127, 3194, 4948, 7726, 4691, 3776, 4127, 0, 7795,
           1182, 9767, 1946, 7726, 0, 7795, 1182, 9767, 1946, 7726]
    check("mode-C reference vector accepted", sendinfo_vm_accept(ref, srv, cli))
    print("self-test: " + ("ALL PASS" if ok else "FAILED"))
    return ok


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="ZTE ONU factory-mode telnet opener (Python port of zteOnu-adapt)")
    ap.add_argument("-i", "--ip", default="192.168.1.1", help="ONU ip address")
    ap.add_argument("--http-port", type=int, default=80, help="ONU http port (default 80)")
    ap.add_argument("--tp", "--telnet-port", dest="telnet_port", type=int, default=23,
                    help="ONU telnet port (default 23)")
    ap.add_argument("-u", "--user", default=None,
                    help="factory mode auth username (default: CMCCAdmin with --adapt, else telecomadmin)")
    ap.add_argument("-p", "--pass", dest="passwd", default=None,
                    help="factory mode auth password (default: aDm8H%%MdA with --adapt, else nE7jA%%5m)")
    ap.add_argument("-m", "--mac", default="",
                    help="client MAC for SendInfo (tunnel: the tunnel endpoint NIC)")
    ap.add_argument("--dev-mac", default="",
                    help="override the re_rand handshake token (6-byte block 0); newrand uses mode-A and ignores it")
    ap.add_argument("--adapt", action="store_true",
                    help="new-firmware adapt flow (v2 handshake + required SendInfo; for 2024-10+ firmware)")
    ap.add_argument("--solidify", choices=["restart", "reboot"], default=None,
                    help="write permanent telnet (root/Zte521): 'restart' = in-place telnetd "
                         "restart, 'reboot' = reboot the device")
    ap.add_argument("--temp-user", default="", help="gate-state escape: existing temp account")
    ap.add_argument("--temp-pass", default="", help="gate-state escape: its password")
    ap.add_argument("--self-test", action="store_true", help="run protocol self-tests and exit")
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("serve", help="start the web UI")
    sp.add_argument("--listen", default="0.0.0.0:8088",
                    help="host:port (default 0.0.0.0:8088, all interfaces; no auth - "
                         "only use on a trusted LAN)")
    sub.add_parser("telnet", help="try temporary telnet with default parameters")
    args = ap.parse_args()

    if len(sys.argv) == 1:
        web_serve("0.0.0.0:8088")
        return

    if args.user is None:
        args.user = "CMCCAdmin" if args.adapt else "telecomadmin"
    if args.passwd is None:
        args.passwd = "aDm8H%MdA" if args.adapt else "nE7jA%5m"

    if args.cmd == "serve":
        web_serve(args.listen)
        return
    if args.self_test:
        sys.exit(0 if self_test() else 1)

    try:
        if args.temp_user:
            opts = {"action": "solidify-login", "ip": args.ip,
                    "telnet_port": args.telnet_port, "mode": args.solidify or "restart",
                    "temp_user": args.temp_user, "temp_pass": args.temp_pass}
            run_task(opts)
            return

        opts = {"action": "solidify" if args.solidify else "temp",
                "ip": args.ip, "port": args.http_port, "user": args.user,
                "pass": args.passwd, "telnet_port": args.telnet_port, "mac": args.mac,
                "dev_mac": getattr(args, "dev_mac", ""),
                "adapt": args.adapt, "mode": args.solidify or "restart"}
        run_task(opts)
    except Exception as ex:
        if args.adapt:
            raise RuntimeError("%s\n提示：若已多次尝试，设备可能停在工厂态，请断电重启光猫并关闭所有管理页面后重试" % ex)
        raise


if __name__ == "__main__":
    main()
