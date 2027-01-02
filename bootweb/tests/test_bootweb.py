import ctypes as C
import gzip
import hashlib
import http.client
import importlib.util
import json
from pathlib import Path
import random
import socket
import struct
import sys
import tarfile
import threading
import time
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from host.core import Core, EnvStatus, LAYOUTS, Result, SelfPort, Task, ValidationError
from host.simulator import SparseNand
from fixtures import (BOARD, F7005_BOARD, F7005_PREFIX, PREFIX, SG350H_BOARD,
                      SG350H_PREFIX, UBI_BOOTARGS, boot, fdt_f7005, fdt_f7015mv3, fit, meta,
                      nand_seed, nand_seed_f7005, nand_seed_sg350h, root,
                      sg350h_initramfs, sg350h_slot, squashfs, sys_parts_f7005, system, tar,
                      trailer, ubi, uimage)


class ValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Validation needs a known base: the production host library ships no
        # fingerprint and fails closed, so use the synthetic test core.
        cls.core = Core(testing=True)

    def reject(self, data, message=None, **kwargs):
        with self.assertRaisesRegex(ValidationError, message or "."):
            self.core.validate(data, **kwargs)

    def test_hash_and_crc_vectors(self):
        # Real mkfs.jffs2 clean marker, not a mutually-consistent synthetic CRC.
        self.assertEqual(root(), bytes.fromhex("851903200c000000b1b01ee4"))
        for n in (0, 1, 55, 56, 63, 64, 65, 4096, 65536, 131073):
            data = bytes((i * 37) % 256 for i in range(n))
            result = C.create_string_buffer(65)
            self.core.lib.bw_sha256(data, n, result)
            self.assertEqual(result.value.decode(), hashlib.sha256(data).hexdigest())
            self.assertEqual(self.core.lib.bw_crc32(data, n), zlib.crc32(data))

    def test_layouts_sizes_order_and_fixed_targets(self):
        result = self.core.validate(system(), layout="f7005")
        self.assertEqual(result.layout, 0)
        self.assertEqual([s.name for s in result.writes[:result.count]], [b"rootfs.ubi", b"kernel"])
        self.assertEqual([s.offset for s in result.writes[:result.count]], [0x1700000, 0x700000])
        self.assertEqual([s.capacity for s in result.writes[:result.count]], [0xe900000, 0x1000000])
        self.assertFalse(result.report()["flashable_release"])
        self.assertEqual(self.core.validate(system(format=tarfile.GNU_FORMAT)).count, 2)
        # The default layout of the binding is the F7005 table.
        self.assertEqual(self.core.validate(system()).layout, 0)

    def test_accepts_upstream_root_member_alias(self):
        # sysupgrade-tar.sh names the root member "root"; bootweb must accept it
        # without a repack and still report the canonical span name.
        parts = sys_parts_f7005()
        parts["root"] = parts.pop("rootfs.ubi")
        result = self.core.validate(system(parts), layout="f7005")
        self.assertEqual([s.name for s in result.writes[:result.count]], [b"rootfs.ubi", b"kernel"])

    def test_wrong_board_base_and_metadata(self):
        p = sys_parts_f7005()
        p["CONTROL"] = b"BOARD=other\n"
        self.reject(system(p), "CONTROL board")
        self.reject(system(), "unknown/unadapted", base="0" * 64)
        for key, bad in (("metadata_version", "1.2"), ("compat_version", "2.0"),
                         ("supported_devices", ["other", "other"]),
                         ("version", {"board": BOARD, "target": "other"})):
            m = meta()
            m[key] = bad
            self.reject(system(metadata=m))
        raw = json.dumps(meta()).encode().replace(b'"metadata_version":', b'"metadata_version":"1.1","metadata_version":')
        self.reject(system(metadata_raw=raw), "JSON")
        raw = json.dumps(meta()).encode().replace(b'"version"', b'"ver\\u0073ion"')
        self.reject(system(metadata_raw=raw), "JSON")

    def raw(self, data, layout):
        result, error = Result(), C.create_string_buffer(192)
        rc = self.core.lib.bw_validate(data, len(data),
                                       self.core.bases["f7005"].encode(), layout,
                                       C.byref(result), error)
        return rc, error.value.decode()

    def test_fdt_geometry_alias_and_protection(self):
        self.core.validate(system(), layout="f7005")
        cases = [dict(board="other"),
                 dict(changes={"u-boot": (0x0, 0x200000)}),
                 dict(changes={"others": (0x300000, 0x300000)}),
                 dict(changes={"parameter tags": (0x500000, 0x100000)}),
                 dict(changes={"kernel": (0x700000, 0x800000)}),
                 dict(changes={"ubi": (0x1600000, 0xea00000)}),
                 dict(mtd_alias=True), dict(readonly=False)]
        for case in cases:
            with self.subTest(case=case):
                p = sys_parts_f7005()
                p["dtb"] = fdt_f7005(**case)
                self.reject(system(p), "FDT")
        # Layout 1 is SG350H, layout 2 the G7716V6 installer; every id outside
        # the compiled table fails closed.
        for layout in (len(LAYOUTS), len(LAYOUTS)+1, 0xffffffff):
            rc, message = self.raw(system(), layout)
            self.assertNotEqual(rc, 0, layout)
            self.assertIn("unsupported partition layout id", message)
        for off, word in ((0, 0), (4, 39), (8, 0xfffffffc), (12, 0), (16, 56), (36, 0xffffffff)):
            p = sys_parts_f7005()
            data = bytearray(p["dtb"])
            struct.pack_into(">I", data, off, word)
            p["dtb"] = bytes(data)
            self.reject(system(p), "FDT")

    def test_g7716_layout_is_installer_only(self):
        # Layout 2 is bound to the measured G7716V6 fingerprint but accepts no
        # firmware package: the stock 14 partitions (wlan/usercfg included)
        # stay read-only and only bootweb's own slot is maintainable.
        self.assertEqual(self.core.bases["g7716"],
                         hashlib.sha256(b"G" * 0x20000).hexdigest())
        with self.assertRaisesRegex(ValidationError, "only installs bootweb"):
            self.core.validate(system(), layout="g7716")
        with self.assertRaisesRegex(ValidationError, "only installs bootweb"):
            self.core.validate(system(), layout="g7716", base="0" * 64)

    def test_bad_crc_and_truncated_kernel(self):
        for off, text in ((4, "header CRC"), (70, "data CRC")):
            p = sys_parts_f7005()
            data = bytearray(p["kernel"])
            data[off] ^= 1
            p["kernel"] = bytes(data)
            self.reject(system(p), text)
        for arg in (dict(load=0x88000000), dict(entry=0x88000000), dict(arch=2), dict(comp=0), dict(size=1)):
            p = sys_parts_f7005()
            p["kernel"] = uimage(**arg)
            self.reject(system(p), "uImage")
        # The root member is a whole UBI container, never a JFFS2 node.
        p = sys_parts_f7005()
        p["rootfs.ubi"] = root(0x20007)
        self.reject(system(p), "root is neither")

    def test_fdt_bootargs_cannot_override_layout(self):
        # CONFIG_CMDLINE_FROM_BOOTLOADER makes the U-Boot env authoritative on
        # this board: /chosen must not carry bootargs at all.
        old = "console=ttyAMA0,115200n8 root=/dev/mtdblock5 rootfstype=jffs2 ro rootwait"
        for args in (old, UBI_BOOTARGS):
            p = sys_parts_f7005()
            p["dtb"] = fdt_f7005(bootargs=args)
            with self.subTest(args=args):
                self.reject(system(p), "bootargs")

    def test_each_capacity_and_oversized_tar_size(self):
        p = sys_parts_f7005()
        p["kernel"] = bytes(0x1000001)
        self.reject(system(p), "capacity")
        # Advertise an oversized rootfs.ubi member without allocating 233 MiB.
        data = bytearray(tar([(PREFIX + "/rootfs.ubi", b"R")]))
        data[124:136] = f"{0xe900001:011o}\0".encode()
        data[148:156] = b"        "
        data[148:156] = f"{sum(data[:512]):06o}\0 ".encode()
        self.reject(trailer(bytes(data), bytes(8) + json.dumps(meta()).encode()), "truncated")

    def test_missing_duplicate_special_and_paths(self):
        for name in ("CONTROL", "kernel", "dtb"):
            p = sys_parts_f7005()
            del p[name]
            self.reject(system(p), "missing")
        # rootfs.ubi is mandatory: a missing/empty root member is not a PEB.
        p = sys_parts_f7005()
        del p["rootfs.ubi"]
        self.reject(system(p), "missing archive member")
        for name in ("CONTROL", "kernel", "dtb", "rootfs.ubi"):
            self.reject(system(extras=[(PREFIX + "/" + name, b"X")]), "duplicate")
        for path in ("../outside", "/etc/shadow", PREFIX + "/../CONTROL", "CONTROL", PREFIX + "/script", PREFIX + "//rootfs.ubi"):
            self.reject(system(extras=[(path, b"X")]), "member/path")
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE, tarfile.FIFOTYPE, tarfile.XHDTYPE):
            info = tarfile.TarInfo(PREFIX + "/rootfs.ubi")
            info.type = kind
            self.reject(system(extras=[("ignored", info)]))

    def test_fwtool_crc_chain_and_archive_end(self):
        valid = system()
        data = bytearray(valid)
        data[1024] ^= 1
        self.reject(bytes(data), "fwtool CRC")
        self.core.validate(trailer(valid, b"not a verified cryptographic signature", 0))
        for count in (1, 15, 16, 512, 1024, 4096):
            self.reject(valid[:-count])
        # Nonzero data after the first tar end, with a repaired outer CRC.
        data = bytearray(tar([(PREFIX + "/" + k, v) for k, v in sys_parts_f7005().items()]))
        data[-512] = 1
        self.reject(trailer(bytes(data), bytes(8) + json.dumps(meta()).encode()), "tar end")
        self.reject(tar([(PREFIX + "/" + k, v) for k, v in sys_parts_f7005().items()]), "fwtool")

    def test_uboot_packages_are_rejected(self):
        # The F7005 is covered by secure boot, so every U-Boot package fails.
        base = self.core.base_for("f7005")
        for payload in (None, b"C" * 1, b"C" * 0x160000, b"C" * 0x200000):
            with self.subTest(payload=len(payload or b"")):
                with self.assertRaisesRegex(ValidationError, "U-Boot updates are not supported"):
                    self.core.validate(boot(base, payload=payload), base=base, layout="f7005")

    def test_random_inputs_and_mutations_are_bounded(self):
        rng = random.Random(840)
        for _ in range(150):
            self.reject(rng.randbytes(rng.randrange(1536, 65536)))
        good = system()
        for _ in range(80):
            data = bytearray(good)
            i = rng.randrange(len(data) - 16)
            data[i] ^= rng.randrange(1, 256)
            self.reject(bytes(data))


