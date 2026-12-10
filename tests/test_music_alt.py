# -*- coding: utf-8 -*-
"""会员曲换源的回归：认版本、认歌手、认时长、别给错版本。

场景：网易云没会员，搜到一首 VIP 歌点下载必然失败。这时候去别的平台 /
同一平台的免费版本里找一份真能下的，给一个「下这首」的按钮。

这里全用假数据，不联网：
  · 版本后缀、歌手别名、时长差多少算「不是同一版本」
  · 搜索结果的会员标记（fee=1/4 才算会员，fee=8 是免费低码率）
  · alternatives 的三条出口：其实能下 / 找到替代 / 一个都没有
  · 替代结果里不能带 kind（前端靠 kind=audio 判断直链素材，带了会走错管线）

跑法：python tests/test_music_alt.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("VDL_DATA_DIR", os.path.join(ROOT, "Temp", "test_music_alt"))

import music      # noqa: E402

OK = [0]
FAIL = []


def check(cond, name):
    if cond:
        OK[0] += 1
        print("  ok  " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name)


print("=== 1. 版本后缀 / 歌手 / 时长 ===")
check(music._norm_title("晴天 (Live)") == "晴天", "去掉 (Live) 后缀")
check(music._norm_title("稻香（钢琴版）") == "稻香", "全角括号也认")
check(music._norm_title(" 起风了 ") == "起风了", "去空白")
check(music._norm_title("孤勇者 陈奕迅") == "孤勇者陈奕迅", "空格不参与比对")

check(music._artist_hit("周杰伦", "周杰伦") is True, "同名歌手")
check(music._artist_hit("周杰伦 Jay Chou", "周杰伦") is True, "名字包含也算同一人")
check(music._artist_hit("周深", "吴青峰") is False, "不同歌手不认")
check(music._artist_hit("", "周深") is False, "歌手不明时不硬凑")

check(music._dur_ok(256, 256) is True, "时长一样")
check(music._dur_ok(256, 250) is True, "差几秒算同一个版本")
check(music._dur_ok(256, 178) is False, "差 30% 是另一个东西（改编/片段）")
check(music._dur_ok(0, 178) is True, "一边不知道就别拦")

check(music._bad_version("起风了 (伴奏)") is True, "伴奏不要")
check(music._bad_version("起风了 (DJ版)") is True, "DJ 版不要")
check(music._bad_version("起风了") is False, "正常标题放行")

print("=== 2. 搜索结果的会员标记 ===")
fake = {"result": {"songs": [
    {"id": 1, "name": "会员曲", "artists": [{"name": "某人"}], "fee": 1},
    {"id": 2, "name": "付费专辑", "artists": [{"name": "某人"}], "fee": 4},
    {"id": 3, "name": "低码率免费", "artists": [{"name": "某人"}], "fee": 8},
    {"id": 4, "name": "免费曲", "artists": [{"name": "某人"}], "fee": 0},
]}}
real_get = music._get_json
music._get_json = lambda *a, **k: fake
try:
    items = music._search_netease("x", 10)
finally:
    music._get_json = real_get
vip = {x["id"]: x["vip"] for x in items}
check(vip == {"1": True, "2": True, "3": False, "4": False},
      "fee=1/4 才算会员，fee=8 能下（实际值 %s）" % vip)

print("=== 3. alternatives 的三条出口 ===")
# 3.1 其实能下：resolve 成功就直接说 same，别乱找替代
real_resolve = music.resolve
real_search = music.search
real_meta = music.song_meta
try:
    music.resolve = lambda p, s, q="best": [{"url": "http://x/a.mp3", "br": 320000}]
    r = music.alternatives("netease", "999", "某歌", "某人")
    check(r.get("ok") and r.get("same") is True, "会员还有效时不误报（same）")

    # 3.2 找到替代：本首下不了，别的平台有一份
    music.resolve = lambda p, s, q="best": (
        [{"url": "http://x/a.mp3"}] if p == "kugou" else (_ for _ in ()).throw(RuntimeError("要会员")))
    music.search = lambda p, kw, n=20: (
        [{"platform": "kugou", "id": "good", "title": "某歌", "artist": "某人",
          "duration": 200}] if p == "kugou" else [])
    music.MUSIC_PLATFORMS = ("netease", "kugou")     # qq 也拿掉，省一次假搜索
    music.song_meta = lambda p, s: {"title": "某歌", "artist": "某人", "duration": 200}
    r = music.alternatives("netease", "999")
    hit = r.get("hit") or {}
    check(r.get("ok") is True and hit.get("id") == "good", "别的平台有就直接给（%s）" % hit.get("title"))
    check(hit.get("same_platform") is False, "标成「别的平台」")
    check("kind" not in hit, "替代结果不带 kind（带了会被当成直链素材走错管线）")

    # 3.3 一个都没有：明确说不，别返回空壳
    music.search = lambda p, kw, n=20: []
    music.resolve = lambda p, s, q="best": (_ for _ in ()).throw(RuntimeError("要会员"))
    r = music.alternatives("netease", "999")
    check(r.get("ok") is False and r.get("error"), "找不到时给一句人话（%s）" % r.get("error"))
finally:
    music.resolve = real_resolve
    music.search = real_search
    music.song_meta = real_meta
    music.MUSIC_PLATFORMS = ("netease", "qqmusic", "kugou")

print("=== 4. 接口与前端接上了 ===")
srv = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
js = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
css = open(os.path.join(ROOT, "web", "style.css"), encoding="utf-8").read()
check('"/api/music/alt"' in srv, "服务端有 /api/music/alt")
check('post("/api/music/alt"' in js, "前端会去问替代源")
check("vipAltFlow" in js and '.altgo' in js, "提示行里有能点的「下这首」")
check("s.vip" in js and ".mtag.vip" in css, "结果行标出「会员」")
check("rest.every" in js.split("视频 / 电子书结果")[1][:200],
      "视频/电子书那条分支只认非音乐，音乐条目不会被当成直链素材")
check("if meta.get(\"title\"):" in open(os.path.join(ROOT, "music.py"),
                                        encoding="utf-8").read(),
      "查不到歌名时不拿 hash 顶替（否则文件名会变成一串 hash）")

print("\n=== %d 项通过，%d 项失败 ===" % (OK[0], len(FAIL)))
for x in FAIL:
    print("  - " + x)
sys.exit(1 if FAIL else 0)
