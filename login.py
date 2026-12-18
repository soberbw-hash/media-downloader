# -*- coding: utf-8 -*-
"""账号登录 —— 只用「用户自己日常的浏览器」，不再弹独立 / 无痕窗口。

以前点「登录」会由 Playwright 拉起一个全新的空白 profile（cookies/_profile）。
虽然用的是 Chrome 的程序，窗口里却没有任何登录态，看起来就是个无痕窗，
用户还得在里面重新登一次。这一版彻底拿掉它：

  点「打开」   -> os.startfile / open / xdg-open，走系统关联，在用户日常
                 那个已经登录好的浏览器里新开一个标签页。默认浏览器是
                 运行时读系统设置拿到的，谁用就认谁机器上设的那个。
  同步登录态  -> 随包附带 browser-extension/，装一次，点扩展图标就用
                 chrome.cookies 把已登录站点的 cookie 送进本机服务。
  兜底        -> 手动粘贴 cookie，所有站点都支持。

不去撬正在运行的 Chrome 的 cookie 库：Windows 上 Cookies 库被独占锁，
Chrome 127+ 还有 App-Bound 加密，硬读既不稳也不体面（实测读不出来）。
扩展是用户主动授权、能读到 HttpOnly、且跨机器通用的干净通道。
"""
import json
import os
import re
import sys
import json
import shlex
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

import paths

BASE = os.path.dirname(os.path.abspath(__file__))
COOKIE_DIR = paths.cookie_dir()
PROFILE_DIR = os.path.join(COOKIE_DIR, "_profile")   # 旧版遗留，保留仅为兼容

# 冻结成 macOS .app 之后，程序包是只读的，而且拖进 Chrome 的扩展目录
# 不能跟着软件升级一起没掉。启动就复制一份到用户数据目录，持久保存。
_FROZEN = getattr(sys, "frozen", False)
EXT_DIR = (os.path.join(paths.data_dir(), "browser-extension")
           if _FROZEN else os.path.join(BASE, "browser-extension"))


def _prepare_ext_dir():
    """把随包扩展对齐到用户数据目录。

    打包后程序包只读，扩展得留在用户目录才不会被升级冲掉。但**不能只复制
    一次**：扩展里那份站点清单（PLATFORMS）是写死的，只复制一次的话，以后
    新支持一个网站，用户那边的扩展永远是旧的，同步不过来。所以按文件内容
    对齐一遍，不同才写。
    """
    if not _FROZEN:
        return
    src = os.path.join(BASE, "browser-extension")
    if not os.path.isdir(src):
        return
    try:
        for dirpath, _dirnames, filenames in os.walk(src):
            rel = os.path.relpath(dirpath, src)
            dst_dir = EXT_DIR if rel == "." else os.path.join(EXT_DIR, rel)
            os.makedirs(dst_dir, exist_ok=True)
            for fn in filenames:
                a = os.path.join(dirpath, fn)
                b = os.path.join(dst_dir, fn)
                try:
                    if os.path.isfile(b):
                        with open(a, "rb") as fa, open(b, "rb") as fb:
                            if fa.read() == fb.read():
                                continue
                except Exception:
                    pass
                shutil.copy2(a, b)
    except Exception:
        pass


_prepare_ext_dir()