class EngineHarness:
    @classmethod
    def setUpClass(cls):
        cls.core = Core(testing=True)

    def execute(self, data, nand, layout="f7005"):
        error, scratch = C.create_string_buffer(192), C.create_string_buffer(0x20000)
        ubi = C.create_string_buffer(0x1000000)
        rc = self.core.lib.bw_execute(data, len(data), self.core.base_for(layout).encode(), LAYOUTS[layout],
                                       C.byref(nand.port), scratch, len(scratch), ubi, len(ubi), error)
        self.assertEqual(nand.errors, [])
        return rc, error.value.decode()


class F7015MV3Tests(EngineHarness, unittest.TestCase):
    layout = "f7015mv3"

    def package(self, **kwargs):
        dtb = fdt_f7015mv3(**kwargs)
        board = "zte_f7015mv3"
        return system({"CONTROL": b"BOARD=zte_f7015mv3\n",
                       "kernel": fit(dtb=dtb), "root": squashfs()},
                      prefix="sysupgrade-" + board,
                      metadata=meta(board=board, devices=("zte,f7015mv3", "zte,zxhn-f7015mv3")))

    def test_f7015_partition_limits(self):
        data = self.package()
        r = self.core.validate(data, layout=self.layout)
        self.assertEqual([(w.offset, w.capacity) for w in r.writes[:r.count]],
                         [(39 << 20, 216 << 20), (23 << 20, 16 << 20)])
        nand = SparseNand(b"M" * 0x200000, layout=self.layout)
        self.assertEqual(self.execute(data, nand, self.layout), (0, ""))
        erased = {off for action, off in nand.events if action == "erase"}
        self.assertEqual(erased, set(range(23 << 20, 255 << 20, 0x20000)))
        self.assertTrue(all(23 << 20 <= off < 255 << 20 for _, off in nand.events))

    def test_n19_stop_before_kernel_on_root_failure(self):
        data = self.package()
        for failure, off in (("bad", 23 << 20), ("bad", 39 << 20),
                             ("fail_erase", 39 << 20), ("fail_write", 39 << 20)):
            with self.subTest(failure=failure, off=off):
                nand = SparseNand(b"M" * 0x200000, layout=self.layout)
                getattr(nand, failure).add(off)
                rc, error = self.execute(data, nand, self.layout)
                self.assertNotEqual(rc, 0, error)
                self.assertTrue(all(39 << 20 <= pos < 255 << 20 for _, pos in nand.events))
                if failure == "bad":
                    self.assertFalse(nand.events)

    def test_reject_cross_flash(self):
        with self.assertRaises(ValidationError):
            self.core.validate(system(), layout=self.layout)
        with self.assertRaises(ValidationError):
            self.core.validate(self.package(), layout="f7005")
        nand = SparseNand(nand_seed(), layout=self.layout)
        rc, error = self.execute(self.package(), nand, self.layout)
        self.assertNotEqual(rc, 0)
        self.assertIn("fingerprint", error)
        self.assertFalse(nand.events)

    def test_reject_changed_geometry(self):
        for options in (dict(readonly=False), dict(mtd_alias=True),
                        dict(changes={"kernel": (7 << 20, 16 << 20)}),
                        dict(changes={"ubi": (39 << 20, 217 << 20)}),
                        dict(labels={"bbt_reserved": "free"})):
            with self.subTest(options=options), self.assertRaisesRegex(ValidationError, "FDT"):
                self.core.validate(self.package(**options), layout=self.layout)

    def test_bbt_read_error_stops_before_erase(self):
        nand = SparseNand(b"M" * 0x200000, layout=self.layout)
        nand.fail_read.add(255 << 20)
        rc, error = self.execute(self.package(), nand, self.layout)
        self.assertNotEqual(rc, 0)
        self.assertIn("protected", error)
        self.assertFalse(nand.events)


