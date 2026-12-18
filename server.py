# -*- coding: utf-8 -*-
"""音视频下载器 - 本地服务

启动方式（默认就是独立窗口，不用选）：
  诊断.bat        -> server.py --app   无地址栏的独立窗口，关窗即退出
  诊断.bat web    -> server.py --web   普通浏览器标签，仅作兜底
  （诊断.bat 是前台跑，报错会留在窗口里；它不是日常启动入口）

服务只跑一个实例：第二次双击会复用已在运行的服务，只负责开窗口。
"""
import base64
import json
import os
import random
import re
import secrets
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

import paths as paths_mod  # noqa: E402
import core  # noqa: E402
import login as login_mod  # noqa: E402
import picker  # noqa: E402
import updater as updater_mod  # noqa: E402

APP_VERSION = "1.24.21"         # 改版本号记得同步 version.txt 和 GitHub 上的 version.txt
UPDATE_REPO = "soberbw-hash/media-downloader"

# 识曲上传的上限（base64 长度）。20MB 原文件约 27MB base64，够一段音频了。
RECOGNIZE_MAX_B64 = 28 * 1024 * 1024

CONFIG_PATH = paths_mod.config_path()
DEFAULT_CFG = {
    "out_dir": paths_mod.default_downloads(),
    "out_dir_set": False,
    "quality": "best",
    "proxy": "",
    "cookies_file": "",
    "concurrency": 3,
    "sph_api": "",
    "sph_token": "",    # 视频号解析接口的 Bearer 凭证（没有就留空）
    "push_key": "",     # 「一键收网页」书签的钥匙，存住免得重启后书签失效
    "name_tpl": "{date}_{platform}_{author}_{title}",   # 默认按日期_平台_作者_标题命名，空 = 沿用解析器自己的命名
    "save_cover": False,     # 下载完顺手存一张封面
    "down_subs": False,      # 顺便把字幕存成 .srt
    "save_danmaku": False,   # B站弹幕存成同名 .xml（附件都收进同名文件夹）
    "save_desc": False,      # 简介/元信息存成同名 .txt（附件都收进同名文件夹）
    "custom_sites": [],      # 自己加的资源站搜索入口：{name,url(含{q}),tip}
    "custom_sources": [],    # 自己接的第三方 JSON 接口：见 sources.py
    "auto_update": True,     # 有新版后台下好、空闲时自动替换并重启
}

PORT_MIN = 8765
PORT_MAX = 8785

# 搜索列表里点「下载」时，把 (平台, id) 还原成一条能走 classify 的链接
_music_url = core.music_song_url

# 封面 / 海报代理：只放行这几个域名
# hdslb.com  —— 浏览器直连会被 Chrome 的 ORB 拦（net::ERR_BLOCKED_BY_ORB）
# doubanio.com —— 有防盗链，必须带 Referer
IMG_PROXY_HOSTS = ("hdslb.com", "doubanio.com", "bilibili.com")
IMG_REFERER = {
    "doubanio.com": "https://movie.douban.com/",
    "bilibili.com": "https://www.bilibili.com/",
}
IMG_CACHE = {}          # url -> (content-type, bytes)


def _img_referer(host):
    """按域名后缀找 Referer。img3.doubanio.com 也要用豆瓣的 Referer，
    拿不到的话豆瓣防盗链会直接拒掉。"""
    for d, ref in IMG_REFERER.items():
        if host == d or host.endswith("." + d):
            return ref
    return "https://www.bilibili.com/"

MODE = "web"          # web | app
_SRV = None
_QUIT_TIMER = None
_QUIT_AT = 0.0
_QUIT_LOCK = threading.Lock()

_lock = threading.Lock()


def load_cfg():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            for k, v in DEFAULT_CFG.items():
                cfg.setdefault(k, v)
            # 发给别人的干净副本里写的是相对路径（"下载的文件"）：
            # 按包根目录解析，解压到哪台机器、哪个盘都能直接用。
            d = (cfg.get("out_dir") or "").strip()
            if d and not os.path.isabs(d):
                cfg["out_dir"] = os.path.abspath(
                    os.path.join(paths_mod.APP_DIR, "..", d))
            # 老版本能单独设「音乐目录」，现在只留一个下载目录；
            # 旧配置里那个键直接丢掉，免得音乐还偷偷下到别处去。
            cfg.pop("music_dir", None)
            return cfg
        except Exception:
            pass
    return dict(DEFAULT_CFG)


def save_cfg(cfg):
    """先写临时文件再换名，避免断电 / 被杀时把配置写坏。"""
    paths_mod.ensure_data_dir()      # macOS 上数据目录首次可能还不存在
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


_PRIVATE_HOST_RE = re.compile(r"^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)")


def src_url_ok(url):
    """用户自己填的接口地址能不能存。

    默认只认 https——填一个明文 http 的公网地址，等于把搜索关键词摊在网线上。
    例外是本机 / 局域网的 http：自己搭在 NAS 或内网服务器上的接口没有证书，
    拦掉只会让人以为软件不支持。
    """
    u = (url or "").strip()
    if u.startswith("https://"):
        return True
    if not u.startswith("http://"):
        return False
    try:
        host = (urllib.parse.urlsplit(u).hostname or "").lower()
    except Exception:
        return False
    return host in ("localhost", "::1") or bool(_PRIVATE_HOST_RE.match(host))


def normalize_dir(path):
    """把用户填的目录整理成绝对路径；不可用时返回 (None, 原因)。"""
    p = (path or "").strip().strip('"').strip("'")
    if not p:
        return None, "目录不能为空"
    p = os.path.expandvars(os.path.expanduser(p))
    if not os.path.isabs(p):
        return None, "请填完整路径，例如 D:\\视频\\下载"
    p = os.path.normpath(p)
    try:
        os.makedirs(p, exist_ok=True)
        probe = os.path.join(p, ".vd_writable")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("1")
        os.remove(probe)
    except Exception as e:
        return None, "这个目录写不进去：%s" % e
    return p, ""


CFG = load_cfg()
# 「一键收网页」书签带的钥匙：本地服务有副作用，别让随便一个网页都能推任务
# 进来。钥匙要存下来，否则软件一重启用户就得重新拖书签。
if not (CFG.get("push_key") or "").strip():
    CFG["push_key"] = secrets.token_hex(8)
    save_cfg(CFG)
PUSH_KEY = CFG["push_key"]
MANAGER = core.Manager(CFG)


# ---------------- 自动更新 ----------------
# state: idle / checking / downloading / waiting / applying / done / error / manual
_UPD = {
    "state": "idle", "percent": 0.0, "detail": "", "error": "",
    "has_update": False, "latest": "", "current": APP_VERSION,
    "proxy_hint": False,
    "manual_url": "https://github.com/%s/releases/latest" % UPDATE_REPO,
    "auto": bool(CFG.get("auto_update", True)), "updated_at": 0,
}
_UPD_LOCK = threading.Lock()
_UPD_BUSY = False
_UPD_PREPARED = None     # 下好但还没应用的那一包，给「立刻更新」和后台自动装用

# 「用户是不是真在用」只看鼠标键盘，不看 /api/state 轮询——那个 0.8 秒一次，
# 拿它当活动信号等于永远等不到安静的时候，自动更新就再也不会自己装。
_LAST_USER = [time.time()]
# 多久没有操作算「人走了」，可以趁空偷偷重启。可用环境变量压短（测试用）
_QUIET_SECS = float(os.environ.get("VDL_UPDATE_QUIET") or 600)
# 兜底：下好这么久还没装，只要手头没任务就装上，别一直挂着
_READY_MAX = float(os.environ.get("VDL_UPDATE_MAXWAIT") or 12 * 3600)


def note_user():
    """记一笔真实操作（鼠标 / 键盘 / 滚轮）。"""
    _LAST_USER[0] = time.time()


def user_idle():
    """用户已经多久没碰过了（秒）。"""
    return max(0.0, time.time() - _LAST_USER[0])


def update_status():
    with _UPD_LOCK:
        return dict(_UPD)


# ---------------- 网络状态：境外站现在能不能下 ----------------
_NET = {"at": 0.0, "proxy": "", "overseas": True}
_NET_LOCK = threading.Lock()


def net_state():
    """给前端一句人话判断：能不能到境外站。
    有代理不能直接当成「通」——公司电脑那个系统代理常年挂着但出不去，
    得真握一次手；没代理就直连试一下（开了 TUN 的照样通）。
    结果缓存 60 秒，别每贴一次链接就探一遍。"""
    with _NET_LOCK:
        if _NET["at"] and time.time() - _NET["at"] < 60:
            return dict(_NET)
        px = core.resolve_proxy("youtube", CFG.get("proxy"))
        ok = core.proxy_reaches(px) if px else False
        if not ok:
            ok = core.reach_overseas()      # 代理不通也可能 TUN 直连就通
        _NET.update({"at": time.time(), "proxy": px, "overseas": bool(ok)})
        return dict(_NET)


def _set_upd(**kw):
    with _UPD_LOCK:
        _UPD.update(kw)
        _UPD["updated_at"] = time.time()


def _busy_tasks():
    """还有任务在跑就先别重启，免得把人家下到一半的东西打断。"""
    try:
        with MANAGER.lock:
            return bool(MANAGER.workers)
    except Exception:
        return False


