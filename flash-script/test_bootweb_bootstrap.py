import hashlib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import boards
import bootweb_menu as menu
from bootweb_mtdrw import mtd_writable, mtd_writesize, write_partition


class BootstrapTests(unittest.TestCase):
    def test_detects_stock_f7005_and_sg350h(self):
        self.assertIs(boards.detect(("whole flash", "u-boot", "others", "kernel1")),
                      boards.F7005MV3)
        self.assertIs(boards.detect(("u-boot", "others", "kernel", "ubi")),
                      boards.F7005MV3)
        self.assertIs(boards.detect(("boot", "others", "kernel1", "ubiconcat0")),
                      boards.SG350H)

    def test_write_flag_uses_sysfs_without_mtdrw(self):
        terminal = Mock()
        for flags, writable in (("0x400", True), ("0x0", False)):
            with self.subTest(flags=flags):
                terminal.reset_mock()
                terminal.run.return_value = flags
                self.assertIs(mtd_writable(terminal, "/dev/mtd0"), writable)
                terminal.run.assert_called_once_with("cat /sys/class/mtd/mtd0/flags 2>/dev/null", 20)

    def test_mtdrw_info_fallback_and_missing_geometry(self):
        terminal = Mock()
        terminal.run.side_effect = ["", "flags=0x400 writesize=0x800"]
        self.assertTrue(mtd_writable(terminal, "/dev/mtd0"))
        terminal.run.side_effect = ["", "flags=0x400 writesize=0x800"]
        self.assertEqual(mtd_writesize(terminal, "/dev/mtd0"), 2048)
        terminal.run.side_effect = ["", ""]
        with self.assertRaises(RuntimeError):
            mtd_writesize(terminal, "/dev/mtd0")

    def test_stock_step3_pads_last_page_and_verifies_full_slot(self):
        image = Path(__file__).with_name("f7005") / "bootweb-f7005-ubi.img"
        data = image.read_bytes()
        board = boards.F7005MV3
        part = {"dev": "/dev/mtd0", "size": 0x10000000, "erasesize": 0x20000}
        expected = hashlib.md5(data.ljust(board.bootweb_len, b"\xff")).hexdigest()
        for digest, success in ((expected, True), ("0" * 32, False)):
            with self.subTest(readback_ok=success):
                state = menu.State(probed=True, backed_up=True, kind="stock", writable=True,
                                   fp_ok=True, blank=True, bootweb_img=image)
                with patch.multiple(menu, BOARD=board, S=state, Device=Mock(),
                                    confirm_write=Mock(return_value=True),
                                    require_whole=Mock(return_value=part),
                                    mtd_writesize=Mock(return_value=2048),
                                    upload=Mock(), write_partition=Mock(return_value=digest + "  /tmp/bw.chk")):
                    def check_upload(terminal, ip, port, source, target):
                        self.assertEqual(source.read_bytes(), data + b"\xff" * 832)

                    menu.upload.side_effect = check_upload
                    menu.step3()
                    menu.Device.assert_called_once_with(board, needs_mtdrw=True)
                    menu.write_partition.assert_called_once_with(
                        menu.Device.return_value.t, "/dev/mtd0", 0x4C0000, 137216,
                        "/tmp/bootweb.img", 0x40000, use_mtdrw=True)
                self.assertEqual(state.bootweb, success)
        self.assertEqual(image.read_bytes(), data)

    def test_flash_operations_short_circuit_and_read_the_full_slot(self):
        terminal = Mock()
        terminal.run.return_value = "MEMERASE: Invalid argument"
        with self.assertRaises(RuntimeError):
            write_partition(terminal, "/dev/mtd0", 0x4C0000, 137216, "/tmp/bootweb.img",
                            0x40000, use_mtdrw=True)
        command = terminal.run.call_args.args[0]
        self.assertIn("0x40000 && /tmp/mtdrw write", command)
        self.assertIn("0x4c0000 0x40000 /tmp/bw.chk && md5sum", command)
