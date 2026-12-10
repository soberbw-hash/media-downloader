# -*- coding: utf-8 -*-
"""音乐下载：网易云 / QQ音乐 / 酷狗

只做「搜索 → 拿直链 → 下载」这一条链，元数据交给文件名和 history.json。

实测结论（2026-11，写死在这里免得以后又去试一遍）：
  · 网易云  搜索免登录；直链走 /song/media/outer/url 的 302，免费曲目直接可用，
            VIP/无版权曲目会 302 到 163.com/404。带 Cookie 能多解锁一批。
  · QQ音乐  搜索免登录；播放地址要 vkey，未登录时 purl 恒为空 → 必须登录。
  · 酷狗    搜索要跳过证书校验（CDN 证书对不上）；play_url 目前返回空，仅留实验位。
  · Apple Music / Spotify 完整音轨有 DRM，不做；iTunes 目录只能拿到 30 秒试听。
"""
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request

import paths

UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

BASE = os.path.dirname(os.path.abspath(__file__))

MUSIC_PLATFORMS = ("netease", "qqmusic", "kugou")

#: 各平台「算登录」的关键 cookie。有它才说明这份 cookie 是你的账号，
#: 也才可能拿到会员音质；只有游客 cookie 的会直接被判断成没登录。
LOGIN_KEYS = {
    "netease": ("MUSIC_U",),
    "qqmusic": ("qm_keyst", "qqmusic_key"),
}

#: 平台名，报错时用
PLAT_NAME = {"netease": "网易云音乐", "qqmusic": "QQ音乐", "kugou": "酷狗"}

#: 网易云的 fee：0 免费 / 1 黑胶VIP / 4 付费专辑 / 8 免费但低码率。
#: 1 和 4 没会员点了也下不了，搜索时就要标出来。
VIP_FEE = (1, 4)

#: 账号查询缓存：{platform: (时间, 结果)}。前端每 3 秒轮询登录态，
#: 不缓存会把接口打成限流。
_ACC = {}
_ACC_TTL = 90


# ---------- 网络 ----------
def _opener(verify=True, follow=True):
    handlers = [urllib.request.ProxyHandler({})]
    if not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    if not follow:
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        handlers.append(_NoRedirect())
    return urllib.request.build_opener(*handlers)


def _request(url, headers=None, data=None, timeout=25, verify=True, follow=True):
    h = {"User-Agent": UA_PC}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    return _opener(verify, follow).open(req, timeout=timeout)


def _get_json(url, headers=None, data=None, timeout=25, verify=True):
    with _request(url, headers, data, timeout, verify) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def cookie_path(platform):
    return os.path.join(paths.cookie_dir(), "music_%s.txt" % platform)


def parse_cookie(raw):
    """把用户粘进来的东西揉成一行 Cookie 头。

    认这些形态（都是从浏览器里能直接复制到的）：
      · `MUSIC_U=xxx; __csrf=yyy`                        —— DevTools 里复制的那串
      · `Cookie: MUSIC_U=xxx; ...`                       —— 从请求头整行复制
      · cURL 命令（`-H 'Cookie: ...'` 或 `-b '...'`）
      · Netscape cookies.txt（7 列 tab 分隔，yt-dlp 导出的那种）
      · JSON 数组 [{"name":"MUSIC_U","value":"xxx"}, ...] —— 插件导出的
    认不出来就返回空串，让上层报错，别把垃圾写进文件。
    """
    raw = (raw or "").strip()
    if not raw:
        return ""

    # JSON（插件导出）
    if raw[0] in "[{":
        try:
            d = json.loads(raw)
        except Exception:
            d = None
        if isinstance(d, dict) and isinstance(d.get("cookies"), list):
            d = d["cookies"]
        if isinstance(d, list):
            pairs = []
            for c in d:
                if isinstance(c, dict) and c.get("name"):
                    pairs.append("%s=%s" % (c["name"], c.get("value", "")))
            return "; ".join(pairs)
        if isinstance(d, dict):
            return "; ".join("%s=%s" % (k, v) for k, v in d.items()
                             if isinstance(v, (str, int)))

    # cURL
    if raw.lower().startswith("curl ") or " -h " in raw.lower():
        m = re.search(r"-H\s+['\"]Cookie:\s*([^'\"]+)['\"]", raw, re.I)
        if not m:
            m = re.search(r"(?:-b|--cookie)\s+['\"]([^'\"]+)['\"]", raw, re.I)
        if m:
            raw = m.group(1).strip()

    raw = re.sub(r"^cookie\s*:\s*", "", raw.strip(), flags=re.I)

    # Netscape cookies.txt
    if "\t" in raw:
        pairs = []
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7 and parts[5]:
                pairs.append("%s=%s" % (parts[5], parts[6]))
        return "; ".join(pairs)

    # 一行 / 多行 key=value
    pairs, seen = [], set()
    for chunk in re.split(r"[;\n]+", raw):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k = chunk.split("=", 1)[0].strip()
        if not k or k in seen:
            continue
        seen.add(k)
        pairs.append(chunk)
    return "; ".join(pairs)


def cookie_header(platform):
    """读 cookies/music_<platform>.txt，返回一行 Cookie 头；没有就空串。"""
    path = cookie_path(platform)
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return parse_cookie(f.read())
    except OSError:
        return ""


def cookie_has_login(platform, ck=None):
    """这份 cookie 里有没有该平台的关键登录项。"""
    ck = ck if ck is not None else cookie_header(platform)
    if not ck:
        return False
    names = {p.split("=", 1)[0].strip() for p in ck.split(";") if "=" in p}
    return any(k in names for k in LOGIN_KEYS.get(platform, ()))


