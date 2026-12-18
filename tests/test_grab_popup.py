# -*- coding: utf-8 -*-
"""弹窗改版（1.2.5）真浏览器测试：
  · content.js 盘点页面里的 video/audio/img/背景图（小图不收）；
  · popup 分类、预览、下载按钮消息、版本显示。

    "/d/Desktop/音视频下载器/程序/runtime/python.exe" tests/test_grab_popup.py
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "browser-extension")
EXE = r"C:/Program Files/Google/Chrome/Application/chrome.exe"
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8cfc0f01f00050001ff9dd89d0000000049454e44ae426082")


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>测试页</title></head><body>
<video src="https://cdn.example.com/v.mp4" poster="/p.jpg" width="640" height="360"></video>
<audio src="song.mp3"></audio>
<img src="https://cdn.example.com/pic.jpg" width="400" height="300">
<img src="https://cdn.example.com/tiny.png" width="8" height="8">
<img data-src="https://cdn.example.com/lazy.jpg" width="120" height="90">
<div style="width:200px;height:150px;background-image:url('https://cdn.example.com/bg.jpg')"></div>
<script>
window.__vdlCollect = null;
window.chrome = { runtime: { onMessage: { addListener: function (fn) { window.__vdlCollect = fn; } } } };
</script></body></html>"""

POPUP_MOCK = """
window.__sent = [];
window.__items = %s;
Object.defineProperty(window, 'chrome', {configurable: true, writable: true, value: {
  runtime: {
    getManifest: () => ({version: '1.2.10'}),
    sendMessage: (msg) => {
      window.__sent.push(msg);
      if (msg && msg.type === 'listall') {
        return Promise.resolve({ok: true, page: 'https://example.com/p', title: '测试页', items: window.__items});
      }
      if (msg && msg.type === 'sync') return Promise.resolve({ok: true, msg: '同步完成'});
      return Promise.resolve({ok: true, tip: msg && msg.type === 'dlmedia' ? '已开始下载' : '已加入下载'});
    }
  },
  storage: { local: {
    get: async () => ({auto: true, lastSync: Date.now() - 60000}),
    set: async () => {}
  } }
} });
"""

