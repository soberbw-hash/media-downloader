# -*- coding: utf-8 -*-
"""推荐页/精选页多视频瀑布流：小圆钮跟随鼠标所在卡片、不闪烁、点得动，并投递单条作品链接。

需要 playwright + 本机 Chrome：
    "/d/Desktop/音视频下载器/程序/runtime/python.exe" tests/test_grab_grid.py
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CT = open(os.path.join(ROOT, "browser-extension", "content.js"), encoding="utf-8").read()
EXE = r"C:/Program Files/Google/Chrome/Application/chrome.exe"

MOCK = """<script>
window.__msgs = [];
window.chrome = {
  runtime: { sendMessage: function (m, cb) {
    window.__msgs.push(m);
    setTimeout(function () { cb({ok: true, tip: '已交软件解析'}); }, 0);
  } },
  storage: { local: {
    get: function (k, cb) { cb({}); },
    set: function (o, cb) { if (cb) cb(); }
  } }
};
</script>"""

GRID = """<!doctype html><html><head><meta charset="utf-8"><title>抖音精选电脑版</title><style>
body{margin:0;background:#161823;font-family:sans-serif}
ul{list-style:none;margin:0;padding:0}
.card{position:absolute;background:#222}
.card video{display:block;width:100%;height:100%;background:#000}
</style></head><body>
<ul>
  <li class="card" id="c1" style="left:40px;top:50px;width:400px;height:260px">
    <a href="https://www.douyin.com/video/7715041363360228701">
      <video></video>
    </a>
  </li>
  <li class="card" id="c2" style="left:520px;top:50px;width:300px;height:200px">
    <a href="https://www.douyin.com/video/7715041363360228702">
      <video></video>
    </a>
  </li>
</ul>
__MOCK__
</body></html>"""

DATA_ATTR = """<!doctype html><html><head><meta charset="utf-8"><title>抖音推荐</title><style>
body{margin:0;background:#161823}
video{display:block;width:360px;height:220px;background:#000}
</style></head><body>
<div data-e2e="feed-active-video" data-e2e-vid="7715041363360228799">
  <video></video>
</div>
__MOCK__
</body></html>"""


def box_of(pg):
    b = pg.locator('[data-vdl="grab"] .g').bounding_box()
    assert b, "小圆钮没出来"
    return b


def near(a, b, tol=4):
    return abs(a - b) <= tol


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=EXE, headless=True)

        # ---------- 1) 卡片网格：初始落在最大的卡上 ----------
        pg = b.new_page(viewport={"width": 1100, "height": 700})
        page = GRID.replace("__MOCK__", MOCK)
        pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=page)
                 if r.request.url.startswith("https://www.douyin.com/jingxuan") else r.fulfill(status=404, body=""))
        pg.goto("https://www.douyin.com/jingxuan", wait_until="load")
        pg.add_script_tag(content=CT)
        pg.wait_for_timeout(350)
        b0 = box_of(pg)
        assert near(b0["x"], 388) and near(b0["y"], 202), "初始没贴在最大视频右下角: %r" % (b0,)
        print("  OK 初始贴在最大的视频卡右下角:", {k: round(b0[k]) for k in ("x", "y")})

        # ---------- 2) 鼠标移到第二张卡：按钮跟过去 ----------
        pg.mouse.move(520 + 150, 50 + 100)
        pg.mouse.move(530 + 150, 50 + 100)   # 真实移动会带一点抖动
        pg.wait_for_timeout(500)
        b1 = box_of(pg)
        assert near(b1["x"], 768) and near(b1["y"], 142), "鼠标悬停的卡没接管小圆钮: %r" % (b1,)
        print("  OK 鼠标停在哪张卡，按钮就贴到哪张卡:", {k: round(b1[k]) for k in ("x", "y")})

        # ---------- 3) 页面不停重排 + 别的卡变大：按钮不闪不跳 ----------
        pg.evaluate("""() => {
          let n = 0;
          window.__churn = setInterval(() => {
            const c1 = document.getElementById('c1');
            // 模拟抖音悬停缩放/回流：另一张卡一会儿大一会儿小
            c1.style.width = (n % 2 ? 420 : 400) + 'px';
            c1.style.height = (n % 2 ? 280 : 260) + 'px';
            const d = document.createElement('i');
            d.style.display = 'none';
            document.body.appendChild(d);
            if (++n > 40) d.remove();
          }, 110);
        }""")
        seen = []
        for _ in range(10):
            pg.wait_for_timeout(110)
            bb = box_of(pg)
            seen.append((round(bb["x"]), round(bb["y"])))
        pg.evaluate("() => clearInterval(window.__churn)")
        assert all(s == seen[0] for s in seen), "按钮在重排中来回跳了: %r" % (seen,)
        assert near(seen[0][0], 768) and near(seen[0][1], 142), "按钮被别的卡抢走了: %r" % (seen[0],)
        print("  OK 重排/别的卡变大时按钮纹丝不动，10 次采样全是一个位置:", seen[0])

        # ---------- 4) 鼠标移到按钮上：位置冻住，点击能投递单条作品链接 ----------
        cx, cy = b1["x"] + b1["width"] / 2, b1["y"] + b1["height"] / 2
        pg.mouse.move(cx, cy)
        pg.evaluate("""() => {
          // 模拟：鼠标一离开卡片，卡片收起悬停态；同时另一张卡放大
          const c1 = document.getElementById('c1'), c2 = document.getElementById('c2');
          c1.style.width = '460px'; c1.style.height = '300px';
          c2.style.width = '240px'; c2.style.height = '160px';
        }""")
        pg.wait_for_timeout(500)
        b2 = box_of(pg)
        assert near(b2["x"], b1["x"], 2) and near(b2["y"], b1["y"], 2), \
            "鼠标压到按钮上后位置被挪走了（点不动的主因）: %r -> %r" % (b1, b2)
        pg.mouse.down()
        pg.mouse.up()
        pg.wait_for_timeout(300)
        msgs = pg.evaluate("() => window.__msgs.slice()")
        assert len(msgs) == 1, "点按钮没发出消息（click 丢了）: %r" % (msgs,)
        assert msgs[0].get("type") == "vdl-grab", msgs[0]
        assert msgs[0].get("page") == "https://www.douyin.com/video/7715041363360228702", \
            "没投递单条作品链接，还是推荐页地址: %r" % (msgs[0].get("page"),)
        tip = pg.locator('[data-vdl="grab"] .g').get_attribute("data-tip")
        assert tip == "已交软件解析", tip
        print("  OK 鼠标压上去不挪位，点一下成功投递单条作品链接:", msgs[0]["page"])
        pg.close()

        # ---------- 5) 作品 ID 挂在容器属性上（data-e2e-vid），没有 <a> 也能定位 ----------
        pg2 = b.new_page(viewport={"width": 900, "height": 600})
        page2 = DATA_ATTR.replace("__MOCK__", MOCK)
        pg2.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=page2)
                  if r.request.url.startswith("https://www.douyin.com/") else r.fulfill(status=404, body=""))
        pg2.goto("https://www.douyin.com/?recommend=1", wait_until="load")
        pg2.add_script_tag(content=CT)
        pg2.wait_for_timeout(300)
        pg2.locator('[data-vdl="grab"] .g').click()
        pg2.wait_for_timeout(250)
        m2 = pg2.evaluate("() => window.__msgs.slice()")
        assert len(m2) == 1 and m2[0].get("page") == "https://www.douyin.com/video/7715041363360228799", \
            "从 data-e2e-vid 拿作品 ID 失败: %r" % (m2,)
        print("  OK 推荐页容器只有 data-e2e-vid 时也能拼出单条链接:", m2[0]["page"])
        pg2.close()

        b.close()

    print("全部通过：推荐页网格 5 项")


if __name__ == "__main__":
    main()
