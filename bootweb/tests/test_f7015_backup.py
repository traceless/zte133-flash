import hashlib
import http.client
import re
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "flash-script"))
import stock_backup as backup
import f7015_stock as stock
import bootweb_menu


class FakeStock:
    def __init__(self):
        self.s = MagicMock()
        self.s.getsockname.return_value = (backup.LAN[0], 12345)
        self.s.getpeername.return_value = (backup.LAN[1], 23)
        self.corrupt = False
        self.offsets = []
        self.ecc = "0"

    def run(self, command, timeout=60):
        if command.startswith("dd if="):
            return backup.F7015_N19 + "  -"
        if command.startswith("df "):
            return "1"
        if command.startswith("umask "):
            return "OK"
        if command.startswith("rm -f "):
            return ""
        if "curl " in command:
            start, count = map(int, re.search(r"skip=(\d+) count=(\d+)", command).groups())
            self.offsets.append(start)
            data = bytes([start % 256]) * (count * 131072)
            url = urlsplit(re.search(r"http://\S+", command).group())
            with closing(http.client.HTTPConnection(url.hostname, url.port, timeout=5)) as conn:
                conn.request("PUT", url.path, data)
                response = conn.getresponse()
                if response.status != 204:
                    raise ValueError("HTTP failure")
            h = hashlib.sha256(data).hexdigest()
            return ("bad" if self.corrupt else h) + "  part\nSENT"
        return {
            "uname -n": "F7015MV3", "uname -m": "aarch64", "id -u": "0",
            "cat /proc/mtd": 'mtd0: 10000000 00020000 "whole flash"',
            "cat /sys/class/mtd/mtd0/writesize": "2048",
            "cat /sys/class/mtd/mtd0/bad_blocks": "0",
            "cat /sys/class/mtd/mtd0/ecc_failures": self.ecc,
        }[command]


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        change = patch.multiple(backup, TOTAL=2*backup.CHUNK,
                                F7015_N19=hashlib.sha256(bytes(131072)).hexdigest(),
                                LAN=("127.0.0.1", "127.0.0.1"))
        change.start()
        self.addCleanup(change.stop)
        self.t = FakeStock()

    def test_loopback(self):
        path, h = backup.backup(self.t, self.root)
        self.assertEqual(self.t.offsets, [0, 32])
        self.assertEqual(path.read_bytes(), bytes(backup.CHUNK) + bytes([32])*backup.CHUNK)
        self.assertEqual(h, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual((path.parent / "SHA256SUMS").read_text(), h + "  flash.bin\n")

    def test_bad_transfer(self):
        self.t.corrupt = True
        with self.assertRaisesRegex(ValueError, "分块"):
            backup.backup(self.t, self.root)
        self.assertFalse(list(self.root.rglob("flash.bin")))
        self.assertFalse(list(self.root.rglob("SHA256SUMS")))

    def test_interrupted(self):
        with patch.object(backup, "receive", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            backup.backup(self.t, self.root)
        self.assertFalse(list(self.root.rglob("flash.bin")))

    def test_wrong_fingerprint(self):
        run = self.t.run
        self.t.run = lambda c: "bad" if c.startswith("dd ") else run(c)
        with self.assertRaisesRegex(ValueError, "指纹"):
            backup.backup(self.t, self.root)
        self.assertFalse(self.t.offsets)

    def test_ecc(self):
        self.t.ecc = "1"
        with self.assertRaisesRegex(ValueError, "ecc_failures"):
            backup.backup(self.t, self.root)
        self.assertFalse(self.t.offsets)

    def test_board_menu(self):
        with patch("builtins.input", return_value=str(len(bootweb_menu.BOARDS)+1)), \
                patch.object(stock, "menu") as menu, patch("builtins.print"):
            bootweb_menu.menu()
            menu.assert_called_once()

    def test_failed_backup_never_probes_or_writes(self):
        t = MagicMock()
        t.s.getsockname.return_value = ("192.168.1.100", 1)
        with patch("builtins.input", side_effect=["3", str(self.root)]), patch("builtins.print"), \
                patch("bootweb_mtdrw.Telnet", return_value=t), patch("getpass.getpass", return_value="x"), \
                patch.object(backup, "backup", side_effect=ValueError("checksum")), \
                patch.object(stock, "probe") as probe, patch.object(stock, "stage") as stage:
            with self.assertRaises(SystemExit):
                stock.menu()
            probe.assert_not_called()
            stage.assert_not_called()
            t.close.assert_called_once()

    def test_choices(self):
        stages = (b"", b"", bytes(stock.SLOT) + stock.WRITER_PATH.read_bytes().ljust(
            stock.END-stock.SLOT, b"\xff"))
        for choice, answer, writes in (("1", "", []), ("2", "", [False]),
                                       ("3", "", [False]), ("3", "INSTALL F7015MV3 N19", [False, True])):
            t = MagicMock()
            t.s.getsockname.return_value = ("192.168.1.100", 1)
            with self.subTest(choice=choice, answer=answer), patch("builtins.print"), \
                    patch("builtins.input", side_effect=[choice, str(self.root), answer]), \
                    patch("bootweb_mtdrw.Telnet", return_value=t), patch("getpass.getpass", return_value="x"), \
                    patch.object(backup, "backup", return_value=(self.root / "flash.bin", "digest")) as save, \
                    patch.object(stock, "probe", return_value=stages) as probe, patch.object(stock, "stage") as stage:
                stock.menu()
                save.assert_called_once()
                self.assertEqual(probe.call_count, len(writes))
                self.assertEqual([c.kwargs.get("write", False) for c in stage.call_args_list], writes)
                t.close.assert_called_once()


class F7005BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = bootweb_menu.State(kind="stock", probed=True, writable=True)
        for cm in (patch.multiple(bootweb_menu, BOARD=backup.F7005MV3, CONN="telnet",
                                  BACK=self.root, S=self.state),
                   patch("builtins.input", return_value=str(self.root)), patch("builtins.print")):
            cm.start()
            self.addCleanup(cm.stop)

    def test_profiles_and_cross_model_rejection(self):
        t = FakeStock()
        original = t.run
        for fp in backup.F7005MV3.bases:
            t.run = lambda cmd: "F7005MV3" if cmd == "uname -n" else (
                fp + "  -" if cmd.startswith("dd ") else original(cmd))
            self.assertEqual(backup.identify(t, "F7005MV3"), fp)
            with self.assertRaises(ValueError):
                backup.identify(t, "F7015MV3")
        t.run = lambda cmd: "F7005MV3" if cmd == "uname -n" else original(cmd)
        with self.assertRaisesRegex(ValueError, "指纹"):
            backup.identify(t, "F7005MV3")

    def test_step2(self):
        env = stock.build_env([(b"bootcmd", b"zxboot")])
        data = bytes(stock.ENV) + env + bytes(0x300000-stock.ENV-len(env))
        full = self.root / "flash.bin"
        full.write_bytes(data)
        with patch.object(bootweb_menu, "Device") as device, \
                patch.object(backup, "backup", return_value=(full, "digest")) as save, \
                patch.object(bootweb_menu, "read_env_block", return_value=(env, [], "<")), \
                patch.object(bootweb_menu, "require_whole", return_value={"dev": "/dev/mtd0"}), \
                patch.object(bootweb_menu, "read_md5", return_value=bootweb_menu.md5(full)):
            bootweb_menu.step2()
            save.assert_called_once_with(device.return_value.t, str(self.root), "F7005MV3")
            self.assertTrue(self.state.backed_up)
            full.write_bytes(bytes(len(data)))
            with self.assertRaisesRegex(RuntimeError, "环境块"):
                bootweb_menu.step2()
            self.assertFalse(self.state.backed_up)
            save.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                bootweb_menu.step2()
            self.assertFalse(self.state.backed_up)
            device.reset_mock()
            bootweb_menu.step3()
            bootweb_menu.step4()
            device.assert_not_called()

    def test_ssh_not_stock(self):
        for kind in ("openwrt5", "openwrt6"):
            self.state.kind = kind
            self.assertFalse(bootweb_menu.stock_f7005())
