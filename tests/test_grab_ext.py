# -*- coding: utf-8 -*-
"""网页下载扩展回归：清单 / 页面脚本 / 后台抓取 / Referer 透传 / 真投一条。

跑法：python tests/test_grab_ext.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "browser-extension")
sys.path.insert(0, ROOT)

ok = 0


def log(*a):
    print(*a, flush=True)


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    log("  OK", msg)


def read(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return f.read()


log("=== 1. 清单 ===")
mf = json.loads(read(EXT, "manifest.json"))
check(mf["version"] == "1.2.9", "版本升到 1.2.9（跨域 iframe 注入 + 同步缺项上报）")
check("<all_urls>" in mf["host_permissions"], "注入范围是全站（用户选的那档）")
for _p in ("cookies", "storage", "alarms", "webRequest", "tabs", "downloads", "scripting"):
    check(_p in mf["permissions"], "权限里有 %s" % _p)
cs = (mf.get("content_scripts") or [])[0]
check(cs["js"] == ["content.js"], "注入的是 content.js")
check(cs["matches"] == ["<all_urls>"], "内容脚本匹配所有站点")
check(cs.get("all_frames") is True, "顶层和跨域 iframe（内嵌播放器）都注入")
check(os.path.isfile(os.path.join(EXT, "content.js")), "content.js 在包里")

log("=== 2. 页面脚本 ===")
ct = read(EXT, "content.js")
check("var IS_TOP = window === window.top" in ct and "(IS_TOP ? location.href : '')" in ct,
      "iframe 里也出钮；iframe 不自带整页链接（后台用 tab.url 补），消息监听只在顶层")
check("attachShadow" in ct, "按钮用 shadow DOM，隔离站点样式")
check("2147483647" in ct, "z-index 顶到最上层，盖得住播放器控件")
check("MIN_W" in ct and "MIN_H" in ct, "有尺寸门槛，背景小视频不算")
check("getBoundingClientRect" in ct, "按播放器实际位置摆钮")
check("fullscreenchange" in ct, "全屏切换时把钮挂到全屏元素里")
check("/^https?:\\/\\//i" in ct, "blob:/data: 一律丢掉（拿不到真文件）")
check("type: 'vdl-grab'" in ct, "点击发的消息类型是 vdl-grab")
check("pointerdown" in ct and "stopPropagation" in ct,
      "按下就先拦掉，站点播放器抢不走这次点击")
check("pointermove" in ct and "setPointerCapture" in ct,
      "小圆钮可拖动：按下抓指针、移动跟手")
check("grabPos" in ct and "chrome.storage.local" in ct,
      "拖到的位置记进扩展存储，下次打开还在那儿")
check("suppressClick" in ct and "dx * dx + dy * dy < 25" in ct,
      "拖动超过 5px 才算拖，松手那一下不会误触发下载")
check("clampPos" in ct and "edge-l" in ct,
      "拖出屏幕会被夹回可视区，贴左边缘气泡换到右边")
check(".g.ok::after,.g.bad::after{opacity:1" in ct,
      "点完的结果（已加入 / 已交解析 / 没抓到）直接亮出来，不用悬停才知道")

log("=== 3. 后台脚本 ===")
bg = read(EXT, "background.js")
check("chrome.webRequest.onBeforeRequest" in bg, "监听页面发出的媒体请求（blob 播放的关键）")
check('types: ["media", "xmlhttprequest", "other"]' in bg, "媒体 / XHR / 其他 三类都看")
check("mediaByTab" in bg, "按标签页分开存，不会串到别的页面")
check("function rank" in bg, "有地址优先级：清单 > 完整文件 > 分片")
check("Promise.all(jobs)" in bg, "端口并行探测（21 个串着试会等十几秒）")
check('"videodl://open"' in bg, "没端口时用协议把软件叫起来")
check("/api/add" in bg, "投给主下载页同一个入口")
check("referer: item.referer" in bg, "投递时带 Referer")
check("MEDIA_TTL" in bg, "抓到的地址有保质期，不会拿十分钟前的旧链接去下")
check("PARSER_HOSTS" in bg and "function pageParsable" in bg,
      "软件自己能解析的站（抖音/B站/小红书…）优先把整页链接交给软件")
check("已交软件解析" in bg, "整页交解析时有明确回执，不再像点了没反应")
check('msg.type === "listall"' in bg and 'msg.type === "dlmedia"' in bg,
      "弹窗能拿到页面全部媒体（listall），图片走浏览器直接下载（dlmedia）")
check("askContent(tab.id, { type: \"vdl-collect\" })" in bg,
      "后台向内容脚本要页面 DOM 里的媒体元素")
check("function collectPageMedia" in ct and "vdl-collect" in ct,
      "内容脚本能盘点页面里的 video / audio / img / 背景图")
check("onerror" in read(EXT, "popup.js"),
      "预览加载失败有兜底提示")
check("if (!direct) return sendPage();" in bg,
      "没抓到完整地址（或只有分片）时退到整页解析，不再直接报「没抓到」")

log("=== 4. Referer 真的进了请求头 ===")
import hls  # noqa: E402

_hdr = {}
_local = "http://127.0.0.1:{port}/media/master.m3u8"


class _Sink(BaseHTTPRequestHandler):
    def do_GET(self):
        _hdr.update({k.lower(): v for k, v in self.headers.items()})
        body = b"#EXTM3U\n#EXT-X-VERSION:3\n"
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


_srv = ThreadingHTTPServer(("127.0.0.1", 0), _Sink)
_threading = threading.Thread(target=_srv.serve_forever, daemon=True)
_threading.start()
_u = _local.format(port=_srv.server_address[1])
REF = "https://www.example.com/watch/abc?from=feed"

try:
    base = hls.default_headers(_u)
    check(base["Referer"] == "http://127.0.0.1:%d/" % _srv.server_address[1],
          "没传 referer 时还是老规矩：同源根路径")
    hls._read_text(_u, hls.default_headers(_u, REF), "", 5)
    check(_hdr.get("referer") == REF,
          "传了 referer 就用它（服务器收到 %s）" % _hdr.get("referer"))
finally:
    _srv.shutdown()

import inspect  # noqa: E402

check("referer" in inspect.signature(hls.download).parameters, "hls.download 收 referer 参数")
check("referer" in inspect.signature(hls.default_headers).parameters,
      "default_headers 收 referer 参数")

import core  # noqa: E402

check("referer" in inspect.signature(core.Manager.add).parameters, "入队接口收 referer")
_t = core.Task("1", "https://x/y.m3u8", "direct", "直链 / HLS")
check(getattr(_t, "referer", None) == "", "任务上默认是空 referer（普通粘贴不带）")
_src = read(ROOT, "core.py")
_ab = _src[_src.index("def add_blocks"):]
check("hint_ref" in _ab and "referer=hint_ref" in _ab, "add_blocks 把 block 的 referer 透下去")
check('not hint_ref.lower().startswith(("http://", "https://"))' in _ab,
      "只认 http(s) 的 referer，乱七八糟的值直接丢")

log("=== 5. 真投一条到隔离服务 ===")
tmp = tempfile.mkdtemp(prefix="vdl_grab_")
env = os.environ.copy()
env.update({"VDL_FORCE_NEW": "1", "VDL_NO_OPEN": "1",
            "VDL_NO_AUTO_UPDATE": "1", "VDL_DATA_DIR": tmp})
pf = os.path.join(tmp, "port.txt")
env["VDL_PORT_FILE"] = pf
logf = open(os.path.join(tmp, "srv.log"), "wb")
srv = subprocess.Popen([sys.executable, "server.py", "none"], cwd=ROOT,
                       env=env, stdout=logf, stderr=subprocess.STDOUT)
port = 0
try:
    for _ in range(90):
        if os.path.isfile(pf):
            _s = read(pf).strip()
            if _s.isdigit():
                port = int(_s)
                break
        time.sleep(0.2)
    assert port, "隔离服务没起来"

    def post(blocks):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/add" % port,
            data=json.dumps({"blocks": blocks}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-VDL-Ext": "1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))

    d = post([{"text": "https://cdn.example.com/v/movie.m3u8",
               "referer": "https://www.example.com/watch/1",
               "title": "测试片子"}])
    check(d.get("ok") is True, "接口认这条")
    check(len(d.get("added") or []) == 1, "入队一条")
    t0 = d["added"][0]
    check(t0.get("platform") == "direct", "m3u8 被认成直链 / HLS")
    check(t0.get("title") == "测试片子", "扩展给的标题保住了，没被地址顶掉")

    d2 = post([{"text": "https://cdn.example.com/v/movie.m3u8",
                "referer": "https://www.example.com/watch/1"}])
    check(d2.get("ok") is False and d2.get("skipped"),
          "同一条再投一次会被去重挡下（按钮连点不会下一遍）")
finally:
    srv.terminate()
    try:
        srv.wait(timeout=6)
    except Exception:
        srv.kill()
    logf.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

log("=== 6. 唤起链路 ===")
_srv_src = read(ROOT, "server.py")
check("def register_protocol" in _srv_src, "server 启动时注册 videodl://（bat 启动这条线也有 exe 之外的入口）")
check("Software\\Classes\\videodl" in _srv_src, "写的是 HKCU 的 Software\\Classes\\videodl")
check('"URL Protocol"' in _srv_src, "带 URL Protocol 标记，Windows 才认这个是协议")
check('os.environ.get("VDL_FORCE_NEW") == "1"' in _srv_src, "回归测试不写注册表")
check('startswith("videodl://")' in _srv_src, "命令行里认得出协议链接")
check("_electron_launch_args(url, link)" in _srv_src, "链接透传给壳")
check("args.append(link)" in _srv_src, "壳的启动参数里确实带上了这条链接")
check('"grab=" + urllib.parse.quote' in _srv_src, "回退到浏览器 --app 时链接挂地址栏")
_el = read(ROOT, "electron", "main.js")
check("requestSingleInstanceLock" in _el, "壳只跑一个实例")
check("second-instance" in _el, "第二次启动只把已有窗口顶到前面，不另开一个")
check("isMinimized()" in _el and "focus()" in _el, "唤起时最小化了就还原、然后聚焦")
check("win.on('closed'" in _el and "app.quit()" in _el,
      "主窗关掉就退进程：隐藏的通知窗不会留下空壳占单实例锁")
check("createWindow(); return;" in _el,
      "万一还是空壳，第二次启动会重建窗口而不是静默退出")
_spec = read(ROOT, "tools", "macos.spec")
check("CFBundleURLSchemes" in _spec and '"videodl"' in _spec,
      "mac 的 .app 也声明了同一协议")
_app = read(ROOT, "web", "app.js")
check("searchParams.get(\"grab\")" in _app, "页面能接住挂地址栏的那条链接")
check("clean.searchParams.delete(\"grab\")" in _app, "投完把参数抹掉，刷新不会重下")

log("=== 7. 软件更新时扩展自动重载 ===")
check("function verCmp" in bg, "版本按数字段比，不是字符串比")
check("chrome.runtime.reload()" in bg, "发现新版就 reload，让浏览器重新从磁盘读扩展")
check("async function checkUpdate" in bg, "有独立的更新检查逻辑")
check("ext_version" in bg, "探活时读后端的磁盘版本")
check("busy > 0" in bg, "忙的时候不 reload，免得打断正在投的下载")
check("checkUpdate();" in bg, "启动和定时都会触发检查")
check("type === \"checkupdate\"" in bg, "popup 的检查按钮有对应消息处理")
check("updateState" in bg and "updateTip" in bg, "reload 失败有手动兜底提示")
_pl = read(EXT, "popup.html")
check("检查更新" in _pl and "checkupdate" in read(EXT, "popup.js"), "popup 有检查按钮")
check("getManifest().version" in read(EXT, "popup.js"), "popup 显示的是真实版本")
_li = read(ROOT, "login.py")
check("def disk_extension_version" in _li, "后端能读磁盘上随包扩展的版本")
check('json.load(f).get("version")' in _li, "读的是 manifest 里的 version 字段")
check("\"disk_version\"" in _li, "扩展面板也能拿到磁盘版本")
_srv = read(ROOT, "server.py")
check('"ext_version": login_mod.disk_extension_version()' in _srv,
      "ping 把磁盘版本带给扩展（探活顺带查，不多一次请求）")

# 真起一个隔离服务，验证 ping 里带的就是磁盘上 manifest 的版本
tmp2 = tempfile.mkdtemp(prefix="vdl_ver_")
env2 = os.environ.copy()
env2.update({"VDL_FORCE_NEW": "1", "VDL_NO_OPEN": "1",
             "VDL_NO_AUTO_UPDATE": "1", "VDL_DATA_DIR": tmp2})
pf2 = os.path.join(tmp2, "port.txt")
env2["VDL_PORT_FILE"] = pf2
logf2 = open(os.path.join(tmp2, "srv.log"), "wb")
srv2 = subprocess.Popen([sys.executable, "server.py", "none"], cwd=ROOT,
                        env=env2, stdout=logf2, stderr=subprocess.STDOUT)
try:
    port2 = 0
    for _ in range(90):
        if os.path.isfile(pf2):
            _s = read(pf2).strip()
            if _s.isdigit():
                port2 = int(_s)
                break
        time.sleep(0.2)
    assert port2, "隔离服务没起来"
    with urllib.request.urlopen("http://127.0.0.1:%d/api/ping" % port2, timeout=8) as r:
        ping = json.loads(r.read().decode("utf-8"))
    check(ping.get("ok") is True, "ping 照旧可用")
    check(ping.get("ext_version") == mf["version"],
          "ping 带的 ext_version 就是磁盘 manifest 的版本（%s）" % ping.get("ext_version"))
finally:
    srv2.terminate()
    try:
        srv2.wait(timeout=6)
    except Exception:
        srv2.kill()
    logf2.close()
    import shutil
    shutil.rmtree(tmp2, ignore_errors=True)

log("=== 8. 点图标就列出来下载（小圆钮不是唯一入口）===")
check('msg.type === "listmedia"' in bg, "popup 能问后台要这页抓到的地址")
check("MEDIA_STORE" in bg and "chrome.storage.local.get(MEDIA_STORE)" in bg,
      "抓到的地址落 storage：service worker 被回收也不会丢")
check("function flushMedia" in bg, "地址缓存有节流落盘，不会每来一个请求写一次")
check("function mediaFor" in bg, "列表按标签页合并内存与磁盘缓存")
check("chrome.tabs.query({ lastFocusedWindow: true })" in bg,
      "当前页没抓到时会去别的标签页找，不给人空列表")
check("segments" in bg, "分片单独报个数，不拿分片去下载")
check('msg.type === "graburl"' in bg, "列表里点下载走同一个投递入口")
check('msg.type === "parsepage"' in bg, "兜底：把整页地址交给软件解析（强力下载）")
check("function isMediaUrl" in bg and "douyinvod" in bg and "mime_type=" in bg,
      "媒体识别不只认后缀：抖音 douyinvod 无后缀视频流/音频流也能抓")
check('type: "vdl-pagelink"' in bg and "vdl-pagelink" in ct,
      "解析整页先向内容脚本要单条作品链接（抖音推荐/热点榜页）")
check("function pageItemLink" in ct, "内容脚本能定位当前视频所在作品链接")
check("function askContent" in bg and "chrome.scripting.executeScript" in bg,
      "扩展 reload 后旧标签页没内容脚本时自动补注入再读 DOM")
check("UPDATE_ALARM" in bg and "function scheduleUpdate" in bg,
      "更新检查有独立闹钟，不跟账号同步开关绑死")
check("a.name === UPDATE_ALARM" in bg, "闹钟来了真的会查更新")
_pl2 = read(EXT, "popup.html")
check('id="mediaList"' in _pl2 and 'id="parse"' in _pl2,
      "popup 有媒体列表和解析当前页按钮")
check('data-f="all"' in _pl2 and 'data-f="image"' in _pl2 and 'id="pv"' in _pl2,
      "popup 有分类筛选（全部/视频/音频/图片）和预览层")
_pp = read(EXT, "popup.js")
for _t in ("listall", "listmedia", "graburl", "parsepage", "dlmedia"):
    check('type: "%s"' % _t in _pp, "popup 会发 %s 消息" % _t)
check("renderMedia()" in _pp, "点开图标就自动渲染媒体列表")
check("openPreview" in _pp and "closePreview" in _pp, "点某一项可以预览、Esc 或点外面关掉")
_appjs = read(ROOT, "web", "app.js")
check("function extVerCmp" in _appjs and "disk_version" in _appjs,
      "软件面板拿浏览器版本和磁盘版本直接比")
check("浏览器里还是旧版" in _appjs, "旧版扩展会明说，不再假装已连上")
check("刷新扩展（只需这一次）" in _appjs, "提示只让人刷一次，之后自动")
_note = read(EXT, "安装说明.txt")
check("1.2.9" in _note and "解析整页" in _note,
      "安装说明写清了两条下载路和老版本只需手动刷一次")
# 扩展同步的站点清单必须覆盖后端所有 SITES：漏一个就会被 extension_info 判成「扩展旧了」
import re as _re
import login as _login
_bg_ids = set(_re.findall(r'id:\s*"([a-z0-9_]+)"', bg))
_missing = [pid for pid in _login.SITES if pid not in _bg_ids]
check(not _missing, "扩展 PLATFORMS 覆盖 login.SITES 全部站点（漏了: %s）" % _missing)
check("yuanbao.tencent.com" in bg, "扩展会同步腾讯元宝的 Cookie")
check("parent" in bg and "hy_token" in bg and "tencent.com" in bg,
      "扩展会到父域 .tencent.com 捞元宝的 hy_token / hy_user")
check("missing.push" in bg and "items, missing" in bg,
      "同步时把一项 cookie 都没有的平台也报给软件（面板能说清为什么未登录）")
check("if (IS_TOP && window.chrome" in ct,
      "vdl-collect / vdl-pagelink 只在顶层 frame 应答，不让 iframe 抢答")

log()
log("全部通过：%d 项" % ok)
