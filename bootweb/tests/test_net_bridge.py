"""Real lwIP and bridge, entirely in-memory Ethernet; NO OS network interface."""
import ctypes as C
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from host.platform import INIT, NOW, POLL, Platform

FRAME_SEND = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p, C.c_size_t)
FRAME_RECV = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_size_t)
FRAME_POLL = C.CFUNCTYPE(C.c_int, C.c_void_p, FRAME_RECV, C.c_void_p)
RANDOM = C.CFUNCTYPE(C.c_uint32, C.c_void_p)


class Ethernet(C.Structure):
    _fields_ = [("context", C.c_void_p), ("mac", C.c_ubyte * 6), ("start", INIT),
                ("send", FRAME_SEND), ("poll", FRAME_POLL), ("now", NOW),
                ("random", RANDOM), ("watchdog", POLL)]


def checksum(data):
    data += bytes(len(data) % 2)
    value = sum(struct.unpack("!" + "H" * (len(data) // 2), data))
    while value >> 16:
        value = (value & 0xffff) + (value >> 16)
    return value ^ 0xffff


class NetTests(unittest.TestCase):
    def test_virtual_arp_tcp_stream_duplicates_checksum_and_disconnect(self):
        suffix = ".dll" if sys.platform == "win32" else ".so"
        path = ROOT / ".build" / ("bootweb-net-test" + suffix)
        if not path.is_file():
            self.skipTest("build with --test-net to test the actual native TCP bridge")
        lib = C.CDLL(str(path))
        lib.bw_lwip_bind.argtypes = [C.POINTER(Platform), C.POINTER(Ethernet)]
        lib.bw_lwip_bind.restype = C.c_int
        incoming, outgoing, callback_errors = [], [], []
        clock = [1000]
        pc, dev = bytes.fromhex("020000000002"), bytes.fromhex("020000000001")
        pcip, devip = bytes([192, 168, 9, 2]), bytes([192, 168, 9, 1])

        def transmit(ctx, p, n):
            outgoing.append(C.string_at(p, n))
            return 0

        def poll(ctx, receive, arg):
            clock[0] += 1
            try:
                while incoming:
                    data = incoming.pop(0)
                    receive(arg, data, len(data))
            except Exception as error:
                callback_errors.append(str(error))
                return -1
            return 0

        callbacks = [INIT(lambda ctx: 0), FRAME_SEND(transmit), FRAME_POLL(poll),
                     NOW(lambda ctx: clock[0]), RANDOM(lambda ctx: 0x84001337), POLL(lambda ctx: None)]
        ethernet = Ethernet(None, (C.c_ubyte * 6)(*dev), *callbacks)
        platform = Platform()
        self.assertEqual(lib.bw_lwip_bind(C.byref(platform), C.byref(ethernet)), 0)
        self.assertEqual(platform.nand.capabilities, 0)
        self.assertEqual(platform.listen(None, 0xc0a80901, 80), 0)
        # ARP request and response. Frames never leave Python memory.
        arp = struct.pack("!HHBBH", 1, 0x800, 6, 4, 1) + pc + pcip + bytes(6) + devip
        incoming.append(b"\xff" * 6 + pc + b"\x08\x06" + arp)
        platform.poll(None)
        self.assertTrue(any(frame[12:14] == b"\x08\x06" and frame[20:22] == b"\x00\x02" for frame in outgoing))
        outgoing.clear()

        def packet(seq, ack, flags, data=b"", *, port=40000):
            tcp = struct.pack("!HHIIBBHHH", port, 80, seq, ack, 5 << 4, flags, 16384, 0, 0) + data
            pseudo = pcip + devip + struct.pack("!BBH", 0, 6, len(tcp))
            tcp = tcp[:16] + struct.pack("!H", checksum(pseudo + tcp)) + tcp[18:]
            ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0, pcip, devip)
            ip = ip[:10] + struct.pack("!H", checksum(ip)) + ip[12:]
            return dev + pc + b"\x08\x00" + ip + tcp

        def decoded(frame):
            if frame[12:14] != b"\x08\x00":
                return None
            off = 14 + (frame[14] & 15) * 4
            seq, ack = struct.unpack_from("!II", frame, off + 4)
            size = (frame[off + 12] >> 4) * 4
            total = struct.unpack_from("!H", frame, 16)[0]
            return seq, ack, frame[off + 13], frame[off + size:14 + total]

        incoming.append(packet(1000, 0, 2))
        platform.poll(None)
        syn = next(decoded(frame) for frame in outgoing if decoded(frame) and decoded(frame)[2] & 0x12 == 0x12)
        outgoing.clear()
        server_seq = syn[0] + 1
        incoming.append(packet(1001, server_seq, 0x10))
        platform.poll(None)
        fd = platform.accept(None)
        self.assertGreater(fd, 0)
        request = b"GET /api/state HTTP/1.1\r\nHost: 192.168.9.1\r\n\r\n"
        incoming.append(packet(1001, server_seq, 0x18, request))
        platform.poll(None)
        buf = C.create_string_buffer(32768)
        n = platform.recv(None, fd, buf, len(buf), 20)
        self.assertEqual(buf.raw[:n], request)
        # Same TCP sequence retransmitted: no second request delivered.
        incoming.append(packet(1001, server_seq, 0x18, request))
        platform.poll(None)
        self.assertLess(platform.recv(None, fd, buf, len(buf), 5), 0)
        # Bad TCP checksum does not reach the upload stream.
        broken = bytearray(packet(1001 + len(request), server_seq, 0x18, b"BAD"))
        broken[-1] ^= 1
        incoming.append(bytes(broken))
        platform.poll(None)
        self.assertLess(platform.recv(None, fd, buf, len(buf), 5), 0)
        # Ring wrap across >16 KiB, drained with real TCP receive-window updates.
        client_seq = 1001 + len(request)
        for index in range(28):
            body = bytes([index]) * 1000
            incoming.append(packet(client_seq, server_seq, 0x18, body))
            platform.poll(None)
            n = platform.recv(None, fd, buf, len(buf), 20)
            self.assertEqual(buf.raw[:n], body)
            client_seq += len(body)
        response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
        outgoing.clear()
        self.assertEqual(platform.send(None, fd, response, len(response)), len(response))
        payloads = [decoded(frame)[3] for frame in outgoing if decoded(frame)]
        self.assertIn(response, payloads)
        incoming.append(packet(client_seq, server_seq + len(response), 0x10))
        platform.poll(None)
        incoming.append(packet(client_seq, server_seq + len(response), 0x14))
        platform.poll(None)
        self.assertEqual(platform.recv(None, fd, buf, len(buf), 20), 0)
        platform.close(None, fd)
        # Dropped connections before accept must not exhaust all stream slots.
        for index in range(4):
            port = 41000 + index
            outgoing.clear()
            incoming.append(packet(2000, 0, 2, port=port))
            platform.poll(None)
            syn = next(decoded(frame) for frame in outgoing if decoded(frame) and decoded(frame)[2] & 0x12 == 0x12)
            incoming.append(packet(2001, syn[0] + 1, 0x10, port=port))
            incoming.append(packet(2001, syn[0] + 1, 0x14, port=port))
            platform.poll(None)
        self.assertEqual(callback_errors, [])
        self.assertEqual(platform.nand.capabilities, 0)

    def test_virtual_dhcp_server_discover_request_nak_and_release(self):
        suffix = ".dll" if sys.platform == "win32" else ".so"
        path = ROOT / ".build" / ("bootweb-net-test" + suffix)
        if not path.is_file():
            self.skipTest("build with --test-net to test the actual native TCP bridge")
        if os.environ.get("BW_NET_DHCP_CHILD") != "1":
            env = dict(os.environ, BW_NET_DHCP_CHILD="1")
            proc = subprocess.run(
                [sys.executable, "-m", "unittest",
                 "test_net_bridge.NetTests.test_virtual_dhcp_server_discover_request_nak_and_release"],
                cwd=str(ROOT / "tests"), env=env, capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            return
        lib = C.CDLL(str(path))
        lib.bw_lwip_bind.argtypes = [C.POINTER(Platform), C.POINTER(Ethernet)]
        lib.bw_lwip_bind.restype = C.c_int
        incoming, outgoing, callback_errors = [], [], []
        clock = [1000]
        dev = bytes.fromhex("020000000001")
        pc1 = bytes.fromhex("020000000002")
        pc2 = bytes.fromhex("020000000003")

        def transmit(ctx, p, n):
            outgoing.append(C.string_at(p, n))
            return 0

        def poll(ctx, receive, arg):
            clock[0] += 1
            try:
                while incoming:
                    data = incoming.pop(0)
                    receive(arg, data, len(data))
            except Exception as error:
                callback_errors.append(str(error))
                return -1
            return 0

        callbacks = [INIT(lambda ctx: 0), FRAME_SEND(transmit), FRAME_POLL(poll),
                     NOW(lambda ctx: clock[0]), RANDOM(lambda ctx: 0x84001337), POLL(lambda ctx: None)]
        ethernet = Ethernet(None, (C.c_ubyte * 6)(*dev), *callbacks)
        platform = Platform()
        self.assertEqual(lib.bw_lwip_bind(C.byref(platform), C.byref(ethernet)), 0)
        self.assertEqual(platform.listen(None, 0xc0a80901, 80), 0)
        outgoing.clear()  # discard initial gratuitous ARP emitted on link-up

        def build_dhcp(src_mac, xid, options, *, flags=0, ciaddr=b"\x00\x00\x00\x00",
                       src_ip=b"\x00\x00\x00\x00", dst_ip=b"\xff\xff\xff\xff",
                       dst_mac=b"\xff\xff\xff\xff\xff\xff", bad_udp_csum=False):
            bootp = bytearray(240)
            bootp[0:4] = bytes([1, 1, 6, 0])
            struct.pack_into("!IHH", bootp, 4, xid, 0, flags)
            bootp[12:16] = ciaddr
            bootp[28:34] = src_mac
            bootp[236:240] = bytes([0x63, 0x82, 0x53, 0x63])
            payload = bytes(bootp) + options + b"\xff"
            if len(payload) < 300:
                payload += bytes(300 - len(payload))
            udp = struct.pack("!HHHH", 68, 67, 8 + len(payload), 0) + payload
            pseudo = src_ip + dst_ip + struct.pack("!BBH", 0, 17, len(udp))
            ucsum = checksum(pseudo + udp) or 0xffff
            if bad_udp_csum:
                ucsum ^= 1
            udp = udp[:6] + struct.pack("!H", ucsum) + udp[8:]
            ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 1, 0, 64, 17, 0, src_ip, dst_ip)
            ip = ip[:10] + struct.pack("!H", checksum(ip)) + ip[12:]
            return dst_mac + src_mac + b"\x08\x00" + ip + udp

        def parse_dhcp(frame):
            self.assertEqual(frame[12:14], b"\x08\x00")
            ihl = (frame[14] & 0x0f) * 4
            ip = frame[14:14 + ihl]
            self.assertEqual(checksum(ip), 0)
            self.assertEqual(ip[9], 17)
            udp_start = 14 + ihl
            sport, dport, ulen, ucsum = struct.unpack_from("!HHHH", frame, udp_start)
            self.assertEqual((sport, dport), (67, 68))
            pseudo = ip[12:20] + struct.pack("!BBH", 0, 17, ulen)
            self.assertEqual(checksum(pseudo + frame[udp_start:udp_start + ulen]), 0)
            dhcp = frame[udp_start + 8:udp_start + ulen]
            self.assertEqual(dhcp[0:3], bytes([2, 1, 6]))
            self.assertEqual(dhcp[236:240], bytes([0x63, 0x82, 0x53, 0x63]))
            opts = {}
            pos = 240
            while pos < len(dhcp):
                opt = dhcp[pos]
                pos += 1
                if opt == 0:
                    continue
                if opt == 255:
                    break
                olen = dhcp[pos]
                opts[opt] = dhcp[pos + 1:pos + 1 + olen]
                pos += 1 + olen
            return {
                "dst_mac": frame[0:6],
                "src_ip": ip[12:16],
                "dst_ip": ip[16:20],
                "xid": struct.unpack_from("!I", dhcp, 4)[0],
                "yiaddr": dhcp[16:20],
                "siaddr": dhcp[20:24],
                "chaddr": dhcp[28:34],
                "opts": opts,
            }

        # Bad UDP checksum must be ignored.
        incoming.append(build_dhcp(pc1, 0x11223344, bytes([53, 1, 1]), bad_udp_csum=True))
        platform.poll(None)
        self.assertEqual(outgoing, [])

        # DISCOVER (broadcast flag set) -> OFFER 192.168.9.100 via broadcast.
        incoming.append(build_dhcp(pc1, 0x11223344, bytes([53, 1, 1]), flags=0x8000))
        platform.poll(None)
        self.assertEqual(len(outgoing), 1)
        offer = parse_dhcp(outgoing.pop(0))
        self.assertEqual(offer["dst_mac"], b"\xff" * 6)
        self.assertEqual(offer["dst_ip"], b"\xff\xff\xff\xff")
        self.assertEqual(offer["xid"], 0x11223344)
        self.assertEqual(offer["yiaddr"], bytes([192, 168, 9, 100]))
        self.assertEqual(offer["opts"][53], b"\x02")
        self.assertEqual(offer["opts"][1], bytes([255, 255, 255, 0]))
        self.assertEqual(offer["opts"][3], bytes([192, 168, 9, 1]))
        self.assertEqual(offer["opts"][54], bytes([192, 168, 9, 1]))

        # REQUEST for stale foreign IP -> DHCPNAK so client immediately rediscovers.
        incoming.append(build_dhcp(pc1, 0x22334455, bytes([53, 1, 3, 50, 4, 192, 168, 1, 50])))
        platform.poll(None)
        self.assertEqual(len(outgoing), 1)
        nak = parse_dhcp(outgoing.pop(0))
        self.assertEqual(nak["dst_mac"], b"\xff" * 6)
        self.assertEqual(nak["dst_ip"], b"\xff\xff\xff\xff")
        self.assertEqual(nak["yiaddr"], b"\x00\x00\x00\x00")
        self.assertEqual(nak["opts"][53], b"\x06")

        # REQUEST for offered IP (unicast reply) -> DHCPACK to pc1 MAC and 192.168.9.100.
        req_opts = bytes([53, 1, 3, 50, 4, 192, 168, 9, 100, 54, 4, 192, 168, 9, 1])
        incoming.append(build_dhcp(pc1, 0x33445566, req_opts))
        platform.poll(None)
        self.assertEqual(len(outgoing), 1)
        ack = parse_dhcp(outgoing.pop(0))
        self.assertEqual(ack["dst_mac"], pc1)
        self.assertEqual(ack["dst_ip"], bytes([192, 168, 9, 100]))
        self.assertEqual(ack["yiaddr"], bytes([192, 168, 9, 100]))
        self.assertEqual(ack["opts"][53], b"\x05")

        # Second client gets next pool address 192.168.9.101.
        incoming.append(build_dhcp(pc2, 0x44556677, bytes([53, 1, 1])))
        platform.poll(None)
        self.assertEqual(len(outgoing), 1)
        offer2 = parse_dhcp(outgoing.pop(0))
        self.assertEqual(offer2["yiaddr"], bytes([192, 168, 9, 101]))
        self.assertEqual(offer2["dst_mac"], pc2)

        # RELEASE frees pc1 slot; next DISCOVER from pc2 keeps .101, new pc3 can reuse .100.
        incoming.append(build_dhcp(pc1, 0x55667788, bytes([53, 1, 7, 54, 4, 192, 168, 9, 1]),
                                   ciaddr=bytes([192, 168, 9, 100]),
                                   src_ip=bytes([192, 168, 9, 100]),
                                   dst_ip=bytes([192, 168, 9, 1]), dst_mac=dev))
        platform.poll(None)
        self.assertEqual(outgoing, [])
        pc3 = bytes.fromhex("020000000004")
        incoming.append(build_dhcp(pc3, 0x66778899, bytes([53, 1, 1])))
        platform.poll(None)
        offer3 = parse_dhcp(outgoing.pop(0))
        self.assertEqual(offer3["yiaddr"], bytes([192, 168, 9, 100]))

        # Request directed at another Server ID must be ignored.
        other_srv = bytes([53, 1, 3, 50, 4, 192, 168, 9, 100, 54, 4, 192, 168, 9, 254])
        incoming.append(build_dhcp(pc3, 0x778899aa, other_srv))
        platform.poll(None)
        self.assertEqual(outgoing, [])
        self.assertEqual(callback_errors, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
