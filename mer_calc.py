"""MERJni.calc 纯 Python 复现（sign + mask）。

sign:  T = reverse(Base64(content));  digest = HMAC-SHA1("9FF169D646A3", T)
       sign = Base64(prefix12 || digest)
mask:  key16 = sign[:8] + sign[-8:]
       pad = (8-(len(custom)+2)%8)%8
       header = [ (r0 & 0xF8) | pad ] + (pad+2) 个随机字节
       stream = header || custom || 0 填充到 8 的倍数
       C_i = P_{i-1} ^ C_{i-2} ^ E(P_i ^ C_{i-1})   (P0=C0=C-1=0)
       mask = Base64(C)
"""
import base64
import hashlib
import hmac
import os
import struct

KEY12 = b"9FF169D646A3"
DELTA = 0x9E3779B9
M = 0xFFFFFFFF


def tea_enc(v0, v1, k):
    s = 0
    for _ in range(16):
        s = (s + DELTA) & M
        v0 = (v0 + ((((v1 << 4) & M) + k[0]) ^ ((v1 + s) & M) ^ ((v1 >> 5) + k[1]))) & M
        v1 = (v1 + ((((v0 << 4) & M) + k[2]) ^ ((v0 + s) & M) ^ ((v0 >> 5) + k[3]))) & M
    return v0, v1


def tea_dec(v0, v1, k):
    s = (DELTA * 16) & M
    for _ in range(16):
        v1 = (v1 - ((((v0 << 4) & M) + k[2]) ^ ((v0 + s) & M) ^ ((v0 >> 5) + k[3]))) & M
        v0 = (v0 - ((((v1 << 4) & M) + k[0]) ^ ((v1 + s) & M) ^ ((v1 >> 5) + k[1]))) & M
        s = (s - DELTA) & M
    return v0, v1


def _k(key16):
    return struct.unpack(">4I", key16)


def _E(block, key16):
    v0, v1 = struct.unpack(">2I", block)
    c0, c1 = tea_enc(v0, v1, _k(key16))
    return struct.pack(">2I", c0, c1)


def _D(block, key16):
    v0, v1 = struct.unpack(">2I", block)
    p0, p1 = tea_dec(v0, v1, _k(key16))
    return struct.pack(">2I", p0, p1)


def _xor(*bs):
    r = bytearray(8)
    for b in bs:
        for i in range(8):
            r[i] ^= b[i]
    return bytes(r)


def digest20(content: bytes) -> bytes:
    t = base64.b64encode(content)[::-1]
    return hmac.new(KEY12, t, hashlib.sha1).digest()


def sign_of(content: bytes, prefix12: bytes) -> str:
    if len(prefix12) != 12:
        raise ValueError("prefix must be 12 bytes")
    return base64.b64encode(prefix12 + digest20(content)).decode()


def mask_of(custom: bytes, sign: str, header: bytes | None = None) -> str:
    key16 = (sign[:8] + sign[-8:]).encode()
    pad = (8 - (len(custom) + 2) % 8) % 8
    if header is None:
        header = bytes([os.urandom(1)[0] & 0xF8 | pad]) + os.urandom(pad + 2)
    assert len(header) == pad + 3 and (header[0] & 0x07) == pad, "bad header"
    stream = header + custom
    stream += b"\x00" * ((8 - len(stream) % 8) % 8)
    out = b""
    prevP = b"\x00" * 8
    prevC = b"\x00" * 8
    prevC2 = b"\x00" * 8
    for i in range(0, len(stream), 8):
        P = stream[i:i + 8]
        C = _xor(prevP, prevC2, _E(_xor(P, prevC), key16))
        out += C
        prevC2, prevC, prevP = prevC, C, P
    return base64.b64encode(out).decode()


def calc(content: bytes, custom: bytes, prefix12: bytes | None = None, header: bytes | None = None) -> str:
    if prefix12 is None:
        prefix12 = bytes(ord("A") + (b % 26) for b in os.urandom(12))
    sign = sign_of(content, prefix12)
    mask = mask_of(custom, sign, header)
    return sign + " " + mask


if __name__ == "__main__":
    # 1) 摘要校验（历史实测值）
    for content, expect in [
        (b"hello", "ea9852c6527c6f2867ed0d0ec3268e6e0f8523e5"),
        (b"", "3382f2de07c5a7d07e33d579bc7532fd34f3f481"),
        (b"abc", "7ce4e5b10a67d2a67826dddb814972dcdaaaafed"),
    ]:
        got = digest20(content).hex()
        print("digest", content, got, "OK" if got == expect else "MISMATCH")
    # 2) 真实样本整链复现：sign 前缀 TEdTSlpV… 时 mask 应为 I4w+HuXMuVsfJ+DTxN+Uhg==
    sign_real = "TEdTSlpVSk1QSEpB6phSxlJ8byhn7Q0OwyaObg+FI+U="
    prefix = base64.b64decode(sign_real)[:12]
    hdr = bytes.fromhex("09f6aa57")            # 真实明文 header（pad=1 → 4 字节）
    m = mask_of(b"a&b&c", sign_real, hdr)
    print("mask real:", m, "OK" if m == "I4w+HuXMuVsfJ+DTxN+Uhg==" else "MISMATCH")
    s = sign_of(b"hello", prefix)
    print("sign real:", s, "OK" if s == sign_real else "MISMATCH")
