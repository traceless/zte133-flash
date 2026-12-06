#!/usr/bin/env python3
"""Minimal TFTP server (RFC 1350) — read-only, octet mode. Pure stdlib."""
import socket, struct, sys, os, logging

logging.basicConfig(level=logging.INFO, format="[TFTP] %(message)s")

OP_RRQ = 1; OP_WRQ = 2; OP_DATA = 3; OP_ACK = 4; OP_ERR = 5

def send_err(sock, addr, code, msg):
    pkt = struct.pack("!HH", OP_ERR, code) + msg.encode() + b'\x00'
    sock.sendto(pkt, addr)

def serve_file(sock, addr, filename):
    try:
        path = os.path.abspath(os.path.join(ROOT, filename))
        if not path.startswith(ROOT + os.sep):
            send_err(sock, addr, 2, "illegal path"); return
        f = open(path, 'rb')
    except Exception as e:
        logging.error("open %s: %s", filename, e)
        send_err(sock, addr, 1, "not found"); return

    sz = os.path.getsize(path)
    logging.info("serving %s (%d bytes) to %s", filename, sz, addr)
    block = 0
    try:
        while True:
            data = f.read(512)
            block += 1
            pkt = struct.pack("!HH", OP_DATA, block) + data
            last_pkt = pkt
            sock.sendto(pkt, addr)
            sock.settimeout(3.0)
            retries = 0
            while True:
                try:
                    resp, raddr = sock.recvfrom(1024)
                except socket.timeout:
                    retries += 1
                    if retries > 3:
                        logging.error("gave up block %d", block); return
                    sock.sendto(last_pkt, addr); continue
                if raddr != addr: continue
                if len(resp) < 4: continue
                op, blk = struct.unpack("!HH", resp[:4])
                if op == OP_ACK and blk == block: break
                elif op == OP_ERR: logging.warning("client err"); return
            sock.settimeout(None)
            if len(data) < 512: break
    finally:
        f.close()
        sock.settimeout(None)
        logging.info("done %s", filename)

def main():
    global ROOT
    ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 69

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
    logging.info("listening on 0.0.0.0:%d root=%s", port, ROOT)

    while True:
        data, addr = sock.recvfrom(4096)
        if len(data) < 2: continue
        op = struct.unpack("!H", data[:2])[0]
        if op == OP_RRQ:
            rest = data[2:]
            parts = rest.split(b'\x00')
            filename = parts[0].decode()
            serve_file(sock, addr, filename)
        else:
            send_err(sock, addr, 4, "unsupported")

if __name__ == "__main__":
    main()
