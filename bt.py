# -*- coding: utf-8 -*-
"""BT / 磁力下载：调 aria2c 的 JSON-RPC，不自己实现 BEP-3。

为什么用 aria2c 而不是 libtorrent：libtorrent 的 Python 轮子按平台各编一份，
装不上就整个软件起不来；aria2c 是单文件 exe（约 5MB），跟 ffmpeg 一样放 bin/，
坏了最多是这个功能不可用，不会连累其它下载。

一个任务起一个 aria2c 实例，用完就关：
  · 好处是任务之间不会串（同一个 daemon 共用队列，取消一个容易误伤另一个）；
  · 代价是每个 BT 任务多一个 5MB 的进程，同时下载数本来就限死，可以接受。

对外只暴露一个函数：download(url, out_dir, progress, ...) -> 路径 或 (目录, 文件列表)
"""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import sys
import time
import urllib.request

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0

MAGNET_RE = re.compile(r"^magnet:\?", re.I)
TORRENT_RE = re.compile(r"\.torrent(?:$|\?)", re.I)

# 公共 tracker：磁力只靠 DHT 经常要等很久，挂一批熟 tracker 命中率高得多
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.tracker.cl:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://opentracker.i2p.rocks:6969/announce",
    "https://tracker.tamersunion.org:443/announce",
]

# 多久没动静就认输（秒）。BT 冷门种子可能几分钟才连上节点，
# 但一动不动超过这个数基本就是死种，继续等只是让用户干耗。
STALL_SECONDS = 180.0


def is_bt(url):
    u = (url or "").strip()
    return bool(MAGNET_RE.match(u) or TORRENT_RE.search(u))


def available():
    """内置的 aria2c 在哪；没有就返回空串。"""
    try:
        import paths
        return paths.aria2c_path() or ""
    except Exception:
        return ""