def _apply_update(prepared, relaunch=True):
    """写替换计划 → 起独立助手 → 主程序退出，助手接着换文件。

    relaunch=False 用于「用户自己关软件」这条路径：文件换掉但不重新拉起，
    下次他点图标打开就是新版——中间没有任何窗口闪一下，这是最无感的装法。
    """
    global _UPD_PREPARED
    test_env = os.environ.get("VDL_NO_AUTO_UPDATE") == "1"
    try:
        plan_dir = os.path.join(prepared["workdir"], "plan")
        os.makedirs(plan_dir, exist_ok=True)
        try:
            port = _SRV.server_address[1]
        except Exception:
            port = 0
        # VDL_UPDATE_TARGET 只给回归测试用：把替换目标指到临时目录，别碰真源码
        target = os.environ.get("VDL_UPDATE_TARGET") or BASE
        plan = updater_mod.make_plan(
            plan_dir, prepared["version"], target, prepared["staged"],
            prepared["files"], updater_mod.default_launch(MODE),
            port=port, archive=prepared.get("archive") or "",
            mode=prepared["mode"], no_restart=(test_env or not relaunch),
            no_wait=test_env)
        _UPD_PREPARED = prepared
        if test_env:
            # 回归测试：助手就地跑一遍，不等退出、不真重启
            ok, msg = updater_mod.run_helper(plan)
            _set_upd(state="done" if ok else "error",
                     detail="已更新好，重启软件生效" if ok else "替换失败，已回滚",
                     error="" if ok else msg)
            return ok
        ok, msg = updater_mod.spawn_helper(plan)
        if not ok:
            _set_upd(state="error", detail="更新没成，可手动下载", error=msg)
            return False
        if not relaunch:
            # 用户正在关软件：助手会在进程退干净后把文件换掉，不再拉起。
            _set_upd(state="done", percent=100,
                     detail="新版已装好，下次打开就是 v%s" % prepared["version"])
            return True
        _set_upd(state="applying", percent=100, detail="正在更新，马上回来…")
        # 不能走 arm_quit：前端每轮询一次 /api/state 就 note_activity()，会把退出取消掉
        t = threading.Timer(1.5, _do_quit)
        t.daemon = True
        t.start()
        return True
    except Exception as e:
        _set_upd(state="error", detail="更新没成，可手动下载", error=str(e)[:140])
        updater_mod.log("应用失败: %r" % (e,))
        return False


def _ready_to_apply():
    """下好的包现在能不能装：没任务在跑，而且人已经离开（或等太久了）。"""
    with _UPD_LOCK:
        prepared, state = _UPD_PREPARED, _UPD["state"]
    if not prepared or state != "waiting":
        return None
    if _busy_tasks():
        return None
    age = time.time() - float(prepared.get("at") or 0)
    if user_idle() >= _QUIET_SECS or age >= _READY_MAX:
        return prepared
    return None


def _apply_on_quit():
    """关软件时顺手把下好的新版换上（不重启）。下次打开就是新版，零打扰。"""
    with _UPD_LOCK:
        prepared, state = _UPD_PREPARED, _UPD["state"]
    if not prepared or state != "waiting":
        return False
    if _busy_tasks():          # 还有东西在下：别把人家下到一半的活打断
        return False
    updater_mod.log("退出时应用 v%s" % prepared.get("version"))
    return _apply_update(prepared, relaunch=False)


def _apply_watch_loop():
    """盯着「已下好」的那一包，等一个不打扰人的时机悄悄装上。"""
    while True:
        time.sleep(5)
        try:
            if not CFG.get("auto_update", True):
                continue
            prepared = _ready_to_apply()
            if prepared:
                updater_mod.log("趁空闲应用 v%s（已无人操作 %.0fs）"
                                % (prepared.get("version"), user_idle()))
                _apply_update(prepared)
        except Exception as e:
            updater_mod.log("自动应用更新出错: %r" % (e,))


def _auto_check_loop():
    """启动先查一次，之后隔一阵再查——软件常驻好几天也能拿到新版。

    间隔带随机抖动：大家都盯同一个 GitHub 接口，整点一起打容易被限流。
    """
    try:
        time.sleep(float(os.environ.get("VDL_UPDATE_FIRST") or 6))
    except (TypeError, ValueError):
        time.sleep(6)
    while True:
        try:
            with _UPD_LOCK:
                busy, state = _UPD_BUSY, _UPD["state"]
            # 正在下载 / 等着装 / 正在装的时候别插一脚
            if not busy and state in ("idle", "error", "done", "manual"):
                _update_worker()
        except Exception as e:
            updater_mod.log("自动检查更新出错: %r" % (e,))
        try:
            gap = float(os.environ.get("VDL_UPDATE_GAP") or 0)
        except (TypeError, ValueError):
            gap = 0
        time.sleep(gap or (25 * 60 + random.uniform(-120, 120)))



def _update_worker(wait_idle=True):
    """检查 → 后台下载 → 摆着等下手的时机。真正替换由后台看门线程做。"""
    global _UPD_BUSY, _UPD_PREPARED
    with _UPD_LOCK:
        if _UPD_BUSY:
            return
        _UPD_BUSY = True
    try:
        _set_upd(state="checking", detail="正在检查…", error="", percent=0)
        info = updater_mod.check(APP_VERSION, timeout=10)
        if not info["ok"]:
            _set_upd(state="idle", detail="启动时自动检查新版", error=info["error"])
            return
        if not info["has_update"]:
            _set_upd(state="idle", detail="已是最新 v" + APP_VERSION,
                     has_update=False, latest=info["latest"], error="")
            return
        if not info["asset"]:
            # Mac 的 DMG 是发版后 CI 单独补传的，刚发完那几分钟确实会空一段
            detail = ("新版 v%s 的 Mac 包还在传，过几分钟再点检查" % info["latest"]
                      if IS_MAC else "发现新版 v%s，点右边下载" % info["latest"])
            _set_upd(state="manual", has_update=True, latest=info["latest"],
                     detail=detail,
                     manual_url=info["url"], proxy_hint=info["proxy_hint"],
                     error=info["error"])
            return
        _set_upd(state="downloading", percent=0, detail="正在下载新版…",
                 has_update=True, latest=info["latest"],
                 proxy_hint=info["proxy_hint"], manual_url=info["url"], error="")
        tag = "".join(c if c.isalnum() or c in "._-" else "_" for c in info["latest"])
        workdir = os.path.join(tempfile.gettempdir(), "vdl_update_" + tag)
        os.makedirs(workdir, exist_ok=True)

        def prog(**kw):
            total = max(1, kw.get("total") or 1)
            p = min(99.0, (kw.get("done") or 0) * 100.0 / total)
            _set_upd(percent=round(p, 1), detail="正在下载新版…")

        mode, archive, staged, files = "hot", "", "", []
        if IS_MAC or os.environ.get("VDL_FORCE_FULL_UPDATE") == "1":
            archive = updater_mod.fetch_full(info, workdir, prog)
            mode = "full"
        else:
            try:
                staged, _n = updater_mod.fetch_hot(info, workdir, prog)
            except updater_mod.UnsupportedZip as e:
                updater_mod.log("热更读包失败，退回整包：%r" % (e,))
                archive = updater_mod.fetch_full(info, workdir, prog)
            if archive:
                mode = "full"
                if not IS_MAC:
                    staged, files = updater_mod.hot_from_archive(archive, workdir)
                    mode = "hot"          # Windows 整包也只换代码，不动 runtime 和数据
        if mode == "hot" and staged and not files:
            for root, _dirs, fs in os.walk(staged):
                for f in fs:
                    files.append(os.path.relpath(os.path.join(root, f), staged)
                                 .replace(os.sep, "/"))
            files.sort()
        prepared = dict(version=info["latest"], staged=staged, files=files,
                        archive=archive, mode=mode, workdir=workdir,
                        at=time.time())
        _UPD_PREPARED = prepared
        # 下好就先摆着，等一个不打扰人的时机再换（人离开十分钟 / 关软件）。
        # 不在这儿 while 等任务跑完立刻重启：任务刚结束往往正是用户回到电脑前
        # 想看结果的时候，窗口突然关掉重开是最难受的时机。
        _set_upd(state="waiting", percent=100,
                 detail="新版 v%s 已下好，会在你不用的时候自动换上" % info["latest"])

    except Exception as e:
        _set_upd(state="error", detail="更新没成，点「检查更新」重试",
                 error=str(e)[:150])
        updater_mod.log("更新失败: %r" % (e,))
    finally:
        with _UPD_LOCK:
            _UPD_BUSY = False


def start_update(wait_idle=True):
    """幂等：已经在下 / 已经在装就直接回状态，不重复起线程。"""
    with _UPD_LOCK:
        busy = _UPD_BUSY
        _UPD["auto"] = bool(CFG.get("auto_update", True))
    if not busy:
        t = threading.Thread(target=_update_worker, args=(wait_idle,), daemon=True)
        t.start()
    return update_status()


# ---------------- 退出（关掉独立窗口 = 退出软件） ----------------
def arm_quit(delay=1.6):
    """安排一次退出；期间若有别的页面还在请求，会被 note_activity 取消。"""
    global _QUIT_TIMER, _QUIT_AT
    with _QUIT_LOCK:
        if _QUIT_TIMER is not None:
            _QUIT_TIMER.cancel()
        _QUIT_AT = time.time()
        t = threading.Timer(delay, _do_quit)
        t.daemon = True
        _QUIT_TIMER = t
        t.start()


def cancel_quit():
    global _QUIT_TIMER
    with _QUIT_LOCK:
        if _QUIT_TIMER is not None:
            _QUIT_TIMER.cancel()
            _QUIT_TIMER = None


def note_activity():
    """收到普通请求就记一笔。如果刚发过退出、之后还有人在请求，
    说明窗还没真关（比如别处还开着页面），撤销这次退出。"""
    global _QUIT_TIMER
    with _QUIT_LOCK:
        if _QUIT_TIMER is not None and time.time() - _QUIT_AT > 0.15:
            _QUIT_TIMER.cancel()
            _QUIT_TIMER = None


def _do_quit():
    # 关软件前如果手里已经攥着下好的新版，顺手换上（不重启）：
    # 下次打开直接是新版，中间不闪窗口、不等下载，这是最不打扰人的装法。
    try:
        _apply_on_quit()
    except Exception as e:
        updater_mod.log("退出时应用更新失败: %r" % (e,))   # 装不上也得正常退
    # 队列已在任务加入时落盘；退出 != 用户主动取消，启动后让用户继续。
    try:
        if _SRV is not None:
            _SRV.shutdown()
    except Exception:
        pass
    time.sleep(0.25)
    # 兜底：确保进程真的结束（后台线程还可能挂着）
    try:
        os._exit(0)
    except Exception:
        pass


# 本地服务只监听 127.0.0.1，但任意网页都能用 form / fetch 往这些接口发请求
# （CSRF：偷偷塞下载任务、写 cookies、清记录）。浏览器会自动带上 Origin /
# Sec-Fetch-Site，我们据此只放行三类来源：
#   1) 本机界面本身（http://127.0.0.1:<本服务端口>）
#   2) 用户自己装的浏览器扩展（chrome-extension:// / moz-extension:// …）
#   3) 没有 Origin 的原生调用（curl / 脚本 / 书签小工具）
# 其它一律 403；CORS 头也只回显白名单里的 Origin，不再用 *。
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
_EXT_SCHEMES = ("chrome-extension", "moz-extension", "edge-extension",
                "webkit-extension")