def save_cookie(platform, raw):
    """保存一份 cookie。返回规范化后的一行，认不出来抛 ValueError。
    写法固定成单行，cookie_header 才读得回来。"""
    if platform not in LOGIN_KEYS:
        raise ValueError("这个平台不支持导入 cookie")
    ck = parse_cookie(raw)
    if not ck:
        raise ValueError("没认出 cookie 格式，复制「名字=值; 名字=值」那一串就行")
    if not cookie_has_login(platform, ck):
        need = " / ".join(LOGIN_KEYS[platform])
        raise ValueError("这份 cookie 里没有 %s，不是登录状态。请先在浏览器里登录 %s"
                         % (need, PLAT_NAME.get(platform, platform)))
    os.makedirs(os.path.dirname(cookie_path(platform)), exist_ok=True)
    with open(cookie_path(platform), "w", encoding="utf-8") as f:
        f.write(ck + "\n")
    _ACC.pop(platform, None)
    return ck


def clear_cookie(platform):
    """退出登录：删掉这份 cookie。返回是否真的删了。"""
    try:
        os.remove(cookie_path(platform))
        _ACC.pop(platform, None)
        return True
    except OSError:
        return False


# ---------- 账号 / 会员态 ----------
def account(platform, fresh=False, ck=None):
    """查这份 cookie 是谁的、是不是会员。

    返回 {"ok": True, "name": 昵称, "vip": bool, "detail": "黑胶VIP"}，
    没登录或失效返回 {"ok": False, "error": "..."}。
    结果缓存 90 秒，前端轮询不会把接口打爆。
    传入 ck 时按「临时校验」处理：不读缓存也不写缓存（登录窗口里用）。
    """
    if platform not in LOGIN_KEYS:
        return {"ok": False, "error": "不支持"}
    tmp = ck is not None
    if not tmp and not fresh:
        hit = _ACC.get(platform)
        if hit and time.time() - hit[0] < _ACC_TTL:
            return hit[1]
    if not tmp:
        ck = cookie_header(platform)
    if not ck:
        r = {"ok": False, "error": "没登录"}
    elif not cookie_has_login(platform, ck):
        r = {"ok": False, "error": "cookie 里没有登录项"}
    else:
        try:
            r = _account_netease(ck) if platform == "netease" else _account_qq(ck)
        except Exception as e:
            r = {"ok": False, "error": "查询失败：%s" % str(e)[:60]}
    if not tmp:
        _ACC[platform] = (time.time(), r)
    return r


def _account_netease(ck):
    h = {"Referer": "https://music.163.com/", "Cookie": ck}
    d = _get_json("https://music.163.com/api/nuser/account/get", h, timeout=12)
    p = d.get("profile") or {}
    if not p:
        return {"ok": False, "error": "cookie 已失效，重新登录"}
    # vipType: 0 普通 / 11 黑胶VIP（新版还会带 redVipLevel）
    lv = int(p.get("vipType") or p.get("redVipLevel") or 0)
    return {"ok": True, "name": p.get("nickname") or "",
            "vip": lv > 0,
            "detail": ("黑胶VIP" if lv >= 11 else ("音乐包" if lv > 0 else "")),
            "expire": int(p.get("vipExpireTime") or 0)}


def _account_qq(ck):
    uin = ""
    m = re.search(r"\buin=o?(\d+)", ck)
    if m:
        uin = m.group(1)
    body = json.dumps({
        "comm": {"ct": 24, "cv": 0, "format": "json", "uin": uin or "0"},
        "req_0": {"module": "music.UserInfo.userInfoServer",
                  "method": "GetLoginUserInfo", "param": {}},
    }, ensure_ascii=False).encode()
    d = _get_json("https://u.y.qq.com/cgi-bin/musicu.fcg", data=body,
                  headers={"Referer": "https://y.qq.com/", "Cookie": ck,
                           "Content-Type": "application/json"}, timeout=12)
    req = d.get("req_0") or {}
    data = req.get("data") or {}
    if not data:
        return {"ok": False, "error": "cookie 已失效，重新登录"}
    vip = data.get("vipInfo") or {}
    lv = int(vip.get("vipLevel") or data.get("viptype") or 0)
    return {"ok": True, "name": data.get("nick") or data.get("nickname") or "",
            "vip": lv > 0,
            "detail": ("绿钻" if lv > 0 else ""),
            "expire": int(vip.get("vipEndTime") or 0)}


# ---------- 链接识别 ----------
SHORT_HOSTS = ("163cn.tv", "y.qq.com/n/ryqq/song", "url.cn")


def _flatten_hash(url):
    """网易云分享出来常是 music.163.com/#/song?id=xxx 这种 hash 路由，
    urlsplit 会把 # 后面整段当 fragment 丢掉，这里先把它拼回路径。"""
    if "#" not in url:
        return url
    head, _, tail = url.partition("#")
    tail = tail.strip()
    if not tail:
        return head
    base = head.split("?")[0].rstrip("/")
    return base + (tail if tail.startswith("/") else "/" + tail)