class EnvTests(EngineHarness, unittest.TestCase):
    def check(self, nand):
        error, status = C.create_string_buffer(192), EnvStatus()
        rc = self.core.lib.bw_env_check(C.byref(nand.port), C.create_string_buffer(0x20000),
                                       0x20000, C.byref(status), error)
        self.assertEqual(rc, 0, error.value.decode())
        return status

    def test_env_at_0x280000_without_envver_is_clean(self):
        # The vendor F7005 env is a plain CRC block at 0x280000 with no envver.
        nand = SparseNand(nand_seed(), capabilities=0x1ff)
        body = (b"baudrate=115200\0"
                b"bootcmd=nand read 0x93000000 0x4c0000 0x40000\0"
                b"ethaddr=02:00:00:00:00:01\0")
        env = bytearray(b"\xff" * 0x20000)
        env[4:4 + len(body)] = body
        env[0:4] = struct.pack("<I", zlib.crc32(bytes(env[4:])) & 0xffffffff)
        nand.blocks[0x280000] = env
        status, error = EnvStatus(), C.create_string_buffer(192)
        rc = self.core.lib.bw_env_check_at(C.byref(nand.port), 0x280000, 0x20000,
                                           C.create_string_buffer(0x20000), 0x20000,
                                           C.byref(status), 0, error)
        self.assertEqual(rc, 0, error.value.decode())
        self.assertTrue(status.crc_ok)
        self.assertTrue(status.version_ok)
        self.assertFalse(status.needs_repair)
        self.assertEqual(status.ethaddr.decode(), "02:00:00:00:00:01")
        # bw_env_check() is the fixed-offset wrapper and must see the same block.
        wrapper = self.check(nand)
        self.assertTrue(wrapper.crc_ok)
        self.assertFalse(wrapper.needs_repair)

    def test_sg350h_env_is_512k_at_0x180000(self):
        nand = SparseNand(nand_seed(), capabilities=0x1ff)
        body = (b"baudrate=115200\0"
                b"bootcmd=zxboot\0"
                b"ethaddr=00:29:47:00:00:32\0")
        env = bytearray(b"\xff" * 0x80000)
        env[4:4 + len(body)] = body
        env[0:4] = struct.pack("<I", zlib.crc32(bytes(env[4:])) & 0xffffffff)
        nand.place(0x180000, env)
        status, error = EnvStatus(), C.create_string_buffer(192)
        rc = self.core.lib.bw_env_check_at(C.byref(nand.port), 0x180000, 0x80000,
                                           C.create_string_buffer(0x80000), 0x80000,
                                           C.byref(status), 0, error)
        self.assertEqual(rc, 0, error.value.decode())
        self.assertTrue(status.crc_ok)
        self.assertFalse(status.needs_repair)
        self.assertEqual(status.ethaddr.decode(), "00:29:47:00:00:32")


class EngineTests(EngineHarness, unittest.TestCase):
    def test_test_and_production_profiles_cannot_mix(self):
        # A package validated against the synthetic test base must not pass the
        # production library, even on the default F7005 layout.
        with self.assertRaises(ValidationError):
            Core().validate(system(), base=self.core.bases["f7005"])
        self.assertNotEqual(self.core.bases["f7005"], Core().bases["f7005"])

    def test_system_write_order_readback_and_protected_bytes(self):
        seed, p = nand_seed(), sys_parts_f7005()
        nand = SparseNand(seed)
        rc, error = self.execute(system(p), nand)
        self.assertEqual(rc, 0, error)
        writes = [off for op, off in nand.events if op == "write"]
        groups = []
        for off in writes:
            part = "root" if off >= 0x1700000 else "kernel"
            if not groups or part != groups[-1]:
                groups.append(part)
        self.assertEqual(groups, ["root", "kernel"])
        for label, off in (("rootfs.ubi", 0x1700000), ("kernel", 0x700000)):
            self.assertEqual(nand.read(off, len(p[label])), p[label])
        # u-boot/env, others/bootweb and parameter tags stay untouched.
        self.assertEqual(nand.read(0, 0x200000), seed)
        self.assertEqual(nand.read(0x200000, 0x500000), b"\xff" * 0x500000)

    def test_root_writes_need_phase_capability(self):
        # RAM/ECC/backup and the native-layout gate open, root stays closed.
        nand = SparseNand(nand_seed(), capabilities=0x27)
        rc, error = self.execute(system(), nand)
        self.assertNotEqual(rc, 0)
        self.assertIn("root partition writes are disabled", error)
        self.assertEqual(nand.events, [])
        # The kernel-only form does not exist: rootfs.ubi is mandatory.
        p = sys_parts_f7005()
        del p["rootfs.ubi"]
        nand = SparseNand(nand_seed(), capabilities=0x27)
        rc, error = self.execute(system(p), nand)
        self.assertNotEqual(rc, 0)
        self.assertIn("missing archive member", error)
        self.assertEqual(nand.events, [])

    def test_uboot_packages_are_rejected_without_touching_nand(self):
        seed = nand_seed()
        nand = SparseNand(seed)
        rc, error = self.execute(boot(self.core.base_for("f7005")), nand)
        self.assertNotEqual(rc, 0)
        self.assertIn("U-Boot updates are not supported", error)
        self.assertEqual(nand.events, [])

    def test_all_rejection_paths_erase_nothing(self):
        for caps in (0, 0x07, 0x27):
            nand = SparseNand(nand_seed(), capabilities=caps)
            rc, _ = self.execute(system(), nand)
            self.assertNotEqual(rc, 0, caps)
            self.assertEqual(nand.events, [])
        for defect in ("unknown-base", "kernel-all-bad", "ecc-read"):
            nand = SparseNand(nand_seed())
            if defect == "unknown-base":
                nand.blocks[0][0] ^= 1
            if defect == "kernel-all-bad":
                nand.bad.update(range(0x700000, 0x1700000, 0x20000))
            if defect == "ecc-read":
                nand.fail_read.add(0x0)
            rc, _ = self.execute(system(), nand)
            self.assertNotEqual(rc, 0, defect)
            self.assertEqual(nand.events, [], defect)

    def test_badblock_skip_stays_inside_partition(self):
        nand = SparseNand(nand_seed())
        nand.bad.add(0x1700000)
        p = sys_parts_f7005()
        rc, error = self.execute(system(p), nand)
        self.assertEqual(rc, 0, error)
        self.assertNotIn(("erase", 0x1700000), nand.events)
        self.assertEqual(nand.read(0x1720000, len(p["rootfs.ubi"])), p["rootfs.ubi"])

    def test_io_and_readback_failures_never_success(self):
        # A single failed erase is skipped (see the F7005 late-bad tests); only
        # write, readback and protected-area faults must abort the task.
        for defect in ("write", "readback", "protected"):
            nand = SparseNand(nand_seed())
            if defect == "write":
                nand.fail_write.add(0x1700000)
            elif defect == "readback":
                nand.corrupt_readback = 0x1700000
            else:
                nand.mutate_protected = True
            rc, error = self.execute(system(), nand)
            self.assertNotEqual(rc, 0, (defect, error))
            if defect != "protected":
                self.assertFalse(any(op == "write" and off < 0x1700000 for op, off in nand.events))

    def test_kernel_fault_injection_never_reports_success(self):
        # Incompressible payload so the kernel spans several 2 KiB pages and the
        # injected power loss lands mid-image rather than before the first page.
        parts = sys_parts_f7005()
        parts["kernel"] = uimage(gzip.compress(b"".join(
            hashlib.sha256(bytes([i & 0xff])).digest() for i in range(400)), mtime=0))
        data, seed = system(parts), nand_seed()
        cases = {
            "erase-all-fail": lambda n: n.fail_erase.update(range(0x700000, 0x1700000, 0x20000)),
            "power-loss-page": lambda n: n.fail_write.add(0x700000 + 3 * 0x800),
            "readback-mismatch": lambda n: setattr(n, "corrupt_readback", 0x700000),
            "protected-mutation": lambda n: setattr(n, "mutate_protected", True),
            "kernel-all-bad": lambda n: n.bad.update(range(0x700000, 0x1700000, 0x20000)),
        }
        for name, setup in cases.items():
            with self.subTest(case=name):
                nand = SparseNand(seed)
                setup(nand)
                rc, error = self.execute(data, nand)
                self.assertNotEqual(rc, 0, (name, error))
                self.assertTrue(error, name)
                # u-boot/env, others/bootweb and parameter tags stay identical.
                if name != "protected-mutation":
                    self.assertEqual(nand.read(0, 0x200000), seed)
                self.assertEqual(nand.read(0x200000, 0x500000), b"\xff" * 0x500000)
                self.assertFalse(any(off < 0x700000 for _, off in nand.events))
                if name == "power-loss-page":
                    self.assertIn(("write", 0x700000 + 2 * 0x800), nand.events)
                    self.assertNotIn(("write", 0x700000 + 3 * 0x800), nand.events)

    def test_failed_update_still_audits_protected_regions(self):
        nand = SparseNand(nand_seed())
        nand.mutate_protected = True
        nand.fail_write.add(0x700000)
        rc, error = self.execute(system(), nand)
        self.assertNotEqual(rc, 0)
        self.assertIn("protected region hash changed", error)