ITEMS = [
    {"type": "video", "url": "https://cdn.example.com/v/clip.mp4", "poster": "",
     "width": 1280, "height": 720, "duration": 12.4, "label": ""},
    {"type": "image", "url": "https://cdn.example.com/i/1.jpg", "poster": "",
     "width": 800, "height": 600, "duration": 0, "label": "正文大图"},
    {"type": "image", "url": "https://cdn.example.com/i/2.png", "poster": "",
     "width": 300, "height": 200, "duration": 0, "label": ""},
    {"type": "audio", "url": "https://cdn.example.com/a/song.mp3", "poster": "",
     "width": 0, "height": 0, "duration": 65, "label": "一首歌"},
]


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=EXE, headless=True)

        # ---------- 1) content.js 盘点页面媒体 ----------
        pg = b.new_page(viewport={"width": 900, "height": 700})
        def _route(r):
            u = r.request.url
            if u == "https://example.com/p":
                return r.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGE)
            if u.endswith("bg.jpg"):
                return r.fulfill(status=200, content_type="image/png", body=PNG_1X1)
            # 其余图片/媒体故意 404：让 naturalWidth 为 0，尺寸走 width/height 属性（贴近未加载完的图）
            return r.fulfill(status=404, content_type="text/plain", body="")
        pg.route("**/*", _route)
        pg.goto("https://example.com/p", wait_until="load")
        pg.add_script_tag(content=read(os.path.join(EXT, "content.js")))
        pg.wait_for_timeout(200)
        res = pg.evaluate("""() => new Promise((resolve) => {
            window.__vdlCollect({type: 'vdl-collect'}, {}, resolve);
        })""")
        assert res and res.get("ok"), res
        items = res["items"]
        kinds = [x["type"] for x in items]
        assert kinds.count("video") == 1 and kinds.count("audio") == 1, kinds
        urls = [x["url"] for x in items]
        assert any("pic.jpg" in u for u in urls), urls
        assert any("lazy.jpg" in u for u in urls), "data-src 懒加载图没收: %r" % urls
        assert any("bg.jpg" in u for u in urls), "背景图没收: %r" % urls
        assert any("song.mp3" in u for u in urls), urls
        assert not any("tiny.png" in u for u in urls), "8px 小图不该收: %r" % urls
        v = [x for x in items if x["type"] == "video"][0]
        assert v["poster"] == "https://example.com/p.jpg", v
        assert v["width"] == 640 and v["height"] == 360, v
        print("  OK content.js 盘点到视频/音频/图片/懒加载/背景图，小图已过滤:", len(items), "条")

        # ---------- 2) popup 列表 / 筛选 / 预览 / 下载 ----------
        pg2 = b.new_page(viewport={"width": 420, "height": 700})
        raw = read(os.path.join(EXT, "popup.html"))
        mock_js = POPUP_MOCK % json.dumps(ITEMS, ensure_ascii=False)
        popup_js = read(os.path.join(EXT, "popup.js"))
        doc = raw.replace('<script src="popup.js"></script>',
                          '<script>%s</script><script>%s</script>' % (mock_js, popup_js))
        pg2.on("pageerror", lambda e: print("  POPUP PAGEERROR:", e))

        def _popup_route(r):
            u = r.request.url
            if u == "https://example.com/popup":
                return r.fulfill(status=200, content_type="text/html; charset=utf-8", body=doc)
            if u.startswith("https://cdn.example.com/"):
                return r.fulfill(status=200, content_type="image/png", body=PNG_1X1)
            return r.fulfill(status=404, content_type="text/plain", body="")

        pg2.route("**/*", _popup_route)
        pg2.goto("https://example.com/popup", wait_until="load")
        pg2.wait_for_timeout(500)

        cards = pg2.locator("#mediaList .card")
        assert cards.count() == 4, "应渲染 4 张卡片: %d" % cards.count()
        assert pg2.locator("#ver").inner_text() == "v1.2.10", pg2.locator("#ver").inner_text()
        assert pg2.locator("#c-all").inner_text() == "4"
        assert pg2.locator("#c-video").inner_text() == "1"
        assert pg2.locator("#c-image").inner_text() == "2"
        assert pg2.locator("#c-audio").inner_text() == "1"
        print("  OK 弹窗列出 4 项，分类计数正确，版本 v1.2.10")

        pg2.locator('.tab[data-f="image"]').click()
        pg2.wait_for_timeout(150)
        assert pg2.locator("#mediaList .card").count() == 2, "图片筛选数量不对"
        # 点图片卡片 → 预览层出现，点外面关闭
        pg2.locator("#mediaList .card").first.click()
        pg2.wait_for_timeout(250)
        assert pg2.locator("#pv.on").count() == 1, "预览层没弹出来"
        assert pg2.locator("#pvBody img").count() == 1, "图片预览里没有 img"
        assert "正文大图" in pg2.locator("#pvTitle").inner_text()
        pg2.keyboard.press("Escape")
        pg2.wait_for_timeout(150)
        assert pg2.locator("#pv.on").count() == 0, "Esc 没关掉预览"
        print("  OK 点卡片弹预览，Esc 关闭")

        # 图片列表里点下载 → dlmedia
        pg2.locator("#mediaList .dl").first.click()
        pg2.wait_for_timeout(300)
        sent = pg2.evaluate("() => window.__sent.map(x => x.type)")
        assert "dlmedia" in sent, sent
        assert pg2.locator("#out").inner_text() == "已开始下载", pg2.locator("#out").inner_text()

        # 视频列表里点下载 → graburl；点解析整页 → parsepage；同步 → sync
        pg2.locator('.tab[data-f="video"]').click()
        pg2.wait_for_timeout(150)
        pg2.locator("#mediaList .dl").first.click()
        pg2.wait_for_timeout(300)
        pg2.locator("#parse").click()
        pg2.wait_for_timeout(300)
        pg2.locator("#sync").click()
        pg2.wait_for_timeout(300)
        sent = pg2.evaluate("() => window.__sent.map(x => x.type)")
        for t in ("graburl", "parsepage", "sync"):
            assert t in sent, "缺 %s：%r" % (t, sent)
        g = pg2.evaluate("() => window.__sent.filter(x => x.type === 'graburl').slice(-1)[0]")
        assert g["url"].endswith("clip.mp4") and g["referer"] == "https://example.com/p", g
        print("  OK 视频下载走 graburl、图片走 dlmedia，解析整页与同步按钮正常")

        # 视频预览（mp4 直接播）
        pg2.locator("#mediaList .card").first.click()
        pg2.wait_for_timeout(200)
        assert pg2.locator("#pvBody video").count() == 1, "mp4 预览没放 video 元素"
        pg2.locator("#pvClose").click()
        pg2.wait_for_timeout(100)
        assert pg2.locator("#pv.on").count() == 0
        print("  OK 视频卡片预览播放器正常、关闭按钮正常")

        b.close()

    print("全部通过：弹窗改版 6 项")


if __name__ == "__main__":
    main()