def parse_url(url):
    """认出这是哪个平台、什么类型。返回 dict 或 None。"""
    u = (url or "").strip()
    sp = urllib.parse.urlsplit(_flatten_hash(u) if "://" in u else "https://" + _flatten_hash(u))
    host = (sp.netloc or "").lower().split(":")[0]
    q = urllib.parse.parse_qs(sp.query)

    if host.endswith("music.163.com"):
        if "/song" in sp.path:
            sid = (q.get("id") or [""])[0]
            if sid:
                return {"platform": "netease", "kind": "song", "id": sid}
        if "/playlist" in sp.path:
            pid = (q.get("id") or [""])[0]
            if pid:
                return {"platform": "netease", "kind": "playlist", "id": pid}
        if "/album" in sp.path:
            aid = (q.get("id") or [""])[0]
            if aid:
                return {"platform": "netease", "kind": "album", "id": aid}
        m = re.search(r"(?:song|playlist|album)/(\d+)", sp.path)
        if m:
            kind = "playlist" if "playlist/" in sp.path else ("album" if "album/" in sp.path else "song")
            return {"platform": "netease", "kind": kind, "id": m.group(1)}

    if host.endswith("y.qq.com") or host.endswith("i.y.qq.com") or host.endswith("c.y.qq.com"):
        m = re.search(r"/songDetail/([0-9A-Za-z]+)", sp.path)
        if m:
            return {"platform": "qqmusic", "kind": "song", "id": m.group(1)}
        m = re.search(r"/albumDetail/([0-9A-Za-z]+)", sp.path)
        if m:
            return {"platform": "qqmusic", "kind": "album", "id": m.group(1)}
        m = re.search(r"/playsquare/([0-9A-Za-z]+)", sp.path) or re.search(r"/playlist/(\d+)", sp.path)
        if m:
            return {"platform": "qqmusic", "kind": "playlist", "id": m.group(1)}
        mid = (q.get("albummid") or [""])[0]
        if mid:
            return {"platform": "qqmusic", "kind": "album", "id": mid}
        sid = (q.get("songmid") or [""])[0]
        if sid:
            return {"platform": "qqmusic", "kind": "song", "id": sid}

    if host.endswith("kugou.com"):
        m = re.search(r"hash=([0-9a-f]{32})", u, re.I)
        if m:
            return {"platform": "kugou", "kind": "song", "id": m.group(1)}
        m = re.search(r"/song/([0-9a-f]{32})", sp.path, re.I)
        if m:
            return {"platform": "kugou", "kind": "song", "id": m.group(1)}

    return None


def parse_url_follow(url):
    """parse_url 的增强版：碰到 163cn.tv 这类短链，先跟一次跳转再认。"""
    info = parse_url(url)
    if info:
        return info
    host = (urllib.parse.urlsplit(_flatten_hash(url)).netloc or "").lower()
    if not any(host.endswith(h) for h in ("163cn.tv", "url.cn", "t.cn")):
        return None
    try:
        with _request(url, follow=True, timeout=12) as r:
            final = r.geturl()
        return parse_url(final)
    except Exception:
        return None


# ---------- 歌单 / 专辑展开 ----------
def _mk(platform, sid, title="", artist=""):
    return {"platform": platform, "id": str(sid or ""), "title": (title or "").strip(),
            "artist": (artist or "").strip()}


def _artists(song):
    """网易云和 QQ 的歌手字段名不一样，统一成「A / B」"""
    arr = song.get("ar") or song.get("artists") or song.get("singer") or []
    names = [str(a.get("name") or "").strip() for a in arr if isinstance(a, dict)]
    return " / ".join([n for n in names if n])


def playlist_tracks(info, limit=200):
    """把歌单 / 专辑链接展开成单曲列表 [{"platform","id","title","artist"}]。
    读不出来抛 RuntimeError，消息里说清卡在哪。单曲链接返回空列表。"""
    if not info:
        return []
    plat, kind, pid = info.get("platform"), info.get("kind"), str(info.get("id") or "")
    if kind not in ("playlist", "album") or not pid:
        return []
    if plat == "netease":
        return _tracks_netease(kind, pid, limit)
    if plat == "qqmusic":
        return _tracks_qq(kind, pid, limit)
    if plat == "kugou":
        raise RuntimeError("酷狗的歌单暂时读不了，贴单曲链接可以下")


def _tracks_netease(kind, pid, limit):
    headers = {"Referer": "https://music.163.com/"}
    if kind == "playlist":
        d = _get_json("https://music.163.com/api/v6/playlist/detail?id=%s" % pid, headers)
        pl = d.get("playlist") or {}
        ids = [t.get("id") for t in (pl.get("trackIds") or []) if t.get("id")]
        if not ids:
            raise RuntimeError("这个歌单是空的，或者不是公开歌单")
        ids = ids[:limit]
        out = []
        # 详情接口一次 100 首，拿名字和歌手，列表里立刻能看懂
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            try:
                dd = _get_json("https://music.163.com/api/song/detail?ids=%s"
                               % json.dumps(chunk).replace(" ", ""), headers, timeout=20)
            except Exception:
                continue
            for s in dd.get("songs") or []:
                out.append(_mk("netease", s.get("id"), s.get("name"), _artists(s)))
        if not out:      # 详情接口抽风时退回只有 id，下载时再查
            out = [_mk("netease", i) for i in ids]
        return out

    if kind == "album":
        d = _get_json("https://music.163.com/api/v1/album/%s" % pid, headers)
        songs = d.get("songs") or []
        if not songs:
            raise RuntimeError("这张专辑读不出来，可能已经下架")
        return [_mk("netease", s.get("id"), s.get("name"), _artists(s))
                for s in songs[:limit]]

    raise RuntimeError("网易云只支持歌单和专辑链接")


