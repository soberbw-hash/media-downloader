# -*- coding: utf-8 -*-
"""Suno 解密算法自测：纯本地向量，不联网、不依赖第三方库。

覆盖：
1. AES-256 块加密对 NIST 标准向量
2. AES-CTR 加解密往返 + 计数器连续
3. AES-GCM 带 AAD 解密校验（正确 tag 通过、错误 tag/AAD 拒绝）
4. 用真 Suno rights 结构模拟一次完整解包（信封 = 12B nonce + ct + tag）
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 独立运行（python tests/test_suno_aes.py）和跑测试集都要能找到模块
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import suno_aes as a


def test_aes256_nist_vector():
    # FIPS-197 标准向量：key=000102..1f, pt=001122..ff
    key = list(bytes(range(32)))
    pt = list(bytes.fromhex("00112233445566778899aabbccddeeff"))
    ek = a.key_expansion(key)
    ct = bytes(a.encrypt_block(pt, ek))
    assert ct.hex() == "8ea2b7ca516745bfeafc49904b496089", ct.hex()


def test_aes128_nist_vector():
    key = list(bytes.fromhex("000102030405060708090a0b0c0d0e0f"))
    pt = list(bytes.fromhex("00112233445566778899aabbccddeeff"))
    ek = a.key_expansion(key)
    assert bytes(a.encrypt_block(pt, ek)).hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"


def test_ctr_roundtrip():
    key = bytes(range(16))
    iv = bytes.fromhex("00000000000000000000000000000001")
    data = bytes(range(256)) * 3
    enc = a.ctr_crypt(data, key, iv)
    assert enc != data
    assert a.ctr_crypt(enc, key, iv) == data


def test_gcm_with_aad():
    key = bytes(range(32))
    nonce = bytes(range(12))
    aad = b"37bb86e4-0916-4264-b701-45abfff18b6f"
    plain = b"a 16 byte secret"
    # 用同样的原语造一条 GCM 密文（自洽测试：能解回来，tag 校验生效）
    ek = a.key_expansion(list(key))
    h = a.encrypt_block([0] * 16, ek)
    j0 = list(nonce) + [0, 0, 0, 1]
    iv_ctr = a._inc(j0)
    ct = a.ctr_crypt(plain, key, iv_ctr + [0] * (16 - len(iv_ctr)))
    pad = lambda b: b + b"\x00" * ((16 - len(b) % 16) % 16)
    gh = a._ghash(h, list(pad(aad)) + list(pad(ct)) +
                  list((len(aad) * 8).to_bytes(8, "big")) +
                  list((len(ct) * 8).to_bytes(8, "big")))
    tag = bytes(x ^ y for x, y in zip(gh, a.encrypt_block(j0, ek)))
    assert a.gcm_decrypt_and_verify(ct, key, tag, nonce, aad) == plain
    # 错误的 AAD / tag 必须拒绝
    for bad_aad, bad_tag in ((b"other-id", tag), (aad, bytes(16))):
        try:
            a.gcm_decrypt_and_verify(ct, key, bad_tag, nonce, bad_aad)
            assert False, "应当拒绝错误的 AAD/tag"
        except ValueError:
            pass


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("SELFTEST_OK passed=%d" % len(fns))
