# -*- coding: utf-8 -*-
"""自定义影视接口（空壳）：只说 Apple CMS V10 这套公开协议，不内置任何采集站。

软件自己不提供片源，只做三件事：
  1. 把用户填的接口地址当搜索源用：`?ac=videolist&wd=关键词`；
  2. 下载时按 `?ac=videolist&ids=<id>` 拿到该片的播放地址，交给 HLS 引擎；
  3. 探活 + 连续失败自动暂停，别让一个死接口拖慢每次搜索。

为什么只做 CMS：它是国内影视聚合站最通行的公开接口格式，一份代码能对接一大片；
其它站点的规则各家一套，做全兼容的成本远超收益（这也是 legado 那种规则引擎
存在的理由）。用户想接别的站，走 sources.py 里那个通用 JSON 接口即可。

配置形状（存在 config.json 的 custom_sources 里）：
  {"id":"my1", "name":"某某资源", "type":"cms",
   "url":"https://x.com/api.php/provide/vod/",
   "fields":{...}  # 可选，字段名不一样时才要
  }
"""
import json
import time
import urllib.parse

import paths

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# CMS V10 的标准字段名。各家大多沿用，个别站会改名，所以允许 fields 覆盖
FIELDS = {
    "id": "vod_id", "title": "vod_name", "cover": "vod_pic",
    "year": "vod_year", "area": "vod_area", "type": "type_name",
    "remarks": "vod_remarks", "play": "vod_play_url",
    "actor": "vod_actor", "director": "vod_director", "desc": "vod_blurb",
}

# 连续失败到这几个数就歇一会儿（秒）。探测成功或用户手动探活会清零。
COOL_STEPS = ((3, 600), (6, 6 * 3600), (10, 24 * 3600))


# ---------------------------------------------------------------- 小工具
def norm_base(url):
    """把用户粘的地址收拾成一个 base：去掉 ac/videolist 之类查询串和末尾斜杠。"""
    u = (url or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    sp = urllib.parse.urlsplit(u)
    # 很多人直接把「搜过的地址」整条粘进来，参数留着会拼出 ac=videolist&ac=...
    return urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path.rstrip("/"), "", ""))


def api_url(base, **params):
    b = norm_base(base)
    if not b:
        return ""
    return b + "/?" + urllib.parse.urlencode(params)


def search_url(base, kw, page=1):
    return api_url(base, ac="videolist", wd=(kw or "").strip(), pg=page)


def detail_url(base, vid):
    return api_url(base, ac="videolist", ids=vid)


def is_cms_url(u):
    """看起来像不像 CMS 的接口地址（用户直接把它粘进下载框时用）。"""
    s = (u or "").lower()
    return "ac=videolist" in s and ("ids=" in s or "wd=" in s)


def pick_playable(play_field):
    """从 vod_play_url 里挑一条能下的地址。

    格式是「线路1$$$第01集$http://a.m3u8#第02集$http://b.m3u8」这样的多线路，
    集与集之间用 #，集名与地址之间用 $。取第一条线路的第一集——
    用户点「下载」要的是马上能下的东西，不是让他先选一集。
    """
    text = str(play_field or "").strip()
    if not text:
        return "", ""
    line = text.split("$$$")[0]                      # 只看第一条线路
    for ep in line.split("#"):
        ep = ep.strip()
        if not ep:
            continue
        name, _, link = ep.partition("$")
        link = link.strip()
        if link.startswith("//"):
            link = "https:" + link
        if link.startswith("http://") or link.startswith("https://"):
            return (name.strip() or "正片"), link
    return "", ""


def episodes(play_field):
    """所有集数（第一条线路），给「下整季」用得上；暂时只给 UI 展示条数。"""
    line = str(play_field or "").strip().split("$$$")[0]
    out = []
    for ep in line.split("#"):
        name, _, link = ep.partition("$")
        link = link.strip()
        if link.startswith("//"):
            link = "https:" + link
        if link.startswith("http"):
            out.append({"name": name.strip() or ("第%d集" % (len(out) + 1)),
                        "url": link})
    return out


# ---------------------------------------------------------------- 统计 / 自动停用
def _stats_path():
    return paths.data_file("cms_stats.json")