class F7005Tests(EngineHarness, unittest.TestCase):
    """F7005MV3: 5-partition table, UBI root, write floor at 0x700000."""
    def package(self, replace=None, **kwargs):
        parts = sys_parts_f7005()
        parts.update(replace or {})
        return system(parts, prefix=F7005_PREFIX, **kwargs)

    def reject(self, data, message, **kwargs):
        with self.assertRaises(ValidationError) as raised:
            self.core.validate(data, layout="f7005", **kwargs)
        if message:
            self.assertIn(message, str(raised.exception))
        return raised.exception

    def test_spans_follow_the_new_table(self):
        result = self.core.validate(self.package(), layout="f7005")
        self.assertEqual(result.layout, 0)
        self.assertEqual([result.writes[i].name.decode() for i in range(result.count)],
                         ["rootfs.ubi", "kernel"])
        self.assertEqual([result.writes[i].offset for i in range(result.count)],
                         [0x1700000, 0x700000])
        self.assertEqual([result.writes[i].capacity for i in range(result.count)],
                         [0xe900000, 0x1000000])

    def test_metadata_must_match_the_runtime_layout(self):
        # fixtures.system() infers F7005 metadata from the CONTROL board, so the
        # plain package above already proves the positive case. Negative cases:
        self.reject(self.package(metadata=meta(board="zte_other", devices=("zte,f7005mv3",))),
                    "wrong metadata board/target")
        self.reject(self.package(metadata=meta(board=F7005_BOARD,
                                               devices=("skyworth,sk-d840n",))),
                    "missing supported device identifiers")
        # Identical duplicates are harmless and have been produced by
        # OpenWrt's append-metadata; they must not block a stock sysupgrade.
        self.core.validate(self.package(metadata=meta(board=F7005_BOARD,
                                                      devices=("zte,f7005mv3", "zte,f7005mv3"))),
                           layout="f7005")

    def test_accepts_upstream_root_member_alias(self):
        parts = sys_parts_f7005()
        parts["root"] = parts.pop("rootfs.ubi")
        result = self.core.validate(system(parts, prefix=F7005_PREFIX), layout="f7005")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.writes[0].name.decode(), "rootfs.ubi")

    def test_accepts_table_without_whole_flash(self):
        parts = sys_parts_f7005()
        parts["dtb"] = fdt_f7005(whole=False)
        result = self.core.validate(system(parts, prefix=F7005_PREFIX), layout="f7005")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.writes[1].name.decode(), "kernel")

    def test_accepts_fit_kernel_container(self):
        parts = sys_parts_f7005()
        parts["kernel"] = fit()
        result = self.core.validate(system(parts, prefix=F7005_PREFIX), layout="f7005")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.writes[1].name.decode(), "kernel")
        self.assertEqual(result.writes[1].length, len(parts["kernel"]))
        self.assertEqual(result.writes[1].offset, 0x700000)

    def test_rejects_malformed_fit_kernel(self):
        for bad in (fit(empty_data=True), fit(kernel="kernel-2"), fit(drop_config=True)):
            self.reject(self.package({"kernel": bad}), "FIT")
        truncated = bytearray(fit())
        truncated[4:8] = struct.pack(">I", len(truncated) + 0x100)
        self.reject(self.package({"kernel": bytes(truncated)}), "FIT")

    def test_rejects_wrong_board_or_wrong_table(self):
        self.reject(self.package({"dtb": fdt_f7005(board="skyworth,sk-d840n")}), "wrong FDT board")
        self.reject(self.package({"dtb": fdt_f7005(changes={"ubi": (0x1600000, 0xe900000)})}),
                    "FDT layout mismatch")
        self.reject(self.package({"dtb": fdt_f7005(mtd_alias="mtd0")}), "unexpected mtd alias")
        self.reject(self.package({"dtb": fdt_f7005(bootargs="root=/dev/ubiblock0_0")}),
                    "must not carry bootargs")
        self.reject(self.package({"dtb": fdt_f7005(labels={"others": "misc"})}),
                    "FDT partition order/label changed")

    def test_builds_ubi_from_stock_squashfs_root(self):
        # A stock sysupgrade.bin root is raw squashfs; execution must build the
        # same layout ubinize would create and write it through the normal path.
        p = sys_parts_f7005()
        raw = squashfs(300000)
        p["rootfs.ubi"] = raw
        data = system(p, prefix=F7005_PREFIX)
        result = self.core.validate(data, layout="f7005")
        self.assertEqual(result.root_generated, 1)
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        rc, error = self.execute(data, nand, "f7005")
        self.assertEqual(rc, 0, error)
        image = nand.read(0x1700000, 0x50000)
        self.assertEqual(image[0:4], b"UBI#")
        self.assertEqual(image[0x20000:0x20004], b"UBI#")
        self.assertEqual(image[0x800:0x804], b"UBI!")
        self.assertEqual(image[0x20800:0x20804], b"UBI!")
        vtbl = image[0x1000:0x1000 + 2 * 172]
        self.assertEqual(struct.unpack_from(">I", vtbl, 0)[0], 3)
        self.assertEqual(vtbl[16:22], b"rootfs")
        self.assertEqual(struct.unpack_from(">I", vtbl, 172)[0], 1864 - 2 - 3 - 42)
        self.assertEqual(vtbl[172 + 16:172 + 27], b"rootfs_data")
        # First rootfs LEB is PEB 2, whose user data starts at 0x41000.
        self.assertEqual(nand.read(0x1741000, 8), raw[:8])

    def test_generated_ubi_skips_bad_blocks(self):
        p = sys_parts_f7005()
        p["rootfs.ubi"] = squashfs(300000)
        data = system(p, prefix=F7005_PREFIX)
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        nand.bad.add(0x1700000)
        rc, error = self.execute(data, nand, "f7005")
        self.assertEqual(rc, 0, error)
        self.assertNotIn(("erase", 0x1700000), nand.events)
        self.assertEqual(nand.read(0x1720000, 4), b"UBI#")
        self.assertEqual(nand.read(0x1761000, 8), squashfs(300000)[:8])

    def test_stock_sysupgrade_without_dtb_uses_fit_dtb(self):
        # OpenWrt sysupgrade-tar.sh packs CONTROL/kernel/root only; for a FIT
        # the DTB is inside the kernel container and must still be validated.
        # F7005 has no on-flash dtb slot.
        p = sys_parts_f7005()
        del p["dtb"]
        p["kernel"] = fit(dtb=fdt_f7005())
        p["rootfs.ubi"] = squashfs(300000)
        data = system(p, prefix=F7005_PREFIX)
        result = self.core.validate(data, layout="f7005")
        self.assertEqual(result.count, 2)
        self.assertEqual(result.root_generated, 1)
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        rc, error = self.execute(data, nand, "f7005")
        self.assertEqual(rc, 0, error)
        self.assertNotIn(("erase", 0x4C0000), nand.events)

    def test_rejects_non_ubi_or_unaligned_root(self):
        self.reject(self.package({"rootfs.ubi": ubi(0x18000)}), "PEB-aligned")
        bad = bytearray(ubi())
        bad[0:4] = b"XXXX"
        self.reject(self.package({"rootfs.ubi": bytes(bad)}), "root is neither")
        self.reject(self.package({"rootfs.ubi": ubi(0x10000)}), "PEB-aligned")
        parts = sys_parts_f7005()
        del parts["rootfs.ubi"]
        self.reject(system(parts, prefix=F7005_PREFIX), "missing archive member")

    def test_rejects_oversized_kernel(self):
        self.reject(self.package({"kernel": uimage() + b"\0" * 0x1000000}), "capacity")

    def test_rejects_uboot_updates(self):
        self.reject(boot(self.core.base_for("f7005")), "U-Boot updates are not supported")

    def test_execute_never_touches_protected_area(self):
        seed, parts = nand_seed_f7005(), sys_parts_f7005()
        nand = SparseNand(seed, layout="f7005")
        rc, error = self.execute(self.package(parts), nand, "f7005")
        self.assertEqual(rc, 0, error)
        self.assertEqual(nand.read(0x700000, len(parts["kernel"])), parts["kernel"])
        self.assertEqual(nand.read(0x1700000, len(parts["rootfs.ubi"])), parts["rootfs.ubi"])
        self.assertFalse(any(0x4C0000 <= off < 0x500000 for _, off in nand.events))
        self.assertEqual(nand.read(0, 0x200000), seed)
        self.assertFalse(any(off < 0x700000 for _, off in nand.events))

    def test_read_only_attach_refuses_kernel_and_root_spans(self):
        nand = SparseNand(nand_seed_f7005(), capabilities=0x07, layout="f7005")
        rc, error = self.execute(self.package(), nand, "f7005")
        self.assertNotEqual(rc, 0)
        self.assertIn("native layout gate is locked", error)
        self.assertEqual(nand.events, [])

    def test_new_badblock_after_preflight_is_skipped_live(self):
        p = sys_parts_f7005()
        p["rootfs.ubi"] = squashfs(300000)
        data = system(p, prefix=F7005_PREFIX)
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        failed_block = 0x7d40000
        nand.new_bad_after_preflight.add(failed_block)
        rc, error = self.execute(data, nand, "f7005")
        self.assertEqual(rc, 0, error)
        self.assertGreaterEqual(nand.bad_queries[failed_block], 2)
        self.assertNotIn(("erase", failed_block), nand.events)
        self.assertFalse(any(op == "write" and failed_block <= off < failed_block + 0x20000
                             for op, off in nand.events))
        self.assertEqual(nand.read(0x1700000, 4), b"UBI#")

    def test_erase_failure_is_skipped_even_if_driver_still_reports_good(self):
        for late_bad in (False, True):
            with self.subTest(late_bad=late_bad):
                p = sys_parts_f7005()
                p["rootfs.ubi"] = squashfs(300000)
                data = system(p, prefix=F7005_PREFIX)
                nand = SparseNand(nand_seed_f7005(), layout="f7005")
                failed_block = 0x7d40000
                if late_bad:
                    nand.new_bad_after_erase.add(failed_block)
                else:
                    nand.fail_erase.add(failed_block)
                rc, error = self.execute(data, nand, "f7005")
                self.assertEqual(rc, 0, error)
                self.assertNotIn("NAND erase failed", error)
                self.assertFalse(any(op == "write" and failed_block <= off < failed_block + 0x20000
                                     for op, off in nand.events))
                self.assertEqual(nand.read(0x1700000, 4), b"UBI#")

    def test_erase_failure_in_a_linear_span_aborts(self):
        # Skipping a block in the raw kernel span would shift every later
        # byte, so an erase failure there must abort instead of "succeeding".
        data = system()
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        nand.fail_erase.add(0x700000)
        rc, error = self.execute(data, nand, "f7005")
        self.assertNotEqual(rc, 0)
        self.assertIn("linear span", error)
        self.assertFalse(any(op == "write" and 0x700000 <= off < 0x720000
                             for op, off in nand.events))


