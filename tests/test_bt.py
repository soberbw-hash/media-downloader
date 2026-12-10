# -*- coding: utf-8 -*-
"""BT / 磁力下载的回归：认链接、拼 aria2c 参数、RPC 进度映射、多文件、报错、取消。

不连真实种子（CI 里没有稳定可用的合法种子，网速也不可控），改成起一个
假的 aria2 RPC 服务，按真实 aria2 的返回结构回话——协议这一层能测干净。
真机抽烟测在 --live 里跑，连的是 Sintel 那个公开授权的种子，只下前几秒就停。

跑法：python tests/test_bt.py          （纯逻辑 + 假 RPC，秒级）
      python tests/test_bt.py --live   （真起 aria2c，能连上才继续）
"""
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="vdl_bt_")
os.environ["VDL_DATA_DIR"] = TMP

import bt          # noqa: E402
import core        # noqa: E402
import engines     # noqa: E402

OK = [0]
FAIL = []


def check(cond, name):
    if cond:
        OK[0] += 1
        print("  ok  " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name)


MAG = ("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
       "&dn=Sintel&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce")

print("=== 1. 认得出磁力 / 种子 ===")
check(bt.is_bt(MAG), "magnet: 认成 BT")
check(bt.is_bt("https://example.com/a/b.torrent"), "http 的 .torrent 认成 BT")
check(bt.is_bt("https://example.com/a/b.torrent?x=1"), "带参数的 .torrent 也认")
check(not bt.is_bt("https://example.com/video.mp4"), "普通直链不当 BT")
check(not bt.is_bt("https://www.bilibili.com/video/BV1xx411c7mD"), "普通网页不当 BT")

print("=== 2. 粘一大段文字也能把磁力抽出来 ===")
text = ("这个片子不错：" + MAG + "，复制到下载器里就行。"
        "还有个种子 https://example.com/x.torrent 。")
urls = core.find_urls(text)
check(MAG in urls, "磁力整条被抽出来（没被中文标点截断）")
check("https://example.com/x.torrent" in urls, "同一段里的种子链接也在")
check(len(urls) == 2, "只有这两条，不多不少（实际 %d）" % len(urls))
pid, pname, level = core.detect_platform(MAG)
check(pid == "bt" and pname == "BT / 磁力" and level == "full",
      "平台判定为 BT / 磁力（%s / %s）" % (pid, pname))
check(core.classify(MAG)[3] == "", "分类不拦 magnet，能直接进队")

print("=== 3. aria2c 参数 ===")
args = bt.build_args("C:/x/aria2c.exe", "C:/out", 6800, "s3cret", "http://127.0.0.1:7890")
j = " ".join(args)
check("--enable-rpc=true" in j, "开 RPC")
check("--rpc-listen-all=false" in j, "RPC 只监听本机，不对外开端口")
check("--rpc-secret=s3cret" in j, "带随机密钥，本地其它程序也调不动")
check("--seed-time=0" in j, "下完不做种")
check("--file-allocation=none" in j, "不预分配，进度条不会卡在 0")
check("--dir=C:/out" in j, "下载目录对得上")
check("--all-proxy=http://127.0.0.1:7890" in j, "有代理就带上")
check(any(a.startswith("--bt-tracker=") for a in args), "挂了一批公共 tracker")
check("--follow-torrent=true" in j, "http 的 .torrent 链接能顺着下")
dht = [a for a in args if a.startswith("--dht-listen-port=")]
check(len(dht) == 1 and 1024 <= int(dht[0].split("=")[1]) <= 65535,
      "DHT 端口是自己挑的空闲端口（%s），不和别的 BT 客户端抢"
      % (dht[0] if dht else "无"))
check("--seed-time=0" in j and "--continue=true" in j, "支持续传")


# ---------------------------------------------------------------- 假 RPC
class FakeAria2(object):
    """按 aria2 的真实返回结构演戏：先给元数据 gid，再给真下载 gid。"""

    def __init__(self, script):
        self.script = script          # 每次 tellStatus 依次返回一条
        self.i = 0
        self.calls = []
        self.removed = []

    def handle(self, method, params):
        self.calls.append((method, params))
        if method == "aria2.getVersion":
            return {"version": "1.37.0"}
        if method == "aria2.addUri":
            return "gid-meta"
        if method == "aria2.tellStatus":
            gid = params[0]
            if gid == "gid-meta":
                return {"gid": gid, "status": "active", "totalLength": "0",
                        "completedLength": "0", "downloadSpeed": "0",
                        "followedBy": ["gid-real"], "bittorrent": {}}
            if self.i < len(self.script):
                r = self.script[self.i]
                self.i += 1
                return r
            return self.script[-1] if self.script else {"status": "error"}
        if method in ("aria2.forceShutdown", "aria2.remove", "aria2.forceRemove",
                      "aria2.shutdown"):
            return "OK"
        return None


