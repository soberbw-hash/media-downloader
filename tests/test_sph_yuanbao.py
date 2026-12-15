# -*- coding: utf-8 -*-
"""视频号本地解析（元宝 + ISAAC-64）回归测试。

全部离线：ISAAC-64 用固定种子比对已知参考实现，元宝/feed 接口用打桩，
不联网、不依赖真实 Cookie。核心断言是「与上游 MIT 项目逐字节一致」。
"""
import os
import sys
import struct
import json
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import sph

OK = 0
FAIL = 0


def check(cond, msg):
    global OK, FAIL
    if cond:
        OK += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def section(name):
    print("--", name)


# ── 1. 参考 ISAAC-64（从上游 MIT 项目移植，作为逐字节基准）────────
class RefISAAC64:
    def __init__(self, key_uint64):
        self.rand_cnt = 255
        self.aa = 0; self.bb = 0; self.cc = 0
        self.seed = [0] * 256
        self.mm = [0] * 256
        self.seed[0] = key_uint64
        self.rand64_init()

    def mix(self, a, b, c, d, e, f, g, h):
        mask = 0xFFFFFFFFFFFFFFFF
        a = (a - e) & mask; f = (f ^ (h >> 9)) & mask; h = (h + a) & mask
        b = (b - f) & mask; g = (g ^ ((a << 9) & mask)) & mask; a = (a + b) & mask
        c = (c - g) & mask; h = (h ^ (b >> 23)) & mask; b = (b + c) & mask
        d = (d - h) & mask; a = (a ^ ((c << 15) & mask)) & mask; c = (c + d) & mask
        e = (e - a) & mask; b = (b ^ (d >> 14)) & mask; d = (d + e) & mask
        f = (f - b) & mask; c = (c ^ ((e << 20) & mask)) & mask; e = (e + f) & mask
        g = (g - c) & mask; d = (d ^ (f >> 17)) & mask; f = (f + g) & mask
        h = (h - d) & mask; e = (e ^ ((g << 14) & mask)) & mask; g = (g + h) & mask
        return a, b, c, d, e, f, g, h

    def rand64_init(self):
        golden = 0x9e3779b97f4a7c13
        a = b = c = d = e = f = g = h = golden
        for _ in range(4):
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
        for i in range(0, 256, 8):
            a = (a + self.seed[i]) & 0xFFFFFFFFFFFFFFFF
            b = (b + self.seed[i+1]) & 0xFFFFFFFFFFFFFFFF
            c = (c + self.seed[i+2]) & 0xFFFFFFFFFFFFFFFF
            d = (d + self.seed[i+3]) & 0xFFFFFFFFFFFFFFFF
            e = (e + self.seed[i+4]) & 0xFFFFFFFFFFFFFFFF
            f = (f + self.seed[i+5]) & 0xFFFFFFFFFFFFFFFF
            g = (g + self.seed[i+6]) & 0xFFFFFFFFFFFFFFFF
            h = (h + self.seed[i+7]) & 0xFFFFFFFFFFFFFFFF
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
            self.mm[i] = a; self.mm[i+1] = b; self.mm[i+2] = c; self.mm[i+3] = d
            self.mm[i+4] = e; self.mm[i+5] = f; self.mm[i+6] = g; self.mm[i+7] = h
        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & 0xFFFFFFFFFFFFFFFF
            b = (b + self.mm[i+1]) & 0xFFFFFFFFFFFFFFFF
            c = (c + self.mm[i+2]) & 0xFFFFFFFFFFFFFFFF
            d = (d + self.mm[i+3]) & 0xFFFFFFFFFFFFFFFF
            e = (e + self.mm[i+4]) & 0xFFFFFFFFFFFFFFFF
            f = (f + self.mm[i+5]) & 0xFFFFFFFFFFFFFFFF
            g = (g + self.mm[i+6]) & 0xFFFFFFFFFFFFFFFF
            h = (h + self.mm[i+7]) & 0xFFFFFFFFFFFFFFFF
            a, b, c, d, e, f, g, h = self.mix(a, b, c, d, e, f, g, h)
            self.mm[i] = a; self.mm[i+1] = b; self.mm[i+2] = c; self.mm[i+3] = d
            self.mm[i+4] = e; self.mm[i+5] = f; self.mm[i+6] = g; self.mm[i+7] = h
        self.isaac64()

    def isaac64(self):
        self.cc = (self.cc + 1) & 0xFFFFFFFFFFFFFFFF
        self.bb = (self.bb + self.cc) & 0xFFFFFFFFFFFFFFFF
        for i in range(256):
            rem = i % 4
            if rem == 0:
                self.aa = (~(self.aa ^ (self.aa << 21))) & 0xFFFFFFFFFFFFFFFF
            elif rem == 1:
                self.aa = (self.aa ^ (self.aa >> 5)) & 0xFFFFFFFFFFFFFFFF
            elif rem == 2:
                self.aa = (self.aa ^ (self.aa << 12)) & 0xFFFFFFFFFFFFFFFF
            elif rem == 3:
                self.aa = (self.aa ^ (self.aa >> 33)) & 0xFFFFFFFFFFFFFFFF
            self.aa = (self.aa + self.mm[(i + 128) % 256]) & 0xFFFFFFFFFFFFFFFF
            x = self.mm[i]
            y = (self.mm[(x >> 3) % 256] + self.aa + self.bb) & 0xFFFFFFFFFFFFFFFF
            self.mm[i] = y
            self.bb = (self.mm[(y >> 11) % 256] + x) & 0xFFFFFFFFFFFFFFFF
            self.seed[i] = self.bb

    def isaac_random(self):
        result = self.seed[self.rand_cnt]
        if self.rand_cnt == 0:
            self.isaac64(); self.rand_cnt = 255
        else:
            self.rand_cnt -= 1
        return result