class TaskTests(EngineHarness, unittest.TestCase):
    def prepare(self, data):
        self.task, self.buffer = Task(), C.create_string_buffer(len(data))
        self.token = b"a" * 64
        api = self.core.lib
        self.assertEqual(api.bw_task_init(C.byref(self.task), self.buffer, len(self.buffer),
                                          self.core.bases["f7005"].encode(), 0, self.token), 0)
        self.assertEqual(api.bw_task_begin(C.byref(self.task), len(data), 1), 0)
        return api

    def test_full_upload_then_confirm_and_idempotence(self):
        data = system()
        api = self.prepare(data)
        self.assertNotEqual(api.bw_task_confirm(C.byref(self.task), 1, b"0" * 64, self.token), 0)
        split = len(data) // 2
        self.assertEqual(api.bw_task_feed(C.byref(self.task), data[:split], split), 0)
        self.assertEqual(api.bw_task_feed(C.byref(self.task), data[split:], len(data) - split), 0)
        self.assertEqual(api.bw_task_finish(C.byref(self.task)), 0)
        self.assertEqual(self.task.state, 3)
        digest = self.task.result.package_sha256
        self.assertNotEqual(api.bw_task_confirm(C.byref(self.task), 2, digest, self.token), 0)
        self.assertNotEqual(api.bw_task_confirm(C.byref(self.task), 1, digest, b"b" * 64), 0)
        self.assertEqual(api.bw_task_confirm(C.byref(self.task), 1, digest, self.token), 0)
        self.assertEqual(api.bw_task_confirm(C.byref(self.task), 1, digest, self.token), 0)
        nand, scratch = SparseNand(nand_seed()), C.create_string_buffer(0x20000)
        self.assertEqual(api.bw_task_run(C.byref(self.task), C.byref(nand.port), scratch, len(scratch)), 0)
        count = len(nand.events)
        self.assertEqual(self.task.state, 6)
        self.assertEqual(api.bw_task_confirm(C.byref(self.task), 1, digest, self.token), 0)
        self.assertNotEqual(api.bw_task_run(C.byref(self.task), C.byref(nand.port), scratch, len(scratch)), 0)
        self.assertEqual(len(nand.events), count)
        self.assertNotEqual(api.bw_task_cancel(C.byref(self.task), self.token), 0)

    def test_disconnect_partial_upload_has_no_ready_state(self):
        data = system()
        api = self.prepare(data)
        api.bw_task_feed(C.byref(self.task), data[:1024], 1024)
        self.assertNotEqual(api.bw_task_finish(C.byref(self.task)), 0)
        self.assertEqual(self.task.state, 7)
        self.assertIn(b"truncated", self.task.error)
        self.assertEqual(api.bw_task_cancel(C.byref(self.task), self.token), 0)
        self.assertEqual(self.task.state, 0)

    def test_confirm_freezes_exact_bytes(self):
        data = system()
        api = self.prepare(data)
        api.bw_task_feed(C.byref(self.task), data, len(data))
        api.bw_task_finish(C.byref(self.task))
        api.bw_task_confirm(C.byref(self.task), 1, self.task.result.package_sha256, self.token)
        # A mutation need not remain valid: the approval is bound to ALL bytes.
        self.buffer[100] = b"X"
        nand, scratch = SparseNand(nand_seed()), C.create_string_buffer(0x20000)
        self.assertNotEqual(api.bw_task_run(C.byref(self.task), C.byref(nand.port), scratch, len(scratch)), 0)
        self.assertEqual(nand.events, [])
        self.assertIn(b"frozen", self.task.error)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = Core()

    def header(self, method="GET", path="/api/state", extra=""):
        return (f"{method} {path} HTTP/1.1\r\nHost: 192.168.9.1\r\n{extra}\r\n").encode()

    def test_bounded_http_contract(self):
        self.assertEqual(self.core.parse_http(self.header()).path, b"/api/state")
        good = "Content-Length: 1536\r\nX-Bootweb-Token: " + "a" * 64 + "\r\n"
        self.assertEqual(self.core.parse_http(self.header("POST", "/api/upload", good)).length, 1536)
        cases = [self.header("DELETE"), self.header(path="/api/cmd"), self.header(path="/api/state?x=1"),
                 self.header(extra="Content-Length: 1\r\n"),
                 self.header("POST", "/api/upload"), self.header("POST", "/api/upload", good + "Content-Length: 1536\r\n"),
                 self.header("POST", "/api/upload", good + "Transfer-Encoding: chunked\r\n"),
                 self.header("POST", "/api/upload", good + "Expect: 100-continue\r\n"),
                 self.header(extra="Host: evil.invalid\r\n"), self.header(extra="Origin: x\r\nOrigin: y\r\n"),
                 self.header(extra=" folded: 1\r\n"), self.header(extra="X-Test: a\nb\r\n"),
                 self.header() + b"GET / HTTP/1.1\r\n\r\n", b"X" * 4097]
        for data in cases:
            with self.subTest(data=data[:100]):
                with self.assertRaises(ValidationError):
                    self.core.parse_http(data)

    def test_real_loopback_server_upload_fail_and_locked_confirm(self):
        spec = importlib.util.spec_from_file_location("bootweb_demo", ROOT / "tools/serve_demo.py")
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        core = Core(testing=True)
        with demo.Demo(port=0, layout="f7005", core=core) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            port = server.server_address[1]
            def request(method, path, body=None, headers=None):
                con = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                con.request(method, path, body=body, headers=headers or {})
                response = con.getresponse()
                result = response.read()
                con.close()
                return response.status, result
            try:
                code, page = request("GET", "/")
                self.assertEqual(code, 200)
                self.assertLessEqual(len(page), 32768)
                code, data = request("GET", "/api/state")
                state = json.loads(data)
                self.assertFalse(state["can_confirm"])
                headers = {"X-Bootweb-Token": state["token"], "Content-Type": "application/octet-stream"}
                code, data = request("POST", "/api/upload", system(), headers)
                state = json.loads(data)
                self.assertEqual((code, state["state"]), (200, "ready"))
                code, _ = request("POST", "/api/confirm", state["id"] + "\n" + state["result"]["sha256"] + "\n", headers)
                self.assertEqual(code, 409)
                code, _ = request("POST", "/api/upload", system(), headers)
                self.assertEqual(code, 409)
                self.assertEqual(request("POST", "/api/cancel", b"", headers)[0], 200)
                bad = bytearray(system())
                bad[100] ^= 1
                code, data = request("POST", "/api/upload", bytes(bad), headers)
                self.assertEqual((code, json.loads(data)["state"]), (409, "failed"))
                self.assertEqual(request("POST", "/api/cancel", b"", headers)[0], 200)
                self.assertEqual(request("GET", "/api/state", headers={"Host": "evil.invalid"})[0], 409)
            finally:
                server.shutdown()
                thread.join(2)

    def test_disconnect_after_confirmation_continues_once_and_status_stays_available(self):
        spec = importlib.util.spec_from_file_location("bootweb_demo_sim", ROOT / "tools/serve_demo.py")
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        with demo.Demo(port=0, boot=nand_seed(), core=Core(testing=True),
                       layout="f7005") as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            port = server.server_address[1]
            stopped, resume = threading.Event(), threading.Event()
            first = [True]
            original = server.nand.progress

            def progress(phase, done, total):
                original(phase, done, total)
                if phase == "erase" and done == 0 and first[0]:
                    first[0] = False
                    stopped.set()
                    resume.wait(3)

            server.nand.progress = progress

            def request(method, path, body=None):
                con = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                headers = {"X-Bootweb-Token": server.token} if method == "POST" else {}
                con.request(method, path, body, headers)
                response = con.getresponse()
                data = json.loads(response.read())
                con.close()
                return response.status, data

            def detached(path, body, declared=None):
                with socket.create_connection(("127.0.0.1", port), timeout=3) as connection:
                    head = (f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Bootweb-Token: {server.token}\r\n"
                            f"Content-Length: {len(body) if declared is None else declared}\r\n\r\n").encode()
                    connection.sendall(head + body)
                    connection.shutdown(socket.SHUT_WR)
                    # Leave without reading; writing must not depend on this socket.

            try:
                data = system()
                detached("/api/upload", data[:1024], declared=len(data))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if request("GET", "/api/state")[1]["state"] == "failed":
                        break
                    time.sleep(0.01)
                self.assertEqual(request("GET", "/api/state")[1]["state"], "failed")
                self.assertEqual(server.nand.events, [])
                self.assertEqual(request("POST", "/api/cancel", b"")[0], 200)
                code, state = request("POST", "/api/upload", data)
                self.assertEqual((code, state["state"]), (200, "ready"))
                confirm = (state["id"] + "\n" + state["result"]["sha256"] + "\n").encode()
                detached("/api/confirm", confirm)
                self.assertTrue(stopped.wait(2), "writer did not continue after browser disconnect")
                self.assertEqual(request("GET", "/api/state")[1]["state"], "writing")
                self.assertEqual(request("POST", "/api/confirm", confirm)[0], 202)
                self.assertEqual(request("POST", "/api/cancel", b"")[0], 409)
                self.assertEqual(request("POST", "/api/upload", data)[0], 409)
                resume.set()
                server.worker.join(3)
                self.assertFalse(server.worker.is_alive())
                self.assertEqual(request("GET", "/api/state")[1]["state"], "success")
                events = len(server.nand.events)
                self.assertEqual(request("POST", "/api/confirm", confirm)[0], 202)
                self.assertEqual(len(server.nand.events), events)
                self.assertEqual(server.nand.errors, [])
            finally:
                resume.set()
                if server.worker:
                    server.worker.join(3)
                server.shutdown()
                thread.join(2)