def load_stats():
    try:
        with open(_stats_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_stats(d):
    try:
        p = _stats_path()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        import os
        os.replace(tmp, p)
    except Exception:
        pass


def cooldown_left(sid):
    """还要歇多久（秒）。0 = 现在就能用。"""
    st = (load_stats().get(sid) or {})
    until = float(st.get("off_until") or 0)
    return max(0, until - time.time())


def note_ok(sid, ms=0):
    d = load_stats()
    cur = d.get(sid) or {}
    cur.update({"ok": int(cur.get("ok") or 0) + 1, "fail": 0,
                "last_ms": int(ms), "off_until": 0, "last_error": "",
                "last_ok": int(time.time())})
    d[sid] = cur
    save_stats(d)


def note_fail(sid, msg, ms=0):
    d = load_stats()
    cur = d.get(sid) or {}
    fail = int(cur.get("fail") or 0) + 1
    cur.update({"fail": fail, "last_error": str(msg or "")[:200],
                "last_ms": int(ms)})
    for need, secs in COOL_STEPS:
        if fail >= need:
            cur["off_until"] = int(time.time() + secs)
    d[sid] = cur
    save_stats(d)
    return fail


def clear_stats(sid):
    d = load_stats()
    d.pop(sid, None)
    save_stats(d)


def status_of(sid):
    """给界面看的：能用 / 冷却中 / 错误。"""
    st = load_stats().get(sid) or {}
    left = cooldown_left(sid)
    return {"ok": int(st.get("ok") or 0), "fail": int(st.get("fail") or 0),
            "ms": int(st.get("last_ms") or 0),
            "error": str(st.get("last_error") or ""),
            "cooling": int(left), "last_ok": int(st.get("last_ok") or 0)}


# ---------------------------------------------------------------- 抓取
def _fetch(url, timeout=12, proxy=None):
    import urllib.request
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9"})
    opener = None
    if proxy:
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        except Exception:
            opener = None
    if opener:
        with opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _json(url, timeout=12, proxy=None):
    text = _fetch(url, timeout=timeout, proxy=proxy)
    text = text.strip()
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    try:
        return json.loads(text)
    except ValueError:
        raise RuntimeError("接口返回的不是 JSON，检查地址（要的是苹果 CMS V10 接口）")


def _rows(d):
    rows = d.get("list") if isinstance(d, dict) else None
    if rows is None and isinstance(d, dict):
        rows = d.get("data")
    if isinstance(rows, dict):
        rows = rows.get("list") or rows.get("data")
    return rows if isinstance(rows, list) else []


def _get(row, fields, key):
    return str(row.get(fields.get(key) or FIELDS[key]) or "").strip()


def search(src, kw, limit=12, proxy=None):
    """按关键词搜一个 CMS 接口，返回统一卡片。"""
    sid = src["id"]
    left = cooldown_left(sid)
    if left > 0:
        raise RuntimeError("接口连续失败，已暂停 %d 分钟（可在设置里重新探活）"
                           % max(1, int(left / 60)))
    base = src.get("url") or ""
    url = search_url(base, kw)
    t0 = time.time()
    try:
        d = _json(url, timeout=int(src.get("timeout") or 12), proxy=proxy)
    except Exception as e:
        note_fail(sid, str(e), (time.time() - t0) * 1000)
        raise
    take = time.time() - t0
    rows = _rows(d)
    fields = src.get("fields") or {}
    out = []
    for i, row in enumerate(rows[:limit]):
        if not isinstance(row, dict):
            continue
        vid = _get(row, fields, "id")
        title = _get(row, fields, "title")
        if not title:
            continue
        play = _get(row, fields, "play")
        ep_name, ep_url = pick_playable(play)
        bits = [x for x in (_get(row, fields, "year"), _get(row, fields, "area"),
                            _get(row, fields, "type"), _get(row, fields, "remarks")) if x]
        desc = " · ".join(bits)
        if ep_url:
            # 搜索里就带播放地址的站（很常见），点下载直接就是正片
            page, download = ep_url, ep_url
            if ep_name and ep_name not in ("正片", "HD"):
                desc = (desc + " · " if desc else "") + ep_name
        else:
            # 没带地址的站，卡片指向 detail 接口，下载时再去取
            page = download = detail_url(base, vid) if vid else ""
            if not page:
                continue
        out.append({
            "platform": "cms", "id": "%s-%s" % (sid, vid or i), "kind": "video",
            "title": title, "author": _get(row, fields, "actor") or
            _get(row, fields, "director"), "cover": _get(row, fields, "cover"),
            "duration": 0, "desc": desc[:120], "url": page, "download": download,
            "page": page, "source": sid, "source_name": src.get("name") or sid,
        })
    if rows and not out:
        note_fail(sid, "接口返回了数据但结构不对", take * 1000)
    else:
        note_ok(sid, take * 1000)
    return out


def probe(url, sid="", keyword="爱情", proxy=None, timeout=10):
    """探活：真搜一次，回报耗时和条数。sid 传了就顺便清掉失败计数。"""
    base = norm_base(url)
    if not base:
        return {"ok": False, "ms": 0, "count": 0, "error": "地址是空的"}
    t0 = time.time()
    try:
        d = _json(search_url(base, keyword), timeout=timeout, proxy=proxy)
        ms = int((time.time() - t0) * 1000)
        rows = _rows(d)
        if sid:
            note_ok(sid, ms)
        name = ""
        if isinstance(d, dict):
            name = str(d.get("msg") or "")[:20]
        return {"ok": True, "ms": ms, "count": len(rows), "name": name,
                "base": base, "error": ""}
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        if sid:
            note_fail(sid, str(e), ms)
        return {"ok": False, "ms": ms, "count": 0, "base": base,
                "error": _human(str(e))}


def resolve(url, proxy=None, timeout=14):
    """下载前把「detail 接口地址」翻译成真正的视频地址。

    返回 {"url","title","cover","episodes"}；不是 CMS 地址就返回 {}，
    让引擎链继续试下一个。
    """
    if not is_cms_url(url):
        return {}
    try:
        d = _json(url, timeout=timeout, proxy=proxy)
    except Exception:
        return {}
    rows = _rows(d)
    if not rows:
        return {}
    row = rows[0]
    if not isinstance(row, dict):
        return {}
    fields = {}
    name, link = pick_playable(_get(row, fields, "play"))
    if not link:
        return {}
    return {"url": link, "title": _get(row, fields, "title"), "ep": name,
            "cover": _get(row, fields, "cover"),
            "episodes": episodes(_get(row, fields, "play"))}


def _human(msg):
    raw = (msg or "").strip()
    m = raw.lower()
    if "timed out" in m or "timeout" in m:
        return "连不上（超时），可能被墙或接口挂了"
    # Windows 下连接被拒是 10061 + 中文「积极拒绝」，两个都要认，
    # 不然界面上会出现「<urlopen error [WinError 10061] 由于目标计算机…>」这种原始报错
    if "10061" in m or "connection refused" in m or "积极拒绝" in m:
        return "那个地址上没有服务在听，检查一下端口和路径对不对"
    if "10060" in m or "unreachable" in m or "无法连接" in m:
        return "网络到不了那个地址，先看看网络通不通"
    if "404" in m or "not found" in m:
        return "接口地址不对（404），看看是不是少了 /api.php/provide/vod"
    if "403" in m:
        return "接口拒绝访问（403），有的站要带自己的域名 Referer"
    if "ssl" in m or "certificate" in m or "证书" in m:
        return "HTTPS 证书有问题，换成 http 地址或换一家"
    if "不是 json" in m or "json" in m:
        return "返回的不是 JSON，可能不是苹果 CMS V10 接口"
    if "name or service" in m or "getaddrinfo" in m or "解析" in m:
        return "域名解析不了，地址可能写错了"
    # 兜底也别把 urlopen 的壳和尖括号丢给用户
    s = raw.replace("<", "").replace(">", "")
    s = s.replace("urlopen error", "").strip(" ：:[]")
    return (s or "探活失败")[:60]


def sources_of(cfg):
    """从 config 里挑出 type=cms 的那些，保持用户填的顺序。"""
    out = []
    for s in (cfg or {}).get("custom_sources") or []:
        if not isinstance(s, dict):
            continue
        if str(s.get("type") or "json") != "cms":
            continue
        url = norm_base(s.get("url") or "")
        if not url:
            continue
        name = str(s.get("name") or "").strip() or url.split("//")[-1][:20]
        sid = "cms_" + (str(s.get("id") or name).strip().replace(" ", "")[:20]
                        or str(abs(hash(url)) % 100000))
        out.append({"id": sid, "name": name[:20], "url": url,
                    "fields": s.get("fields") if isinstance(s.get("fields"), dict) else {},
                    "off": bool(s.get("off"))})
    return out


def to_ui(cfg):
    """给设置页的完整信息：每个接口 + 探活/冷却状态。"""
    out = []
    for s in sources_of(cfg):
        st = status_of(s["id"])
        out.append({"id": s["id"], "name": s["name"], "url": s["url"],
                    "off": bool(s["off"]), **st})
    return out
