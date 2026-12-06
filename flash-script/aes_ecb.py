#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯 Python AES-ECB（零填充），供 zteonu_telnet.py 使用。

只实现 ECB，不提供 CBC/GCM；密钥支持 16/24/32 字节（AES-128/192/256）。
协议数据量很小，优先代码可读性，不做侧信道防护。

对外接口与原 pycryptodome 封装保持一致：
  ecb_encrypt(data, key) -> bytes
  ecb_decrypt(data, key) -> bytes
"""

SBOX = (
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5,
    0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0,
    0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc,
    0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a,
    0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0,
    0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b,
    0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85,
    0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5,
    0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17,
    0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88,
    0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c,
    0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9,
    0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6,
    0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e,
    0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94,
    0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68,
    0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
)

INV_SBOX = [0] * 256
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i

RCON = (
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80,
    0x1b, 0x36, 0x6c, 0xd8, 0xab, 0x4d,
)


def _xtime(a):
    a <<= 1
    return (a ^ 0x1b) & 0xff if a & 0x100 else a & 0xff


_MUL2 = [_xtime(i) for i in range(256)]
_MUL3 = [_MUL2[i] ^ i for i in range(256)]


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xff
        if hi:
            a ^= 0x1b
        b >>= 1
    return p


_MUL9 = [_gmul(i, 9) for i in range(256)]
_MUL11 = [_gmul(i, 11) for i in range(256)]
_MUL13 = [_gmul(i, 13) for i in range(256)]
_MUL14 = [_gmul(i, 14) for i in range(256)]


def _expand_key(key):
    nk = len(key) // 4
    if nk not in (4, 6, 8):
        raise ValueError("AES key must be 16, 24 or 32 bytes")
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = w[i - 1][:]
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])

    round_keys = []
    for r in range(nr + 1):
        rk = []
        for word in w[4 * r:4 * r + 4]:
            rk.extend(word)
        round_keys.append(rk)
    return nr, round_keys


def _add_round_key(s, rk):
    for i in range(16):
        s[i] ^= rk[i]


def _sub_bytes(s):
    for i in range(16):
        s[i] = SBOX[s[i]]


def _inv_sub_bytes(s):
    for i in range(16):
        s[i] = INV_SBOX[s[i]]


def _shift_rows(s):
    # 状态按列存放：s[4*c + r]
    old = s[:]
    for r in range(1, 4):
        for c in range(4):
            s[4 * c + r] = old[4 * ((c + r) % 4) + r]


def _inv_shift_rows(s):
    old = s[:]
    for r in range(1, 4):
        for c in range(4):
            s[4 * c + r] = old[4 * ((c - r) % 4) + r]


def _mix_columns(s):
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        s[i] = _MUL2[a0] ^ _MUL3[a1] ^ a2 ^ a3
        s[i + 1] = a0 ^ _MUL2[a1] ^ _MUL3[a2] ^ a3
        s[i + 2] = a0 ^ a1 ^ _MUL2[a2] ^ _MUL3[a3]
        s[i + 3] = _MUL3[a0] ^ a1 ^ a2 ^ _MUL2[a3]


def _inv_mix_columns(s):
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        s[i] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
        s[i + 1] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
        s[i + 2] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
        s[i + 3] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]


class AES:
    """单块 AES（16 字节），密钥 16/24/32 字节。"""

    def __init__(self, key):
        self.nr, self.round_keys = _expand_key(bytes(key))

    def encrypt_block(self, block):
        if len(block) != 16:
            raise ValueError("block must be 16 bytes")
        s = list(block)
        _add_round_key(s, self.round_keys[0])
        for r in range(1, self.nr):
            _sub_bytes(s)
            _shift_rows(s)
            _mix_columns(s)
            _add_round_key(s, self.round_keys[r])
        _sub_bytes(s)
        _shift_rows(s)
        _add_round_key(s, self.round_keys[self.nr])
        return bytes(s)

    def decrypt_block(self, block):
        if len(block) != 16:
            raise ValueError("block must be 16 bytes")
        s = list(block)
        _add_round_key(s, self.round_keys[self.nr])
        for r in range(self.nr - 1, 0, -1):
            _inv_shift_rows(s)
            _inv_sub_bytes(s)
            _add_round_key(s, self.round_keys[r])
            _inv_mix_columns(s)
        _inv_shift_rows(s)
        _inv_sub_bytes(s)
        _add_round_key(s, self.round_keys[0])
        return bytes(s)


def _pad(data):
    if len(data) % 16:
        return data + b"\x00" * (16 - len(data) % 16)
    return data


def ecb_encrypt(data, key):
    """AES-ECB 加密，零填充到 16 字节倍数。"""
    data = _pad(data)
    if not data:
        return b""
    cipher = AES(key)
    return b"".join(
        cipher.encrypt_block(data[i:i + 16])
        for i in range(0, len(data), 16)
    )


def ecb_decrypt(data, key):
    """AES-ECB 解密，零填充后解密，并去掉尾部 0x00（与原实现一致）。"""
    data = _pad(data)
    if not data:
        return b""
    cipher = AES(key)
    return b"".join(
        cipher.decrypt_block(data[i:i + 16])
        for i in range(0, len(data), 16)
    ).rstrip(b"\x00")


def _selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("  PASS " if cond else "  FAIL ") + name)
        ok = ok and bool(cond)

    pt = bytes.fromhex("00112233445566778899aabbccddeeff")
    vectors = (
        ("AES-128", "000102030405060708090a0b0c0d0e0f",
         "69c4e0d86a7b0430d8cdb78070b4c55a"),
        ("AES-192", "000102030405060708090a0b0c0d0e0f"
                    "1011121314151617",
         "dda97ca4864cdfe06eaf70a0ec0d7191"),
        ("AES-256", "000102030405060708090a0b0c0d0e0f"
                    "101112131415161718191a1b1c1d1e1f",
         "8ea2b7ca516745bfeafc49904b496089"),
    )
    for name, key_hex, ct_hex in vectors:
        key = bytes.fromhex(key_hex)
        ct = bytes.fromhex(ct_hex)
        cipher = AES(key)
        check("%s FIPS-197 encrypt" % name, cipher.encrypt_block(pt) == ct)
        check("%s FIPS-197 decrypt" % name, cipher.decrypt_block(ct) == pt)

    key24 = bytes(range(24))
    payload = b"CheckLoginAuth.gch?&version61&user=CMCCAdmin&pass=aDm8H%5m"
    check("zero-padding round trip", ecb_decrypt(ecb_encrypt(payload, key24), key24) == payload)
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if _selftest() else 1)