class EntryTests(unittest.TestCase):
    def test_reset_hold_requires_measured_gpio_and_continuous_three_seconds(self):
        core = Core()
        PRESS = C.CFUNCTYPE(C.c_int, C.c_void_p)
        NOW = C.CFUNCTYPE(C.c_uint64, C.c_void_p)
        POLL = C.CFUNCTYPE(None, C.c_void_p)
        LED = C.CFUNCTYPE(None, C.c_void_p, C.c_int)
        class Entry(C.Structure):
            _fields_ = [("context", C.c_void_p), ("verified", C.c_int),
                        ("pressed", PRESS), ("now", NOW), ("poll", POLL),
                        ("led", LED)]
        core.lib.bw_reset_entry.argtypes = [C.POINTER(Entry)]
        core.lib.bw_reset_entry.restype = C.c_int
        for verified, release, expected in ((False, 5000, -1), (True, 0, 0),
                                             (True, 2999, 0), (True, 3001, 1), (True, -1, -1)):
            clock, reads = [0], [0]
            def press(ctx):
                reads[0] += 1
                return -1 if release == -1 else int(clock[0] < release)
            def poll(ctx):
                clock[0] += 1
            callbacks = PRESS(press), NOW(lambda ctx: clock[0]), POLL(poll)
            led = LED(lambda ctx, on: None)
            io = Entry(None, int(verified), *callbacks, led)
            self.assertEqual(core.lib.bw_reset_entry(C.byref(io)), expected)
            if not verified:
                self.assertEqual(reads[0], 0)