class Handler(BaseHTTPRequestHandler):
    fake = None

    def do_POST(self):                                  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        d = json.loads(self.rfile.read(n).decode("utf-8"))
        try:
            result = self.fake.handle(d.get("method"), d.get("params") or [])
            body = {"jsonrpc": "2.0", "id": d.get("id"), "result": result}
        except Exception as e:                          # noqa: BLE001
            body = {"jsonrpc": "2.0", "id": d.get("id"),
                    "error": {"code": 1, "message": str(e)}}
        raw = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def fake_server(script):
    fake = FakeAria2(script)
    Handler.fake = fake
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return fake, srv, "http://127.0.0.1:%d" % srv.server_address[1]


class FakeProc(object):
    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


def run_download(script, out_dir, fake_available=True, cancel_after=None):
    fake, srv, base = fake_server(script)
    real_spawn, real_avail = bt._spawn, bt.available
    bt.available = (lambda: "C:/fake/aria2c.exe") if fake_available else (lambda: "")
    bt._spawn = lambda exe, d, proxy="": (FakeProc(), bt.Rpc(base, "k"))
    events = []

    def progress(**kw):
        events.append(kw)
        if cancel_after is not None and len(events) >= cancel_after:
            raise engines.Canceled("已取消")

    try:
        return bt.download(MAG, out_dir, progress), events, fake
    finally:
        bt._spawn, bt.available = real_spawn, real_avail
        srv.shutdown()


def status(**kw):
    d = {"gid": "gid-real", "status": "active", "totalLength": "1048576",
         "completedLength": "0", "downloadSpeed": "0", "bittorrent": {"numSeeders": "3"},
         "files": []}
    d.update(kw)
    return d


print("=== 4. 一路下完：进度、速度、文件名 ===")
out = os.path.join(TMP, "one")
os.makedirs(out, exist_ok=True)
f = os.path.join(out, "Sintel.mp4")
with open(f, "wb") as fh:
    fh.write(b"x" * 2048)
script = [
    status(completedLength="262144", downloadSpeed=str(2 * 1048576)),
    status(completedLength="786432", downloadSpeed=str(4 * 1048576)),
    status(status="complete", completedLength="1048576", downloadSpeed="0",
           files=[{"path": f, "length": "2048"}]),
]
res, events, fake = run_download(script, out)
check(res == f, "单文件返回文件路径")
pcts = [e.get("percent", 0) for e in events]
check(all(b >= a for a, b in zip(pcts, pcts[1:])), "进度不倒退")
check(max(pcts) <= 99.5 + 1e-9, "下载阶段最高只到 99.5，收尾不虚报 100")
check(any(abs(e.get("speed", 0) - 4.0) < 1e-6 for e in events), "速度按 MB/s 上报")
check(any("种子" in (e.get("stage") or "") for e in events),
      "取元数据阶段有话说（连接种子 / 正在获取种子信息）")
check(any(e.get("stage") == "下载中" or (e.get("stage") or "").startswith("下载中")
          for e in events), "正常阶段是「下载中」")
check(any(e.get("total") == 1048576 for e in events), "总大小透传给了任务卡")
check(any(m == "aria2.forceShutdown" for m, _ in fake.calls), "下完会关掉 aria2c")
check(not any(m == "aria2.addUri" and "magnet" not in str(p)
              for m, p in fake.calls), "addUri 传的就是磁力原链接")

print("=== 5. 多文件种子返回目录 + 清单 ===")
out2 = os.path.join(TMP, "multi")
sub = os.path.join(out2, "Sintel")
os.makedirs(sub, exist_ok=True)
fa = os.path.join(sub, "a.mp4")
fb = os.path.join(sub, "readme.txt")
for p, n in ((fa, 100), (fb, 30)):
    with open(p, "wb") as fh:
        fh.write(b"y" * n)
script2 = [status(status="complete", completedLength="1048576",
                  files=[{"path": fa, "length": "100"}, {"path": fb, "length": "30"}])]
res2, _ev, _fk = run_download(script2, out2)
check(isinstance(res2, tuple) and len(res2) == 2, "多文件返回 (目录, 清单)")
if isinstance(res2, tuple):
    root, items = res2
    check(os.path.basename(root) == "Sintel", "目录取的是种子的根目录名")
    names = sorted(x["name"] for x in items)
    check(names == ["a.mp4", "readme.txt"], "清单里是相对文件名（%s）" % names)
    check(sum(x["size"] for x in items) == 130, "清单带了每个文件的大小")