def _tracks_qq(kind, pid, limit):
    headers = {"Referer": "https://y.qq.com/"}
    if kind == "playlist":
        u = ("https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg"
             "?type=1&json=1&utf8=1&onlysong=0&format=json&disstid=%s" % pid)
        d = _get_json(u, headers)
        cd = (d.get("cdlist") or [{}])[0] or {}
        songs = cd.get("songlist") or []
        if not songs:
            raise RuntimeError("这个歌单是空的，或者需要登录才能看")
        return [_mk("qqmusic", s.get("songmid") or s.get("mid"),
                    s.get("songname") or s.get("name"), _artists(s))
                for s in songs[:limit]]

    if kind == "album":
        u = "https://c.y.qq.com/v8/fcg-bin/fcg_v8_album_info_cp.fcg?format=json&albummid=%s" % pid
        d = _get_json(u, headers)
        lst = (d.get("data") or {}).get("list") or []
        if not lst:
            raise RuntimeError("这张专辑读不出来")
        return [_mk("qqmusic", s.get("songmid"), s.get("songname"), _artists(s))
                for s in lst[:limit]]

    raise RuntimeError("QQ音乐只支持歌单和专辑链接")


# ---------- 搜索 ----------
def search(platform, keyword, limit=20):
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    if platform == "netease":
        return _search_netease(keyword, limit)
    if platform == "qqmusic":
        return _search_qq(keyword, limit)
    if platform == "kugou":
        return _search_kugou(keyword, limit)
    return []