class SelfUpdateTests(EngineHarness, unittest.TestCase):
    SLOT = 0x4C0000

    @staticmethod
    def image(payload=b"bootweb-self-test" * 64, name=b"bootweb-f7005", load=0x93000000):
        hdr = struct.pack(">IIIIIIIBBBB32s", 0x27051956, 0, 0, len(payload), load, load,
                          zlib.crc32(payload) & 0xffffffff, 0x11, 0x16, 0x01, 0x00,
                          name.ljust(32, b"\x00"))
        hdr = hdr[:4] + struct.pack(">I", zlib.crc32(hdr) & 0xffffffff) + hdr[8:]
        return hdr + payload

    def port(self, nand):
        c = nand.callbacks
        return SelfPort(None, self.SLOT, 0x40000, c[0], c[1], c[2], c[3], c[5])

    def test_valid_image_is_written_and_readback_verified(self):
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        nand.self_slot = (self.SLOT, 0x40000)
        nand.place(self.SLOT, b"\x00" * 0x40000)
        img, error = self.image(), C.create_string_buffer(192)
        name = C.create_string_buffer(33)
        sp = self.port(nand)
        rc = self.core.lib.bw_self_check(C.byref(sp), img, len(img), b"bootweb-f7005", name, error)
        self.assertEqual(rc, 0, error.value.decode())
        self.assertEqual(name.value, b"bootweb-f7005")
        rc = self.core.lib.bw_self_apply(C.byref(sp), img, len(img),
                                         C.create_string_buffer(0x20000), 0x20000, error)
        self.assertEqual(rc, 0, error.value.decode())
        self.assertEqual(nand.read(self.SLOT, len(img)), img)
        self.assertEqual(nand.read(self.SLOT + len(img), 16), b"\xff" * 16)
        self.assertEqual(nand.errors, [])

    def test_wrong_board_or_bad_slot_is_refused_before_erase(self):
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        nand.self_slot = (self.SLOT, 0x40000)
        img, error = self.image(), C.create_string_buffer(192)
        sp = self.port(nand)
        rc = self.core.lib.bw_self_check(C.byref(sp), img, len(img), b"bootweb-sg350h",
                                         C.create_string_buffer(33), error)
        self.assertNotEqual(rc, 0)
        self.assertIn("another board", error.value.decode())
        nand.bad.add(self.SLOT)
        rc = self.core.lib.bw_self_apply(C.byref(sp), img, len(img),
                                         C.create_string_buffer(0x20000), 0x20000, error)
        self.assertNotEqual(rc, 0)
        self.assertIn("bad block", error.value.decode())
        self.assertEqual(nand.events, [])

    def test_oversized_or_foreign_uimage_is_rejected(self):
        nand = SparseNand(nand_seed_f7005(), layout="f7005")
        nand.self_slot = (self.SLOT, 0x40000)
        sp, error = self.port(nand), C.create_string_buffer(192)
        kernel = self.image(load=0x80200000)
        rc = self.core.lib.bw_self_check(C.byref(sp), kernel, len(kernel), b"bootweb-f7005",
                                         C.create_string_buffer(33), error)
        self.assertNotEqual(rc, 0)
        big = self.image(payload=b"x" * 0x40000)
        rc = self.core.lib.bw_self_check(C.byref(sp), big, len(big), b"bootweb-f7005",
                                         C.create_string_buffer(33), error)
        self.assertNotEqual(rc, 0)


class SourceTests(unittest.TestCase):
    def test_page_and_native_hard_stop(self):
        page = (ROOT / "web/index.html").read_bytes()
        self.assertLessEqual(len(page), 32768)
        for bad in (b"cdn.", b"<script src=", b"@import", b"eval(", b"innerHTML", b"/api/cmd", b"/api/exec"):
            self.assertNotIn(bad, page)
        self.assertIn("return -1;", (ROOT / "adapter/vendor_unverified.c").read_text())
        library = (ROOT / "tools/build.py").read_text()
        self.assertIn('"bootweb-test"', library)

    def test_vendor_ram_attach_stays_write_locked(self):
        source = (ROOT / "adapter/vendor_ram.c").read_text()
        for needle in ("BW_VENDOR_RAM_ENABLE", "bw_no_erase", "bw_no_write_page",
                       "bw_no_verify_boot", "bw_no_reboot", "return -1;"):
            self.assertIn(needle, source)
        self.assertIn("capabilities = 0", source.replace("p->nand.", ""))
        library = (ROOT / "tools/build.py").read_text()
        self.assertIn("vendor_unverified.c", library)
        self.assertIn("--vendor-ram", library)
        self.assertIn("--vendor-write", library)

    def test_vendor_ram_read_hook_is_measured_and_restored(self):
        source = (ROOT / "adapter/vendor_ram.c").read_text()
        # The F7005 vendor image exposes no symbols; discovery uses the measured
        # link base and the recv-relative RX hook slot.
        for needle in ("0x82000000ull", "0x9F30Cu"):
            self.assertIn(needle, source)
        # The RX hook is installed for exactly one recv() and restored even
        # when recv fails; a foreign hook is never clobbered.
        self.assertIn("saved = *hook;", source)
        self.assertIn("if (saved) return -1;", source)
        self.assertIn("*hook = saved;", source)
        self.assertIn("bw_copy_bytes(copy, address,", source)
        # Install order: probe() publishes the read path only after discovery,
        # and the network stack is attached afterwards by bw_vendor_net().
        self.assertLess(source.index("bw_discover_mtd()"),
                        source.index("p->nand.read = bw_f7005_read;"))
        self.assertLess(source.index("int bw_vendor_probe("),
                        source.index("int bw_vendor_net("))
        self.assertLess(source.index("p->nand.read = bw_f7005_read;"),
                        source.index("bw_lwip_bind(p, &bw_eth_ops)"))
        self.assertIn("p->nand.erase = bw_no_erase;", source)
        self.assertIn("p->nand.write_page = bw_no_write_page;", source)
        self.assertIn("p->nand.verify_boot = bw_no_verify_boot;", source)
        # Measured write callbacks exist only in the explicit write build and
        # are installed after the read path has been discovered.
        self.assertIn("p->nand.erase = bw_f7005_erase_checked;", source)
        self.assertIn("p->nand.write_page = bw_f7005_write_checked;", source)
        self.assertIn("p->nand.capabilities = BW_WRITE_CAPS;", source)
        self.assertIn("BW_REQUIRED | BW_CAP_ROOT_WRITE | BW_CAP_KERNEL_WRITE | BW_CAP_NATIVE_LAYOUT", source)
        code = "\n".join(line for line in source.splitlines()
                         if not line.lstrip().startswith(("*", "/*", "//")))
        self.assertNotIn("run_command", code)  # the only mention is the warning comment
        self.assertIn("(100u * 1024u * 1024u)", source)
        self.assertIn("D4 per-boot random token", source)
        self.assertIn("p->upload_capacity = sizeof(bw_upload);", source)
        self.assertIn("0x82000000ull", source)

    def test_g7716_window_leds_are_gpio4_line2_to_line5(self):
        entry = (ROOT / "adapter/entry.c").read_text()
        # Measured 2026-12-23 on the panel: driving gpio4 line2..line5 low lit
        # LAN1..LAN4 together, so all four lamps blink for the window cue.
        self.assertIn("#define BW_G7716_LED_BITS    0x003cu", entry)
        self.assertIn("#define BW_G7716_LED_MUX_MASK 0x00000f00u", entry)
        self.assertIn("#define BW_G7716_LED_MUX_GPIO 0x00000f00u", entry)

    def test_g7716_reset_is_gpio1_line9(self):
        entry = (ROOT / "adapter/entry.c").read_text()
        # Measured on a G7716V6: holding Reset pulls gpio1 line9 low.
        # gpio1 line9 = GPIO25 -> pin 66 = p5-0, bank5 mux 0x10e20014
        # bits[1:0] = 3, data 0x10d10054 bit9.
        self.assertIn("#define BW_RESET_PINMUX   0x10e20014u", entry)
        self.assertIn("#define BW_RESET_MUX_MASK 0x00000003u", entry)
        self.assertIn("#define BW_RESET_MUX_GPIO 0x00000003u", entry)
        self.assertIn("#define BW_RESET_DATA     0x10d10054u", entry)
        self.assertIn("#define BW_RESET_BIT      0x0200u", entry)
        self.assertIn("static int bw_reset_gate(void) {", entry)
        # A boot without `serve` or the key clears the RAM staging magic and
        # returns before touching NAND/net.
        self.assertIn("if(!gate) { bw_ramboot_clear();", entry)
        vendor = (ROOT / "adapter/vendor_ram.c").read_text()
        # The encrypted U-Boot has no recovered link address: derive it from gd
        # inside the 1 GiB DRAM window instead of hard-coding a guess.
        self.assertIn("#define BW_LAYOUT_ID      BW_LAYOUT_G7716", vendor)
        self.assertIn("#define BW_UB_DERIVE_BASE 1", vendor)
        self.assertIn("if ((addr - off) & 0x1FFFFFu) return -1;", vendor)
        self.assertIn("#define BW_DRAM_START     0x80000000ull", vendor)
        # Installer caps exclude root/kernel writes and the write window is empty.
        self.assertIn("#define BW_WRITE_CAPS     (BW_REQUIRED | BW_CAP_NATIVE_LAYOUT)", vendor)
        self.assertIn("#define BW_WRITE_END   0u", vendor)

    def test_f7005_badblock_query_uses_byte_offsets(self):
        source = (ROOT / "adapter/vendor_ram.c").read_text(encoding="utf-8")
        start = source.index("static int bw_f7005_is_bad(")
        body = source[start:source.index("\n}", start)]
        self.assertIn("uint32_t offset", body)
        self.assertIn("(uint64_t)offset", body)
        self.assertNotIn("block * BW_ERASE_SIZE", body)
        self.assertIn("offset & (BW_ERASE_SIZE - 1u)", body)

    def test_vendor_ram_reset_and_write_entries_are_measured(self):
        source = (ROOT / "adapter/vendor_ram.c").read_text()
        for needle in ("bw_f7005_erase_checked", "bw_f7005_write_checked",
                       "offset & (BW_PAGE_SIZE - 1u)",
                       "block & (BW_ERASE_SIZE - 1u)",
                       "bw_write_in_window(offset, BW_PAGE_SIZE)",
                       "bw_write_in_window(block, BW_ERASE_SIZE)"):
            self.assertIn(needle, source)
        # The F7005 image has no recoverable do_reset symbol, so the write build
        # must reset through PSCI; the read-only attach keeps the hard stop.
        for needle in ("p->reboot = bw_f7005_reboot;", "bw_psci_system_reset",
                       "movk x0, #0x8400, lsl #16"):
            self.assertIn(needle, source)
        self.assertIn("p->reboot = bw_no_reboot;", source)

    def test_f7005_led_drives_lan_pins_through_gpio_mux(self):
        source = (ROOT / "adapter/entry.c").read_text()
        # LAN1..LAN4 = gpio4 offsets 2..5 = pinctrl pins 62..65, whose 1-bit
        # mux fields are 0x10e20010 bits[8..11]; GPIO = 1 (measured on board).
        for needle in ("#define BW_LED_BANK      0x10d10100u",
                       "#define BW_LED_MUX_REG   0x10e20010u",
                       "#define BW_LED_MUX_MASK  0x00000f00u",
                       "#define BW_LED_BITS      0x003cu"):
            self.assertIn(needle, source)
        # GPIO registers on this block are 16-bit; 32-bit writes do not stick.
        self.assertIn("volatile uint16_t *set", source)
        # The Reset mux is a different register (0x10e20000), so no special
        # "keep the LED mux through the gate" helper is needed.
        self.assertNotIn("bw_led_restore_mux", source)


