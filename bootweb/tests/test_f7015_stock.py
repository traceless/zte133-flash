import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "flash-script"))
import f7015_stock as stock


class StockPlan(unittest.TestCase):
    def setUp(self):
        self.orig = stock.build_env([(b"bootcmd", b"zxboot"), (b"other", b"keep")])
        self.prefix = bytearray(b"\xff" * stock.END)
        self.prefix[stock.ENV:stock.ENV + stock.BLOCK] = self.orig
        self.image = bytes(stock.BLOCK) + b"synthetic"
        patcher = patch.multiple(stock, IMAGE=stock.sha(self.image),
                                 F7015_N19=stock.sha(self.prefix[:stock.BLOCK]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_stages(self):
        live = stock.build_env(stock.split_env(self.orig)[0] + [(b"filesize", b"28f48")])
        stages = stock.plan(bytes(self.prefix), live, self.image)
        for a, b, blocks in zip(stages, stages[1:], [[38, 39], [20]]):
            pieces = range(0, len(a), stock.BLOCK)
            self.assertEqual([i // stock.BLOCK for i in pieces
                              if a[i:i+stock.BLOCK] != b[i:i+stock.BLOCK]], blocks)
        env = dict(stock.split_env(stages[2][stock.ENV:stock.ENV+stock.BLOCK])[0])
        self.assertEqual(env[b"other"], b"keep")
        self.assertEqual(env[b"filesize"], b"28f48")
        self.assertIn(b" 0x1700000 ", env[b"bootcmd"])
        self.assertTrue(env[b"bootcmd"].endswith(b"; zxboot"))
        self.assertNotIn(b"erase ", stock.script(stages))
        self.assertNotIn(b"mtdrw write ", stock.script(stages))
        self.assertLess(stock.script(stages, True).index(b"SLOT_OK"),
                        stock.script(stages, True).index(b"erase /dev/mtd0 0x280000"))

    def test_packaged_writer(self):
        import struct
        import zlib
        image = stock.WRITER_PATH.read_bytes()
        self.assertEqual(stock.sha(image), stock.WRITER)
        self.assertEqual(stock.WRITER_PATH.with_name("SHA256SUMS").read_text().split()[0], stock.WRITER)
        self.assertLessEqual(len(image), stock.END - stock.SLOT)
        fields = struct.unpack(">7I4B32s", image[:64])
        self.assertEqual(fields[0], 0x27051956)
        self.assertEqual(fields[1], zlib.crc32(image[:4] + bytes(4) + image[8:64]))
        self.assertEqual(fields[3:7], (len(image)-64, 0x93000000, 0x93000000, zlib.crc32(image[64:])))
        self.assertEqual(fields[7:11], (17, 22, 1, 0))
        self.assertEqual(fields[-1].rstrip(bytes(1)), b"bootweb-f7015mv3-write")
        stages = stock.plan(bytes(self.prefix), self.orig, image)
        self.assertEqual(stages[2][stock.SLOT:], image.ljust(2*stock.BLOCK, b"\xff"))

    def test_installer_requires_explicit_option_and_confirmation(self):
        stages = stock.plan(bytes(self.prefix), self.orig, stock.WRITER_PATH.read_bytes())
        for options, answer, writes in (([], "INSTALL F7015MV3 N19", False),
                                        (["--install-experimental"], "", False),
                                        (["--install-experimental"], "INSTALL F7015MV3 N19", True)):
            connection = MagicMock()
            connection.s.getsockname.return_value = ("192.168.1.100", 12345)
            with self.subTest(options=options, answer=answer), \
                    patch.object(sys, "argv", ["stock", "backup", "hash", *options]), \
                    patch("bootweb_mtdrw.Telnet", return_value=connection), \
                    patch("getpass.getpass", return_value="test"), \
                    patch("builtins.input", return_value=answer), patch("builtins.print"), \
                    patch.object(stock, "probe", return_value=stages), \
                    patch.object(stock, "stage") as stage:
                stock.main()
                self.assertEqual([call.kwargs.get("write", False) for call in stage.call_args_list],
                                 [False, True] if writes else [False])
                connection.close.assert_called_once()

    def test_reject(self):
        changed = stock.build_env([(b"bootcmd", b"zxboot"), (b"other", b"changed")])
        for live, image in [(self.orig, b"bad"), (changed, self.image),
                            (self.orig[:-1], self.image), (bytes(stock.BLOCK), self.image)]:
            with self.assertRaises(ValueError):
                stock.plan(bytes(self.prefix), live, image)
        for idx in (0, stock.SLOT):
            prefix = self.prefix.copy()
            prefix[idx] = 0
            with self.assertRaises(ValueError):
                stock.plan(bytes(prefix), self.orig, self.image)
