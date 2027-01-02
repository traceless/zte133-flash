import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "flash-script"))
import boards
import bootweb_menu as menu


class MenuGuard(unittest.TestCase):
    def test_ambiguous_stock_and_zwrt(self):
        common = {"u-boot", "others", "parameter tags"}
        for extra in ({"whole flash", "kernel1", "rootfs1"}, {"middle", "kernel", "ubi"}):
            self.assertIsNone(boards.detect(common | extra))
        self.assertEqual(boards.detect(common | {"kernel", "ubi"}), boards.F7005MV3)

    def test_identification(self):
        self.assertTrue(boards.is_f7015("ZXHN F7015MV3"))
        self.assertTrue(boards.is_f7015("zte,f7015mv3"))
        self.assertTrue(boards.is_f7015("", boards.F7015_N19.upper()))
        self.assertFalse(boards.is_f7015("F7005MV3", boards.F7005MV3.bases[0]))

    def test_renamed_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "bootweb-f7005.img"
            image.write_bytes(menu.UIMAGE_MAGIC.ljust(32, b"\0") +
                              b"bootweb-f7015mv3-ram".ljust(32, b"\0"))
            self.assertIsNone(menu._check_image(image))

    def test_probe_failure_clears_state(self):
        with patch.object(menu, "S", menu.State(probed=True, backed_up=True)), \
                patch.object(menu, "find_one", side_effect=OSError):
            with self.assertRaises(OSError):
                menu.step1()
            self.assertEqual(menu.S, menu.State())