class SG350HTests(EngineHarness, unittest.TestCase):
    def test_raw_initramfs_fit_validates_one_kernel1_write_target(self):
        data = sg350h_initramfs()
        result = self.core.validate(data, layout="sg350h")
        self.assertEqual(result.layout, 1)
        self.assertEqual(result.count, 1)
        write = result.writes[0]
        self.assertEqual(write.name, b"kernel1")
        self.assertEqual(write.offset, 0x2200000)
        self.assertEqual(write.capacity, 0x2000000)
        self.assertEqual(write.length, len(data))
        self.assertEqual(write.data_offset, 0)

    def test_raw_initramfs_fit_rejects_wrong_fdt_board(self):
        data = sg350h_initramfs(dtb_board="zte,f7005mv3")
        with self.assertRaisesRegex(ValidationError, "wrong FDT board"):
            self.core.validate(data, layout="sg350h")

    def test_engine_writes_raw_initramfs_to_kernel1(self):
        data = sg350h_initramfs(payload=b"R" * (5 * 1024 * 1024))
        nand = SparseNand(nand_seed_sg350h(), capabilities=0x1ff)
        nand.bad.add(0x2600000)
        rc, error = self.execute(data, nand, layout="sg350h")
        self.assertEqual(rc, 0, error)
        writes = [off for op, off in nand.events if op == "write"]
        self.assertTrue(writes)
        self.assertFalse(any(0x2600000 <= off < 0x2620000 for off in writes))
        self.assertTrue(all(0x2200000 <= off < 0x4200000 for off in writes))

    def test_slot_validates_one_kernel1_write_target(self):
        data = sg350h_slot()
        result = self.core.validate(data, layout="sg350h")
        self.assertEqual(result.layout, 1)
        self.assertEqual(result.count, 1)
        write = result.writes[0]
        self.assertEqual(write.name, b"kernel1")
        self.assertEqual(write.offset, 0x2200000)
        self.assertEqual(write.capacity, 0x2000000)
        self.assertEqual(write.length, len(data))
        self.assertEqual(write.data_offset, 0)

    def test_slot_rejects_magic_header_crc_and_rootfs(self):
        for data in (sg350h_slot(magic=b"\0" * 16),
                     sg350h_slot(header_crc=0),
                     sg350h_slot(fit_crc=0),
                     sg350h_slot(rootfs_size=1),
                     sg350h_slot(fit_offset=0x1e1),
                     sg350h_slot(extra=b"\xff")):
            with self.assertRaises(ValidationError):
                self.core.validate(data, layout="sg350h")

    def test_slot_rejects_wrong_fdt_board(self):
        wrong = fit(dtb=fdt_f7005(board="zte,f7005mv3"), config="conf@00080002")
        with self.assertRaisesRegex(ValidationError, "wrong FDT board"):
            self.core.validate(sg350h_slot(fit_data=wrong), layout="sg350h")

    def test_engine_skips_bad_block_in_kernel1(self):
        # Make the FIT large enough to cross the real 0x2600000 bad block.
        payload = b"P" * (5 * 1024 * 1024)
        data = sg350h_slot(fit_data=fit(payload=payload,
                                        dtb=fdt_f7005(board="star,sg350h"),
                                        config="conf@00080002"))
        nand = SparseNand(nand_seed_sg350h(), capabilities=0x1ff)
        nand.bad.add(0x2600000)
        rc, error = self.execute(data, nand, layout="sg350h")
        self.assertEqual(rc, 0, error)
        writes = [off for op, off in nand.events if op == "write"]
        self.assertTrue(writes)
        self.assertFalse(any(0x2600000 <= off < 0x2620000 for off in writes))
        self.assertTrue(all(0x2200000 <= off < 0x4200000 for off in writes))


if __name__ == "__main__":
    unittest.main(verbosity=2)