def _search_netease(kw, limit):
    url = ("https://music.163.com/api/search/get/web?s=%s&type=1&limit=%d&offset=0"
           % (urllib.parse.quote(kw), limit))
    d = _get_json(url, {"Referer": "https://music.163.com/"})
    out = []
    for s in ((d.get("result") or {}).get("songs") or []):
        fee = int(s.get("fee") or 0)
        out.append({
            "platform": "netease", "id": str(s.get("id")),
            "title": s.get("name") or "",
            "artist": ",".join(a.get("name", "") for a in (s.get("artists") or [])),
            "album": (s.get("album") or {}).get("name") or "",
            "cover": (s.get("album") or {}).get("picUrl") or "",
            "duration": int((s.get("duration") or 0) // 1000),
            "fee": fee,
            # fee=1 黑胶、4 付费专辑：没会员点了也下不了，界面上要提前标出来。
            # fee=8 是「免费但只有低码率」，能下，不算会员。
            "vip": fee in VIP_FEE,
        })
    # 搜索接口只回 picId 不回图，缺封面的批量问一次详情补上（一次请求就够）
    need = [x["id"] for x in out if not x["cover"]]
    if need:
        try:
            det = _get_json("https://music.163.com/api/song/detail?ids=%s"
                            % json.dumps(need).replace(" ", ""),
                            {"Referer": "https://music.163.com/"})
            pic = {}
            for t in (det.get("songs") or []):
                al = t.get("al") or t.get("album") or {}
                u = al.get("picUrl") or al.get("blurPicUrl") or ""
                if u:
                    pic[str(t.get("id"))] = u
            for x in out:
                if not x["cover"]:
                    x["cover"] = pic.get(x["id"], "")
        except Exception:
            pass          # 补不到就空着，前端有占位图兜底
    return out


def _search_qq(kw, limit):
    body = json.dumps({
        "req_1": {"method": "DoSearchForQQMusicDesktop", "module": "music.search.SearchCgiService",
                  "param": {"num_per_page": limit, "page_num": 1, "query": kw, "search_type": 0}},
    }, ensure_ascii=False).encode()
    headers = {"Referer": "https://y.qq.com/", "Content-Type": "application/json"}
    ck = cookie_header("qqmusic")
    if ck:                      # 登录后这个接口才肯多给结果
        headers["Cookie"] = ck
    d = _get_json("https://u.y.qq.com/cgi-bin/musicu.fcg", data=body, headers=headers)
    lst = (((d.get("req_1") or {}).get("data") or {}).get("body") or {}).get("song", {}).get("list") or []
    if not lst:
        return _search_qq_smartbox(kw, limit)   # 未登录时官方搜索只回空，退回联想词
    out = []
    for s in lst:
        album = s.get("album") or {}
        out.append({
            "platform": "qqmusic", "id": s.get("mid") or "",
            "title": s.get("name") or "",
            "artist": ",".join(x.get("name", "") for x in (s.get("singer") or [])),
            "album": album.get("name") or "",
            "cover": "https://y.gtimg.cn/music/photo_new/T002R300x300M000%s.jpg" % album.get("mid", ""),
            "duration": int(s.get("interval") or 0),
        })
    return out


def _search_qq_smartbox(kw, limit):
    """QQ 音乐未登录时 musicu 搜索返回空，联想词接口还能拿到几条。
    结果没有封面和时长，但 songmid 足够下载。"""
    try:
        d = _get_json("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg?format=json&key=%s"
                      % urllib.parse.quote(kw), {"Referer": "https://y.qq.com/"})
    except Exception:
        return []
    items = ((d.get("data") or {}).get("song") or {}).get("itemlist") or []
    out = []
    for s in items[:limit]:
        mid = s.get("mid") or s.get("id") or ""
        if not mid:
            continue
        out.append({
            "platform": "qqmusic", "id": mid,
            "title": s.get("name") or "",
            "artist": s.get("singer") or "",
            "album": "", "cover": "", "duration": 0,
        })
    return out


def _search_kugou(kw, limit):
    url = ("https://mobilecdn.kugou.com/api/v3/search/song?format=json&keyword=%s"
           "&page=1&pagesize=%d&showtype=1" % (urllib.parse.quote(kw), limit))
    d = _get_json(url, {"Referer": "https://www.kugou.com/"}, verify=False)
    out = []
    for s in ((d.get("data") or {}).get("info") or []):
        out.append({
            "platform": "kugou", "id": s.get("hash") or "",
            "title": s.get("songname") or "",
            "artist": s.get("singername") or "",
            "album": s.get("album_name") or "",
            "cover": "",
            "duration": int(s.get("duration") or 0),
        })
    return out


# ---------- 直链 ----------
def resolve(platform, sid, quality="best"):
    """拿到可下载地址列表。失败抛 RuntimeError，消息里写清楚卡在哪。"""
    if platform == "netease":
        return _resolve_netease(sid, quality)
    if platform == "qqmusic":
        return _resolve_qq(sid, quality)
    if platform == "kugou":
        return _resolve_kugou(sid)
    raise RuntimeError("不认识这个音乐平台")


# ---------- 试听 ----------
# 试听的地址跟下载的是同一条直链，但要求放宽一点：
# 只要能播就行，音质差一点无所谓，VIP 歌能试就试。
# 直链带时效（网易云的地址里带时间戳），所以只缓存一小会儿。
_PREVIEW_CACHE = {}
_PREVIEW_TTL = 600


def preview_url(platform, sid):
    """拿一条能直接在浏览器里播的地址。失败抛 RuntimeError（消息说人话）。"""
    key = "%s:%s" % (platform, sid)
    hit = _PREVIEW_CACHE.get(key)
    if hit and time.time() - hit[0] < _PREVIEW_TTL:
        return hit[1]

    cands = []
    err = ""
    try:
        cands = resolve(platform, sid, "720")
    except Exception as e:
        err = str(e)

    # 网易云：直链拿不到时还有一条公开外链（song/media/outer/url），
    # 不少歌（尤其是老歌）走这条能出 mp3
    if not cands and platform == "netease":
        try:
            u = "https://music.163.com/song/media/outer/url?id=%s.mp3" % sid
            r = _request(u, {"Referer": "https://music.163.com/"}, follow=True, timeout=15)
            ctype = (r.headers.get("Content-Type") or "").lower()
            real = r.geturl()
            r.close()
            if "audio" in ctype or "mpeg" in ctype:
                cands = [{"url": real, "br": 0, "size": 0, "ext": "mp3"}]
        except Exception:
            pass

    if not cands:
        # 试听场景把「下不了」改成「试不了」，别让人以为下载也坏了
        msg = (err or "这首暂时试听不了").replace("暂时下不了", "暂时试不了")
        raise RuntimeError(msg)

    c = cands[0]
    out = {"url": c["url"], "ext": c.get("ext") or "mp3"}
    _PREVIEW_CACHE[key] = (time.time(), out)
    return out


def _ext_of(url, br=0, default="mp3"):
    """从地址后缀猜格式。有些 CDN 地址不带后缀，就按码率猜。"""
    p = urllib.parse.urlsplit(url or "").path.lower()
    for e in ("flac", "m4a", "mp3", "ape", "wav"):
        if p.endswith("." + e):
            return e
    return "flac" if br >= 900000 else default


def _resolve_netease(sid, quality):
    ck = cookie_header("netease")
    headers = {"Referer": "https://music.163.com/", "User-Agent": UA_PC}
    if ck:
        headers["Cookie"] = ck
    # 带会员 cookie 时先要无损（999000），拿不到再降 320k / 128k。
    # 没登录就别浪费一次请求去要无损了，直接 320k。
    if quality == "720":
        brs = [320000, 128000]
    elif cookie_has_login("netease", ck):
        brs = [999000, 320000, 128000]
    else:
        brs = [320000, 128000]
    for br in brs:
        try:
            d = _get_json("https://music.163.com/api/song/enhance/player/url?ids=[%s]&br=%d"
                          % (sid, br), headers, timeout=15)
            item = (d.get("data") or [{}])[0] or {}
            url = item.get("url")
            if url:
                got = int(item.get("br") or 0)
                return [{"url": url, "br": got, "size": item.get("size") or 0,
                         "ext": _ext_of(url, got)}]
        except Exception:
            continue

    # 再走 outer 外链：免费曲目还是能给一条 302
    try:
        r = _request("https://music.163.com/song/media/outer/url?id=%s.mp3" % sid,
                     headers, follow=False, timeout=15)
        r.close()
        raise RuntimeError("没跳转")
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") or ""
        if loc and "404" not in loc:
            return [{"url": loc, "br": 0, "size": 0, "ext": _ext_of(loc)}]
        raise RuntimeError(
            "网易云这首拿不到直链（多半是 VIP 或无版权）。"
            "在设置 → 账号里贴上你自己的会员 cookie 再试。"
            if not ck else
            "网易云这首拿不到直链：cookie 已登录但没权限，"
            "可能是会员过期，或者这首歌要单独购买。")


def _resolve_qq(sid, quality="best"):
    ck = cookie_header("qqmusic")
    if not ck:
        raise RuntimeError("QQ音乐的播放地址必须登录才有。"
                           "在设置 → 账号里贴上你自己的 cookie，或者点「登录」。")
    uin = ""
    m = re.search(r"\buin=o?(\d+)", ck)
    if m:
        uin = m.group(1)
    # 音质靠文件名前缀要：F000 无损 / M800 320k mp3 / C400 128k m4a。
    # 会员能拿到 F000，非会员的 F000 会回空 purl，自动落到下一档。
    tries = ([("M800", ".mp3"), ("C400", ".m4a")] if quality == "720"
             else [("F000", ".flac"), ("M800", ".mp3"), ("C400", ".m4a")])
    names = ["%s%s%s%s" % (pre, sid, sid, ext) for pre, ext in tries]
    body = json.dumps({
        "req_0": {"module": "vkey.GetVkeyServer", "method": "CgiGetVkey",
                  "param": {"guid": "10000", "songmid": [sid] * len(names),
                            "songtype": [0] * len(names), "filename": names,
                            "uin": uin or "0", "loginflag": 1, "platform": "20"}}},
        ensure_ascii=False).encode()
    d = _get_json("https://u.y.qq.com/cgi-bin/musicu.fcg", data=body,
                  headers={"Referer": "https://y.qq.com/", "Cookie": ck,
                           "Content-Type": "application/json"})
    infos = (((d.get("req_0") or {}).get("data") or {}).get("midurlinfo") or [])
    out = []
    for i, info in enumerate(infos):
        purl = info.get("purl") or ""
        if not purl:
            continue
        fn = info.get("filename") or (names[i] if i < len(names) else "")
        out.append({"url": "https://ws.stream.qqmusic.qq.com/" + purl, "br": 0,
                    "size": 0, "ext": _ext_of(fn, 0, "mp3")})
    if out:
        return out
    raise RuntimeError("QQ音乐没给地址：要么这首歌是会员专享（你的号没有权限），"
                       "要么 cookie 已经失效，去设置里重登一下。")


def _resolve_kugou(sid):
    for url, hd in (
        ("https://wwwapi.kugou.com/yy/index.php?r=play/getdata&hash=%s&dfid=-&mid=1&platid=4&appid=1014" % sid,
         {"Referer": "https://www.kugou.com/"}),
        ("http://m.kugou.com/app/i/getSongInfo.php?cmd=playInfo&hash=%s" % sid,
         {"Referer": "http://m.kugou.com/"}),
    ):
        try:
            d = _get_json(url, hd, verify=False, timeout=15)
            data = d.get("data") or d
            link = (data.get("play_url") or data.get("url") or "") if isinstance(data, dict) else ""
            if link:
                return [{"url": link, "br": 0, "size": 0, "ext": "mp3"}]
        except Exception:
            continue
    raise RuntimeError("酷狗这边拿不到播放地址（接口需要登录态），暂时下不了。")


# ---------- 会员曲：找一份能直接下的替代品 ----------
# 场景：网易云没会员，搜到一首 VIP 歌，点下载必然失败。与其把人钉在
# 「去开会员」上，不如在别的平台 / 同一平台的免费版本里找一份真能下的，
# 给一个「下这首」的按钮，点一下就换源。
#
# 只在**已经确认这首下不了**之后才调用（resolve 抛异常），所以不会误报：
# 会员 cookie 有效时 resolve 本来就成功，根本走不到这里。

#: 标题里的版本后缀：「晴天 (Live)」「稻香（钢琴版）」→ 只留主干来比对
_VER_RE = re.compile(r"[\(（\[【][^\)）\]】]{0,14}[\)）\]】]")


def _norm_title(s):
    s = _VER_RE.sub("", str(s or ""))
    return re.sub(r"\s+", "", s).lower().strip("-_· ")


def _artist_set(s):
    parts = re.split(r"[/、,&]|feat\.?|ft\.?", str(s or ""), flags=re.I)
    return {re.sub(r"\s+", "", p).lower() for p in parts if p.strip()}


def _artist_hit(a, b):
    """歌手对得上：有交集，或一方名字包含另一方（「周杰伦」vs「周杰伦 Jay」）。"""
    x, y = _artist_set(a), _artist_set(b)
    if not x or not y:
        return False
    if x & y:
        return True
    return any(len(p) > 1 and len(q) > 1 and (p in q or q in p) for p in x for q in y)


#: 这些是「同一个名字但不是同一首歌」的版本，宁可不出主意也别给错东西
_BAD_WORDS = ("伴奏", "纯音乐", "纯钢琴", "dj", "remix", "铃声", "片段",
              "demo", "降调", "加速版", "慢速", "改编")


def _bad_version(title):
    low = str(title or "").lower()
    return any(w in low for w in _BAD_WORDS)


def _dur_ok(src, cand):
    """时长差太多就不是同一个版本（伴奏 / 片段 / 改短了的翻唱）。"""
    src = int(src or 0)
    cand = int(cand or 0)
    if src <= 0 or cand <= 0:
        return True                    # 有一边不知道就别拦，让标题和歌手说话
    return abs(src - cand) <= max(25, src * 0.22)


def _free_versions(platform, sid, title, artist, dur, deadline):
    """同一平台上同名、但不用会员的另一个条目（另一张专辑 / 重录版）。"""
    try:
        hits = search(platform, ("%s %s" % (title, artist)).strip(), 20)
    except Exception:
        return []
    want = _norm_title(title)
    out = []
    for h in hits:
        if time.time() > deadline:
            break
        if str(h.get("id")) == str(sid) or h.get("vip"):
            continue
        if _norm_title(h.get("title")) != want or _bad_version(h.get("title")):
            continue
        if artist and not _artist_hit(artist, h.get("artist")):
            continue
        if not _dur_ok(dur, h.get("duration")):
            continue
        out.append(h)
        if len(out) >= 3:
            break
    return out


def alternatives(platform, sid, title="", artist="", budget=12):
    """给一首下不了的歌找「能直接下」的替代品。永不抛异常。

    返回 {"ok": True, "same": True}      其实能下（会员刚续上 / 刚才只是抖动）
         {"ok": True, "hit": {...}}       找到替代，前端给个「下这首」按钮
         {"ok": False, "error": "..."}    没找到
    """
    deadline = time.time() + budget

    # 先确认是不是真下不了，别把一首其实能下的歌说成要会员
    try:
        resolve(platform, sid, "best")
        return {"ok": True, "same": True}
    except Exception:
        pass

    dur = 0
    if not title:
        try:
            meta = song_meta(platform, sid) or {}
            title = meta.get("title") or ""
            artist = artist or meta.get("artist") or ""
            dur = int(meta.get("duration") or 0)
        except Exception:
            pass
    if not title:
        return {"ok": False, "error": "认不出这首歌的名字，没法换源"}

    want = _norm_title(title)
    cands = []
    # 1) 别的平台：同一个录音，音质和时长都对得上，能下就先给这个
    for other in MUSIC_PLATFORMS:
        if other == platform or time.time() > deadline:
            continue
        try:
            hits = search(other, ("%s %s" % (title, artist)).strip(), 8)
        except Exception:
            hits = []
        got = 0
        for h in hits:
            if time.time() > deadline or got >= 2:
                break
            if _norm_title(h.get("title")) != want or _bad_version(h.get("title")):
                continue
            if artist and not _artist_hit(artist, h.get("artist")):
                continue
            if not _dur_ok(dur, h.get("duration")):
                continue
            cands.append(dict(h, same_platform=False))
            got += 1
    # 2) 同一平台的免费版本。版本可能不一样（另一张专辑 / 重录），前端如实标出来
    for h in _free_versions(platform, sid, title, artist, dur, deadline):
        cands.append(dict(h, same_platform=True))

    for c in cands[:6]:
        if time.time() > deadline:
            break
        try:
            resolve(c["platform"], c["id"], "best")
        except Exception:
            continue           # 这个也下不了，试下一个
        return {"ok": True, "hit": {
            "platform": c["platform"], "id": c["id"],
            "title": c.get("title") or "", "artist": c.get("artist") or "",
            "album": c.get("album") or "", "cover": c.get("cover") or "",
            "duration": c.get("duration") or 0,
            # 不要给 kind：前端靠 kind=audio 判断「直链素材」，给了会被
            # 当成音效直链走错管线（地址是空的一句，任务根本加不进去）。
            "same_platform": bool(c.get("same_platform")),
        }}
    return {"ok": False, "error": "别处也没找到能直接下的"}


# ---------- 下载 ----------
def song_meta(platform, sid):
    """按 id 反查歌曲信息，用于直接粘贴链接的场景。找不到就返回空壳。"""
    if platform == "netease":
        try:
            d = _get_json("https://music.163.com/api/song/detail?ids=[%s]" % sid,
                          {"Referer": "https://music.163.com/"}, timeout=15)
            s = (d.get("songs") or [{}])[0] or {}
            return {"title": s.get("name") or "", "artist": ",".join(
                a.get("name", "") for a in (s.get("artists") or [])),
                "album": (s.get("album") or {}).get("name") or "",
                "cover": (s.get("album") or {}).get("picUrl") or "",
                "duration": int((s.get("duration") or 0) // 1000)}
        except Exception:
            pass
    if platform == "qqmusic":
        try:
            body = json.dumps({"req_1": {"module": "music.pf_song_detail_svr",
                                         "method": "get_song_detail",
                                         "param": {"song_mid": sid}}}, ensure_ascii=False).encode()
            d = _get_json("https://u.y.qq.com/cgi-bin/musicu.fcg", data=body,
                          headers={"Referer": "https://y.qq.com/",
                                   "Content-Type": "application/json"}, timeout=15)
            t = (((d.get("req_1") or {}).get("data") or {}).get("track_info") or {})
            if t:
                return {"title": t.get("name") or "", "artist": ",".join(
                    x.get("name", "") for x in (t.get("singer") or [])),
                    "album": (t.get("album") or {}).get("name") or "",
                    "cover": (t.get("album") or {}).get("picUrl") or "",
                    "duration": int(t.get("interval") or 0)}
        except Exception:
            pass
    return {}


def safe(s, limit=70):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]', " ", s or "")
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:limit].strip(" .-_")


# ---------- ID3 标签（手写 v2.3，不引第三方库） ----------
def _id3_frame(fid, payload):
    return fid.encode("ascii") + len(payload).to_bytes(4, "big") + b"\x00\x00" + payload


def _text_frame(fid, text):
    # encoding=1 → UTF-16LE with BOM，中文不会乱码
    return _id3_frame(fid, b"\x01\xff\xfe" + str(text).encode("utf-16-le"))


def _apic_frame(data, mime):
    payload = b"\x00" + mime.encode() + b"\x00" + b"\x03" + b"\x00" + data
    return _id3_frame("APIC", payload)


def _fetch_cover(url, referer="https://music.163.com/"):
    if not url:
        return None, None
    try:
        with _request(url, {"Referer": referer}, timeout=15) as r:
            data = r.read()
            ct = (r.headers.get("Content-Type") or "").lower()
        if len(data) < 800:
            return None, None
        if "png" in ct:
            return data, "image/png"
        if "webp" in ct:
            return None, None          # ID3 里塞 webp 兼容性差，宁可不要
        return data, "image/jpeg"
    except Exception:
        return None, None


def _strip_id3(data):
    """把文件头已有的 ID3v2 标签剥掉。流媒体返回的 mp3 常有 35 字节的空标签
    （只有编码器信息），留着会和新标签打架。"""
    if len(data) < 10 or data[:3] != b"ID3":
        return data
    size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | \
           ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
    total = 10 + size
    if data[5] & 0x10:          # footer 标志
        total += 10
    return data[total:] if total < len(data) else data


def write_id3(path, meta, referer="https://music.163.com/"):
    """把歌名/歌手/专辑/封面写进 mp3（ID3v2.3）。写不进去就安静地放弃。"""
    low = path.lower()
    if not low.endswith(".mp3"):
        return False                # m4a 是 MP4 盒子结构，另说
    try:
        with open(path, "rb") as f:
            body = _strip_id3(f.read())
    except OSError:
        return False

    frames = b""
    if meta.get("title"):
        frames += _text_frame("TIT2", meta["title"])
    if meta.get("artist"):
        frames += _text_frame("TPE1", meta["artist"])
    if meta.get("album"):
        frames += _text_frame("TALB", meta["album"])
    pic, mime = _fetch_cover(meta.get("cover") or "", referer)
    if pic:
        frames += _apic_frame(pic, mime)
    if not frames:
        return False

    size = len(frames)
    ss = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    try:
        with open(path, "wb") as f:
            f.write(b"ID3\x03\x00\x00" + ss + frames + body)
        return True
    except OSError:
        return False


def _pick_name(meta, fallback):
    title = safe(meta.get("title") or fallback or "未命名")
    artist = safe(meta.get("artist") or "")
    return ("%s - %s" % (title, artist)).strip(" -") if artist else title


def download(url, out_dir, progress, quality="best", cookie_file=None):
    """下载一首。返回文件路径；歌单/专辑在这里只认第一首并给出提示。"""
    info = parse_url(url)
    if not info:
        raise RuntimeError("这不是能识别的音乐链接")

    platform = info["platform"]
    if info["kind"] != "song":
        raise RuntimeError("歌单/专辑请用搜索框逐首挑，或者复制单曲链接。")

    meta = song_meta(platform, info["id"])
    name = _pick_name(meta, info["id"])
    # 只回真实查到的标题/歌手。查不到时别拿 id 顶上去：调用方（core）
    # 已经带着搜索结果里的歌名，这里报一个 hash 会把好名字盖掉，
    # 最后文件名变成「20261210_酷狗音乐_kugou_一串hash.mp3」。
    kw = {"thumb": meta.get("cover") or "", "duration": meta.get("duration") or 0,
          "stage": "获取地址…"}
    if meta.get("title"):
        kw["title"] = meta["title"]
    if meta.get("artist"):
        kw["author"] = meta["artist"]
    progress(**kw)

    cands = resolve(platform, info["id"], quality)
    last = None
    for c in cands:
        try:
            p = _stream(c, os.path.join(out_dir, "%s.%s" % (name, c.get("ext") or "mp3")),
                        progress, platform)
            write_id3(p, meta, _referer(platform))
            return p
        except Exception as e:
            last = e
    raise RuntimeError(str(last or "下载失败"))


def _referer(platform):
    return {"qqmusic": "https://y.qq.com/",
            "kugou": "https://www.kugou.com/"}.get(platform, "https://music.163.com/")


def download_song(platform, sid, out_dir, progress, quality="best",
                  title="", artist="", cover="", duration=0):
    """搜索列表里点下来的一首歌：信息已经在手上，缺封面时再补查一次。"""
    meta = {"title": title, "artist": artist, "cover": cover, "album": ""}
    if not cover or not artist:
        extra = song_meta(platform, sid)
        for k in ("title", "artist", "album", "cover", "duration"):
            if not meta.get(k) and extra.get(k):
                meta[k] = extra[k]
    name = _pick_name(meta, sid)
    progress(title=meta.get("title") or name, author=meta.get("artist") or platform,
             thumb=meta.get("cover") or "", duration=duration or 0, stage="获取地址…")
    cands = resolve(platform, sid, quality)
    last = None
    for c in cands:
        try:
            p = _stream(c, os.path.join(out_dir, "%s.%s" % (name, c.get("ext") or "mp3")),
                        progress, platform)
            write_id3(p, meta, _referer(platform))
            return p
        except Exception as e:
            last = e
    raise RuntimeError(str(last or "下载失败"))


def _stream(cand, out_path, progress, platform):
    from core import resumable_download, unique_path
    out_path = unique_path(out_path)
    hd = {"User-Agent": UA_PC, "Referer": "https://music.163.com/"}
    if platform == "qqmusic":
        hd["Referer"] = "https://y.qq.com/"
    elif platform == "kugou":
        hd["Referer"] = "https://www.kugou.com/"

    def _open(url, headers, timeout):
        r = _request(url, headers, follow=True, timeout=timeout)
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "json" in ctype:
            r.close()
            raise RuntimeError("这个地址返回的是网页，不是音频（多半没版权或要登录）")
        return r

    resumable_download(cand["url"], out_path, progress, _open, hd,
                       timeout=60, label="下载中", chunk=65536)
    if os.path.getsize(out_path) < 30000:
        try:
            os.remove(out_path)
        except OSError:
            pass
        raise RuntimeError("下下来只有几 KB，多半是试听片段")
    return out_path