def ref_decrypt(data, key, enc_len=131072):
    if len(data) == 0:
        return
    inst = RefISAAC64(key)
    n = min(len(data), enc_len)
    for i in range(0, n, 8):
        stream = struct.pack(">Q", inst.isaac_random())
        for j in range(8):
            idx = i + j
            if idx >= n:
                return
            data[idx] ^= stream[j]


section("ISAAC-64 逐字节兼容上游")
for key in (0, 1, 2, 12345, 0xDEADBEEF, 2**64 - 1):
    ref = RefISAAC64(key)
    mine = sph._ISAAC64(key)
    rs = [ref.isaac_random() for _ in range(1000)]
    ms = [mine.rand64() for _ in range(1000)]
    check(rs == ms, "随机流一致 key=%d" % key)
    a = bytearray(bytes((i * 37 + 11) % 256 for i in range(200000)))
    b = bytearray(a)
    ref_decrypt(a, key)
    sph.decrypt(b, key)
    check(a == b, "解密结果一致 key=%d" % key)

section("解密不变量")
d = bytearray(bytes(range(256)) * 600)      # 153600 字节，跨过 128KB
orig = bytes(d)
sph.decrypt(d, 777)
check(bytes(d) != orig, "加密头确实改变")
check(bytes(d)[sph.ENC_LEN:] == orig[sph.ENC_LEN:], "128KB 之后保持明文")
sph.decrypt(d, 777)
check(bytes(d) == orig, "同 key 解密两次还原")
sph.decrypt(bytearray(), 777) is None
check(True, "空数据不崩")

section("链接识别")
check(sph.share_id("https://weixin.qq.com/sph/AbCd1234") == "AbCd1234", "分享 id 提取")
check(sph.share_id("https://weixin.qq.com/sph/abc") == "", "短 id 不认")
check(sph.is_direct("https://finder.video.qq.com/251/20302/stodownload?encfilekey=x&token=y"), "直链识别")
check(not sph.is_direct("https://weixin.qq.com/sph/AbCd1234"), "分享链接不是直链")
check(not sph.is_direct("https://finder.video.qq.com/other"), "非 stodownload 不算直链")

section("高清优选")
info = {"media": "u_main", "h264": "u_264", "h265": "u_265"}
check(sph._pick_media(info, "best") == "u_265", "best 选 h265")
check(sph._pick_media(info, "1080") == "u_265", "1080 选 h265")
check(sph._pick_media(info, "worst") == "u_264", "低档选 h264")
check(sph._pick_media({"media": "u_main", "h264": "", "h265": ""}, "best") == "u_main", "缺档回退主地址")
check(sph._pick_media({}, "best") == "", "空信息返回空")

