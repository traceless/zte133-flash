#!/usr/bin/env python3
"""Build the exact C validator for the host, plus an unadapted AArch64 ELF.

Use a local Zig 0.14.1 path; nothing is installed system-wide or downloaded.
The separate synthetic test DLL can NEVER be linked into the AArch64 output.
"""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [ROOT / "src" / (name + ".c") for name in
           ("hash", "json", "fdt", "layout", "package", "ubi", "flash", "env", "task", "http", "entry_gate")]
def lwip_sources(path):
    core = [path / ("core/" + x + ".c") for x in
            ("init", "def", "inet_chksum", "ip", "mem", "memp", "netif", "pbuf",
             "stats", "sys", "tcp", "tcp_in", "tcp_out", "timeouts")]
    return (core + [path / ("core/ipv4/" + x + ".c") for x in ("etharp", "icmp", "ip4", "ip4_addr")]
            + [path / "netif/ethernet.c", ROOT / "adapter/lwip/bridge.c"])


def main():
    default_zig = (ROOT / ".build/toolchain/zig-x86_64-windows-0.14.1/zig.exe"
                   if sys.platform == "win32"
                   else ROOT / ".build/toolchain/zig-x86_64-linux-0.14.1/zig")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zig", type=Path, default=default_zig)
    parser.add_argument("--board", choices=("f7005", "sg350h", "d840l"), default="f7005",
                        help="select native adapter constants/output name")
    parser.add_argument("--host-only", action="store_true")
    parser.add_argument("--test-core", action="store_true", help="also build isolated synthetic-NAND test DLL")
    parser.add_argument("--test-net", action="store_true", help="also build the in-memory Ethernet/TCP test DLL")
    parser.add_argument("--test-service", action="store_true", help="also build the isolated native HTTP service test DLL")
    parser.add_argument("--ubsan", action="store_true", help="trap undefined behavior in HOST libraries only")
    parser.add_argument("--lwip-dir", type=Path, default=ROOT / ".build/deps/lwip-2.2.0/src",
                        help="pinned BSD lwIP source tree only; no foreign board drivers are used")
    parser.add_argument("--vendor-ram", action="store_true",
                        help="link the gate-locked read-only attach (BW_VENDOR_RAM_ENABLE=1); "
                             "default stays the unconditional hard stop")
    parser.add_argument("--vendor-write", action="store_true",
                        help="ALSO enable the measured erase/page-write/reset callbacks "
                             "(BW_VENDOR_WRITE_ENABLE=1; implies --vendor-ram; root+kernel only)")
    parser.add_argument("--f7005-base", metavar="SHA256", default="",
                        help="expected SHA256 of the F7005 read-only 0x0..0x20000 block. "
                             "Empty logs the measured value and fails closed")
    parser.add_argument("--sg350h-base", metavar="SHA256", default="",
                        help="expected SHA256 of the SG350H boot 0x0..0x20000 block. "
                             "Empty logs the measured value and fails closed")
    parser.add_argument("--d840l-base", metavar="SHA256", default="",
                        help="expected SHA256 of the SK-D840L u-boot 0x0..0x20000 block. "
                             "Empty logs the measured value and fails closed")
    parser.add_argument("--vendor-debug", action="store_true",
                        help="verbose bring-up log (BW_VENDOR_DEBUG=1) for a new U-Boot build")
    parser.add_argument("--f7005-write-test", action="store_true",
                        help="ALSO enable the F7005 erase/page-write path and run a single-block "
                             "erase/write/verify/erase test inside the kernel window, choosing "
                             "only an already-erased block "
                             "(BW_F7005_WRITE_TEST=1; requires --vendor-ram)")
    args = parser.parse_args()
    if args.vendor_write:
        args.vendor_ram = True
    if args.f7005_write_test and not args.vendor_ram:
        parser.error("--f7005-write-test requires --vendor-ram")
    if args.f7005_write_test and args.board != "f7005":
        parser.error("--f7005-write-test is F7005-only")
    zig = args.zig.resolve()
    if not zig.is_file():
        parser.error("provide --zig; no compiler was found")
    build = ROOT / ".build"
    build.mkdir(exist_ok=True)
    flags = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fno-builtin",
             "-I" + str(ROOT / "include"), "-I" + str(ROOT / "src"), "-I" + str(build)]
    suffix = ".dll" if sys.platform == "win32" else ".so"
    fake_f7005 = hashlib.sha256(b"B" * 0x20000).hexdigest()
    fake_sg350h = hashlib.sha256(b"S" * 0x20000).hexdigest()
    fake_d840l = hashlib.sha256(b"D" * 0x20000).hexdigest()
    host_flags = [*flags, *(["-fsanitize=undefined", "-fsanitize-trap=undefined"] if args.ubsan else [])]
    command = [str(zig), "cc", *host_flags, *map(str, SOURCES), "-shared"]
    if sys.platform != "win32":
        command += ["-fPIC"]
    subprocess.run([*command, '-DBW_BASE_F7005="' + args.f7005_base + '"',
                    '-DBW_BASE_SG350H="' + args.sg350h_base + '"',
                    '-DBW_BASE_D840L="' + args.d840l_base + '"',
                    "-o", str(build / ("bootweb" + suffix))], check=True)
    if args.test_core:
        subprocess.run([*command, '-DBW_TEST_BASE="' + fake_f7005 + '"',
                        '-DBW_TEST_BASE_F7005="' + fake_f7005 + '"',
                        '-DBW_TEST_BASE_SG350H="' + fake_sg350h + '"',
                        '-DBW_TEST_BASE_D840L="' + fake_d840l + '"', "-o",
                        str(build / ("bootweb-test" + suffix))], check=True)
    if not args.host_only or args.test_service:
        html = (ROOT / "web/index.html").read_bytes()
        if len(html) > 32768:
            parser.error("single-file page exceeds 32 KiB")
        (build / "web.inc").write_text(
            "static const unsigned char bw_page[]={" + ",".join(map(str, html)) + "};\n",
            encoding="utf-8", newline="\n")
    if args.test_service:
        subprocess.run([*command, str(ROOT / "src/service.c"),
                        '-DBW_TEST_BASE="' + fake_f7005 + '"',
                        '-DBW_TEST_BASE_F7005="' + fake_f7005 + '"',
                        '-DBW_TEST_BASE_SG350H="' + fake_sg350h + '"',
                        '-DBW_TEST_BASE_D840L="' + fake_d840l + '"',
                        "-o", str(build / ("bootweb-service-test" + suffix))], check=True)
    if not args.host_only or args.test_net:
        lwip = args.lwip_dir.resolve()
        net_sources = lwip_sources(lwip)
        if not all(p.is_file() for p in net_sources):
            parser.error("provide --lwip-dir pointing to a complete lwIP src/ directory")
    if args.test_net:
        subprocess.run([str(zig), "cc", *host_flags, "-I" + str(ROOT / "adapter/lwip"),
                        "-I" + str(lwip / "include"), *map(str, net_sources),
                        str(ROOT / "src/hash.c"), "-shared", *([] if sys.platform == "win32" else ["-fPIC"]),
                        "-o", str(build / ("bootweb-net-test" + suffix))], check=True)
    if not args.host_only:
        prefix = {"sg350h": "bootweb-sg350h", "d840l": "bootweb-d840l"}.get(args.board, "bootweb")
        if args.vendor_ram:
            define = ["-DBW_VENDOR_RAM_ENABLE=1",
                      '-DBW_BASE_F7005="' + args.f7005_base + '"',
                      '-DBW_BASE_SG350H="' + args.sg350h_base + '"',
                      '-DBW_BASE_D840L="' + args.d840l_base + '"']
            if args.board == "sg350h":
                define.append("-DBW_SG350H=1")
            elif args.board == "d840l":
                define.append("-DBW_D840L=1")
            if args.vendor_write:
                define.append("-DBW_VENDOR_WRITE_ENABLE=1")
                name = prefix + "-write"
            else:
                name = prefix + "-ram"
            if args.vendor_debug:
                define.append("-DBW_VENDOR_DEBUG=1")
                name += "-debug"
            if args.f7005_write_test:
                define.append("-DBW_F7005_WRITE_TEST=1")
                name += "-wtest"
            attach = [str(ROOT / "adapter/vendor_ram.c"), *define]
        else:
            attach = [str(ROOT / "adapter/vendor_unverified.c")]
            name = prefix + "-unadapted"
        elf = build / (name + ".elf")
        link = ["-Wl,-T," + str(ROOT / "adapter/standalone.ld"), "-Wl,-e,bootweb_standalone"]
        subprocess.run([str(zig), "cc", *flags, "-target", "aarch64-freestanding-none",
                        "-ffreestanding", "-ffixed-x18", "-fno-stack-protector", "-mno-outline-atomics", "-nostdlib",
                        "-I" + str(ROOT / "adapter/lwip"), "-I" + str(lwip / "include"),
                        *map(str, net_sources),
                        *map(str, SOURCES), str(ROOT / "src/service.c"),
                        *attach, str(ROOT / "adapter/entry.c"),
                        *link, "-o", str(elf)], check=True)
        subprocess.run([str(zig), "objcopy", "--output-target", "binary", str(elf),
                        str(build / (name + ".bin"))], check=True)
    if args.vendor_write:
        print("Built C core. WRITE build: erase/page-write/reset are live for root+kernel; "
              "u-boot/env/bootweb/parameter tags stay locked. No device was contacted.")
    elif args.f7005_write_test:
        print("Built C core. F7005 WRITE TEST build: erase/_write_oob run once on an "
              "already-erased block in 0xb00000..0xf00000, then the block is erased again. "
              "No other partition is written.")
    elif args.vendor_ram:
        print("Built C core. RAM read-only build: writes/reset stay -1. No device was contacted.")
    else:
        print("Built C core. Native output is UNADAPTED / NOT FLASHABLE; no device was contacted.")


if __name__ == "__main__":
    main()
