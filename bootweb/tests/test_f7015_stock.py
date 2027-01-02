import sys
import unittest
from pathlib import Path
from unittest.mock import patch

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