def origin_allowed(origin, sec_fetch_site="", port=None):
    """判断一次本地请求是否可信。返回 (是否放行, 可回显的 Origin)。

    纯函数，不碰 self，测试可以直接调。
    """
    o = (origin or "").strip()
    site = (sec_fetch_site or "").strip().lower()
    if not o:
        # 跨站请求即使不带 Origin，浏览器也会打上 Sec-Fetch-Site: cross-site
        return (False, "") if site == "cross-site" else (True, "")
    try:
        u = urllib.parse.urlparse(o)
    except Exception:
        return False, ""
    scheme = (u.scheme or "").lower()
    host = (u.hostname or "").lower()
    if scheme in ("http", "https") and host in _LOCAL_HOSTS:
        if port is not None:
            try:
                actual = u.port or (443 if scheme == "https" else 80)
                if actual != int(port):
                    return False, ""
            except (TypeError, ValueError):
                return False, ""
        return True, o
    if scheme in _EXT_SCHEMES:
        return True, o
    # 含 Origin: null（sandbox iframe / data: URL）—— 恶意页面能造，必须拒
    return False, ""


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoDL/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- 工具 ----------
    def _origin_ok(self):
        """本次请求的来源是否可信。端口用服务实际监听的那个。"""
        return origin_allowed(
            self.headers.get("Origin"),
            self.headers.get("Sec-Fetch-Site"),
            getattr(self.server, "server_port", None),
        )

    def _reject_foreign(self, p):
        """写操作统一过一道来源校验。返回 True 表示已经回了 403，调用方直接 return。"""
        ok, _ = self._origin_ok()
        if ok:
            return False
        self._json({"ok": False, "error": "来源不被允许（只接受本机界面和浏览器扩展）"},
                   code=403)
        return True

    def _json(self, obj, code=200, cors=False):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Origin")
        if cors:
            # 只回显可信来源，绝不用 *。恶意站点拿不到 CORS 许可，
            # 就算直接发请求也读不到响应。
            ok, o = self._origin_ok()
            if ok and o:
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-VDL-Ext")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        """扩展跨域 POST 的预检。只给可信来源、且只对扩展同步端点放行。"""
        p = urllib.parse.urlparse(self.path).path
        ok, o = self._origin_ok()
        self.send_response(204)
        self.send_header("Vary", "Origin")
        if ok and o and p == "/api/login/extension":
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-VDL-Ext")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _web_img(self, p):
        """只放行 web/img/ 下的图片：挡掉 ../ 穿越，也只认图片后缀。"""
        name = p[len("/img/"):]
        ext = os.path.splitext(name)[1].lower()
        ctype = {".png": "image/png", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg", ".webp": "image/webp",
                 ".svg": "image/svg+xml"}.get(ext)
        if (not ctype or not name or name.startswith(".")
                or "/" in name or "\\" in name or ".." in name):
            self.send_error(404)
            return
        self._file(os.path.join(BASE, "web", "img", name), ctype)

    def _web_font(self, p):
        """只放行 web/fonts/ 下的 woff2：鸿蒙字体随包走，不走系统字体。"""
        name = p[len("/fonts/"):]
        if (not name.endswith(".woff2") or name.startswith(".")
                or "/" in name or "\\" in name or ".." in name):
            self.send_error(404)
            return
        self._file(os.path.join(BASE, "web", "fonts", name), "font/woff2")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _export_csv(self):
        """把下载记录导成 CSV 放到下载目录，Excel 双击就能开（带 BOM，不乱码）。"""
        import csv
        try:
            rows = MANAGER.history_snapshot("", limit=100000)
            target = os.path.join(CFG.get("out_dir") or BASE, "下载记录.csv")
            tmp = target + ".tmp"
            with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["标题", "作者", "平台", "类型", "时长(秒)", "大小(MB)",
                            "下载时间", "文件路径", "原链接"])
                for x in rows:
                    w.writerow([
                        x.get("title") or "", x.get("author") or "",
                        x.get("platform_name") or "",
                        {"audio": "音乐", "images": "图集"}.get(x.get("kind"), "视频"),
                        int(x.get("duration") or 0),
                        round((x.get("size") or 0) / 1048576.0, 1),
                        time.strftime("%Y-%m-%d %H:%M",
                                      time.localtime(x.get("done_at") or time.time())),
                        x.get("path") or "", x.get("url") or "",
                    ])
            os.replace(tmp, target)
            self._json({"ok": True, "path": target, "count": len(rows)})
        except Exception as e:
            self._json({"ok": False, "error": str(e)[:200]})

    # ---------- 图集：任务里的图片文件 ----------
    def _task(self, tid):
        with MANAGER.lock:
            return MANAGER.tasks.get(str(tid or ""))

    def _img_path(self, t, idx):
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return None
        if not t or not t.images or i < 0 or i >= len(t.images):
            return None
        name = t.images[i].get("name") or ""
        # 只允许任务自己记录的文件名，防止越权读盘
        if not name or "/" in name or "\\" in name:
            return None
        p = os.path.join(t.filepath or "", name)
        return p if os.path.isfile(p) else None

    def _img_ctype(self, path):
        ext = os.path.splitext(path)[1].lower()
        return {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".webp": "image/webp", ".gif": "image/gif",
            ".bmp": "image/bmp", ".avif": "image/avif", ".heic": "image/heic",
        }.get(ext, "application/octet-stream")

    def _zip_names(self, t, idxs):
        base = core.safe_name("%s - %s" % (t.title or "图集", t.author or ""), 50)
        return "%s（%d张）.zip" % (base, len(idxs))

    def _fetch_img(self, u, host):
        """取一张图。取不到返回 (None, None)。"""
        try:
            req = urllib.request.Request(u, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/131.0.0.0 Safari/537.36"),
                "Referer": _img_referer(host),
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=15) as r:
                data = r.read()
                ct = r.headers.get("Content-Type") or ""
            if not ct.startswith("image/"):
                # 返回的不是图（比如被重定向到 HTML 页面），当失败处理
                return None, None
            if len(IMG_CACHE) > 300:
                IMG_CACHE.clear()
            IMG_CACHE[u] = (ct, data)
            return ct, data
        except Exception:
            return None, None

    def _proxy_img(self):
        """封面 / 海报代理。

        为什么要有这个：
        - B站图床（i0/i1/i2.hdslb.com）浏览器直连会被 Chrome 的 ORB 拦掉，
          报 net::ERR_BLOCKED_BY_ORB，图根本进不来
        - 豆瓣图床（img*.doubanio.com）有防盗链，必须带 Referer 才给图

        顺带两件实在事：
        - B站原图一张 1.8MB，列表里 24 张就是 40 多兆；
          加上 @320w_200h_1c.jpg 之后一张 18KB，够看就行
        - 豆瓣 l_ratio 海报一张 250KB，换 s_ratio 只要 30KB
        - 取过的图缓存在内存里，重复翻同一页不用再下载一遍

        只放行白名单里的域名，不做通用代理，免得本地服务变成漏洞。
        """
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        u = (qs.get("u") or [""])[0]
        if not u.startswith(("http://", "https://")):
            self.send_error(400)
            return
        host = ""
        try:
            host = (urllib.parse.urlparse(u).hostname or "").lower()
        except Exception:
            host = ""
        if not any(host == d or host.endswith("." + d) for d in IMG_PROXY_HOSTS):
            self.send_error(403)
            return

        # 先换成小图规格；万一这个规格没有，再回头取原图
        orig = u
        if host.endswith("hdslb.com") and "@" not in u:
            u = u + "@320w_200h_1c.jpg"
        elif host.endswith("doubanio.com") and "/l_ratio_poster/" in u:
            u = u.replace("/l_ratio_poster/", "/s_ratio_poster/")

        hit = IMG_CACHE.get(u)
        if hit:
            ct, data = hit
        else:
            ct, data = self._fetch_img(u, host)
            if not data and u != orig:
                ct, data = self._fetch_img(orig, host)
            if not data:
                self.send_error(404)
                return

        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def _music_audio(self):
        """试听音频代理：把 CDN 的音频流转给浏览器的 <audio>。

        要点：
        - 带对 Referer，否则 CDN 回 403（网易云尤其明显）
        - 浏览器的 Range 头原样带过去，<audio> 才能拖进度、读时长
        - 只允许转发这三个音乐平台的地址，不做通用代理，免得变成漏洞
        """
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        plat = (qs.get("platform") or [""])[0]
        sid = (qs.get("id") or [""])[0]
        if plat not in ("netease", "qqmusic", "kugou") or not sid:
            self.send_error(400)
            return
        try:
            import music as music_mod
            info = music_mod.preview_url(plat, sid)
        except Exception:
            self.send_error(404)
            return

        referer = {"qqmusic": "https://y.qq.com/",
                   "kugou": "https://www.kugou.com/"}.get(plat, "https://music.163.com/")
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0.0.0 Safari/537.36"),
            "Referer": referer,
        }
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng
        try:
            req = urllib.request.Request(info["url"], headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                ctype = r.headers.get("Content-Type") or "audio/mpeg"
                if "html" in ctype.lower() or "json" in ctype.lower():
                    self.send_error(502)
                    return
                self.send_response(r.status)
                self.send_header("Content-Type", ctype)
                for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
                    v = r.headers.get(h)
                    if v:
                        self.send_header(h, v)
                self.end_headers()
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except Exception:
            try:
                self.send_error(502)
            except Exception:
                pass

    # ---------- GET ----------
    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._file(os.path.join(BASE, "web", "index.html"), "text/html; charset=utf-8")
        elif p == "/app.js":
            self._file(os.path.join(BASE, "web", "app.js"), "application/javascript; charset=utf-8")
        elif p == "/style.css":
            self._file(os.path.join(BASE, "web", "style.css"), "text/css; charset=utf-8")
        elif p == "/icons.js":
            self._file(os.path.join(BASE, "web", "icons.js"),
                       "application/javascript; charset=utf-8")
        elif p.startswith("/img/"):
            self._web_img(p)
        elif p.startswith("/fonts/"):
            self._web_font(p)
        elif p == "/push":
            self._push_page()
        elif p == "/api/touch":
            # 前端把真实的鼠标 / 键盘操作报上来。刷新页面时也会走一次，
            # 好让「刚打开软件」的人不会被当成已经走了。
            note_user()
            self._json({"ok": True, "idle": round(user_idle(), 1)})
        elif p == "/api/state":
            from urllib.parse import parse_qs
            qs = parse_qs(urllib.parse.urlparse(self.path).query)
            # 清记录是写操作：跨站 <img src> 也能触发，先验来源
            if qs.get("clear"):
                if self._reject_foreign(p):
                    return
                MANAGER.clear_done()
            note_activity()
            self._json({
                "mode": MODE,
                "version": APP_VERSION,
                "tasks": MANAGER.snapshot(),
                "config": CFG,
                "push_key": PUSH_KEY,
                # 诊断用：Mac 版随包的 ffmpeg 到底找没找到，一眼能看出来
                "ffmpeg": paths_mod.ffmpeg_path(),
                # 同理：磁力 / BT 靠 aria2c，没找到就得说清楚，不然用户只看到「下不了」
                "aria2c": paths_mod.aria2c_path(),
                # 网盘解析不在 core.PLATFORMS 里（域名由 netdisk.py 单独认），
                # 但要让用户在首屏「支持」行看到它，别以为这功能不存在
                "platforms": [{"id": x["id"], "name": x["name"], "level": x["level"]}
                              for x in core.PLATFORMS]
                             + [{"id": "netdisk",
                                 "name": "蓝奏云 / 百度网盘 / 夸克", "level": "full"}],
                # 前端已有每秒一次的轮询，更新状态搭这趟车，不另开定时器
                "update": update_status(),
            })
        elif p == "/api/img":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            t = self._task((qs.get("t") or [""])[0])
            fp = self._img_path(t, (qs.get("i") or ["0"])[0])
            if not fp:
                self.send_error(404)
                return
            self._file(fp, self._img_ctype(fp))
        elif p == "/api/proxy_img":
            # 豆瓣图床有防盗链、B站图床被 Chrome 的 ORB 拦，
            # 封面和海报统一由服务端代取
            self._proxy_img()
        elif p == "/api/music/audio":
            # 试听代理：网易云/QQ 的 CDN 有防盗链，浏览器直连拿不到。
            # 这儿代取音频流，顺带把浏览器的 Range 请求原样带过去，
            # 这样 <audio> 能拖进度、也能显示时长
            self._music_audio()
        elif p == "/api/check_update":
            self._json(self._check_update())
        elif p == "/api/update/status":
            self._json({"ok": True, "update": update_status()})
        elif p == "/api/ping":
            # 顺带告诉扩展「磁盘上随包的扩展版本」。扩展在后台探活时一比对，
            # 发现磁盘比自己新就自动 reload，把软件更新的扩展捞进来 ——
            # 用户不用再手动去 chrome://extensions 点刷新。
            self._json({"ok": True, "mode": MODE,
                        "ext_version": login_mod.disk_extension_version()})
        elif p == "/api/net":
            self._json(net_state())
        elif p == "/api/search/sources":
            # 搜索页的来源按钮、资源站直达按钮都由后端下发，加源不用改前端
            import sources as sources_mod
            import cms as cms_mod
            self._json({
                "ok": True,
                "sources": sources_mod.sources_for_ui(CFG),
                "sites": sources_mod.site_links(CFG),
                "custom_sites": CFG.get("custom_sites") or [],
                "custom_sources": CFG.get("custom_sources") or [],
                "cms_sources": cms_mod.to_ui(CFG),
                "builtin_count": len(sources_mod.SITE_LINKS),
                "version": APP_VERSION,
            })
        elif p == "/api/search/more":
            # 慢源在后台跑完后，前端拿 token 来把补齐的结果取走
            import aggregate
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._json(aggregate.more((qs.get("token") or [""])[0]))
        elif p == "/api/history":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q = (qs.get("q") or [""])[0]
            self._json({"items": MANAGER.history_snapshot(q)})
        elif p == "/api/export":
            # 导出会在下载目录写 CSV，同样验一下来源
            if self._reject_foreign(p):
                return
            self._export_csv()
        elif p == "/api/login/state":
            _, binfo = login_mod.launch_options()
            try:
                port = self.server.server_address[1]
            except Exception:
                port = 0
            self._json({"sites": login_mod.sites(), "status": login_mod.status(),
                        "default_browser": binfo,
                        "extension": login_mod.extension_info(),
                        "cookie_dir": login_mod.COOKIE_DIR,
                        "port": port})
        else:
            self.send_error(404)

    def _push_page(self):
        """书签小工具点一下打开的小页面：把当前网页链接直接塞进下载队列。"""
        import html as html_mod

        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        key = (qs.get("k") or [""])[0]
        url = (qs.get("url") or [""])[0].strip()
        ok, msg, hint_title = False, "", ""
        if key != PUSH_KEY:
            msg = "这个书签的钥匙对不上，用不了了"
        elif not (url.startswith("http://") or url.startswith("https://")) or len(url) > 2048:
            msg = "没收到有效链接"
        else:
            try:
                r = core.add_blocks(MANAGER, [{"text": url}])
                ok = bool(r.get("added"))
                if not ok:
                    reasons = [str(x.get("reason") or "")
                               for x in (r.get("skipped") or [])
                               if isinstance(x, dict)]
                    msg = "；".join(dict.fromkeys(x for x in reasons if x)) \
                        or "没认出这是哪家的链接"
                    if "以前下过" in msg:
                        hint_title = "这个以前下过啦"
                        msg = "文件还在下载目录里，不用重复下。想重下就去「历史」里删掉记录。"
            except Exception as e:
                msg = str(e)[:120]

        if ok:
            title, text = "已加入下载队列", "回下载器看进度就行，这个标签页可以关了"
            script = "setTimeout(function(){window.close()},1800)"
        else:
            title = hint_title or "没能加进队列"
            text = html_mod.escape(msg or "再试一次")
            script = ""
        safe_url = html_mod.escape(url[:120])
        doc = (
            "<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>" + title + "</title>"
            "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;"
            "justify-content:center;background:#fafafa;color:#1c1c1c;font:15px/1.7"
            " -apple-system,'Segoe UI','Microsoft YaHei',sans-serif}"
            ".c{max-width:420px;padding:34px 30px;background:#fff;border:1px solid #eee;"
            "border-radius:14px;box-shadow:0 6px 30px rgba(0,0,0,.05);text-align:center}"
            "h1{font-size:19px;margin:0 0 8px}p{color:#777;margin:0 0 18px;font-size:13px}"
            ".u{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
            "color:#aaa;font-size:12px;margin-bottom:18px}"
            "a{display:inline-block;padding:9px 20px;background:#1c1c1c;color:#fff;"
            "border-radius:8px;text-decoration:none;font-size:13px}</style>"
            "<div class=\"c\"><h1>" + title + "</h1><p>" + text + "</p>"
            "<span class=\"u\">" + safe_url + "</span>"
            "<a href=\"/\">回到下载器</a></div><script>" + script + "</script></html>")
        body = doc.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            pass

    def _check_update(self):
        """比版本 + 找对应系统的安装包。网络不通就如实说，别假装是最新。"""
        r = updater_mod.check(APP_VERSION, timeout=8)
        auto = (bool(CFG.get("auto_update", True)) and r["can_auto"]
                and bool(r["asset"]))
        out = {"ok": r["ok"], "current": APP_VERSION, "latest": r["latest"],
               "has_update": r["has_update"], "url": r["url"],
               "error": r["error"], "proxy_hint": r["proxy_hint"],
               "can_auto": r["can_auto"], "auto": auto}
        if r["ok"]:
            _set_upd(current=APP_VERSION, latest=r["latest"],
                     has_update=r["has_update"], proxy_hint=r["proxy_hint"],
                     manual_url=r["url"], auto=auto, error=r["error"])
            # 后台正在下载/安装时，别让一次检查把状态刷回「已是最新」
            with _UPD_LOCK:
                active = _UPD["state"] in ("downloading", "waiting", "applying")
            if not active and not r["has_update"]:
                _set_upd(state="idle", detail="已是最新 v" + APP_VERSION, error="")
        else:
            # 查不到也得把话写进状态里：版本那一行是每秒轮询 /api/state 刷出来的，
            # 只在前端临时改一句，下一轮就被刷回「启动时自动检查新版」，
            # 用户看到的就是「点了检查更新，什么都没变」。
            with _UPD_LOCK:
                active = _UPD["state"] in ("downloading", "waiting", "applying")
            if not active:
                _set_upd(state="idle", latest="", has_update=False,
                         detail=r["error"] or "检查失败，稍后再试", error=r["error"])
        return out

    # ---------- POST ----------
    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        # 所有写操作统一过来源校验：挡住恶意网页用 form / fetch 偷偷发请求
        if self._reject_foreign(p):
            return
        data = self._body()

        if p == "/api/add":
            blocks = data.get("blocks")
            if not isinstance(blocks, list):
                # 兼容旧调用：整段文本当成一批
                blocks = [{"text": data.get("text") or ""}]
            blocks = [b for b in blocks if isinstance(b, dict)]
            if not any((b.get("text") or "").strip() for b in blocks):
                self._json({"ok": False, "error": "没找到有效链接", "added": [],
                            "skipped": [], "batches": []})
                return
            self._json(core.add_blocks(MANAGER, blocks))

        elif p == "/api/cms/probe":
            # 探活：真搜一次，回耗时和条数。只连用户自己填的地址，不内置任何采集站
            import cms as cms_mod
            url = str(data.get("url") or "").strip()
            sid = str(data.get("id") or "").strip()
            if not sid and url:
                # 只给了地址（刚添加、还没保存过）时，按地址找回它对应的 id，
                # 探活结果才会记在这个接口名下，列表里不会永远显示「还没探过」
                for s0 in cms_mod.sources_of(CFG):
                    if cms_mod.norm_base(s0["url"]) == cms_mod.norm_base(url):
                        sid = s0["id"]
                        break
            if not url and sid:
                for s in cms_mod.sources_of(CFG):
                    if s["id"] == sid:
                        url = s["url"]
                        break
            r = cms_mod.probe(url, sid=sid,
                              proxy=(CFG.get("proxy") or "").strip())
            try:
                import aggregate
                aggregate.clear_cache()
            except Exception:
                pass
            self._json(r)

        elif p == "/api/cms/reset":
            # 手动「重新启用」：把连续失败计数清掉，冷却立刻结束
            import cms as cms_mod
            sid = str(data.get("id") or "").strip()
            if sid:
                cms_mod.clear_stats(sid)
            self._json({"ok": True})

        elif p == "/api/cms/import":
            # 订阅导入：别人导出的接口清单，一次贴进来
            import cms as cms_mod
            payload = data.get("data")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except ValueError:
                    self._json({"ok": False, "error": "这段内容不是 JSON"})
                    return
            if isinstance(payload, dict):
                payload = payload.get("sources") or []
            if not isinstance(payload, list):
                self._json({"ok": False, "error": "格式不对，要的是一个列表"})
                return
            cur = [s for s in (CFG.get("custom_sources") or []) if isinstance(s, dict)]
            if len(cur) >= 20:
                self._json({"ok": False, "error": "接口已经满 20 个了，先删几个"})
                return
            have = {cms_mod.norm_base(s.get("url") or "") for s in cur}
            added, skipped = 0, 0
            for s in payload:
                if not isinstance(s, dict):
                    skipped += 1
                    continue
                name = str(s.get("name") or "").strip()[:20]
                url = cms_mod.norm_base(s.get("url") or "")
                if not name or not url.startswith("https://"):
                    skipped += 1
                    continue
                if url in have or len(cur) >= 20:
                    skipped += 1
                    continue
                have.add(url)
                cur.append({"id": ("".join(c for c in name if c.isalnum()) or "cms")[:20],
                            "name": name, "url": url, "type": "cms",
                            "fields": s.get("fields") if isinstance(s.get("fields"), dict) else {}})
                added += 1
            CFG["custom_sources"] = cur
            save_cfg(CFG)
            MANAGER.set_config(CFG)
            try:
                import aggregate
                aggregate.clear_cache()
            except Exception:
                pass
            self._json({"ok": True, "added": added, "skipped": skipped,
                        "cms_sources": cms_mod.to_ui(CFG)})

        elif p == "/api/cancel_all":
            self._json({"ok": True, "count": MANAGER.cancel_all()})

        elif p == "/api/login/start":
            # 现在就是「用系统默认浏览器打开站点」，不再拉起任何独立 / 无痕窗口
            pid = str(data.get("platform") or "")
            ok, msg = login_mod.start(pid)
            self._json({"ok": ok, "msg": msg,
                        "error": "" if ok else msg,
                        "status": login_mod.status()})

        elif p == "/api/login/open_default":
            ok, msg = login_mod.open_site(str(data.get("platform") or ""))
            self._json({"ok": ok, "msg": msg, "error": "" if ok else msg})

        elif p == "/api/login/extension":
            # 浏览器扩展把「用户日常浏览器里已登录」的 cookie 送进来。
            # 只认已知平台、只写本机 cookies 目录，不上传任何地方。
            items = data.get("items")
            if not isinstance(items, list):
                items = [{"platform": data.get("platform"),
                          "cookies": data.get("cookies")}]
            login_mod.note_extension(data)
            results = []
            for it in items[:40]:
                if not isinstance(it, dict):
                    continue
                pid = str(it.get("platform") or "")
                ok, msg = login_mod.import_cookies_bulk(
                    pid, it.get("cookies") or [])
                results.append({"platform": pid, "ok": ok, "msg": msg})
            good = [r for r in results if r["ok"]]
            if good:
                login_mod.mark_synced(len(good))
            login_mod.note_sync(results, data.get("missing") or [])
            bad = [r for r in results if not r["ok"]]
            if good:
                msg = "已从浏览器同步 %d 个平台" % len(good)
                if bad:
                    msg += "，%d 个没同步上" % len(bad)
            else:
                msg = (results[0]["msg"] if results
                       else "浏览器里还没有登录任何平台，先去网站登一次")
            self._json({"ok": bool(good), "msg": msg, "results": results},
                       cors=True)

        elif p == "/api/login/open_ext_dir":
            ok, msg = login_mod.open_ext_dir()
            self._json({"ok": ok, "msg": msg, "error": "" if ok else msg})

        elif p == "/api/login/setup_ext":
            # 一个按钮把扩展文件夹选中；扩展页让用户自己从浏览器菜单点进去
            ok, msg = login_mod.setup_ext()
            self._json({"ok": ok, "msg": msg, "error": "" if ok else msg})

        elif p == "/api/login/cancel":
            login_mod.cancel()
            self._json({"ok": True, "status": login_mod.status()})

        elif p == "/api/login/import":
            ok, msg = login_mod.import_cookie(str(data.get("platform") or ""),
                                              str(data.get("cookie") or ""))
            self._json({"ok": ok, "error": "" if ok else msg, "msg": msg})

        elif p == "/api/login/logout":
            ok, msg = login_mod.logout(str(data.get("platform") or ""))
            self._json({"ok": ok, "msg": msg})

        elif p == "/api/retry":
            ok = MANAGER.retry(str(data.get("id")))
            self._json({"ok": ok, "error": "这条任务暂时不能重试，等它停下来再试" if not ok else ""})

        elif p == "/api/retry_failed":
            self._json({"ok": True, "count": MANAGER.retry_failed()})

        elif p == "/api/cancel":
            ok = MANAGER.cancel(str(data.get("id")))
            self._json({"ok": ok})

        elif p == "/api/clear":
            # only=error：只清失败记录（失败堆多了单独收一堆）；不带就收掉所有已结束的
            only = str(data.get("only") or "").strip().lower()
            self._json({"ok": True, "count": MANAGER.clear_done(only_error=(only == "error"))})

        elif p == "/api/history_clear":
            MANAGER.clear_history()
            self._json({"ok": True})

        elif p == "/api/music/search":
            plat = str(data.get("platform") or "all")
            kw = str(data.get("q") or "").strip()
            limit = int(data.get("limit") or 24)
            if plat not in ("netease", "qqmusic", "kugou", "all"):
                self._json({"ok": False, "error": "这个平台还没接", "items": []})
                return
            try:
                import music as music_mod
                if plat == "all":
                    # 全网：能下的两个平台一起搜，结果交错排，免得一个平台把列表占满
                    parts = []
                    for name in ("netease", "qqmusic"):
                        try:
                            parts.append(music_mod.search(name, kw, max(8, limit // 2)))
                        except Exception:
                            parts.append([])      # 单个平台挂了不影响另一个
                    merged = []
                    for i in range(max([len(x) for x in parts] or [0])):
                        for x in parts:
                            if i < len(x):
                                merged.append(x[i])
                    items = merged[:limit]
                else:
                    items = music_mod.search(plat, kw, limit)
                self._json({"ok": True, "items": items})
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200], "items": []})

        elif p == "/api/music/add":
            items = data.get("items") or []
            batch = MANAGER.next_batch()
            added = []
            pairs = []
            skipped = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                plat = it.get("platform") or "netease"
                sid = str(it.get("id") or "")
                url = _music_url(plat, sid)
                if not url:
                    continue
                t, why = MANAGER.add(url, batch=batch, title=str(it.get("title") or ""),
                                     author=str(it.get("artist") or ""))
                if t:
                    added.append(t.id)
                    # 回一份「哪首歌对应哪个任务」，前端才能在搜索结果行里
                    # 直接显示这首的进度，不用翻到底部任务区才知道下好没有
                    pairs.append({"tid": t.id, "platform": plat, "song": sid})
                elif why:
                    # 已经有同一条任务时，把那条任务的状态也带回去，
                    # 这样搜索结果行里能直接显示「已下好」，
                    # 而不是笼统一句「已经在列表里了」
                    ex = MANAGER.find_task(url)
                    skipped.append({"platform": plat, "song": sid, "reason": why,
                                    "tid": ex.id if ex else "",
                                    "status": ex.status if ex else ""})
            self._json({"ok": True, "added": added, "count": len(added),
                        "pairs": pairs, "skipped": skipped})

        elif p == "/api/sfx/add":
            # 音效：素材站给的是 wav / mp3 直链，照样走下载管线，
            # 只是标题要用搜到的名字，不然文件名会变成一串网址
            items = data.get("items") or []
            batch = MANAGER.next_batch()
            added, pairs, skipped = [], [], []
            for it in items:
                if not isinstance(it, dict):
                    continue
                url = str(it.get("url") or "").strip()
                if not url.startswith("http"):
                    continue
                title = str(it.get("title") or "").strip()
                t, why = MANAGER.add(url, batch=batch, title=title, title_hint=title,
                                     author=str(it.get("author") or "").strip(), audio_label="音效")
                if t:
                    added.append(t.id)
                    # 前端靠这个在结果行里显示「下载中 / 已下好」
                    pairs.append({"tid": t.id,
                                  "platform": str(it.get("platform") or ""),
                                  "song": str(it.get("id") or "")})
                elif why:
                    ex = MANAGER.find_task(url)
                    skipped.append({"url": url, "reason": why,
                                    "platform": str(it.get("platform") or ""),
                                    "song": str(it.get("id") or ""),
                                    "tid": ex.id if ex else "",
                                    "status": ex.status if ex else ""})
            self._json({"ok": True, "added": added, "count": len(added),
                        "pairs": pairs, "skipped": skipped})

        elif p == "/api/music/preview":
            # 试听：先探一条能播的直链，把本地代理地址给前端
            plat = str(data.get("platform") or "")
            sid = str(data.get("id") or "")
            if plat not in ("netease", "qqmusic", "kugou") or not sid:
                self._json({"ok": False, "error": "这个平台暂时不能试听"})
                return
            try:
                import music as music_mod
                music_mod.preview_url(plat, sid)
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200]})
                return
            qs = urllib.parse.urlencode({"platform": plat, "id": sid})
            self._json({"ok": True, "url": "/api/music/audio?" + qs,
                        "title": str(data.get("title") or ""),
                        "artist": str(data.get("artist") or "")})

        elif p == "/api/music/alt":
            # 会员曲换了源下：先确认这首是真下不了，再去别的平台 / 同平台
            # 免费版本里找一份能直接下的。找到了前端弹一句「下这首」。
            plat = str(data.get("platform") or "")
            sid = str(data.get("id") or "")
            if plat not in ("netease", "qqmusic", "kugou") or not sid:
                self._json({"ok": False, "error": "参数不对"})
                return
            try:
                import music as music_mod
                self._json(music_mod.alternatives(
                    plat, sid, str(data.get("title") or ""),
                    str(data.get("artist") or "")))
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:160]})

        elif p == "/api/music/recognize":
            # 听歌识曲：前端把录的音（或选的文件）base64 过来，
            # 这儿落成临时文件交给 recognize 去认
            b64 = str(data.get("data") or "")
            ext = str(data.get("ext") or "webm").lstrip(".").lower()
            if not b64:
                self._json({"ok": False, "error": "没收到音频"})
                return
            if len(b64) > RECOGNIZE_MAX_B64:
                self._json({"ok": False,
                            "error": "文件太大了（超过 20MB），截一小段或者直接用录音"})
                return
            if ext not in ("webm", "ogg", "opus", "mp3", "m4a", "aac",
                           "wav", "flac", "mp4", "mov", "mkv", "avi", "m4v"):
                self._json({"ok": False, "error": "这个格式认不了，换个音频或视频文件"})
                return
            tmpdir = tempfile.mkdtemp(prefix="sr_up_")
            src = os.path.join(tmpdir, "in." + ext)
            try:
                try:
                    raw = base64.b64decode(b64)
                except Exception:
                    self._json({"ok": False, "error": "音频数据坏了，再试一次"})
                    return
                with open(src, "wb") as f:
                    f.write(raw)
                import recognize as rec_mod
                r = rec_mod.recognize(src)
                self._json(dict(r, ok=True))
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200]})
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)

        elif p == "/api/search/intent":
            # 「全部」类型下，先问一句这关键词到底是在找什么：
            # 搜「火烧的音效」就该往音效源去，而不是拿 B站 视频糊一脸
            kw = str(data.get("q") or "").strip()
            try:
                import intent
                self._json(dict(intent.guess(kw), ok=True))
            except Exception as e:
                self._json({"ok": False, "kind": "video", "label": "视频",
                            "error": str(e)[:120]})

        elif p == "/api/search":
            kw = str(data.get("q") or "").strip()
            try:
                limit = max(1, min(60, int(data.get("limit") or 24)))
            except (TypeError, ValueError):
                limit = 24
            if not kw:
                self._json({"ok": False, "error": "先输入关键词", "items": []})
                return
            want = data.get("sources")
            kind = str(data.get("kind") or "") or None
            q_used = kw
            # 「全部」：按关键词自动判断该搜哪一类源，顺便把「音效 / 电子书」
            # 这类类型词从查询里摘掉，否则「三体 电子书」原样丢给书源会搜不到
            if data.get("auto"):
                try:
                    import intent
                    g = intent.guess(kw)
                    kind = g["kind"] if g["kind"] in intent.AGG_KINDS else "video"
                    if g["kind"] in intent.AGG_KINDS:
                        q_used = intent.clean(kw, kind)
                        import sources as sources_mod
                        auto_ids = intent.source_ids(kind, sources_mod.all_sources(CFG))
                        if auto_ids:
                            want = auto_ids
                except Exception:
                    kind = None
            # 老前端只传 platform，这边照旧认，别让它一升级就搜不了
            if not isinstance(want, list) or not want:
                plat = str(data.get("platform") or "all")
                want = [plat] if plat in ("bili", "youtube") else None
            try:
                import aggregate
                # 电子书筛选条件单独走一份 cfg，别污染全局配置（会影响粘贴下载）
                search_cfg = dict(CFG)
                bf = data.get("book_filter")
                if isinstance(bf, dict):
                    search_cfg["book_filter"] = {
                        k: str(bf.get(k) or "")[:16]
                        for k in ("lang", "year", "fmt") if bf.get(k)
                    }
                r = aggregate.search(
                    q_used, limit, want, search_cfg,
                    proxy=(CFG.get("proxy") or "").strip() or None,
                    refresh=bool(data.get("refresh")), kind=kind)
                r["q_used"] = q_used
                r["kind"] = kind
                self._json(r)
            except Exception as e:
                self._json({"ok": False, "error": "搜索没跑起来：" + str(e)[:120],
                            "items": []})

        elif p == "/api/search/open_site":
            # 资源站直达：只打开名单里的站点，地址由后端按模板拼好
            import sources as sources_mod
            sid = str(data.get("id") or "")
            q = str(data.get("q") or "").strip()
            site = next((s for s in sources_mod.site_links(CFG)
                         if s.get("id") == sid), None)
            if not site:
                self._json({"ok": False, "error": "没找到这个站点"})
                return
            url = sources_mod.site_url(site["url"], q)
            host = (urllib.parse.urlsplit(url).hostname or "").lower()
            if not url.startswith("https://") or host not in sources_mod.allowed_hosts(CFG):
                self._json({"ok": False, "error": "这个地址不在允许的站点里"})
                return
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            self._json({"ok": True, "url": url})

        elif p == "/api/movie/search":
            kw = str(data.get("q") or "").strip()
            limit = int(data.get("limit") or 10)
            if not kw:
                self._json({"ok": False, "error": "先输入片名", "items": []})
                return
            try:
                import movies as movies_mod
                items, errs = movies_mod.search_movie(kw, limit)
                self._json({"ok": True, "items": items, "errors": errs})
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200], "items": []})

        elif p == "/api/movie/source":
            # 单片「查正版」：只查 B站影视区有没有正版、是不是大会员
            kw = str(data.get("q") or "").strip()
            if not kw:
                self._json({"ok": False, "error": "先输入片名", "items": []})
                return
            try:
                import movies as movies_mod
                got = movies_mod.bili_sources(kw)
                self._json({"ok": True, "items": got})
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200], "items": []})

        elif p == "/api/movie/episodes":
            # 挑集：番剧整季页里选单集
            u = str(data.get("url") or "").strip()
            if not u:
                self._json({"ok": False, "error": "先输入番剧链接", "items": []})
                return
            try:
                import movies as movies_mod
                eps = movies_mod.bili_episodes(u, int(data.get("limit") or 30))
                self._json({"ok": True, "items": eps})
            except Exception as e:
                self._json({"ok": False, "error": str(e)[:200], "items": []})

        elif p == "/api/config":
            with _lock:
                if "out_dir" in data:
                    fixed, err = normalize_dir(data.get("out_dir"))
                    if not fixed:
                        self._json({"ok": False, "error": err, "config": CFG})
                        return
                    CFG["out_dir"] = fixed
                    CFG["out_dir_set"] = True   # 用户明确设过目录
                if data.get("quality") in ("best", "1080", "720", "audio"):
                    CFG["quality"] = data["quality"]
                for k in ("proxy", "cookies_file", "sph_api", "sph_token",
                          "name_tpl"):
                    if k in data:
                        CFG[k] = str(data[k]).strip()
                if "auto_update" in data:
                    CFG["auto_update"] = bool(data["auto_update"])
                    with _UPD_LOCK:
                        _UPD["auto"] = CFG["auto_update"]
                if "save_cover" in data:
                    CFG["save_cover"] = bool(data["save_cover"])
                if "down_subs" in data:
                    CFG["down_subs"] = bool(data["down_subs"])
                if "save_danmaku" in data:
                    CFG["save_danmaku"] = bool(data["save_danmaku"])
                if "save_desc" in data:
                    CFG["save_desc"] = bool(data["save_desc"])
                if "concurrency" in data:
                    try:
                        CFG["concurrency"] = max(1, min(8, int(data["concurrency"])))
                    except (TypeError, ValueError):
                        pass
                # 自己加的资源站 / 第三方接口：只留 https、带 {q} 的，别存进奇怪地址
                # 例外是影视接口（type=cms）：它的地址就是接口根路径，没有 {q}
                for k in ("custom_sites", "custom_sources"):
                    if k not in data or not isinstance(data[k], list):
                        continue
                    clean = []
                    for s in data[k][:20]:
                        if not isinstance(s, dict):
                            continue
                        name = str(s.get("name") or "").strip()[:20]
                        url = str(s.get("url") or "").strip()
                        ctype = str(s.get("type") or "json").strip().lower()
                        is_cms = (k == "custom_sources" and ctype == "cms")
                        if not name or not src_url_ok(url):
                            continue
                        if not is_cms and "{q}" not in url:
                            continue
                        item = {"name": name, "url": url,
                                "tip": str(s.get("tip") or "").strip()[:40]}
                        if k == "custom_sources":
                            f = s.get("fields")
                            item["fields"] = f if isinstance(f, dict) else {}
                            if is_cms:
                                import cms as cms_mod
                                item["type"] = "cms"
                                item["url"] = cms_mod.norm_base(url)[:200]
                                item["off"] = bool(s.get("off"))
                                item["id"] = ("".join(c for c in name if c.isalnum())
                                              or "cms")[:20]
                            else:
                                item["type"] = "json"
                                item["id"] = ("".join(c for c in name if c.isalnum()) or "src")[:20]
                                item["root"] = str(s.get("root") or "").strip()[:60]
                        clean.append(item)
                    CFG[k] = clean
                    try:
                        import aggregate
                        aggregate.clear_cache()
                    except Exception:
                        pass
                save_cfg(CFG)
                MANAGER.set_config(CFG)
            self._json({"ok": True, "config": CFG})

        elif p == "/api/open":
            target = data.get("path") or CFG.get("out_dir")
            tid = data.get("id")
            if tid:
                with MANAGER.lock:
                    t = MANAGER.tasks.get(str(tid))
                    target = t.filepath if t and t.status in ("done", "partial") else ""
                if not target:
                    self._json({"ok": False, "error": "这条任务还没有可打开的文件"})
                    return
            try:
                if target and os.path.isfile(target):
                    _reveal_file(target)
                elif target and os.path.isdir(target):
                    _open_path(target)
                else:
                    error = ("找不到原文件，可能已移动、改名或删除" if tid or data.get("path")
                             else "下载目录不存在，请在设置里选择目录")
                    self._json({"ok": False, "error": error})
                    return
                self._json({"ok": True})
            except Exception as e:
                self._json({"ok": False, "error": str(e)})

        elif p == "/api/open_url":
            # 只在系统浏览器里打开白名单站点（现在只有视频号助手），
            # 不接任意网址，免得变成「随便点一下就开网页」的口子
            url = (data.get("url") or "").strip()
            host = urllib.parse.urlsplit(url).hostname or ""
            if not url.startswith("https://") or not host.endswith("weixin.qq.com"):
                self._json({"ok": False, "error": "不支持的地址"})
                return
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
            self._json({"ok": True})

        elif p == "/api/pickdir":
            start = (data.get("path") or CFG.get("out_dir") or "").strip()
            got = picker.pick_folder(initial=start, title="选择下载目录")
            if got and os.path.isdir(got):
                self._json({"ok": True, "path": got})
            elif got:
                self._json({"ok": True, "path": got, "warn": "目录不存在，保存时会自动创建"})
            else:
                self._json({"ok": False, "canceled": True})

        elif p == "/api/alive":
            # 页面刚加载完：撤销一次待执行的退出（用于区分"刷新"和"关窗"）
            cancel_quit()
            self._json({"ok": True})

        elif p == "/api/touch":
            # 真实操作的心跳（鼠标 / 键盘 / 播放中）。看门线程靠它判断人走没走。
            note_user()
            self._json({"ok": True, "idle": round(user_idle(), 1)})

        elif p in ("/api/img_save", "/api/img/save"):
            # 单张保存：复制一份到下载目录根下
            t = self._task(data.get("id"))
            fp = self._img_path(t, data.get("i"))
            if not fp:
                self._json({"ok": False, "error": "这张图还没下好或已被清理"})
            else:
                try:
                    dst = core.unique_path(os.path.join(CFG["out_dir"], os.path.basename(fp)))
                    shutil.copy2(fp, dst)
                    self._json({"ok": True, "path": dst})
                except Exception as e:
                    self._json({"ok": False, "error": str(e)})

        elif p == "/api/zip":
            # 打包：items 为空 = 全部
            t = self._task(data.get("id"))
            if not t or not t.images:
                self._json({"ok": False, "error": "这个任务里没有图片"})
                return
            raw = data.get("items")
            if isinstance(raw, list) and raw:
                idxs = []
                for x in raw:
                    try:
                        idxs.append(int(x))
                    except (TypeError, ValueError):
                        pass
            else:
                idxs = list(range(len(t.images)))
            idxs = [i for i in idxs if 0 <= i < len(t.images)]
            if not idxs:
                self._json({"ok": False, "error": "没有选中任何图片"})
                return
            try:
                os.makedirs(CFG["out_dir"], exist_ok=True)
                name = self._zip_names(t, idxs)
                dst = core.unique_path(os.path.join(CFG["out_dir"], name))
                with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as z:
                    n = 0
                    for i in idxs:
                        fp = self._img_path(t, i)
                        if fp:
                            z.write(fp, t.images[i].get("name") or os.path.basename(fp))
                            n += 1
                self._json({"ok": True, "path": dst, "count": n,
                            "size": os.path.getsize(dst)})
            except Exception as e:
                self._json({"ok": False, "error": str(e)})

        elif p == "/api/update/start":
            # 检查到新版就自动走完全程；前端手动点「检查更新」也打这儿
            self._json({"ok": True,
                        "update": start_update(bool(data.get("wait_idle", True)))})
        elif p == "/api/update/apply":
            # 下好了但还在等任务跑完时，用户想立刻装就走这个
            if not _UPD_PREPARED:
                self._json({"ok": False, "error": "还没有下好的新版"})
            else:
                self._json({"ok": _apply_update(_UPD_PREPARED),
                            "update": update_status()})
        elif p == "/api/quit":
            # 关窗：等一会儿再退，给刷新留出撤销的时间
            self._json({"ok": True})
            arm_quit(2.0)

        elif p == "/api/quit_now":
            self._json({"ok": True})
            arm_quit(0.6)

        else:
            if p.startswith("/api/"):
                self._json({"ok": False, "error": "没有这个接口：%s" % p}, 404)
            else:
                self.send_error(404)


# ---------------- 启动 ----------------
class LocalServer(ThreadingHTTPServer):
    """本地服务。重写 server_bind 跳过 getfqdn()：
    默认实现会对 127.0.0.1 做反向 DNS 解析，公司网络里能卡十几秒。"""
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = "127.0.0.1"
        self.server_port = port


def free_port(start=PORT_MIN, end=PORT_MAX):
    for port in range(start, end):
        with socket.socket() as s:
            s.settimeout(0.15)
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start


# 空代理 opener：一次建好反复用。build_opener 在本机实测 10ms/次，
# 探活这种毫秒级路径上重建一次就把整条链路拖慢一个数量级。
_PING_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _probe(port):
    """探测该端口上是否已经跑着本软件。空代理，避免被系统 HTTP_PROXY 带走。"""
    try:
        with _PING_OPENER.open("http://127.0.0.1:%d/api/ping" % port, timeout=0.15) as r:
            return json.loads(r.read().decode("utf-8")).get("ok") is True
    except Exception:
        return False


def _port_hint_path():
    """运行实例把实际端口写在这里，下次启动先认它，不用整个端口段慢慢扫。"""
    return paths_mod.data_file(".runtime-port")


def _write_port_hint(port):
    path = _port_hint_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="ascii") as f:
            f.write(str(port))
        os.replace(tmp, path)          # 原子替换，读的那边不会看到半截数字
    except OSError:
        pass


def _clear_port_hint(port):
    """只清自己写的那个，免得把后来者的端口文件删掉。"""
    if _read_port_hint() != port:
        return
    try:
        os.remove(_port_hint_path())
    except OSError:
        pass


def _read_port_hint():
    try:
        with open(_port_hint_path(), encoding="ascii") as f:
            port = int(f.read().strip())
        return port if PORT_MIN <= port < PORT_MAX else 0
    except (OSError, ValueError):
        return 0


def _listening(port):
    with socket.socket() as s:
        s.settimeout(0.06)
        return s.connect_ex(("127.0.0.1", port)) == 0


def find_running():
    """找已经在跑的本软件实例。

    串行扫 21 个端口要 1.2 秒（每个 connect 都吃满 60ms 超时），双击两次软件
    就是两次长停顿。现在运行实例会留下端口便签：命中就一次探活，约 2ms；
    便签过期/没有（冷启动）就并行扫，约 60ms。两种都不需要用户等。
    """
    hint = _read_port_hint()
    if hint and _listening(hint) and _probe(hint):
        return hint

    # 冷启动或便签失效：并行探活，再按端口顺序验证是不是自己，结果稳定可复现
    ports = [p for p in range(PORT_MIN, PORT_MAX) if p != hint]
    with ThreadPoolExecutor(max_workers=len(ports) or 1) as pool:
        alive = [p for p, ok in zip(ports, pool.map(_listening, ports)) if ok]
    for port in alive:
        if _probe(port):
            _write_port_hint(port)
            return port
    return None


def _browser_exe():
    """找一个能开 --app 独立窗口的 Chromium 系浏览器。

    Safari 不支持 --app，所以 mac 上只认装了 Chrome / Edge / Chromium / Brave 的机器；
    一个都没有就退化成普通浏览器标签（功能一样，只是多了地址栏）。
    """
    if IS_MAC:
        home = os.path.expanduser("~")
        cands = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.join(home, "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    elif IS_WIN:
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        la = os.environ.get("LOCALAPPDATA", "")
        cands = [
            os.path.join(pf86, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(pf, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(pf, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(pf86, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(la, r"Google\Chrome\Application\chrome.exe"),
        ]
    else:
        cands = ["/usr/bin/google-chrome", "/usr/bin/chromium",
                 "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge"]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def _electron_exe():
    """无边框壳的可执行文件：打包目录优先，开发环境用 node_modules 里的。"""
    root = os.path.dirname(os.path.abspath(__file__))
    if IS_WIN:
        cands = [
            os.path.join(root, "electron-dist", "electron.exe"),
            os.path.join(root, "node_modules", "electron", "dist", "electron.exe"),
        ]
    elif IS_MAC:
        cands = [
            os.path.join(root, "electron-dist", "Electron.app", "Contents", "MacOS", "Electron"),
            os.path.join(root, "node_modules", "electron", "dist", "Electron.app",
                         "Contents", "MacOS", "Electron"),
        ]
    else:
        cands = [
            os.path.join(root, "electron-dist", "electron"),
            os.path.join(root, "node_modules", "electron", "dist", "electron"),
        ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def _electron_launch_args(url, link=""):
    """Electron 需要先把应用目录交给它，再传业务 URL。
    扩展通过 videodl:// 唤起时，把那条链接作为额外参数一起带过去，
    由壳（主进程）直接投递到服务，页面不用等自己解析地址栏。"""
    exe = _electron_exe()
    if not exe:
        return None
    root = os.path.dirname(os.path.abspath(__file__))
    args = [exe, root, url]
    if link:
        args.append(link)
    return args


def register_protocol():
    """把 videodl:// 指向「当前这套解释器 + server.py --app」。

    浏览器扩展上点了下载钮之后，靠这个协议把软件叫起来。写 HKCU，
    不需要管理员；每次启动重写一遍，文件夹挪了位置也能自己纠正。
    mac 不走这段 —— .app 的 Info.plist 里已经声明了 URL scheme。
    回归测试（VDL_FORCE_NEW）不写，免得把开发机的注册表改乱。
    """
    if os.name != "nt" or os.environ.get("VDL_FORCE_NEW") == "1":
        return
    try:
        import winreg
    except Exception:
        return
    try:
        script = os.path.abspath(__file__)
        py = sys.executable or ""
        pyw = os.path.join(os.path.dirname(py), "pythonw.exe") if py else ""
        if pyw and os.path.isfile(pyw):
            py = pyw                 # 有 pythonw 就用它，唤起时不闪黑框
        if not py or not os.path.isfile(script):
            return
        cmd = '"%s" "%s" --app "%%1"' % (py, script)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\videodl") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:音视频下载器")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              r"Software\Classes\videodl\shell\open\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)
    except Exception:
        pass


def app_profile_dir():
    if IS_MAC:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support",
                            "VideoDL", "appwin")
    if not IS_WIN:
        root = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        return os.path.join(root, "VideoDL", "appwin")
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, "VideoDL", "appwin")


def _work_area():
    """主屏可用区域（已扣掉任务栏）：(x, y, w, h)。
    这里拿到的和 GetSystemMetrics 一样是逻辑像素，正好喂给 Chromium 的 --window-position。"""
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return 0, 0, 0, 0


def _window_size():
    """按屏幕大小给个合适的初始窗口，别在小屏上超出边界。

    注意：Chromium 的 --window-size 认的是逻辑像素（DIP），跟 GetSystemMetrics
    在非 DPI 感知进程里拿到的是同一套单位，所以这里**不要**乘 DPI 缩放比。
    乘了的话，150% 缩放的 4K 屏上窗口会大出一半。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        u.GetSystemMetrics.restype = ctypes.c_int
        sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        if sw and sh:
            return max(860, min(1220, sw - 80)), max(600, min(880, sh - 120))
    except Exception:
        pass
    return 1220, 880


