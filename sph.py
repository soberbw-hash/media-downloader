# -*- coding: utf-8 -*-
"""微信视频号

视频号的媒体地址长这样（明文 mp4，拿到就能直接下）：
    https://finder.video.qq.com/251/20302/stodownload?encfilekey=...&token=...&sign=...

难点是「怎么拿到这串地址」+「拿到的视频头是加密的」：
  · 分享链接 https://weixin.qq.com/sph/xxxxx 本身不含媒体信息，
    官方预览页只给封面和文案，视频流要登录态才发。
  · 拿到地址后，视频头部 128KB 还被 ISAAC-64 流加密，要用 decodeKey 解开。

三条路（按优先级）：
  1) 本地元宝 Cookie 解析：账号面板导入腾讯元宝 Cookie（hy_token），
     元宝换凭证 → 视频号 feed 接口取流 → ISAAC-64 解密，高清优先、不依赖第三方
  2) 直接粘 finder.video.qq.com 的直链 —— 软件负责下载（带正确的 Referer）
  3) config.json 里的「解析接口」/ 本机 wx_channels_download 的解析服务
"""

import json
import os
import re
import socket
import struct
import time
import random
import urllib.error
import urllib.parse
import urllib.request

from core import safe_name, stream_download, unique_path

# 腾讯元宝的登录态关键 cookie。用户在我们「账号」面板贴元宝 cookie，
# 存在 cookies/yuanbao.txt（和别的站点同一套 Netscape 格式），由这里读出。
YUANBAO_PARSE_URL = "https://yuanbao.tencent.com/api/weixin/get_parse_result"
FEED_INFO_URL = "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info"
ENC_LEN = 131072    # 视频号只加密前 128KB，后面是明文

DIRECT_HOSTS = ("finder.video.qq.com", "findermp.video.qq.com", "wxapp.tc.qq.com")
SHARE_RE = re.compile(r"/sph/([A-Za-z0-9_-]{4,})")

REFERER = "https://channels.weixin.qq.com/"
WX_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 "
         "MicroMessenger/7.0.20 NetType/WIFI Language/zh_CN")

#: 有人本机跑着 wx_channels_download（视频号下载器）的话，它自带解析接口。
#: 发现了就直接用，用户什么都不用配；没装就跳过，别拖慢正常流程。
LOCAL_HELPERS = (
    "http://127.0.0.1:2022/api/channels/parse_sph",
    "http://127.0.0.1:2022/api/channels/feed/profile",
)