section("元宝两步解析（打桩）")
class FakeResp:
    def __init__(self, payload):
        self._p = json.dumps(payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self._p

class FakeOpener:
    def __init__(self, results):
        self.results = results
        self.calls = []
    def open(self, req, timeout=None):
        self.calls.append((req.full_url, req.data, dict(req.headers)))
        return FakeResp(self.results[len(self.calls) - 1])

playable = "https://channels.weixin.qq.com/x?token=TOK123&eid=EID456"
res1 = {"code": 0, "data": {"playable_url": playable}}
feed = {"errCode": 0, "data": {
    "feedInfo": {
        "description": "测试视频", "videoUrl": "https://v/main",
        "h264VideoInfo": {"videoUrl": "https://v/264"},
        "h265VideoInfo": {"videoUrl": "https://v/265"},
        "decodeKey": "12345", "coverUrl": "https://img/cover",
    },
    "authorInfo": {"nickname": "某博主"},
}}

orig_req = sph._yuanbao_request
orig_cookie = sph._yuanbao_cookie
try:
    calls = []
    def fake_req(url, payload, headers, op, timeout):
        calls.append((url, payload, headers))
        return res1 if "yuanbao.tencent.com" in url else feed
    sph._yuanbao_request = fake_req
    sph._yuanbao_cookie = lambda: "hy_token=abc; sessionid=def"
    got = sph.yuanbao_resolve("https://weixin.qq.com/sph/AbCd1234")
    check(got["title"] == "测试视频", "标题提取")
    check(got["author"] == "某博主", "作者提取")
    check(got["h265"] == "https://v/265", "h265 地址")
    check(got["decode_key"] == "12345", "decodeKey 提取")
    check(len(calls) == 2, "两步请求")
    check(calls[0][1] == {"type": "video_channel_url", "url": "https://weixin.qq.com/sph/AbCd1234", "scene": 1}, "元宝请求体")
    check(calls[1][1] == {"baseReq": {"generalToken": "TOK123"}, "exportId": "EID456"}, "feed 请求体")
    check("hy_token=abc" in calls[0][2].get("Cookie", ""), "元宝带 cookie")

    # 元宝失败要抛错，让 resolve 退回其它通道
    sph._yuanbao_request = lambda *a, **k: {"code": 1, "msg": "登录态失效"}
    failed = False
    try:
        sph.yuanbao_resolve("https://weixin.qq.com/sph/AbCd1234")
    except RuntimeError:
        failed = True
    check(failed, "元宝失败抛 RuntimeError")

    # 没 cookie 直接抛
    sph._yuanbao_cookie = lambda: ""
    failed = False
    try:
        sph.yuanbao_resolve("https://weixin.qq.com/sph/AbCd1234")
    except RuntimeError:
        failed = True
    check(failed, "无 cookie 抛错")
finally:
    sph._yuanbao_request = orig_req
    sph._yuanbao_cookie = orig_cookie

section("resolve 通道优先级")
orig_yres = sph.yuanbao_resolve
orig_ycook = sph._yuanbao_cookie
orig_helper = sph._local_helper
try:
    sph._yuanbao_cookie = lambda: "hy_token=x"
    sph.yuanbao_resolve = lambda *a, **k: {
        "title": "元宝标题", "author": "元宝作者", "media": "m",
        "h264": "m264", "h265": "m265", "decode_key": "9", "cover": ""}
    r = sph.resolve("https://weixin.qq.com/sph/AbCd1234", quality="worst")
    check(r[0] == "元宝标题" and r[2] == "m264" and r[3] == "9", "元宝通道优先且带 decodeKey")

    # 元宝失败 → 退回本机 helper
    sph.yuanbao_resolve = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    sph._local_helper = lambda *a, **k: {"title": "本机", "nickname": "作者", "url": "https://v/x.mp4"}
    r = sph.resolve("https://weixin.qq.com/sph/AbCd1234")
    check(r[0] == "本机" and r[3] == "", "元宝失败退回 helper")
finally:
    sph.yuanbao_resolve = orig_yres
    sph._yuanbao_cookie = orig_ycook
    sph._local_helper = orig_helper

section("集成：平台等级 / 元宝失败原因 / 音频")
import core as core_mod
wx = [p for p in core_mod.PLATFORMS if p.get("id") == "weixin"]
check(bool(wx) and wx[0].get("level") == "cookie", "视频号在支持列表里是「要登录」而不是 needs-api")
appjs = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
check('"weixin"' in appjs, "前端支持列表登记了视频号")

# 元宝 cookie 在但解析失败 → 最终报错带出元宝原因（不再误导成「没导入 cookie」）
orig_ycook2 = sph._yuanbao_cookie
orig_yres2 = sph.yuanbao_resolve
orig_helper2 = sph._local_helper
try:
    sph._yuanbao_cookie = lambda: "hy_token=x"
    sph.yuanbao_resolve = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("登录态过期"))
    sph._local_helper = lambda *a, **k: None
    err = ""
    try:
        sph.resolve("https://weixin.qq.com/sph/AbCd1234")
    except RuntimeError as e:
        err = str(e)
    check("登录态过期" in err and "元宝" in err, "元宝失败原因带进最终错误")
finally:
    sph._yuanbao_cookie = orig_ycook2
    sph.yuanbao_resolve = orig_yres2
    sph._local_helper = orig_helper2

# quality=audio → 下完走 _to_mp3
import tempfile as _tf
orig_sd = sph.stream_download
orig_to_mp3 = sph._to_mp3
called = {}
td = _tf.mkdtemp(prefix="sph-audio-")
def fake_sd(urls, out_path, progress, headers=None, min_bytes=102400):
    with open(out_path, "wb") as f:
        f.write(b"\0" * 200000)
    return out_path, urls[0]
def fake_mp3(path, progress):
    called["from"] = path
    return path[:-4] + ".mp3"
try:
    sph.stream_download = fake_sd
    sph._to_mp3 = fake_mp3
    sph.download("https://finder.video.qq.com/251/20302/stodownload?x=1", td, lambda **k: None, quality="audio")
    check(bool(called), "选「只要音频」时视频号下完会调转 mp3")
finally:
    sph.stream_download = orig_sd
    sph._to_mp3 = orig_to_mp3
    import shutil as _sh
    _sh.rmtree(td, ignore_errors=True)

section("API 结构常量")
check("yuanbao.tencent.com" in sph.YUANBAO_PARSE_URL, "元宝接口域名")
check("get_feed_info" in sph.FEED_INFO_URL, "feed 接口")
check(sph.ENC_LEN == 131072, "加密长度 128KB")

print("\n结果: %d 通过 / %d 失败" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