# need: 出现任意一个就说明登录成功
SITES = {
    "xiaohongshu": {
        "name": "小红书", "url": "https://www.xiaohongshu.com/explore",
        "need": ["web_session"], "domains": ["xiaohongshu.com"],
        # web_session 只有登录后才有（游客 cookie 里没有），拿它当登录判据
        "required": True,
        "tip": "小红书不给未登录访客视频地址，必须登录",
    },
    "instagram": {
        "name": "Instagram", "url": "https://www.instagram.com/accounts/login/",
        "need": ["sessionid"], "domains": ["instagram.com"], "required": True,
        "overseas": True,
        "tip": "必须登录；还要能打开 Instagram（代理已配好）",
    },
    "douyin": {
        "name": "抖音", "url": "https://www.douyin.com/",
        "need": ["sessionid", "sid_tt"], "domains": ["douyin.com"],
        "required": False,
        "tip": "可选。公开视频不登录也能下；登录后好友/私密内容也能下",
    },
    "kuaishou": {
        "name": "快手", "url": "https://www.kuaishou.com/",
        "need": ["kuaishou.server.web_st", "kuaishou.server.web_ph"],
        "domains": ["kuaishou.com"], "required": False,
        "tip": "可选。游客也能解析，登录后成功率更稳",
    },
    "bilibili": {
        "name": "B站", "url": "https://passport.bilibili.com/login",
        "need": ["SESSDATA"], "domains": ["bilibili.com"], "required": False,
        "tip": "可选。不登录能下 720P；登录后能下 1080P 以上",
    },
    "weibo": {
        "name": "微博", "url": "https://weibo.com/login.php",
        "need": ["SUB"], "domains": ["weibo.com", "weibo.cn"], "required": False,
        "tip": "可选。大部分视频不登录也能下",
    },
    "yuanbao": {
        "name": "腾讯元宝", "url": "https://yuanbao.tencent.com/",
        # 实测 hy_token / hy_user 挂在父域 .tencent.com 下，只认子域会把真登录态挡掉
        "need": ["hy_token"], "domains": ["yuanbao.tencent.com", "tencent.com"],
        "required": False,
        "tip": "视频号下载就登这个：腾讯元宝是视频号的登录入口，登录态只用于解析视频号链接",
    },
    "music_netease": {
        "name": "网易云音乐", "url": "https://music.163.com/",
        "need": ["MUSIC_U"], "domains": ["music.163.com"], "required": False,
        "music": "netease",
        "tip": "可选。不登录能下免费歌；贴上会员 cookie 能拿无损，VIP 曲也能下",
    },
    "music_qqmusic": {
        "name": "QQ音乐", "url": "https://y.qq.com/",
        "need": ["qm_keyst"], "domains": ["qq.com"], "required": True,
        "music": "qqmusic",
        "tip": "必须登录。QQ 音乐的播放地址是登录后按账号下发的，会员能拿无损",
    },
    "suno": {
        "name": "Suno", "url": "https://suno.com/",
        "need": ["__session", "__clerk_db_jwt"],
        "domains": ["suno.com", "suno.ai"], "required": False,
        "overseas": True,
        "tip": "可选。登录后能下自己账号里的歌；不登录游客只给加密片段，下不了",
    },
    # 网盘：分享链接的取链接口要认账号，所以必须登录。登完扩展会自动同步，
    # 之后贴分享链接就能直接下（netdisk.py 读 cookies/<id>.txt）
    "baidu": {
        "name": "百度网盘", "url": "https://pan.baidu.com/",
        "need": ["BDUSS"], "domains": ["baidu.com"], "required": True,
        "tip": "要登录。百度网盘的下载地址只给登录用户，不登录下不了",
    },
    "quark": {
        "name": "夸克网盘", "url": "https://pan.quark.cn/",
        "need": ["__puus", "__pus", "b-user-id"],
        "domains": ["quark.cn"], "required": True,
        "tip": "要登录。夸克分享的直链只给登录用户，不登录拿不到",
    },
    "uc": {
        "name": "UC网盘", "url": "https://drive.uc.cn/",
        "need": ["__puus", "__pus", "UC_AT"],
        "domains": ["uc.cn"], "required": True,
        "tip": "要登录。UC 网盘和夸克同一套账号体系，登过一次就能下",
    },
    "xunlei": {
        "name": "迅雷网盘", "url": "https://pan.xunlei.com/",
        "need": ["sub", "uid", "sessionid"],
        "domains": ["xunlei.com"], "required": True,
        "tip": "要登录迅雷账号，分享的下载地址按账号下发",
    },
    "123pan": {
        "name": "123云盘", "url": "https://www.123pan.com/",
        "need": ["authorToken", "token"],
        "domains": ["123pan.com", "123865.com", "123684.com", "123pan.cn"],
        "required": False,
        "tip": "可选。公开分享不登录也能下；登录后能下自己网盘里的分享",
    },
    "pan115": {
        "name": "115网盘", "url": "https://115.com/",
        "need": ["SEID", "UID", "CID"],
        "domains": ["115.com", "115cdn.com"], "required": True,
        "tip": "要登录 115 账号，分享的下载地址只在登录态里给",
    },
    "c139": {
        "name": "139云盘", "url": "https://yun.139.com/",
        "need": [], "domains": ["139.com"], "required": False,
        "tip": "可选。登录中国移动云盘后自动同步",
    },
    "guangya": {
        "name": "光鸭云盘", "url": "https://www.guangyapan.com/",
        "need": [], "domains": ["guangyapan.com", "guangyapan.cn"],
        "required": False,
        "tip": "可选。登录后自动同步",
    },
}

STATE = {"state": "idle", "platform": "", "msg": "", "since": 0}
_LOCK = threading.Lock()
_EXT_SYNC = {"at": 0, "count": 0}
_EXT_REPORT = {"version": "", "platforms": [], "at": 0}
# 上一次同步的结果：哪个平台失败、缺什么 cookie。界面上要能看见原因，
# 不能只让人看到「未登录」然后猜。
_LAST_SYNC = {"at": 0, "ok": 0, "failed": [], "missing": []}
# 扩展上次上报的版本/站点清单，落盘一份：重启后还认得「装的是旧扩展」
_EXT_STATE = os.path.join(paths.data_dir(), "ext_state.json")


def _set(state, platform="", msg=""):
    with _LOCK:
        STATE["state"] = state
        STATE["platform"] = platform
        STATE["msg"] = msg
        STATE["since"] = time.time()


def status():
    with _LOCK:
        return dict(STATE)


def cookie_file(pid):
    """返回该平台已保存的 cookies 文件，没有就返回 None"""
    p = os.path.join(COOKIE_DIR, "%s.txt" % pid)
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


# 真·登录态探测：cookie 文件在 ≠ 还有效。小红书的 web_session 会被服务端
# 悄悄作废，光看文件在不在，界面会一直骗人「已登录」，直到下载失败才发现。
# 音乐站已有 music.account，这里给视频站补一个轻量探测，带缓存扛住轮询。
_ACC = {}                 # pid -> (时间, 结果)
_ACC_TTL = 90             # 秒。账号面板 1.5 秒轮询，不能每次真发请求
_XHS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _read_netscape(path):
    """Netscape cookie 文件读成 Cookie 请求头字符串"""
    parts = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                c = line.rstrip("\n").split("\t")
                if len(c) >= 7:
                    parts.append("%s=%s" % (c[5], c[6]))
    except Exception:
        pass
    return "; ".join(parts)