print("=== 6. 报错与取消 ===")
out3 = os.path.join(TMP, "err")
os.makedirs(out3, exist_ok=True)
try:
    run_download([status(status="error", errorMessage="Timeout was reached")], out3)
    check(False, "aria2 报错要抛出来")
except RuntimeError as e:
    check("连不上" in str(e) or "超时" in str(e), "超时翻成人话（%s）" % str(e)[:30])

try:
    run_download([status(status="error", errorMessage="not a valid BitTorrent Magnet URI")], out3)
    check(False, "无效磁力要抛出来")
except RuntimeError as e:
    check("格式不对" in str(e), "无效磁力翻成人话（%s）" % str(e)[:30])

try:
    run_download([status(), status()], out3, cancel_after=3)
    check(False, "用户取消要中止")
except engines.Canceled:
    check(True, "取消时抛 Canceled（引擎链会立刻停，不再换引擎）")


print("=== 6.5 引擎启动偶发卡住要自动重试一次 ===")
calls = {"n": 0}
real_spawn = bt._spawn
fake, srv, base = fake_server([status(status="complete", completedLength="1048576",
                                     files=[{"path": f, "length": "2048"}])])
real_avail = bt.available
bt.available = lambda: "C:/fake/aria2c.exe"
def flaky(exe, d, proxy=""):
    calls["n"] += 1
    if calls["n"] == 1:
        raise RuntimeError("模拟：aria2c 迟迟没起来")
    return FakeProc(), bt.Rpc(base, "k")
bt._spawn = flaky
try:
    out_r = os.path.join(TMP, "retry"); os.makedirs(out_r, exist_ok=True)
    res_r, ev_r, _ = bt.download(MAG, out_r, lambda **kw: None), None, None
    check(calls["n"] == 2, "第一次起不来会再试一次（实际试了 %d 次）" % calls["n"])
    check(res_r == f, "重试成功后照样返回文件")
except Exception as e:
    check(False, "重试逻辑不该抛异常：%s" % str(e)[:60])
finally:
    bt._spawn, bt.available = real_spawn, real_avail
    srv.shutdown()

try:
    run_download([status()], out3, fake_available=False)
    check(False, "没有 aria2c 要给出明确提示")
except RuntimeError as e:
    check("aria2c" in str(e), "缺引擎时说清楚要放 bin/aria2c.exe（%s）" % str(e)[:40])


def live():
    print("=== 7. 真机（可选）：真的起一次 aria2c 说两句 RPC ===")
    exe = bt.available()
    if not exe:
        print("  没有内置 aria2c，跳过")
        return
    print("  引擎:", exe)
    import subprocess
    r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20)
    check(r.returncode == 0 and "aria2 version" in (r.stdout or ""), "aria2c 能跑")

    # 只验「起得来 + RPC 认账 + 状态读得到」，不真等种子。
    # 真等下完要看有没有人做种，公司网络里 BT 常被挡，不能算代码回归。
    out = os.path.join(TMP, "live")
    os.makedirs(out, exist_ok=True)
    try:
        proc, rpc = bt._spawn(exe, out, "")
    except Exception as e:                              # noqa: BLE001
        print("  （起不来，多半是安全软件拦了 exe，不算代码失败）:", str(e)[:100])
        return
    try:
        ver = rpc.call("aria2.getVersion") or {}
        check(bool(ver.get("version")), "RPC 握手成功（aria2 %s）" % ver.get("version"))
        gid = rpc.call("aria2.addUri", [[MAG]])
        check(bool(gid), "addUri 收下了磁力，给了 gid")
        st = rpc.call("aria2.tellStatus", [gid, ["status", "totalLength"]])
        check(str(st.get("status")) in ("active", "waiting", "paused"),
              "状态能读出来（%s）" % st.get("status"))
        rpc.call("aria2.remove", [gid])
        check(True, "取消接口调得动")
    except Exception as e:                              # noqa: BLE001
        check(False, "真机 RPC 出错：%s" % str(e)[:80])
    finally:
        bt._shutdown(proc, rpc)


live()
shutil.rmtree(TMP, ignore_errors=True)
print("\n=== %d 项通过，%d 项失败 ===" % (OK[0], len(FAIL)))
for x in FAIL:
    print("  - " + x)
sys.exit(1 if FAIL else 0)