def open_window(url, mode, link=""):
    """app = 无地址栏独立窗口（走 Edge/Chrome 的 --app），web = 普通浏览器标签。"""
    if mode != "app":
        webbrowser.open(url)
        return "browser"

    # 优先用无边框 Electron 壳；没装或用户强制 VDL_SHELL=chrome 时回退浏览器 --app。
    if os.environ.get("VDL_SHELL", "") != "chrome":
        args = _electron_launch_args(url, link)
        if args:
            try:
                flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
                env = os.environ.copy()
                env.pop("ELECTRON_RUN_AS_NODE", None)  # 宿主注入的变量会让 Electron 退化成 Node
                subprocess.Popen(args, creationflags=flags, close_fds=True, env=env)
                return "app"
            except Exception:
                pass

    exe = _browser_exe()
    if not exe:
        webbrowser.open(url)
        return "browser"

    try:
        profile = app_profile_dir()
        fresh = not os.path.isdir(profile)      # 第一次开：给窗口摆个居中位置
        os.makedirs(profile, exist_ok=True)
        w, h = _window_size()
        # 回退到浏览器 --app 时没有 argv 可传，把链接挂到地址栏上，
        # 页面开起来会自己认出 ?grab= 并投递（见 web/app.js 末尾）
        open_url = url
        if link:
            open_url += ("&" if "?" in open_url else "?") + \
                        "grab=" + urllib.parse.quote(link, safe="")
        args = [
            exe,
            "--app=" + open_url,
            "--window-size=%d,%d" % (w, h),
            "--user-data-dir=" + profile,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
            "--hide-crash-restore-bubble",  # 崩过一次后别再弹"恢复页面"横条，破坏软件感
            "--disable-sync",
        ]
        if fresh:
            ax, ay, aw, ah = _work_area()
            if aw and ah:
                args.append("--window-position=%d,%d" % (
                    max(0, ax + (aw - w) // 2), max(0, ay + (ah - h) // 2)))
        flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
        subprocess.Popen(args, creationflags=flags, close_fds=True)
        return "app"
    except Exception:
        webbrowser.open(url)
        return "browser"


def _open_path(target):
    """用系统默认程序打开文件 / 文件夹。Windows 用 startfile，mac 用 open，Linux 用 xdg-open。"""
    if IS_WIN:
        os.startfile(target)                # noqa: 只有 Windows 有
        return
    subprocess.Popen(["open" if IS_MAC else "xdg-open", os.path.abspath(target)], close_fds=True)


def _reveal_file(target):
    """定位下载成品：打开所在文件夹，并尽量把这个文件选中。

    只用 explorer 自己的 /select 开关，**不碰文件关联**：
    曾经这里用 ShellExecuteExW 的 "explore" 动词去选中文件，一旦系统关联写坏了
    （实测这台机器的网易云命令少一个空格：`cloudmusic.exe"--play="%1"`），
    shell 会把 "explore" 退回成「打开这个文件」，于是弹一个
    「该文件没有与之关联的应用可以执行该操作」的系统错误框 —— 用户点「打开」
    只是想找文件，不该被这种弹窗拦住。

    /select 最坏的情况只是「没选中，但文件夹打开了」，永远不会弹错误框。

    只调一次 explorer（login_mod.explorer_select）：先前这里先开文件夹、
    再 /select 一次，等于两个窗口；而且列表参数里的 '/select,"路径"' 会被
    Python 再转义一层，explorer 认不出就退回打开「文档」——用户看到的就是
    左一个「文档」、右一个下载目录。整串命令行一次就够，中文/空格路径都稳。
    """
    target = os.path.abspath(target)
    folder = os.path.dirname(target)
    if IS_WIN:
        try:
            login_mod.explorer_select(target)
        except Exception:
            try:
                os.startfile(folder)            # noqa: 只有 Windows 有；开目录不会触发「打开文件」
            except Exception:
                pass
        return
    try:
        if IS_MAC:
            subprocess.Popen(["open", "-R", target], close_fds=True)
            return
    except OSError:
        pass
    _open_path(folder)


def fail_box(msg):
    if IS_MAC:
        try:
            esc = str(msg).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            subprocess.run(["osascript", "-e",
                            'display alert "音视频下载器" message "%s" as critical' % esc],
                           capture_output=True, timeout=120)
            return
        except Exception:
            print(msg)
            return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, msg, "音视频下载器", 0x00000010)  # MB_ICONERROR
    except Exception:
        print(msg)


def _fix_streams():
    """pythonw.exe 下 sys.stdout / sys.stderr 是 None，print 会直接崩，
    这里改成写日志文件，出错也能翻得到。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        d = paths_mod.log_dir()
        os.makedirs(d, exist_ok=True)
        f = open(os.path.join(d, "app.log"), "a", encoding="utf-8", buffering=1)
        f.write("\n==== %s ====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
    except Exception:
        class _Null(object):
            def write(self, *a):
                pass

            def flush(self):
                pass

        if sys.stdout is None:
            sys.stdout = _Null()
        if sys.stderr is None:
            sys.stderr = _Null()


def blog(msg):
    """启动过程打点，写到 logs/boot.log，pythonw 下也看得到。"""
    try:
        d = paths_mod.log_dir()
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "boot.log"), "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def main():
    global MODE, _SRV

    _fix_streams()
    blog("main start argv=%s" % (sys.argv[1:],))

    mode = "web"
    for a in sys.argv[1:]:
        a = a.strip().lstrip("-").lower()
        if a in ("app", "window", "exe"):
            mode = "app"
        elif a in ("web", "browser"):
            mode = "web"
        elif a in ("none", "server", "silent"):
            mode = "server"
    MODE = mode
    blog("mode=%s" % mode)

    # 浏览器扩展通过 videodl:// 唤起时，命令行里带着要下的那条链接。
    # 这里只做原样透传：真正投递（并带上 Referer）由 Electron 壳去发，
    # 因为壳自己知道页面在哪个端口，也不用等页面加载完。
    _link = ""
    for a in sys.argv[1:]:
        if a.strip().lower().startswith("videodl://"):
            _link = a.strip()
            break
    if _link:
        blog("protocol link=%s" % _link[:120])

    # 扩展要能用 videodl:// 唤起，得先把协议注册好。失败不影响启动。
    register_protocol()

    try:
        os.makedirs(CFG["out_dir"], exist_ok=True)
    except Exception:
        # 目录没了（移动硬盘拔掉 / 路径写错）：退回程序内的 downloads，别让启动失败
        CFG["out_dir"] = DEFAULT_CFG["out_dir"]
        CFG["out_dir_set"] = False
        try:
            os.makedirs(CFG["out_dir"], exist_ok=True)
            save_cfg(CFG)
        except Exception:
            pass

    # 已经有实例在跑：不再起第二个服务，只开窗口
    # VDL_FORCE_NEW 只给回归测试用：另起隔离实例，不碰用户正在用的那个
    running = None if os.environ.get("VDL_FORCE_NEW") == "1" else find_running()
    blog("find_running=%s" % running)
    if running:
        url = "http://127.0.0.1:%d/" % running
        how = open_window(url, mode, _link)
        blog("reused url=%s how=%s" % (url, how))
        print("服务已在运行：%s（%s）" % (url, "独立窗口" if how == "app" else "浏览器"))
        return

    # 每次新开软件，底部任务列表都是空的：上次没下完的、失败的、已经下好的，
    # 一起收掉，省得一打开就对着半屏红字。只清「列表」，history.json 里
    # 下载成功的记录照旧（右上角「历史」还在），下到硬盘上的文件一个不动。
    # VDL_KEEP_TASKS=1 给回归测试用（要验重启后队列还在的那种）。
    if os.environ.get("VDL_KEEP_TASKS") != "1":
        try:
            dropped = MANAGER.clear_all_tasks()
            if dropped:
                blog("cleared tasks=%d" % dropped)
        except Exception as e:
            blog("clear tasks failed: %r" % (e,))

    port = free_port()
    blog("free_port=%s" % port)
    try:
        srv = LocalServer(("127.0.0.1", port), Handler)
    except Exception as e:
        blog("bind failed: %r" % (e,))
        fail_box("启动失败：端口被占用\n%s" % e)
        return

    _SRV = srv
    _write_port_hint(port)
    blog("bound ok")
    # 从旧版升上来的用户跑的是旧更新器，没有刷新图标那一步；新版启动后
    # 自己补刷一次（每个版本只一次），否则更新完桌面还是旧图标。异步、失败不影响启动。
    try:
        threading.Thread(target=updater_mod.refresh_icon_once,
                         args=(APP_VERSION,), daemon=True).start()
    except Exception:
        pass
    # 回归测试用：把真正监听的端口写出来。本机 8765 常常被用户正在用的那份占着，
    # 测试要是靠扫端口，就会连到它身上，跑出来全是假结果。
    _pf = os.environ.get("VDL_PORT_FILE")
    if _pf:
        try:
            with open(_pf, "w", encoding="utf-8") as _f:
                _f.write(str(port))
        except OSError:
            pass
    url = "http://127.0.0.1:%d/" % port

    if mode == "app":
        threading.Timer(0.6, lambda: open_window(url, "app", _link)).start()
        print("音视频下载器已在独立窗口打开。关掉窗口即退出。")
    elif mode == "server":
        print("音视频下载器已启动：", url)
    else:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        print("音视频下载器已启动：", url)
        print("关闭这个窗口即停止服务。")

    # 自动更新全程不打扰：启动几秒查一次，之后每 25 分钟再查（常驻几天也能拿到新版）；
    # 下好的包由看门线程盯着，等用户离开十来分钟、或者关软件的时候才换上去。
    # 回归测试用 VDL_FORCE_NEW 起隔离实例：只要没另外指定更新源，就别碰线上 Release。
    _auto_ok = (
        CFG.get("auto_update", True)
        and os.environ.get("VDL_NO_AUTO_UPDATE") != "1"
        and not (os.environ.get("VDL_FORCE_NEW") == "1"
                 and not os.environ.get("VDL_UPDATE_API"))
    )
    if _auto_ok:
        threading.Thread(target=_auto_check_loop, daemon=True).start()
        threading.Thread(target=_apply_watch_loop, daemon=True).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _clear_port_hint(port)
        try:
            srv.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception as _e:
        import traceback
        traceback.print_exc()
        if MODE == "app":
            fail_box("启动失败：\n%s" % _e)
        time.sleep(0.2)
