"""Exercise the exact freestanding C HTTP server with memory-only streams/NAND.

This is NOT the Python demo server. No socket, device, UART or OS NIC is opened.
The service DLL is explicitly marked as a synthetic-base test build.
"""
import ctypes as C
import hashlib
import json
from pathlib import Path
import struct
import sys
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from host.platform import ACCEPT, CLOSE, INIT, LISTEN, NOW, POLL, RECV, SEND, Platform
from host.core import ERASE, WRITE, LAYOUTS
from host.simulator import SparseNand
from fixtures import meta, squashfs, fit, fdt_f7005, fdt_f7015mv3, F7005_PREFIX, nand_seed, nand_seed_g7716, sys_parts_f7005, system

SELF_SLOT, SELF_SIZE = 0x4C0000, 0x40000


def self_image(payload=b"bootweb-self-test" * 64, name=b"bootweb-f7005"):
    head = struct.pack(">IIIIIIIBBBB32s", 0x27051956, 0, 0, len(payload),
                       0x93000000, 0x93000000, zlib.crc32(payload), 0x11, 0x16, 0x01, 0x00,
                       name.ljust(32, b"\x00"))
    return head[:4] + struct.pack(">I", zlib.crc32(head)) + head[8:] + payload


class MemoryHTTP:
    def __init__(self, lib, *, capabilities=0, self_slot=False, layout="f7005", boot=None):
        self.lib = lib
        self.layout = layout
        if boot is None:
            boot = nand_seed_g7716() if layout == "g7716" else nand_seed()
        self.nand = SparseNand(boot, capabilities=capabilities,
                               progress=self.progress, layout=layout)
        self.upload = C.create_string_buffer(2 * 1024**2)
        self.scratch = C.create_string_buffer(0x20000)
        self.ramboot = C.create_string_buffer(0x10000)
        self.token = "a" * 64
        self.queue, self.responses, self.errors = [], [], []
        self.active = None
        self.stopped = False
        self.clock = self.polls = self.requests = self.reboots = 0
        self.on_close = lambda response: None
        self.on_progress = lambda phase, done, total: None
        self.callbacks = (LISTEN(self.listen), ACCEPT(self.accept), RECV(self.recv), SEND(self.send),
                          CLOSE(self.close), POLL(self.poll), NOW(lambda ctx: self.clock),
                          INIT(self.reboot))
        if self_slot:
            self.nand.self_slot = (SELF_SLOT, SELF_SIZE)
            port = (SELF_SLOT, SELF_SIZE, self.nand.callbacks[2], self.nand.callbacks[3])
        else:
            port = (0, 0, ERASE(0), WRITE(0))
        self.platform = Platform(self.nand.port, None, C.addressof(self.upload), len(self.upload),
                                 C.addressof(self.scratch), len(self.scratch), self.token.encode(),
                                 LAYOUTS[layout], *self.callbacks, *port, INIT(self.stop),
                                 C.addressof(self.ramboot), len(self.ramboot))

    def add(self, method, path, body=b"", *, declared=None, host="192.168.9.1", origin=None,
            token=None, disconnect_reply=False):
        if isinstance(body, str):
            body = body.encode()
        headers = f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n"
        if origin is not None:
            headers += f"Origin: {origin}\r\n"
        if method == "POST":
            headers += (f"Content-Length: {len(body) if declared is None else declared}\r\n"
                        f"X-Bootweb-Token: {self.token if token is None else token}\r\n")
        self.queue.append({"request": headers.encode() + b"\r\n" + body,
                           "method": method, "path": path, "read": 0, "reply": bytearray(),
                           "disconnect_reply": disconnect_reply})

    def listen(self, ctx, address, port):
        if (address, port) != (0xc0a80901, 80):
            self.errors.append("incorrect recovery address")
            return -1
        return 0

    def accept(self, ctx):
        if not self.queue:
            return 0
        if self.active:
            self.errors.append("overlapping HTTP request")
            return -1
        self.requests += 1
        self.active = self.queue.pop(0)
        self.active["fd"] = self.requests
        return self.requests

    def recv(self, ctx, fd, dest, size, timeout):
        if not self.active or fd != self.active["fd"]:
            self.errors.append("receive on wrong stream")
            return -1
        at, data = self.active["read"], self.active["request"]
        take = min(size, len(data) - at, 997)  # deliberately fragmented bodies
        if take:
            C.memmove(dest, data[at:at + take], take)
            self.active["read"] += take
        return take

    def send(self, ctx, fd, source, size):
        if not self.active or fd != self.active["fd"]:
            self.errors.append("send on wrong stream")
            return -1
        if self.active["disconnect_reply"]:
            return -1
        take = min(size, 131)  # server must handle partial sends
        self.active["reply"] += C.string_at(source, take)
        return take

    def close(self, ctx, fd):
        try:
            response, self.active = self.active, None
            if not response or response["fd"] != fd:
                raise ValueError("close on wrong stream")
            raw = bytes(response["reply"])
            if raw:
                header, body = raw.split(b"\r\n\r\n", 1)
                response["status"] = int(header.split(b" ", 2)[1])
                fields = dict(line.split(b": ", 1) for line in header.split(b"\r\n")[1:])
                if int(fields[b"Content-Length"]) != len(body):
                    raise ValueError("incorrect response Content-Length")
                response["body"] = (json.loads(body) if b"application/json" in fields[b"Content-Type"] else body)
                response["headers"] = fields
            self.responses.append(response)
            self.on_close(response)
        except Exception as error:
            self.errors.append(str(error))
            self.stopped = True

    def poll(self, ctx):
        self.polls += 1
        if self.polls % 32 == 0:
            self.clock += 1

    def progress(self, phase, done, total):
        self.on_progress(phase, done, total)

    def reboot(self, ctx):
        self.reboots += 1
        self.stopped = True
        return 0

    def stop(self, ctx):
        # Checked between tasks, not inside erase/write/readback.
        return int(self.stopped or not self.queue)

    def run(self):
        rc = self.lib.bw_serve(C.byref(self.platform))
        if self.errors or self.nand.errors:
            raise AssertionError(self.errors + self.nand.errors)
        return rc


class NativeServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        suffix = ".dll" if sys.platform == "win32" else ".so"
        path = ROOT / ".build" / ("bootweb-service-test" + suffix)
        if not path.is_file():
            raise unittest.SkipTest("build with --test-service to exercise the C HTTP server")
        cls.lib = C.CDLL(str(path))
        cls.lib.bw_test_build.restype = C.c_int
        if cls.lib.bw_test_build() != 1:
            raise RuntimeError("refusing a non-synthetic native service test library")
        cls.lib.bw_serve.argtypes, cls.lib.bw_serve.restype = [C.POINTER(Platform)], C.c_int

    def test_page_locked_upload_origin_and_truncated_body(self):
        transport = MemoryHTTP(self.lib)
        data = system()
        transport.add("GET", "/")
        transport.add("GET", "/api/state", host="evil.invalid")
        transport.add("GET", "/api/state", origin="http://evil.invalid")
        transport.add("POST", "/api/upload", data, token="b" * 64)
        transport.add("POST", "/api/upload", data[:1024], declared=len(data))
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/cancel")
        transport.add("POST", "/api/upload", data)
        digest = hashlib.sha256(data).hexdigest()
        transport.add("POST", "/api/confirm", "2\n" + digest + "\n")
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        responses = transport.responses
        self.assertEqual(responses[0]["body"], (ROOT / "web/index.html").read_bytes())
        self.assertIn(b"frame-ancestors 'none'", responses[0]["headers"][b"Content-Security-Policy"])
        self.assertEqual(responses[1]["status"], 200)
        self.assertEqual(responses[2]["status"], 200)
        self.assertEqual(responses[3]["status"], 409)
        self.assertEqual(responses[5]["body"]["state"], "failed")
        self.assertIn("truncated", responses[5]["body"]["error"])
        self.assertEqual(responses[7]["body"]["state"], "ready")
        self.assertFalse(responses[7]["body"]["can_confirm"])
        self.assertEqual(responses[8]["status"], 409)
        self.assertEqual(responses[9]["body"]["state"], "ready")
        self.assertEqual(transport.nand.events, [])
        # A RAM-trial return must remove the callback to the server's old stack.
        before = transport.polls
        self.lib.bw_sha256.argtypes = [C.c_void_p, C.c_size_t, C.c_void_p]
        self.lib.bw_sha256.restype = None
        self.lib.bw_sha256(bytes(65536), 65536, C.create_string_buffer(65))
        self.assertEqual(transport.polls, before)

    def test_confirm_disconnect_writes_once_and_rejects_busy_mutation(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        data = system()
        confirm = "1\n" + hashlib.sha256(data).hexdigest() + "\n"
        transport.add("POST", "/api/upload", data)
        transport.add("POST", "/api/confirm", confirm, disconnect_reply=True)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/reboot")
        transport.add("POST", "/api/confirm", confirm)

        def progress(phase, done, total):
            if phase == "complete":
                transport.add("GET", "/api/state")

        def closed(response):
            state = response.get("body", {})
            if response["path"] == "/api/state" and state.get("phase") == "complete":
                if state["state"] == "writing":
                    transport.add("GET", "/api/state")
                elif state["state"] == "success":
                    transport.add("POST", "/api/confirm", confirm)
                    transport.add("POST", "/api/cancel")

        transport.on_progress, transport.on_close = progress, closed
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.reboots, 0)
        replies = transport.responses
        self.assertEqual(replies[2]["body"]["state"], "writing")
        self.assertFalse(replies[2]["body"]["can_reboot"])
        self.assertEqual([item["status"] for item in replies[3:5]], [409, 409])
        self.assertEqual(replies[-3]["body"]["state"], "success")
        self.assertEqual(replies[-2]["status"], 202)  # idempotent confirm, no replay
        self.assertEqual(replies[-1]["status"], 409)
        # A complete system operation erases each good target block ONCE.
        erases = [off for op, off in transport.nand.events if op == "erase"]
        self.assertEqual(len(erases), len(set(erases)))
        self.assertEqual(len(erases), (0xe900000 + 0x1000000) // 0x20000)

    def test_reboot_is_accepted_only_with_write_attach_when_idle(self):
        transport = MemoryHTTP(self.lib, capabilities=0x07)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/reboot")
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.errors, [])
        self.assertTrue(transport.responses[0]["body"]["can_reboot"])
        self.assertEqual(transport.responses[1]["status"], 202)
        self.assertEqual(transport.reboots, 1)
        # A read-only attach (no RAM/ECC/backup gates) must not offer reboot.
        transport = MemoryHTTP(self.lib, capabilities=0)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/reboot")
        self.assertEqual(transport.run(), 0)
        self.assertFalse(transport.responses[0]["body"]["can_reboot"])
        self.assertEqual(transport.responses[1]["status"], 409)
        self.assertEqual(transport.reboots, 0)

    def test_self_update_is_reported_and_gated_without_slot_hooks(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/self", b"\x27\x05\x19\x56" + b"\x00" * 60)
        self.assertEqual(transport.run(), 0)
        self.assertFalse(transport.responses[0]["body"]["self_supported"])
        self.assertFalse(transport.responses[0]["body"]["self_ready"])
        self.assertEqual(transport.responses[1]["status"], 409)
        self.assertIn("not available", transport.responses[1]["body"]["error"])

    def test_staged_self_image_is_revalidated_before_apply(self):
        # The staging buffer can be overwritten between the check and apply,
        # so apply must verify the bytes it is about to write.
        transport = MemoryHTTP(self.lib, capabilities=0xff, self_slot=True)
        image = self_image()

        def corrupt(response):
            # The staging buffer is not owned by the server between requests:
            # overwrite it after the upload reply, before apply runs.
            if response["path"] == "/api/self":
                C.memmove(transport.upload, b"\x00" * 4, 4)

        transport.on_close = corrupt
        transport.add("POST", "/api/self", image)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/self/apply")
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        replies = transport.responses
        self.assertTrue(replies[1]["body"]["self_supported"])
        self.assertTrue(replies[1]["body"]["self_ready"])
        self.assertEqual(replies[1]["body"]["self_name"], "bootweb-f7005")
        self.assertEqual(replies[1]["body"]["self_sha256"], hashlib.sha256(image).hexdigest())
        self.assertEqual(replies[2]["status"], 409)
        self.assertIn("uImage", replies[2]["body"]["error"])
        self.assertFalse(replies[3]["body"]["self_ready"])
        self.assertEqual(transport.nand.events, [])

    def test_firmware_upload_drops_the_staged_self_image(self):
        # Both uploads share one buffer, so starting a firmware upload must
        # stop advertising the bootweb image that was staged before it.
        transport = MemoryHTTP(self.lib, capabilities=0xff, self_slot=True)
        transport.add("POST", "/api/self", self_image())
        transport.add("POST", "/api/upload", system())
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/self/apply")
        self.assertEqual(transport.run(), 0)
        replies = transport.responses
        self.assertFalse(replies[2]["body"]["self_ready"])
        self.assertNotIn("self_sha256", replies[2]["body"])
        self.assertEqual(replies[3]["status"], 409)
        self.assertIn("no bootweb image staged", replies[3]["body"]["error"])
        self.assertEqual(transport.nand.events, [])

    def test_self_name_is_escaped_in_state_json(self):
        # The uImage name is a raw 32-byte field; quotes must not break JSON.
        transport = MemoryHTTP(self.lib, capabilities=0xff, self_slot=True)
        name = b'bootweb-f7005"\\x'
        transport.add("POST", "/api/self", self_image(name=name))
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[1]["body"]["self_name"], name.decode())

    def test_bootweb_backup_returns_the_slot_without_the_erased_tail(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff, self_slot=True)
        image = self_image(payload=b"bootweb backup " * 100)
        transport.nand.place(SELF_SLOT, image)
        transport.add("GET", "/api/bootweb")
        self.assertEqual(transport.run(), 0)
        response = transport.responses[0]
        self.assertEqual(response["status"], 200)
        self.assertEqual(response["headers"][b"Content-Disposition"],
                         b'attachment; filename="bootweb.img"')
        self.assertEqual(response["body"], image)
        # Reading the slot is not a NAND mutation.
        self.assertEqual(transport.nand.events, [])

    def test_bootweb_backup_of_an_erased_slot_is_empty(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff, self_slot=True)
        transport.add("GET", "/api/bootweb")
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[0]["status"], 200)
        self.assertEqual(transport.responses[0]["body"], b"")

    def test_bootweb_backup_requires_the_slot_hooks(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        transport.add("GET", "/api/bootweb")
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[0]["status"], 409)
        self.assertIn("not available", transport.responses[0]["body"]["error"])

    def test_ramboot_stages_fit_and_returns_to_uboot(self):
        # /api/ramboot writes only to the staging buffer and stops the service,
        # so U-Boot can run `bootm 0x88000000`; no NAND operation is allowed.
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        fit = struct.pack(">II", 0xD00DFEED, 0x100) + b"\0" * (0x100 - 8)
        transport.add("POST", "/api/ramboot", fit)
        self.assertEqual(transport.run(), 0)
        reply = transport.responses[0]
        self.assertEqual(reply["status"], 200)
        self.assertTrue(reply["body"]["ramboot"])
        # hexword serializes a uint32_t, even with a 64-bit host pointer.
        self.assertEqual(reply["body"]["addr"], "0x%08x" % (C.addressof(transport.ramboot) & 0xffffffff))
        self.assertEqual(reply["body"]["bytes"], 0x100)
        self.assertEqual(reply["body"]["sha256"], hashlib.sha256(fit).hexdigest())
        self.assertEqual(transport.ramboot.raw[:0x100], fit)
        self.assertEqual(transport.nand.events, [])

    def test_ramboot_rejects_bad_magic_and_keeps_serving(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        transport.add("POST", "/api/ramboot", b"not-a-fit" + b"\0" * 64)
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[0]["status"], 409)
        self.assertIn("bad magic", transport.responses[0]["body"]["error"])
        self.assertEqual(transport.ramboot.raw[:8], b"\0" * 8)
        self.assertEqual(transport.responses[1]["status"], 200)

    def n19(self, *, caps=0x1ff, command=None, damaged=False):
        sys.path.insert(0, str(ROOT.parent / "flash-script"))
        try:
            from f7015_stock import BOOTCMD
        finally:
            sys.path.pop(0)
        t = MemoryHTTP(self.lib, layout="f7015mv3", boot=b"M" * 0x200000, capabilities=caps)
        body = (b"bootcmd=" + (command or BOOTCMD) + bytes(2)).ljust(0x20000 - 4, bytes(1))
        t.nand.place(0x280000, struct.pack("<I", zlib.crc32(body) ^ int(damaged)) + body)
        return t

    @staticmethod
    def n19_package(root=None):
        board = "zte_f7015mv3"
        return system({"CONTROL": b"BOARD=zte_f7015mv3\n", "kernel": fit(dtb=fdt_f7015mv3()),
                       "root": root or squashfs()}, prefix="sysupgrade-" + board,
                      metadata=meta(board=board, devices=("zte,f7015mv3", "zte,zxhn-f7015mv3")))

    def test_n19_direct_flash(self):
        t = self.n19()
        data = self.n19_package()
        confirm = "1\n" + hashlib.sha256(data).hexdigest() + "\n"
        t.add("POST", "/api/upload", data)
        t.add("POST", "/api/confirm", confirm)
        def progress(phase, done, total):
            if phase == "complete":
                t.add("GET", "/api/state")
        def closed(response):
            body = response.get("body", {})
            if response["path"] == "/api/state":
                if body["state"] == "writing":
                    t.add("GET", "/api/state")
                elif body["state"] == "success":
                    t.add("POST", "/api/reboot")
        t.on_progress, t.on_close = progress, closed
        self.assertEqual(t.run(), 0)
        ready = t.responses[0]["body"]
        self.assertTrue(ready["write_capable"] and ready["can_confirm"])
        self.assertFalse(ready["self_supported"])
        self.assertEqual(t.responses[-2]["body"]["state"], "success")
        self.assertEqual(t.reboots, 1)
        self.assertEqual(t.nand.read(39 << 20, 4), b"UBI#")
        self.assertEqual(t.nand.read(23 << 20, 4), bytes.fromhex("d00dfeed"))
        self.assertTrue(all(23 << 20 <= off < 255 << 20 for _, off in t.nand.events))

    def test_n19_requires_installed_env_and_both_write_caps(self):
        data = self.n19_package()
        for kwargs in (dict(caps=0xff), dict(caps=0x17f), dict(command=b"zxboot"),
                       dict(damaged=True), dict(command=b"zxboot\0bootcmd=zxboot")):
            with self.subTest(**kwargs):
                t = self.n19(**kwargs)
                t.add("POST", "/api/upload", data)
                t.add("POST", "/api/confirm", "1\n" + hashlib.sha256(data).hexdigest() + "\n")
                self.assertEqual(t.run(), 0)
                self.assertFalse(t.responses[0]["body"]["can_confirm"])
                self.assertFalse(t.responses[0]["body"]["write_capable"])
                self.assertEqual(t.responses[1]["status"], 409)
                self.assertFalse(t.nand.events)

    def test_n19_invalid_package_never_erases(self):
        for data in (system(), self.n19_package(b"hsqs"), self.n19_package(squashfs()[:-1]),
                     self.n19_package(b"UBI#" + bytes(131068))):
            t = self.n19()
            t.add("POST", "/api/upload", data)
            self.assertEqual(t.run(), 0)
            self.assertNotEqual(t.responses[0]["body"].get("state"), "ready")
            self.assertFalse(t.nand.events)

    def test_f7015mv3_ramboot(self):
        transport = MemoryHTTP(self.lib, layout="f7015mv3", boot=b"M" * 0x200000)
        image = fit(dtb=fdt_f7015mv3())
        transport.add("POST", "/api/ramboot", image)
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[0]["status"], 200)
        self.assertEqual(transport.ramboot.raw[:len(image)], image)
        self.assertFalse(transport.nand.events)

    def test_f7015mv3_read_only_probe(self):
        transport = MemoryHTTP(self.lib, layout="f7015mv3", boot=b"M" * 0x200000)
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        state = transport.responses[0]["body"]
        self.assertEqual(state["board"], "zte_f7015mv3")
        self.assertEqual(state["layout"], "f7015mv3")
        self.assertTrue(state["fingerprint_known"])
        self.assertFalse(state["can_confirm"])
        self.assertFalse(state["self_supported"])
        wrong = MemoryHTTP(self.lib, layout="f7015mv3", boot=b"M" * 0x200000)
        wrong.add("POST", "/api/ramboot", fit(dtb=fdt_f7005()))
        self.assertEqual(wrong.run(), 0)
        self.assertEqual(wrong.responses[0]["status"], 409)
        self.assertEqual(wrong.ramboot.raw[:8], bytes(8))
        other = MemoryHTTP(self.lib, layout="f7015mv3", boot=nand_seed())
        other.add("GET", "/api/state")
        self.assertNotEqual(other.run(), 0)
        self.assertFalse(other.responses)

    def test_g7716_installer_exposes_only_the_bootweb_slot(self):
        # Layout 2 keeps every stock partition read-only: the state drops the
        # firmware flag, /api/upload refuses the body, and the only NAND
        # mutation is the 0x4C0000..0x500000 bootweb slot.
        transport = MemoryHTTP(self.lib, capabilities=0x27, self_slot=True, layout="g7716")
        image = self_image(name=b"bootweb-g7716")
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/upload", system())
        transport.add("POST", "/api/self", image)
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/self/apply")
        transport.add("GET", "/api/state")
        self.assertEqual(transport.run(), 0)
        replies = transport.responses
        self.assertEqual(replies[0]["body"]["model"], "G7716V6")
        self.assertEqual(replies[0]["body"]["layout"], "g7716")
        self.assertFalse(replies[0]["body"]["firmware_flashing"])
        self.assertEqual(replies[1]["status"], 409)
        self.assertIn("firmware flashing is not enabled", replies[1]["body"]["error"])
        self.assertTrue(replies[2]["body"]["self_ready"])
        self.assertTrue(replies[3]["body"]["self_ready"])
        self.assertEqual(replies[4]["status"], 200)
        self.assertEqual(replies[4]["body"]["self"], "installed")
        self.assertFalse(replies[5]["body"]["self_ready"])
        mutated = [off for op, off in transport.nand.events if op in ("erase", "write")]
        self.assertTrue(mutated)
        self.assertTrue(all(SELF_SLOT <= off < SELF_SLOT + SELF_SIZE for off in mutated))

    def test_layout_targets_and_env_are_f7005(self):
        transport = MemoryHTTP(self.lib, capabilities=0xff)
        data = system(sys_parts_f7005(), prefix=F7005_PREFIX)
        confirm = "1\n" + hashlib.sha256(data).hexdigest() + "\n"
        transport.add("GET", "/api/state")
        transport.add("POST", "/api/upload", data)
        transport.add("POST", "/api/confirm", confirm)

        def progress(phase, done, total):
            if phase == "complete":
                transport.add("GET", "/api/state")

        def closed(response):
            body = response.get("body", {})
            if response["path"] == "/api/state" and body.get("phase") == "complete":
                if body.get("state") == "writing":
                    transport.add("GET", "/api/state")

        transport.on_progress, transport.on_close = progress, closed
        self.assertEqual(transport.run(), 0)
        self.assertEqual(transport.responses[0]["body"]["board"], "zte_f7005mv3")
        self.assertEqual(transport.responses[0]["body"]["model"], "F7005MV3")
        env = transport.responses[0]["body"]["env"]
        self.assertTrue(env["known"])          # read at 0x280000, not 0x180000
        self.assertTrue(env["needs_repair"])   # the test NAND leaves env erased
        self.assertEqual(transport.responses[-1]["body"]["state"], "success")
        erases = [off for op, off in transport.nand.events if op == "erase"]
        self.assertEqual(len(erases), (0xe900000 + 0x1000000) // 0x20000)
        self.assertGreaterEqual(min(erases), 0x700000)
        self.assertNotIn(0x4C0000, erases)
        self.assertIn(0x1700000, erases)
        self.assertEqual(transport.nand.read(0x1700000, 4), b"UBI#")
        self.assertEqual(transport.nand.read(0, 0x200000), nand_seed())

    def test_missing_scratch_never_listens_and_unknown_base_only_warns(self):
        transport = MemoryHTTP(self.lib)
        transport.add("GET", "/api/state")
        transport.platform.scratch = None
        self.assertEqual(transport.run(), -1)
        self.assertEqual(transport.responses, [])
        transport.platform.scratch = C.addressof(transport.scratch)
        # F7005 keeps serving on an unknown fingerprint; the page warns instead.
        transport.nand.blocks[0][0] ^= 1
        self.assertEqual(transport.run(), 0)
        self.assertFalse(transport.responses[0]["body"]["fingerprint_known"])
        self.assertEqual(transport.nand.events, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