# ---------------------------------------------------------------- RPC
class Rpc(object):
    """够用就行的 JSON-RPC 客户端（只用标准库，不引第三方）。"""

    def __init__(self, base, secret="", timeout=8):
        self.base = base.rstrip("/")
        self.secret = secret
        self.timeout = timeout
        self._id = 0

    def call(self, method, params=None):
        self._id += 1
        # aria2 的密钥要写成 "token:<secret>"，直接给裸密钥它会当普通参数忽略
        secret = ("token:" + self.secret) if self.secret else ""
        payload = {"jsonrpc": "2.0", "id": "vdl-%d" % self._id,
                   "method": method, "params": ([secret] if secret else []) + (params or [])}
        req = urllib.request.Request(
            self.base + "/jsonrpc",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        if "error" in d and d["error"]:
            err = d["error"]
            raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
        return d.get("result")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _free_udp_port():
    """DHT / UDP tracker 用的端口。aria2 不接受 0（要求 1024-65535），
    所以自己找一个空的给它，免得和别的 BT 客户端抢 6881。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", 0))
        p = s.getsockname()[1]
    finally:
        s.close()
    return p if p >= 1024 else 0x6881


def build_args(exe, out_dir, port, secret, proxy="", dht_port=0):
    """aria2c 的启动参数。单独拎出来是为了能测——不用真起进程。"""
    dht_port = dht_port or _free_udp_port()
    args = [
        exe,
        "--enable-rpc=true",
        "--rpc-listen-all=false",
        "--rpc-listen-port=%d" % port,
        "--rpc-secret=" + secret,
        "--rpc-allow-origin-all=false",
        "--dir=" + out_dir,
        "--continue=true",
        "--seed-time=0",              # 下完不做种，别偷偷占带宽
        "--file-allocation=none",     # 预分配会把「正在下载」卡住几十秒
        "--bt-save-metadata=true",
        "--follow-torrent=true",      # 给 http 的 .torrent 链接用
        "--dht-listen-port=%d" % dht_port,   # 随机空端口，不和别的 BT 客户端抢 6881
        "--enable-dht=true",
        "--enable-peer-exchange=true",
        "--bt-enable-lpd=false",
        "--max-connection-per-server=4",
        "--split=8",
        "--summary-interval=0",
        "--console-log-level=warn",
        "--quiet=true",
        "--auto-file-renaming=false",
        "--allow-overwrite=false",
        "--bt-tracker=" + ",".join(TRACKERS),
    ]
    if proxy:
        args.append("--all-proxy=" + proxy)
    return args


def _spawn(exe, out_dir, proxy=""):
    """起一个只为这个任务服务的 aria2c，返回 (proc, rpc)。"""
    port = _free_port()
    secret = "vdl" + os.urandom(8).hex()
    args = build_args(exe, out_dir, port, secret, proxy)
    # stderr 落到临时文件：aria2c 起不来时，那句话就是唯一线索。
    # 直接 PIPE 不读会让它写满缓冲区卡死，所以用文件而不是管道。
    log = os.path.join(tempfile.gettempdir(), "vdl_aria2_%d.log" % os.getpid())
    try:
        errf = open(log, "w+", encoding="utf-8", errors="replace")
    except OSError:
        errf = subprocess.DEVNULL
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=errf, close_fds=True)
    if IS_WIN:
        kw["creationflags"] = NO_WINDOW
    proc = subprocess.Popen(args, **kw)
    rpc = Rpc("http://127.0.0.1:%d" % port, secret)
    # 等它把端口挂上。正常 200~600ms 就够了，但企业电脑上每个新进程都会被
    # 安全软件注入 DLL + 扫一遍二进制，我们实测过偶发卡十几秒才进 main()。
    # 所以给到 25 秒，超时才算失败；失败还会自动重试一次（见 download()）。
    deadline = time.time() + 25
    last_err = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            _kill(proc)
            raise RuntimeError("BT 引擎启动失败：%s" % (_log_tail(log) or
                                                       "aria2c 退出码 %s" % proc.returncode))
        try:
            rpc.call("aria2.getVersion")
            return proc, rpc
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
            time.sleep(0.25)
    _kill(proc)
    raise RuntimeError("BT 引擎没起来（%s）" % (last_err or "aria2c 端口没响应"))


def _log_tail(path, limit=200):
    """读 aria2c 的最后一句报错。没有就返回空串。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = [x.strip() for x in f.read().splitlines() if x.strip()]
        return " ".join(lines[-2:])[:limit]
    except OSError:
        return ""


def _kill(proc):
    if not proc or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _shutdown(proc, rpc):
    try:
        rpc.call("aria2.forceShutdown")
    except Exception:
        pass
    try:
        proc.wait(timeout=3)
    except Exception:
        _kill(proc)


# ---------------------------------------------------------------- 主流程
_KEYS = ["gid", "status", "totalLength", "completedLength", "downloadSpeed",
         "connections", "numSeeders", "errorMessage", "followedBy", "files",
         "bittorrent", "seeder"]


def _mb(n):
    try:
        return float(n or 0) / 1048576.0
    except (TypeError, ValueError):
        return 0.0


def _fmt(n):
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return ("%.1f %s" % (v, unit)) if unit != "B" else ("%d B" % v)
        v /= 1024.0
    return "%.1f GB" % v


def download(url, out_dir, progress, quality="best", proxy=""):
    """下一个磁力 / 种子。返回单个文件路径，或 (目录, [{name,size}...])。"""
    exe = available()
    if not exe:
        raise RuntimeError("没找到 BT 引擎（bin/aria2c.exe），放进去就能下磁力")

    os.makedirs(out_dir, exist_ok=True)
    progress(stage="正在启动 BT 引擎…", percent=0, speed=0)
    proc, rpc = None, None
    last_err = None
    for attempt in (1, 2):
        try:
            proc, rpc = _spawn(exe, out_dir, proxy)
            break
        except Exception as e:                # noqa: BLE001 —— 启动失败就再给一次机会
            last_err = e
            if attempt == 1:
                progress(stage="BT 引擎启动慢，再试一次…", percent=0, speed=0)
                time.sleep(0.8)
    if proc is None or rpc is None:
        raise last_err or RuntimeError("BT 引擎起不来")
    gid = ""
    try:
        progress(stage="连接种子…", percent=0, speed=0)
        res = rpc.call("aria2.addUri", [[url]])
        gid = str(res or "")
        if not gid:
            raise RuntimeError("BT 引擎没接下这个链接")

        last_done = 0
        last_move = time.time()
        meta_done = False
        while True:
            st = rpc.call("aria2.tellStatus", [gid, _KEYS]) or {}
            # 磁力先下元数据，下完会给你一个新的 gid，真正的下载在那边
            followed = st.get("followedBy") or []
            if followed:
                gid = str(followed[0])
                meta_done = True
                time.sleep(0.4)
                continue

            status = str(st.get("status") or "")
            total = int(st.get("totalLength") or 0)
            done = int(st.get("completedLength") or 0)
            speed = float(st.get("downloadSpeed") or 0)
            bt = st.get("bittorrent") or {}

            if status == "error":
                msg = str(st.get("errorMessage") or "")
                raise RuntimeError(_human(msg))
            if status == "removed":
                raise RuntimeError("BT 任务被移除了")

            if total <= 0:
                # 还在找节点 / 取种子信息
                peers = bt.get("numSeeders") if isinstance(bt, dict) else None
                stage = "正在获取种子信息…" if peers in (None, "") else "已连上 %s 个种子，正在取信息…" % peers
                progress(stage=stage, percent=0, speed=0)
                if not meta_done and time.time() - last_move > STALL_SECONDS:
                    raise RuntimeError("这个种子拿不到信息，可能已经没人做种")
            else:
                pct = done * 100.0 / total
                stage = "下载中"
                if isinstance(bt, dict) and bt.get("numSeeders"):
                    stage = "下载中 · %s 个种子" % bt["numSeeders"]
                progress(stage=stage, percent=min(99.5, pct), speed=_mb(speed),
                         total=total)
                if done != last_done:
                    last_done, last_move = done, time.time()
                elif time.time() - last_move > STALL_SECONDS:
                    raise RuntimeError("下载停住了（%.0f 秒没有新数据），可能没人做种"
                                       % STALL_SECONDS)
            if status == "complete":
                break
            time.sleep(0.6)

        files = []
        st = rpc.call("aria2.tellStatus", [gid, ["files", "bittorrent"]]) or {}
        for f in st.get("files") or []:
            p = str(f.get("path") or "")
            size = int(f.get("length") or 0)
            if p and os.path.isfile(p) and size > 0:
                files.append({"path": p, "size": size})
        if not files:
            # 少数情况下 path 没回填，退一步自己去目录里挑新出现的
            files = _scan(out_dir)
        if not files:
            raise RuntimeError("种子里没有可用的文件")

        progress(stage="正在收尾…", percent=99.5, speed=0)
        if len(files) == 1:
            return files[0]["path"]
        root = os.path.commonpath([f["path"] for f in files])
        if os.path.isfile(root):
            root = os.path.dirname(root)
        return root, [{"name": os.path.relpath(f["path"], root).replace("\\", "/"),
                       "size": f["size"]} for f in files]
    finally:
        _shutdown(proc, rpc)


def _scan(out_dir):
    out = []
    for base, _dirs, names in os.walk(out_dir):
        for n in names:
            if n.lower().endswith((".part", ".aria2")):
                continue
            p = os.path.join(base, n)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            if size > 0:
                out.append({"path": p, "size": size})
    return out


def _human(msg):
    """aria2 的报错是英文短语，翻成用户能懂的一句话。"""
    m = (msg or "").lower()
    if "not a valid" in m or "bad" in m and "uri" in m:
        return "这个磁力链接格式不对，检查一下有没有被截断"
    if "timeout" in m or "timed out" in m:
        return "连不上任何节点（超时），可能没人做种或被网络拦了"
    if "no space" in m or "disk" in m:
        return "磁盘空间不够了"
    if "permission" in m or "denied" in m:
        return "写不进下载目录（权限或占用）"
    if "already" in m and "exist" in m:
        return "同名文件已经在了，先挪走或改名再下"
    return "BT 下载失败：" + (msg or "原因不明")