# ── ISAAC-64 解密 ───────────────────────────────────────────────
# 视频号 CDN 视频的头 128KB 被一段 ISAAC-64 伪随机流 XOR 过，decodeKey
# 是种子。这是标准 ISAAC 算法的 64 位版本，没有第三方依赖。代码依据 MIT
# 许可项目 x554960766/wechat-mp-tools 的 backend/channels.py 移植。
class _ISAAC64:
    _MASK = 0xFFFFFFFFFFFFFFFF

    def __init__(self, key_uint64):
        self.rand_cnt = 255
        self.aa = self.bb = self.cc = 0
        self.seed = [0] * 256
        self.mm = [0] * 256
        self.seed[0] = key_uint64
        self._init()

    def _mix(self, a, b, c, d, e, f, g, h):
        m = self._MASK
        a = (a - e) & m; f = (f ^ (h >> 9)) & m; h = (h + a) & m
        b = (b - f) & m; g = (g ^ ((a << 9) & m)) & m; a = (a + b) & m
        c = (c - g) & m; h = (h ^ (b >> 23)) & m; b = (b + c) & m
        d = (d - h) & m; a = (a ^ ((c << 15) & m)) & m; c = (c + d) & m
        e = (e - a) & m; b = (b ^ (d >> 14)) & m; d = (d + e) & m
        f = (f - b) & m; c = (c ^ ((e << 20) & m)) & m; e = (e + f) & m
        g = (g - c) & m; d = (d ^ (f >> 17)) & m; f = (f + g) & m
        h = (h - d) & m; e = (e ^ ((g << 14) & m)) & m; g = (g + h) & m
        return a, b, c, d, e, f, g, h

    def _init(self):
        m = self._MASK
        golden = 0x9e3779b97f4a7c13
        a = b = c = d = e = f = g = h = golden
        for _ in range(4):
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
        for i in range(0, 256, 8):
            a = (a + self.seed[i]) & m; b = (b + self.seed[i+1]) & m
            c = (c + self.seed[i+2]) & m; d = (d + self.seed[i+3]) & m
            e = (e + self.seed[i+4]) & m; f = (f + self.seed[i+5]) & m
            g = (g + self.seed[i+6]) & m; h = (h + self.seed[i+7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i:i+8] = [a, b, c, d, e, f, g, h]
        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & m; b = (b + self.mm[i+1]) & m
            c = (c + self.mm[i+2]) & m; d = (d + self.mm[i+3]) & m
            e = (e + self.mm[i+4]) & m; f = (f + self.mm[i+5]) & m
            g = (g + self.mm[i+6]) & m; h = (h + self.mm[i+7]) & m
            a, b, c, d, e, f, g, h = self._mix(a, b, c, d, e, f, g, h)
            self.mm[i:i+8] = [a, b, c, d, e, f, g, h]
        self._isaac()

    def _isaac(self):
        m = self._MASK
        self.cc = (self.cc + 1) & m
        self.bb = (self.bb + self.cc) & m
        for i in range(256):
            rem = i % 4
            if rem == 0:
                self.aa = (~(self.aa ^ (self.aa << 21))) & m
            elif rem == 1:
                self.aa = (self.aa ^ (self.aa >> 5)) & m
            elif rem == 2:
                self.aa = (self.aa ^ (self.aa << 12)) & m
            else:
                self.aa = (self.aa ^ (self.aa >> 33)) & m
            self.aa = (self.aa + self.mm[(i + 128) % 256]) & m
            x = self.mm[i]
            y = (self.mm[(x >> 3) % 256] + self.aa + self.bb) & m
            self.mm[i] = y
            self.bb = (self.mm[(y >> 11) % 256] + x) & m
            self.seed[i] = self.bb

    def rand64(self):
        result = self.seed[self.rand_cnt]
        if self.rand_cnt == 0:
            self._isaac()
            self.rand_cnt = 255
        else:
            self.rand_cnt -= 1
        return result


def decrypt(data, key, enc_len=ENC_LEN):
    """就地解开视频号视频头的 ISAAC-64 XOR 混淆。key 是 decodeKey 整数。"""
    if not data or key is None:
        return data
    n = min(len(data), enc_len)
    rng = _ISAAC64(int(key))
    for i in range(0, n, 8):
        stream = struct.pack(">Q", rng.rand64())
        for j in range(8):
            idx = i + j
            if idx >= n:
                return data
            data[idx] ^= stream[j]
    return data


def _opener(proxy=""):
    """proxy 留空时显式屏蔽环境变量代理，和项目其它模块一致。"""
    p = (proxy or "").strip()
    handler = (urllib.request.ProxyHandler({"http": p, "https": p}) if p
               else urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(handler)


def _candidate_openers(api):
    """本地接口只直连；外部接口先直连，不通再自动走系统代理。

    公司机器上境外解析站直连必然超时，而系统代理是通的——这一步之前没人做，
    所以用户以为「解析接口没用」。
    """
    yield _opener()
    host = (urllib.parse.urlsplit(api).hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return
    try:
        from core import system_proxy
        p = system_proxy()
        if p:
            yield _opener(p)
    except Exception:
        pass


def is_direct(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(h == d or h.endswith("." + d) for d in DIRECT_HOSTS) and "stodownload" in url


def share_id(url):
    m = SHARE_RE.search(url or "")
    return m.group(1) if m else ""


VIDEO_KEYS = ("videoUrl", "video_url", "playable_url", "playUrl", "play_url",
              "download_url", "downloadUrl", "media_url", "mediaUrl",
              "url", "src", "video")


def _walk(obj, depth=0):
    """摊平 JSON：产出 (key, value) 和 (None, 裸字符串)。"""
    if depth > 8:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _walk(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, depth + 1)


def _find_media(obj):
    """在任意结构的 JSON 里找视频地址。

    先找官方直链（带 stodownload 的最可信），再按常见字段名兜底。
    """
    if isinstance(obj, str):
        return obj if ("stodownload" in obj and obj.startswith("http")) else ""

    for _, v in _walk(obj):
        if isinstance(v, str) and "stodownload" in v and v.startswith("http"):
            return v

    for k, v in _walk(obj):
        if k in VIDEO_KEYS and isinstance(v, str) and v.startswith("http"):
            low = v.lower()
            if ".mp4" in low or ".m3u8" in low or "/video" in low:
                return v
    return ""


def _text_field(obj, *names, depth=0):
    """从 JSON 里找第一个非空字符串字段（标题、作者之类）。"""
    if depth > 6:
        return ""
    if isinstance(obj, dict):
        for n in names:
            v = obj.get(n)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            got = _text_field(v, *names, depth=depth + 1)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _text_field(v, *names, depth=depth + 1)
            if got:
                return got
    return ""


def _call_api(api, share_url, timeout=25, token="", op=None):
    """按「POST JSON → GET 查参数」的顺序调解析接口，返回解析后的 JSON。

    token 用来填 Bearer 鉴权（有些公共解析服务要凭证）。
    """
    base = (api or "").strip()
    if not base:
        return None
    op = op or _opener()

    def heads(extra=None):
        h = {"User-Agent": WX_UA, "Accept": "application/json, text/plain, */*"}
        if token:
            h["Authorization"] = "Bearer " + token
        if extra:
            h.update(extra)
        return h

    # 支持 {url} 占位符
    if "{url}" in base:
        target = base.replace("{url}", urllib.parse.quote(share_url, safe=""))
        try:
            with op.open(urllib.request.Request(target, headers=heads()),
                         timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception:
            return None

    body = json.dumps({"url": share_url, "link": share_url}).encode()
    req = urllib.request.Request(base, data=body, headers=heads({
        "Content-Type": "application/json", "Referer": REFERER}))
    try:
        with op.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        pass

    q = base + ("&" if "?" in base else "?") + "url=" + urllib.parse.quote(share_url, safe="")
    try:
        with op.open(urllib.request.Request(q, headers=heads()), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def _local_helper(share_url, timeout=3):
    """本机装了视频号下载器就蹭它的解析接口，零配置。没装立刻放弃。"""
    # 先探端口：没服务时两次 HTTP 超时会白白拖好几秒，用户以为卡死了
    try:
        s = socket.create_connection(("127.0.0.1", 2022), timeout=0.3)
        s.close()
    except OSError:
        return None
    op = _opener()
    body = json.dumps({"url": share_url, "share_url": share_url}).encode()
    for api in LOCAL_HELPERS:
        try:
            req = urllib.request.Request(api, data=body, headers={
                "User-Agent": WX_UA, "Content-Type": "application/json"})
            with op.open(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
            if _find_media(data):
                return data
        except Exception:
            continue
    return None


def _yuanbao_cookie():
    """读 cookies/yuanbao.txt，转成元宝要的 Cookie 头字符串。

    复用 login 的 Netscape 解析；没有就返回空串（自动退回其它通道）。
    """
    try:
        import login
        f = login.cookie_file("yuanbao")
        if not f:
            return ""
        return login._read_netscape(f)
    except Exception:
        return ""


def _rid():
    return "%s-%s" % (hex(int(time.time()))[2:],
                      "".join(random.choices("0123456789abcdef", k=8)))


def _yuanbao_request(url, payload, headers, op, timeout):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers)
    with op.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


_EXPIRED_HINT = "元宝登录态已失效，去「账号」面板重新登录腾讯元宝（视频号）再同步一次"
_LOGIN_WORDS = ("登录", "token", "过期", "失效", "unauth", "cookie", "expire")


def _mark_login_expired(reason=""):
    """解析时撞到 401 / 明确说登录失效：顺手把登录面板的「已登录」改成「已失效」，
    不用等用户下一次点开面板再靠探活发现。"""
    try:
        import login
        login.mark_expired("yuanbao")
    except Exception:
        pass
    return _EXPIRED_HINT + ("（%s）" % str(reason)[:50] if reason else "")


def _is_login_msg(msg):
    low = str(msg or "").lower()
    return any(k in low for k in _LOGIN_WORDS)


def yuanbao_resolve(share_url, cookie="", timeout=25, proxy=""):
    """本地解析：元宝换凭证 → 视频号 feed 接口取流。返回标准化 dict。

    失败抛 RuntimeError，由调用方决定是否退回 sph_api 通道。
    """
    cookie = (cookie or _yuanbao_cookie()).strip()
    if not cookie:
        raise RuntimeError("没有元宝登录态")

    op = _opener(proxy) if proxy else _opener()
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    h1 = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://yuanbao.tencent.com",
        "Referer": "https://yuanbao.tencent.com/chat",
        "User-Agent": ua, "Cookie": cookie, "x-source": "web",
    }
    try:
        res1 = _yuanbao_request(YUANBAO_PARSE_URL,
                                {"type": "video_channel_url", "url": share_url, "scene": 1},
                                h1, op, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError(_mark_login_expired())
        raise RuntimeError("元宝接口返回 %s，稍后再试" % e.code)
    except Exception as e:
        raise RuntimeError("连不上元宝接口：%s" % str(e)[:80])
    data1 = res1.get("data") or {}
    if res1.get("code") != 0 or not data1.get("playable_url"):
        raw = str(res1.get("msg") or "")
        if res1.get("code") in (401, 403) or _is_login_msg(raw):
            raise RuntimeError(_mark_login_expired(raw))
        if res1.get("code") == 0:
            raise RuntimeError(
                "元宝没有返回视频地址（这条可能已删除、设了权限，或暂时解析不了）")
        raise RuntimeError(raw or "元宝解析失败")

    q = urllib.parse.parse_qs(urllib.parse.urlparse(data1["playable_url"]).query)
    token = q.get("token", [""])[0]
    eid = q.get("eid", [""])[0]
    if not token or not eid:
        raise RuntimeError("元宝响应里没有有效的 token / eid")

    referer = ("https://channels.weixin.qq.com/finder-preview/pages/feed"
               "?entry_card_type=48&comment_scene=39&appid=0"
               "&token=%s&entry_scene=0&eid=%s" %
               (urllib.parse.quote(token), urllib.parse.quote(eid)))
    api_url = (FEED_INFO_URL + "?_rid=" + _rid() +
               "&_pageUrl=https%3A%2F%2Fchannels.weixin.qq.com%2Ffinder-preview%2Fpages%2Ffeed")
    h2 = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://channels.weixin.qq.com",
        "Referer": referer, "User-Agent": ua,
    }
    try:
        res2 = _yuanbao_request(api_url,
                                {"baseReq": {"generalToken": token}, "exportId": eid},
                                h2, op, timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError(_mark_login_expired())
        raise RuntimeError("视频号接口返回 %s，稍后再试" % e.code)
    except Exception as e:
        raise RuntimeError("连不上视频号接口：%s" % str(e)[:80])
    if res2.get("errCode", 0) != 0:
        raw = str(res2.get("errMsg") or "")
        if _is_login_msg(raw):
            raise RuntimeError(_mark_login_expired(raw))
        raise RuntimeError(raw or "视频号接口返回错误")

    d = res2.get("data") or {}
    fi = d.get("feedInfo") or {}
    ai = d.get("authorInfo") or {}
    url_main = fi.get("videoUrl") or ""
    url_h264 = (fi.get("h264VideoInfo") or {}).get("videoUrl") or url_main
    url_h265 = (fi.get("h265VideoInfo") or {}).get("videoUrl") or url_main
    return {
        "title": fi.get("description") or "",
        "author": ai.get("nickname") or "",
        "media": url_main or url_h264 or url_h265,
        "h264": url_h264, "h265": url_h265,
        "decode_key": fi.get("decodeKey") or "",
        "cover": fi.get("coverUrl") or "",
    }


def _head_size(url, timeout=6):
    """HEAD 一下拿文件大小（字节），拿不到返回 0。用来比两路流的码率谁是高清。"""
    if not url:
        return 0
    try:
        req = urllib.request.Request(url, method="HEAD", headers=_headers())
        with _opener().open(req, timeout=timeout) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def _pick_media(info, quality, sizer=None):
    """按清晰度档位挑地址。

    实测同一条视频号：h264 是 1080×1920 / 251kb/s，h265 只有 576×1024 / 81kb/s。
    以前 best 盲选 h265，反而把清晰度降了一档。现在用 HEAD 比一下文件大小：
    时长一样，大的那路码率/清晰度更高；拿不到大小就默认 h264（更高分辨率
    且兼容性更好）。「低档」取小的那路；只要音频随便给一路。
    """
    q = (quality or "best").lower()
    a = info.get("h264") or ""
    b = info.get("h265") or ""
    m = info.get("media") or ""
    if q == "audio":
        return a or b or m
    if not a or not b or a == b:
        return (b or a or m) if q in ("worst", "low", "lowest") else (a or b or m)
    sizer = sizer or _head_size
    sa, sb = sizer(a), sizer(b)
    if q in ("worst", "low", "lowest", "h264"):
        if sa and sb:
            return b if sb < sa else a
        return a          # h264 通常是原画那路；真拿不到大小时别乱降档
    # best / 1080 / 720p / highest / h265：谁大选谁
    if sa and sb:
        return b if sb > sa * 1.05 else a
    return a


def resolve(share_url, api="", timeout=25, token="", quality="best", proxy=""):
    """把分享链接解析成可下载地址。返回 (title, author, media, decode_key)。

    通道优先级：
      1) 本机元宝 Cookie 本地解析（无需第三方，高清 + decodeKey）
      2) 设置里填的解析接口（自动试直连 / 系统代理）
      3) 本机已运行的视频号下载器接口
    元宝失败不抛给上层，静默退回后两条，用户无感。
    """
    # 1) 元宝本地解析
    yb_err = ""
    if _yuanbao_cookie():
        try:
            info = yuanbao_resolve(share_url, timeout=timeout, proxy=proxy)
            media = _pick_media(info, quality)
            if media:
                return info["title"], info["author"], media, info["decode_key"]
            yb_err = "元宝没给出视频地址"
        except Exception as e:
            # 元宝失败不抛给上层（可能没导 cookie 或用户没走元宝），
            # 但把原因记下来 —— 免得用户明明导了 cookie，最后却看到「没导入 Cookie」的提示
            yb_err = str(e) or "元宝解析失败"

    # 2)/3) 原来的接口通道
    base = (api or "").strip()
    data = None
    if base:
        for op in _candidate_openers(base):
            got = _call_api(base, share_url, timeout, token, op)
            if got and _find_media(got):
                data = got
                break
        if data is None:
            raise RuntimeError(
                "解析接口没回应，或没给视频地址\n"
                "检查 config.json 里的接口地址和凭证；境外接口会自动走系统代理\n"
                "可能是这条视频设了权限，或者接口这会儿限流了"
                + ("\n元宝通道也没成功：%s" % yb_err if yb_err else ""))
    else:
        data = _local_helper(share_url)
        if not data:
            if yb_err:
                if "去「账号」面板" in yb_err:
                    raise RuntimeError(yb_err)
                raise RuntimeError(
                    "元宝解析失败：%s\n"
                    "去「账号」面板重新登录「腾讯元宝（视频号）」并同步一次，再试一次" % yb_err)
            raise RuntimeError(
                "视频号分享链接里没有视频地址\n"
                "在「账号」面板导入腾讯元宝 Cookie 后，软件就能本地解析这类链接；\n"
                "你自己的作品也可以打开 channels.weixin.qq.com（视频号助手），"
                "后台点「下载视频」拿原片；\n"
                "别人的视频不导入 Cookie 的话，只能在手机保存到相册或录屏")
    media = _find_media(data)
    if not media:
        msg = _text_field(data, "error", "errMsg", "msg", "message", "detail")
        raise RuntimeError(msg or "解析接口没返回视频地址，可能这会儿限流了")
    title = _text_field(data, "title", "desc", "description", "caption")
    author = _text_field(data, "nickname", "author", "userName", "name")
    decode = str(_text_field(data, "decode_key", "decodeKey", "key") or "")
    return title, author, media, decode


def _headers():
    return {"User-Agent": WX_UA, "Referer": REFERER, "Accept": "*/*",
            "Accept-Encoding": "identity"}


def _decrypt_file(path, decode_key, progress):
    """下载完成后就地解开头部混淆。只处理前 128KB，很便宜。"""
    key = str(decode_key or "").strip()
    if not key.isdigit():
        return
    try:
        progress(stage="正在还原视频…")
        with open(path, "r+b") as f:
            head = bytearray(f.read(ENC_LEN))
            if not head:
                return
            decrypt(head, int(key))
            f.seek(0)
            f.write(head)
    except Exception:
        # 解密失败就当没加密，别把已经下好的文件弄坏/弄丢
        pass


def _to_mp3(path, progress):
    """视频号只发视频流；用户在设置里选「只要音频 mp3」时，下完用 ffmpeg 抽出来。"""
    try:
        import paths
        import subprocess
        ff = paths.ffmpeg_path()
        if not ff:
            return path
        progress(stage="正在抽取音频…")
        dst = os.path.splitext(path)[0] + ".mp3"
        p = subprocess.run(
            [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", path,
             "-vn", "-c:a", "libmp3lame", "-b:a", "192k", dst],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 10240:
            try:
                os.remove(path)
            except OSError:
                pass
            return dst
    except Exception:
        pass
    return path


def download(url, out_dir, progress, quality="best", api="", token="", proxy=""):
    """直链直接下；分享链接走解析（元宝优先）。返回文件路径。"""
    title = author = ""
    media = url
    decode_key = ""

    if not is_direct(url):
        if not share_id(url):
            raise RuntimeError("这不是视频号链接")
        progress(stage="正在解析分享链接…")
        title, author, media, decode_key = resolve(
            url, api, token=token, quality=quality, proxy=proxy)
        progress(title=title, author=author)

    if not (media or "").startswith("http"):
        raise RuntimeError("拿到的视频地址无效")

    name = "%s - %s.mp4" % (safe_name(title or "视频号视频"),
                            safe_name(author or time.strftime("%Y%m%d-%H%M")))
    out_path = unique_path(os.path.join(out_dir, name))

    path, _ = stream_download([media], out_path, progress, _headers())
    _decrypt_file(path, decode_key, progress)
    if (quality or "").lower() == "audio":
        path = _to_mp3(path, progress)
    return path