def _probe_xhs():
    """真问一次小红书：这份 cookie 服务端还认不认。
    返回 {"ok":..,"error":..,"name":..}。error 里带「失效」前端会标红。
    探测失败（网络/改版）时不写「失效」——宁可不提示，也不能误伤还没过期的用户。"""
    f = cookie_file("xiaohongshu")
    if not f:
        return {"ok": False, "error": "没登录"}
    ck = _read_netscape(f)
    if not ck:
        return {"ok": False, "error": "没登录"}
    try:
        req = urllib.request.Request(
            "https://www.xiaohongshu.com/user/profile/",
            headers={"User-Agent": _XHS_UA, "Cookie": ck,
                     "Referer": "https://www.xiaohongshu.com/"})
        html = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", "ignore")
    except Exception:
        return {}     # 网络不通就算了，别在界面上乱报失效

    idx = html.find("__INITIAL_STATE__")
    if idx < 0:
        return {}     # 页面结构变了，拿不到判据，不瞎说
    try:
        start = html.find("{", idx)
        depth = 0
        in_str = False
        esc = False
        end = -1
        for i in range(start, len(html)):
            ch = html[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end < 0:
            return {}
        blob = html[start:end]
        blob = re.sub(r"new Map\(\s*\[\s*\]\s*\)", "{}", blob)
        blob = re.sub(r"new Set\(\s*\[\s*\]\s*\)", "[]", blob)
        blob = blob.replace("undefined", "null")
        state = json.loads(blob)
    except Exception:
        return {}

    user = state.get("user") or {}
    info = user.get("userInfo") or {}
    if user.get("loggedIn") is True:
        return {"ok": True, "name": info.get("nickname") or ""}
    if user.get("loggedIn") is False:
        # 服务端明确说没登录 → 这份 cookie 过期了
        return {"ok": False, "error": "登录已失效，去「设置 → 账号」重新登录一次"}
    return {}


# 元宝的登录态过期不像小红书那样「文件还在但服务端不认」能靠页面看到，
# 直接拿元宝自己的解析接口探一次：带有效 cookie 会返回 code=0（哪怕分享链接
# 是假的，也只会给空 playable_url）；cookie 失效/过期会直接 401。
_YB_PROBE_SHARE = "https://weixin.qq.com/sph/probe"
_YB_PROBE_TTL = 600        # 元宝是付费解析接口，别探太勤，10 分钟一次够了
_YB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
_YB_EXPIRED = "登录已失效，去「账号」面板重新登录腾讯元宝（视频号）再同步一次"


def _yb_cookie_expired():
    """cookie 文件里 hy_token 自己都写着过期了，不用再问服务端。"""
    f = cookie_file("yuanbao")
    if not f:
        return False
    try:
        with open(f, encoding="utf-8", errors="ignore") as fp:
            for line in fp:
                if line.startswith("#") or not line.strip():
                    continue
                c = line.rstrip("\n").split("\t")
                if len(c) >= 7 and c[5] == "hy_token":
                    try:
                        exp = int(float(c[4]))
                    except (TypeError, ValueError):
                        return False
                    return 0 < exp < time.time()
    except Exception:
        pass
    return False


def _probe_yuanbao():
    f = cookie_file("yuanbao")
    if not f:
        return {"ok": False, "error": "没登录"}
    ck = _read_netscape(f)
    if not ck or "hy_token=" not in ck:
        return {"ok": False, "error": "没登录"}
    if _yb_cookie_expired():
        return {"ok": False, "error": _YB_EXPIRED}
    body = json.dumps({"type": "video_channel_url", "url": _YB_PROBE_SHARE,
                       "scene": 1}).encode("utf-8")
    req = urllib.request.Request(
        "https://yuanbao.tencent.com/api/weixin/get_parse_result", data=body,
        headers={"Accept": "application/json, text/plain, */*",
                 "Content-Type": "application/json",
                 "Origin": "https://yuanbao.tencent.com",
                 "Referer": "https://yuanbao.tencent.com/chat",
                 "User-Agent": _YB_UA, "Cookie": ck, "x-source": "web"})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            raw = r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error": _YB_EXPIRED}
        return {}      # 5xx / 限流：不是登录态问题，别误报
    except Exception:
        return {}      # 断网：宁可不提示，别冤枉登着的人
    try:
        d = json.loads(raw)
    except Exception:
        return {}
    code = d.get("code")
    if code == 0:
        return {"ok": True}
    msg = str(d.get("msg") or d.get("message") or "")
    low = msg.lower()
    if any(k in low for k in ("登录", "token", "过期", "失效", "unauth", "cookie", "expire")):
        return {"ok": False, "error": _YB_EXPIRED + ("（%s）" % msg[:40] if msg else "")}
    return {}


def mark_expired(pid, msg=None):
    """解析时发现登录态被服务端作废了：立刻写进缓存，账号面板不用等探活。"""
    site = SITES.get(pid) or {}
    _ACC[pid] = (time.time(), {"ok": False, "error": msg or (
        "登录已失效，去「账号」面板重新登录%s再同步一次" % site.get("name", "账号"))})


def account(pid, fresh=False):
    """查这个平台登录态是否真的有效。音乐站交给 music，小红书/元宝本地探测。
    带缓存；fresh=True 用于刚导入 cookie 后立刻复查。"""
    if pid not in ("xiaohongshu", "yuanbao"):
        return {}                      # 其它站沿用「cookie 文件在不在」判断
    ttl = _YB_PROBE_TTL if pid == "yuanbao" else _ACC_TTL
    if not fresh:
        hit = _ACC.get(pid)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    r = _probe_yuanbao() if pid == "yuanbao" else _probe_xhs()
    _ACC[pid] = (time.time(), r)
    return r


def _sync_error_of(pid, logged_in):
    """上次同步时这个平台为什么没成（只对「未登录」的平台说，避免误导）。"""
    if logged_in:
        return ""
    ls = _LAST_SYNC
    for x in ls.get("failed") or []:
        if x.get("id") == pid:
            return str(x.get("msg") or "")
    for x in ls.get("missing") or []:
        if x.get("id") == pid:
            return "上次同步时浏览器里还没有 %s 的 cookie" % x.get("name", pid)
    return ""


def sites():
    out = []
    for pid, site in SITES.items():
        f = cookie_file(pid)
        mpid = site.get("music")
        acc = {}
        if mpid:
            try:
                import music as music_mod
                acc = music_mod.account(mpid)      # 自带 90 秒缓存，轮询扛得住
            except Exception:
                acc = {}
        elif pid in ("xiaohongshu", "yuanbao"):
            # 真探一次：cookie 过期了就标「已失效」，别一直骗「已登录」
            try:
                acc = account(pid)
            except Exception:
                acc = {}
        out.append({
            "id": pid, "name": site["name"], "tip": site["tip"],
            "required": bool(site.get("required")),
            "logged_in": bool(f),
            "saved_at": int(os.path.getmtime(f)) if f else 0,
            # 所有站点都允许贴 cookie：用户在自己日常浏览器里已经登录的话，
            # 复制过来就行，不必再登一次
            "importable": True,
            "need": site.get("need") or [],
            "account": acc,
            "sync_msg": _sync_error_of(pid, bool(f)),
        })
    out.sort(key=lambda x: not x["required"])  # 稳定的，必须登录的排前面
    return out


def _match_domain(dom, domains):
    """后缀匹配，host == d 或 host.endswith('.' + d)。精确 key 会漏子域。"""
    dom = (dom or "").lower().lstrip(".")
    return any(dom == d or dom.endswith("." + d) for d in domains)


def import_cookie(pid, raw):
    """手动贴进来的 cookie。音乐平台走 music.save_cookie（会校验关键项），
    其余平台按「名字=值; 名字=值」存成 Netscape 文件。返回 (ok, 消息)。"""
    site = SITES.get(pid)
    if not site:
        return False, "不支持的平台"
    mpid = site.get("music")
    if mpid:
        try:
            import music as music_mod
            music_mod.save_cookie(mpid, raw)
            music_mod.account(mpid, fresh=True)
            return True, "已导入 %s 的 cookie" % site["name"]
        except ValueError as e:
            return False, str(e)
        except Exception as e:
            return False, "导入失败：%s" % str(e)[:120]
    # 其它平台：认得「名字=值; 名字=值」，也认 DevTools 里 Copy all 的 tab 表格
    pairs = []
    lines = (raw or "").strip().splitlines()
    if any("\t" in ln and "=" not in ln for ln in lines[:3]):
        for ln in lines:
            cols = ln.split("\t")
            if len(cols) >= 2 and cols[0].strip() and not cols[0].startswith("#"):
                pairs.append("%s=%s" % (cols[0].strip(), cols[1].strip()))
    else:
        for chunk in re.split(r"[;\n]+", (raw or "").strip()):
            chunk = chunk.strip()
            if "=" in chunk and not chunk.startswith("#"):
                pairs.append(chunk)
    if not pairs:
        return False, "没认出 cookie 格式，粘「名字=值; 名字=值」这样的整串就行"
    got = {p.split("=", 1)[0].strip() for p in pairs}
    need = site.get("need") or []
    if need and not any(n in got for n in need):
        return False, "没看到 %s 的关键登录 cookie（%s），确认是从登录后的页面复制的" % (
            site["name"], " / ".join(need[:2]))
    _write_netscape(pid, [{"name": p.split("=", 1)[0].strip(),
                           "value": p.split("=", 1)[1].strip(),
                           "domain": site["domains"][0], "path": "/",
                           "secure": True, "expires": 0} for p in pairs],
                    "手动导入")
    _ACC.pop(pid, None)                # 新 cookie 立刻复查，别端着旧的「失效」
    return True, "已导入 %s 的 cookie" % site["name"]


def _write_netscape(pid, picked, note):
    os.makedirs(COOKIE_DIR, exist_ok=True)
    lines = ["# Netscape HTTP Cookie File", "# %s，请勿手改" % note, ""]
    now = int(time.time())
    for c in picked:
        dom = (c.get("domain") or "").lstrip(".")
        lines.append("\t".join([
            "." + dom,
            "TRUE",
            c.get("path") or "/",
            "TRUE" if c.get("secure") else "FALSE",
            str(int(c.get("expires") or 0) or (now + 86400 * 365)),
            c.get("name") or "",
            c.get("value") or "",
        ]))
    with open(os.path.join(COOKIE_DIR, "%s.txt" % pid), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def import_cookies_bulk(pid, cookies):
    """浏览器扩展送来的结构化 cookie（含 HttpOnly）。返回 (ok, 消息)。

    只挑这个站点域名下的、只写进本机 cookies 目录，不碰别的站点数据。
    """
    site = SITES.get(pid)
    if not site:
        return False, "不支持的平台"
    if not isinstance(cookies, list):
        return False, "cookie 格式不对"
    picked = []
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        val = str(c.get("value") or "")
        dom = str(c.get("domain") or "")
        if not name or not val or not _match_domain(dom, site["domains"]):
            continue
        try:
            exp = int(float(c.get("expirationDate") or c.get("expires") or 0))
        except (TypeError, ValueError):
            exp = 0
        picked.append({
            "name": name, "value": val,
            "domain": dom.lower().lstrip("."),
            "path": str(c.get("path") or "/"),
            "secure": bool(c.get("secure")),
            "expires": exp,
        })
    if not picked:
        return False, "浏览器里还没有 %s 的 cookie，先去网站登一次" % site["name"]
    got = {c["name"] for c in picked}
    need = site.get("need") or []
    if need and not any(n in got for n in need):
        return False, "%s 还没登录（缺 %s），先去网站登一次" % (
            site["name"], " / ".join(need[:2]))
    mpid = site.get("music")
    if mpid:
        raw = "; ".join("%s=%s" % (c["name"], c["value"]) for c in picked)
        try:
            import music as music_mod
            music_mod.save_cookie(mpid, raw)
            music_mod.account(mpid, fresh=True)
            return True, "已同步 %s 登录态（%d 项）" % (site["name"], len(picked))
        except ValueError as e:
            return False, str(e)
        except Exception as e:
            return False, "同步失败：%s" % str(e)[:120]
    _write_netscape(pid, picked, "由浏览器扩展从你日常的浏览器同步")
    _ACC.pop(pid, None)                # 新 cookie 立刻复查，别端着旧的「失效」
    return True, "已同步 %s 登录态（%d 项）" % (site["name"], len(picked))


def mark_synced(count):
    """记在内存里就行，重启服务不用留痕，也不写进分发包。"""
    if count > 0:
        _EXT_SYNC.update(at=int(time.time()), count=count)


def note_sync(results, missing=None):
    """记下这次同步成没成、哪个平台为什么没成，账号面板要显示。"""
    names = {p: s["name"] for p, s in SITES.items()}
    results = results if isinstance(results, list) else []
    failed, seen = [], set()
    good = 0
    for r in results:
        if not isinstance(r, dict):
            continue
        pid = str(r.get("platform") or "")
        if r.get("ok"):
            good += 1
        else:
            seen.add(pid)
            failed.append({"id": pid, "name": names.get(pid, pid),
                           "msg": str(r.get("msg") or "同步失败")[:120]})
    miss = []
    for pid in (missing if isinstance(missing, list) else [])[:40]:
        pid = str(pid)
        if pid in SITES and pid not in seen:
            miss.append({"id": pid, "name": names.get(pid, pid)})
    _LAST_SYNC.update(at=int(time.time()), ok=good,
                      failed=failed[:40], missing=miss[:40])
    _save_ext_report()


def note_extension(data):
    """扩展每次同步会报自己的版本和站点清单。用它判断「装的是旧扩展」：
    旧扩展的清单里没有新加的站点，那种情况光让用户重新登录是没用的，
    得先把扩展重新加载一次。

    这份记录要落盘：程序重启之后还没收到上报的那几秒，也得能告诉用户
    「扩展该更新了」，不然他会一直点「重新检查」看百度还是未登录。
    """
    if not isinstance(data, dict):
        return
    ver = str(data.get("ext_version") or "").strip()
    plats = data.get("platforms")
    if ver:
        _EXT_REPORT["version"] = ver[:20]
    if isinstance(plats, list):
        _EXT_REPORT["platforms"] = [str(x) for x in plats][:60]
    _EXT_REPORT["at"] = int(time.time())
    _save_ext_report()


def _save_ext_report():
    try:
        os.makedirs(os.path.dirname(_EXT_STATE), exist_ok=True)
        with open(_EXT_STATE, "w", encoding="utf-8") as f:
            json.dump({"version": _EXT_REPORT["version"],
                       "platforms": _EXT_REPORT["platforms"],
                       "at": _EXT_REPORT["at"],
                       "last_sync": _LAST_SYNC}, f, ensure_ascii=False)
    except Exception:
        pass


def _load_ext_report():
    try:
        with open(_EXT_STATE, encoding="utf-8") as f:
            d = json.load(f)
        _EXT_REPORT["version"] = str(d.get("version") or "")[:20]
        plat = d.get("platforms")
        if isinstance(plat, list):
            _EXT_REPORT["platforms"] = [str(x) for x in plat][:60]
        _EXT_REPORT["at"] = int(d.get("at") or 0)
        ls = d.get("last_sync")
        if isinstance(ls, dict):
            _LAST_SYNC.update(at=int(ls.get("at") or 0), ok=int(ls.get("ok") or 0),
                              failed=list(ls.get("failed") or [])[:40],
                              missing=list(ls.get("missing") or [])[:40])
    except Exception:
        pass


_load_ext_report()


def _has_any_cookie():
    try:
        for fn in os.listdir(COOKIE_DIR):
            if fn.endswith(".txt") and os.path.getsize(
                    os.path.join(COOKIE_DIR, fn)) > 64:
                return True
    except Exception:
        pass
    return False


def disk_extension_version():
    """磁盘上随包扩展的版本号（不是浏览器里那一版）。

    软件热更新会把新扩展文件覆盖到 EXT_DIR，但 Chrome/Edge 里「加载未打包」
    的那份不会跟着变，得扩展自己 reload 才生效。这个接口把磁盘版本告诉扩展，
    它一比对就知道该不该 reload。Mac 上 EXT_DIR 是用户数据目录那份，也已经
    由 _prepare_ext_dir 在启动时对齐过，所以读它准没错。
    """
    try:
        with open(os.path.join(EXT_DIR, "manifest.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "")
    except Exception:
        return ""


def extension_info():
    have = set(_EXT_REPORT["platforms"])
    missing = [s["name"] for pid, s in SITES.items() if pid not in have]
    # 还没收到带清单的上报（刚重启/装完）时，用「本机已经有 cookie」推断
    # 扩展以前是能用的 → 现在缺站点就是扩展旧了，宁可多提示一次，
    # 也别让人盯着「未登录」一直点重新检查
    known = bool(_EXT_REPORT["at"]) or _has_any_cookie()
    return {
        "dir": EXT_DIR,
        "exists": os.path.isdir(EXT_DIR) and os.path.isfile(
            os.path.join(EXT_DIR, "manifest.json")),
        "synced": _EXT_SYNC["at"] > 0,
        "synced_at": _EXT_SYNC["at"],
        "synced_count": _EXT_SYNC["count"],
        "version": _EXT_REPORT["version"],
        "disk_version": disk_extension_version(),
        "platforms": _EXT_REPORT["platforms"],
        "missing": missing,
        "stale": bool(missing) and known,
        "last_sync": {"at": _LAST_SYNC["at"], "ok": _LAST_SYNC["ok"],
                      "failed": _LAST_SYNC["failed"],
                      "missing": _LAST_SYNC["missing"]},
    }


def logout(pid):
    """删掉这个平台的登录态。"""
    site = SITES.get(pid)
    if not site:
        return False, "不支持的平台"
    mpid = site.get("music")
    if mpid:
        import music as music_mod
        music_mod.clear_cookie(mpid)
    try:
        os.remove(os.path.join(COOKIE_DIR, "%s.txt" % pid))
    except OSError:
        pass
    if STATE.get("platform") == pid:
        _set("idle", pid, "")
    return True, "已退出 %s" % site["name"]


# ---------- 系统默认浏览器：运行时读，谁用就认谁的 ----------

# Chromium 系可执行文件特征。命中就把它直接交给 playwright 当内核，
# 这样连 Brave / Vivaldi / 360 / QQ 浏览器这类「非官方但设成默认」的也认。
_CHROMIUM_EXE = ("chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe",
                 "opera.exe", "chromium.exe", "360chrome.exe", "qqbrowser.exe",
                 "chrome", "microsoft edge", "brave browser", "vivaldi",
                 "chromium", "google chrome")
_KNOWN_NAME = {
    "chrome.exe": "Chrome", "chrome": "Chrome", "google chrome": "Chrome",
    "msedge.exe": "Edge", "microsoft edge": "Edge",
    "brave.exe": "Brave", "vivaldi.exe": "Vivaldi", "opera.exe": "Opera",
    "chromium.exe": "Chromium", "firefox.exe": "Firefox", "firefox": "Firefox",
    "safari": "Safari", "360chrome.exe": "360浏览器", "qqbrowser.exe": "QQ浏览器",
}
_DEFAULT_CACHE = {"ts": 0.0, "value": None}


def _exe_from_cmd(cmd):
    """把 `"C:\\...\\chrome.exe" --single-argument %1` 里的 exe 摘出来。"""
    if not cmd:
        return ""
    try:
        parts = shlex.split(cmd, posix=(sys.platform != "win32"))
    except Exception:
        parts = cmd.split()
    for s in parts:
        low = s.lower()
        if low.endswith((".exe", ".app/contents/macos/microsoft edge")) or \
                low.endswith(("/chrome", "/chromium", "/firefox", "/brave", "/vivaldi")):
            return s.strip('"')
    return (parts[0].strip('"') if parts else "")


def _win_default():
    """Windows：UserChoice 的 ProgId → HKCR 打开命令。策略锁定时退回 StartMenuInternet。"""
    import winreg
    prog = ""
    for scheme in ("http", "https"):
        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
                    r"\%s\UserChoice" % scheme) as k:
                prog = str(winreg.QueryValueEx(k, "ProgId")[0] or "")
            if prog:
                break
        except Exception:
            continue
    if prog:
        for root in (winreg.HKEY_CLASSES_ROOT, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, prog + r"\shell\open\command") as k:
                    exe = _exe_from_cmd(str(winreg.QueryValueEx(k, "")[0] or ""))
                    if exe and os.path.isfile(exe):
                        return exe
            except Exception:
                continue
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Clients\StartMenuInternet") as k:
            d = str(winreg.QueryValueEx(k, "")[0] or "")
        if d:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Clients\StartMenuInternet\%s\shell\open\command" % d) as k:
                exe = _exe_from_cmd(str(winreg.QueryValueEx(k, "")[0] or ""))
                if exe and os.path.isfile(exe):
                    return exe
    except Exception:
        pass
    return ""


def _mac_default():
    """macOS：读 LaunchServices 的 http handler bundle id。"""
    import plistlib
    p = os.path.expanduser(
        "~/Library/Preferences/com.apple.LaunchServices/"
        "com.apple.launchservices.secure.plist")
    try:
        d = plistlib.load(open(p, "rb"))
        for h in d.get("LSHandlers", []):
            if h.get("LSHandlerURLScheme") == "http":
                bid = str(h.get("LSHandlerRoleAll") or "").lower()
                if "chrome" in bid:
                    return "Chrome"
                if "edge" in bid:
                    return "Edge"
                if "firefox" in bid:
                    return "Firefox"
                if "safari" in bid:
                    return "Safari"
    except Exception:
        pass
    return ""


def _linux_default():
    try:
        out = subprocess.check_output(
            ["xdg-settings", "get", "default-web-browser"],
            timeout=4, stderr=subprocess.DEVNULL).decode("utf-8", "replace").strip()
        return out
    except Exception:
        return ""


def default_browser():
    """返回 {name, exe, chromium}。exe 为空表示没探到，走兜底。
    缓存 30 秒，登录面板轮询时不要反复读注册表。
    """
    now = time.time()
    if _DEFAULT_CACHE["value"] and now - _DEFAULT_CACHE["ts"] < 30:
        return dict(_DEFAULT_CACHE["value"])
    raw = ""
    try:
        if sys.platform == "win32":
            raw = _win_default()
        elif sys.platform == "darwin":
            raw = _mac_default()
        else:
            raw = _linux_default()
    except Exception:
        raw = ""
    exe = raw if raw and os.path.isfile(raw) else ""
    base = os.path.basename(exe or raw).lower()
    if not exe and sys.platform == "darwin":
        # bundle id 形式：映射到常见安装路径
        mac_paths = {
            "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "edge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "firefox": "/Applications/Firefox.app/Contents/MacOS/firefox",
        }
        for key, path in mac_paths.items():
            if key in (raw or "").lower() and os.path.isfile(path):
                exe = path
                base = os.path.basename(path).lower()
                break
    name = _KNOWN_NAME.get(base, "")
    if not name:
        for key, label in _KNOWN_NAME.items():
            if key in base:
                name = label
                break
    if not name and (raw or exe):
        name = os.path.splitext(os.path.basename(exe or raw))[0] or "默认浏览器"
    chromium = bool(exe) and any(k in (base + " " + exe.lower()) for k in _CHROMIUM_EXE)
    val = {"name": name or "默认浏览器", "exe": exe, "chromium": chromium,
           "raw": raw}
    _DEFAULT_CACHE.update(ts=now, value=val)
    return dict(val)


def open_in_default_browser(url):
    """真的走系统关联，打开用户日常那个已登录的浏览器窗口。

    只接 http(s)：chrome:// / edge:// 是浏览器内部页，不是系统注册的协议，
    Windows 上 os.startfile 只会弹「获取打开此 'chrome' 链接的应用」，让用户
    去 Microsoft Store 找兼容程序。扩展页只能从浏览器菜单自己点进去（见 setup_ext）。
    """
    if not (url or "").startswith(("http://", "https://")):
        return False, "地址不合法"
    if os.environ.get("VDL_NO_OPEN") == "1":   # 自测时别真弹窗口打扰人
        return True, ""
    try:
        if sys.platform == "win32":
            os.startfile(url)          # ShellExecute，必走默认浏览器
        elif sys.platform == "darwin":
            subprocess.Popen(["open", url])
        else:
            import webbrowser
            webbrowser.open(url)
        return True, ""
    except Exception as e:
        return False, "打不开默认浏览器：%s" % str(e)[:100]


def chromium_exe():
    """找一台能装扩展的 Chromium 浏览器：默认浏览器优先，其次常见安装位置。

    扩展是 MV3，只有 Chromium 系装得上。默认浏览器若是 Firefox / Safari，
    也别把内部页丢给它，直接找本机装着的 Chrome / Edge。
    """
    d = default_browser()
    if d.get("exe") and d.get("chromium"):
        return d["exe"]
    if sys.platform == "win32":
        cands = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    elif sys.platform == "darwin":
        cands = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        cands = ["/usr/bin/google-chrome", "/usr/bin/chromium",
                 "/usr/bin/microsoft-edge"]
    for path in cands:
        if os.path.isfile(path):
            return path
    return ""


def launch_options():
    """兼容保留：早期版本给 playwright 用的启动参数。

    现在登录不再拉起任何独立窗口，这个函数只用于告诉界面「默认浏览器是谁」，
    以及旧测试里的浏览器识别校验。别再拿它去 launch_persistent_context。
    """
    d = default_browser()
    d["login_exe"] = ""
    d["login_name"] = d["name"]
    exe = chromium_exe()
    if exe:
        d["login_exe"] = exe
        return {"executable_path": exe}, d
    return {}, d


def open_site(pid):
    """点「打开」：用系统默认浏览器打开该站点的登录页。"""
    site = SITES.get(pid)
    if not site:
        return False, "不支持的平台"
    ok, err = open_in_default_browser(site["url"])
    if ok:
        return True, "已在%s里打开 %s" % (
            default_browser()["name"], site["name"])
    return False, err


def paste_key():
    return "Cmd+V" if sys.platform == "darwin" else "Ctrl+V"


def copy_to_clipboard(text):
    """把一段纯文本放进系统剪贴板；自测环境不动用户的剪贴板。"""
    if os.environ.get("VDL_NO_OPEN") == "1":
        return True
    text = text or ""
    try:
        if sys.platform == "win32":
            return _win_clipboard(text)
        if sys.platform == "darwin":
            r = subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=5,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
            try:
                r = subprocess.run(cmd, input=text.encode("utf-8"), timeout=5,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if r.returncode == 0:
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _win_clipboard(text):
    """Windows 直接写 CF_UNICODETEXT，中文路径不会变乱码；失败退回 clip.exe。"""
    try:
        import ctypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            data = (text + "\0").encode("utf-16-le")
            h = k32.GlobalAlloc(0x0002, len(data))          # GMEM_MOVEABLE
            if not h:
                return False
            p = k32.GlobalLock(h)
            ctypes.memmove(p, data, len(data))
            k32.GlobalUnlock(h)
            return bool(u32.SetClipboardData(13, h))        # CF_UNICODETEXT
        finally:
            u32.CloseClipboard()
    except Exception:
        pass
    # 兜底走 PowerShell：clip.exe 只按系统代码页收字节，中文路径会变乱码
    try:
        env = dict(os.environ, VDL_CLIP=text)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Set-Clipboard -Value $env:VDL_CLIP"],
            env=env, timeout=8,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000)                    # 不闪黑框
        return r.returncode == 0
    except Exception:
        return False


def _win_show_in_folder(target):
    """Windows 原生「在文件夹中显示」：SHOpenFolderAndSelectItems。

    跟资源管理器右键「在文件夹中显示」/ Electron shell.showItemInFolder
    是同一个 API：只开一个窗口并选中目标，不靠命令行拼字符串，
    空格/中文/括号/逗号路径都稳。成功返回 True，失败返回 False。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes as wt
        ole32 = ctypes.windll.ole32
        shell32 = ctypes.windll.shell32
        ole32.CoInitializeEx(None, 2)   # STA；已初始化（RPC_E_CHANGED_MODE）也不影响
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILCreateFromPathW.argtypes = [wt.LPCWSTR]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        pidl = shell32.ILCreateFromPathW(target)
        if not pidl:
            return False
        try:
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        finally:
            shell32.ILFree(pidl)
        return hr == 0
    except Exception:
        return False


def explorer_select(target):
    """Windows：打开 target 所在文件夹，并选中 target 本身（只开一个窗口）。

    先走原生 SHOpenFolderAndSelectItems（「在文件夹中显示」同一个 API），
    失败再退回整串命令行 `explorer.exe /select,"路径"`。两条都是踩出来的：
    ① 列表传参时内嵌引号会被 Python 再转义一层，explorer 认不出来就退回
       打开「文档」——用户看到的就是「文档」+ 下载目录两个窗口；
    ② 以前还先 explorer 文件夹再 /select 一次，那本身就是两个窗口。
    """
    if os.environ.get("VDL_NO_OPEN") == "1":   # 自测时别真弹窗口打扰人
        return
    target = os.path.normpath(os.path.abspath(str(target)))
    if _win_show_in_folder(target):
        return
    subprocess.Popen('explorer.exe /select,"%s"' % target, close_fds=True)


def open_ext_dir():
    """在文件管理器里**选中** browser-extension 文件夹本身，而不是打开进去。

    Chrome 2018 起就不收单个 .crx 了（Win/Mac 只认商店签名），但把整个扩展
    文件夹拖进 chrome://extensions 一直有效。选中状态用户按住就能拖，
    不用自己退回上一级去找那个文件夹。
    """
    if not os.path.isdir(EXT_DIR):
        return False, "没找到扩展文件夹（browser-extension）"
    if os.environ.get("VDL_NO_OPEN") == "1":
        return True, "已选中扩展文件夹"
    try:
        if sys.platform == "win32":
            explorer_select(EXT_DIR)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", EXT_DIR])   # Finder 里选中它
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(EXT_DIR)])
        return True, "已选中扩展文件夹"
    except Exception as e:
        return False, "打不开文件夹：%s" % str(e)[:100]


def setup_ext():
    """「选中扩展文件夹」：选中文件夹，顺便把它的路径放进剪贴板。

    chrome:// 是特权内部页，外部程序打不开（命令行传进去只会被换成新标签页），
    而浏览器菜单里本来就有「扩展程序 → 管理扩展程序」这条路。路径复制好，
    「加载未打包」的弹窗里粘贴一下就能直达，不用一层层翻目录。
    """
    ok_dir, msg_dir = open_ext_dir()
    if not ok_dir:
        return False, msg_dir
    copied = copy_to_clipboard(os.path.normpath(EXT_DIR))
    menu = "去浏览器右上角 ⋮ →「扩展程序」→「管理扩展程序」"
    if copied:
        return True, ("文件夹已选中、地址已复制；%s，加载弹窗里粘贴（%s）就到"
                      % (menu, paste_key()))
    return True, "文件夹已选中；" + menu


def start(pid, proxy=None):
    """「登录」主入口：直接用系统默认浏览器打开，不再弹任何自动化窗口。

    登录态由浏览器扩展自动同步回来（只登一个站也行，登谁谁同步）。
    返回 (ok, 人话消息)。proxy 参数留着是为了兼容旧调用，现在用不上。
    """
    if pid not in SITES:
        return False, "不支持的登录平台"
    ok, msg = open_site(pid)
    _set("opened" if ok else "error", pid, msg)
    return ok, msg


def cancel():
    """旧版「取消登录」入口，现在没有后台窗口了，留个空实现免得前端报错。"""
    _set("idle", "", "")
    return True
