# -*- coding: utf-8 -*-
"""自定义影视接口（空壳）的回归：认地址、拼查询、解析播放地址、探活、连续失败暂停。

不内置任何采集站，也不连真实站——起一个假的苹果 CMS 服务按真实结构回话，
协议这一层测干净。真站测试要用户自己填地址才有意义。

跑法：python tests/test_cms.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="vdl_cms_")
os.environ["VDL_DATA_DIR"] = TMP

import cms         # noqa: E402
import core        # noqa: E402
import engines     # noqa: E402
import sources     # noqa: E402

OK = [0]
FAIL = []


def check(cond, name):
    if cond:
        OK[0] += 1
        print("  ok  " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name)


print("=== 1. 地址收拾干净 ===")
check(cms.norm_base("https://a.com/api.php/provide/vod/") ==
      "https://a.com/api.php/provide/vod", "去掉末尾斜杠")
check(cms.norm_base("a.com/api.php/provide/vod") ==
      "https://a.com/api.php/provide/vod", "没写协议补 https")
check(cms.norm_base("https://a.com/api.php/provide/vod/?ac=videolist&wd=x") ==
      "https://a.com/api.php/provide/vod", "把粘进来的查询串剥掉（不然会拼成两个 ac）")
check(cms.norm_base("") == "", "空地址还是空")
su = cms.search_url("https://a.com/api.php/provide/vod/", "三体")
check("ac=videolist" in su and "wd=%E4%B8%89%E4%BD%93" in su, "搜索地址带 ac + 编码后的关键词")
check("pg=1" in su, "带页码")
check("ac=videolist" in cms.detail_url("https://a.com/", "123")
      and "ids=123" in cms.detail_url("https://a.com/", "123"), "详情地址带 ids")

print("=== 2. 播放地址解析 ===")
name, link = cms.pick_playable("第01集$https://v.iqiyi.com/a.m3u8#第02集$https://v.iqiyi.com/b.m3u8")
check(link == "https://v.iqiyi.com/a.m3u8", "多集取第一集")
check(name == "第01集", "集名一起带出来")
name2, link2 = cms.pick_playable("HD$https://cdn.x.com/movie.mp4$$$超清$https://cdn.x.com/hd.mp4")
check(link2 == "https://cdn.x.com/movie.mp4", "多线路只取第一条线路")
check(cms.pick_playable("") == ("", ""), "空字段不炸")
check(cms.pick_playable("第01集$//cdn.x.com/a.m3u8")[1] == "https://cdn.x.com/a.m3u8",
      "// 开头补 https")
check(len(cms.episodes("第01集$https://a/1.m3u8#第02集$https://a/2.m3u8")) == 2,
      "集数能列出来")


# ---------------------------------------------------------------- 假 CMS 站
class FakeCMS(object):
    def __init__(self):
        self.mode = "ok"          # ok / fail / badjson / noplay
        self.hits = 0

    def handle(self, query):
        self.hits += 1
        if self.mode == "fail":
            raise RuntimeError("boom")
        if self.mode == "badjson":
            return "not json at all"
        q = parse_qs(query)
        if q.get("ids"):
            vid = q["ids"][0]
            play = ("第01集$https://cdn.demo/1.m3u8#第02集$https://cdn.demo/2.m3u8"
                    if self.mode != "noplay" else "")
            return json.dumps({"code": 1, "msg": "数据列表", "list": [
                {"vod_id": int(vid), "vod_name": "演示片", "vod_pic": "https://img/x.jpg",
                 "vod_year": "2024", "vod_area": "大陆", "type_name": "动作片",
                 "vod_remarks": "HD", "vod_play_url": play}]}, ensure_ascii=False)
        kw = (q.get("wd") or [""])[0]
        rows = []
        for i in range(3):
            rows.append({"vod_id": 100 + i, "vod_name": "%s 第%d部" % (kw, i + 1),
                         "vod_pic": "https://img/%d.jpg" % i, "vod_year": "2023",
                         "vod_area": "大陆", "type_name": "剧情片",
                         "vod_remarks": "HD", "vod_actor": "某演员",
                         "vod_play_url": ""})
        # 第一条故意带上播放地址：真实站里两种都有
        rows[0]["vod_play_url"] = "正片$https://cdn.demo/direct.mp4"
        return json.dumps({"code": 1, "msg": "数据列表", "page": 1,
                           "total": 3, "list": rows}, ensure_ascii=False)


FAKE = FakeCMS()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):                                   # noqa: N802
        sp = urlsplit(self.path)
        try:
            body = FAKE.handle(sp.query)
            code = 200
        except Exception:
            body, code = "{}", 500
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d/api.php/provide/vod/" % srv.server_address[1]
print("  假接口:", BASE)

SRC = {"id": "cms_demo", "name": "演示接口", "url": BASE, "fields": {}, "off": False}

print("=== 3. 搜索 ===")
rows = cms.search(SRC, "三体", 10)
check(len(rows) == 3, "三条结果（实际 %d）" % len(rows))
first = rows[0]
check(first["title"] == "三体 第1部", "标题按 vod_name")
check(first["url"] == "https://cdn.demo/direct.mp4", "带了播放地址就直接用它")
check("2023" in first["desc"] and "大陆" in first["desc"], "简介里拼了年份和地区")
check(first["platform"] == "cms" and first["source_name"] == "演示接口", "平台与来源标好")
second = rows[1]
check("ac=videolist" in second["url"] and "ids=101" in second["url"],
      "没带地址的走详情接口，下载时再解析")
check(all(r["cover"].startswith("https://img/") for r in rows), "封面透传")

print("=== 4. 详情 → 播放地址 ===")
info = cms.resolve(second["url"])
check(info.get("url") == "https://cdn.demo/1.m3u8", "解析出第一集地址")
check(info.get("ep") == "第01集", "带出集名")
check(len(info.get("episodes") or []) == 2, "集数列表也对")
check(cms.resolve("https://a.com/x.mp4") == {}, "不是接口地址就返回空（交给下一个引擎）")

print("=== 5. 探活 ===")
r = cms.probe(BASE, sid="cms_demo")
check(r["ok"] is True and r["count"] == 3, "探活成功，回条数 %s" % r.get("count"))
check(isinstance(r["ms"], int) and r["ms"] >= 0, "回耗时")
FAKE.mode = "badjson"
r2 = cms.probe(BASE, sid="cms_demo")
check(r2["ok"] is False and "JSON" in r2["error"], "不是 JSON 时给明确提示（%s）" % r2["error"][:30])
FAKE.mode = "fail"
r3 = cms.probe(BASE, sid="")
check(r3["ok"] is False, "接口挂了要报失败")
FAKE.mode = "ok"

print("=== 5b. 报错文案要是人话（别把 urlopen 的壳甩给用户） ===")
CASES = [
    ("<urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。>", "没有服务在听"),
    ("<urlopen error timed out>", "超时"),
    ("<urlopen error [Errno 11001] getaddrinfo failed>", "域名解析"),
    ("HTTP Error 404: Not Found", "404"),
    ("HTTP Error 403: Forbidden", "403"),
    ("<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED]>", "证书"),
]
for raw, want in CASES:
    got = cms._human(raw)
    check(want in got, "%s → %s" % (want, got))
    check("<" not in got and ">" not in got and "urlopen" not in got,
          "不留尖括号和 urlopen（%s）" % got)

print("=== 6. 连续失败会自动暂停 ===")
cms.clear_stats("cms_probe")
for i in range(3):
    try:
        cms.search({"id": "cms_probe", "name": "坏的", "url": "http://127.0.0.1:1/none/",
                    "fields": {}}, "x", 5)
    except Exception:
        pass
st = cms.status_of("cms_probe")
check(st["fail"] >= 3, "连续失败计数到 3（实际 %d）" % st["fail"])
check(st["cooling"] > 0, "开始冷却（还要 %d 秒）" % st["cooling"])
try:
    cms.search({"id": "cms_probe", "name": "坏的", "url": BASE, "fields": {}}, "x", 5)
    check(False, "冷却期内不该再去打接口")
except RuntimeError as e:
    check("暂停" in str(e), "冷却期内直接说在暂停（%s）" % str(e)[:24])
cms.clear_stats("cms_probe")
check(cms.status_of("cms_probe")["cooling"] == 0, "手动清掉后立刻可用")

print("=== 7. 接进现有搜索与下载链路 ===")
cfg = {"custom_sources": [{"name": "演示接口", "url": BASE, "type": "cms"}]}
ui = cms.to_ui(cfg)
check(len(ui) == 1 and ui[0]["name"] == "演示接口", "配置里能挑出影视接口")
srcs = sources.custom_sources(cfg)
cms_srcs = [s for s in srcs if s.get("cms")]
check(len(cms_srcs) == 1, "sources 列表里出现它")
check(cms_srcs and cms_srcs[0]["kind"] == "video", "算作视频源")
check(cms_srcs and sources.run_source(cms_srcs[0], "三体", 5)[0]["platform"] == "cms",
      "run_source 路由到 cms 解析器")
check(sources.custom_sources({"custom_sources": [
    {"name": "普通接口", "url": "https://a.com/s?q={q}", "id": "x", "type": "json"}]})[0]["id"].startswith("c_"),
      "老的通用 JSON 接口没被改坏")
pid, pname, level = core.detect_platform(second["url"])
check(pid == "cms" and level == "full", "卡片地址被认成影视接口（%s / %s）" % (pid, level))
chain = engines.chain_for("cms")
check([e.name for e in chain] == ["cms", "hls"], "引擎链：接口 → 直链/HLS")
check(core.classify(second["url"])[3] == "", "分类不拦它")

# 整条下载链：详情地址 → 播放地址 → 交给 hls（这里只验前半段，hls 有它自己的测试）
fake_hls = {"called": []}
real = None
try:
    import hls
    real = hls.download
    hls.download = lambda url, out, progress, quality="best", proxy="": (
        fake_hls["called"].append(url) or os.path.join(out, "x.mp4"))
    out = os.path.join(TMP, "dl")
    os.makedirs(out, exist_ok=True)
    t = type("T", (), {"url": second["url"], "platform": "cms", "title": "",
                       "thumb": "", "kind": "video"})()
    res = engines.chain_for("cms")[0].fn(t, out, lambda **kw: None,
                                         {"quality": "best", "proxy": "", "cookies": None})
    check(fake_hls["called"] == ["https://cdn.demo/1.m3u8"], "下载时用解析出来的 m3u8")
    check(t.title == "演示片", "片名回填到任务上，文件名不会变成一串数字")
finally:
    if real:
        import hls
        hls.download = real

# ---------- 面板本身：别把说明铺成两行，也别让「怎么获取」无处可点 ----------
html = open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8").read()
css = open(os.path.join(ROOT, "web", "style.css"), encoding="utf-8").read()
js = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
check('id="cmsHelp"' in html and 'id="cmsHelpBox"' in html, "面板里有「怎么获取」入口和它的说明块")
check(html.count("软件不带片源") == 1, "摘要只有一句，不再铺两行长说明")
help_block = html.split('id="cmsHelpBox"')[1][:900]
check("api.php/provide/vod/" in help_block, "说明里给了接口长什么样的例子")
check(".cms-help[hidden] { display: none; }" in css, "说明块隐藏时不会因为 display:grid 漏出来")
code_rule = css.split(".cms-help-row code {")[1].split("}")[0]
check("justify-self: start" in code_rule, "代码块只包住地址，不拉成整行")
check('$("#cmsHelp")' in js and '$("#cmsHelpBox")' in js, "按钮和说明块都在脚本里绑上了")
check('<br>' not in js.split("cms-empty")[1].split("return;")[0], "空列表提示不靠 <br> 硬折行")

srv.shutdown()
shutil.rmtree(TMP, ignore_errors=True)
print("\n=== %d 项通过，%d 项失败 ===" % (OK[0], len(FAIL)))
for x in FAIL:
    print("  - " + x)
sys.exit(1 if FAIL else 0)
