# -*- coding: utf-8 -*-
"""网页小圆钮（content.js）真浏览器行为：可拖动、拖动不误触下载、点一下照常投递、位置记忆。

需要 playwright（随包 runtime python 里有）和本机 Chrome：
    "/d/Desktop/音视频下载器/程序/runtime/python.exe" tests/test_grab_button.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CT = open(os.path.join(ROOT, "browser-extension", "content.js"), encoding="utf-8").read()
EXE = r"C:/Program Files/Google/Chrome/Application/chrome.exe"

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
body{margin:0;background:#eee}
video{position:absolute;left:180px;top:120px;width:640px;height:360px;background:#111}
</style></head><body>
<video></video>
<script>
window.__msgs = [];
window.__stored = {};
window.chrome = {
  runtime: { sendMessage: function (m, cb) {
    window.__msgs.push(m);
    setTimeout(function () { cb(window.__reply || {ok: true, tip: '已交软件解析'}); }, 0);
  } },
  storage: { local: {
    get: function (k, cb) { var o = {}; o[k] = window.__seedPos || undefined; cb(o); },
    set: function (o, cb) { Object.assign(window.__stored, o); if (cb) cb(); }
  } }
};
</script></body></html>"""


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=EXE, headless=True)
        pg = b.new_page(viewport={"width": 1000, "height": 700})
        pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGE))
        pg.goto("https://www.douyin.com/video/7715041363360228772", wait_until="load")
        pg.add_script_tag(content=CT)
        pg.wait_for_timeout(300)

        btn = pg.locator('[data-vdl="grab"] .g')
        assert btn.count() == 1, "小圆钮没出来"
        box0 = btn.bounding_box()
        assert box0 and abs(box0["x"] - 768) <= 3 and abs(box0["y"] - 372) <= 3, \
            "默认应贴在播放器右下角上方: %r" % (box0,)
        print("  OK 默认位置贴播放器右下角:", box0)

        # 1) 轻点一下：照常投递
        btn.click()
        pg.wait_for_timeout(150)
        msgs = pg.evaluate("() => window.__msgs.slice()")
        assert len(msgs) == 1 and msgs[0].get("type") == "vdl-grab", "点了没发 vdl-grab: %r" % (msgs,)
        assert msgs[0].get("page") == "https://www.douyin.com/video/7715041363360228772", msgs[0]
        tip = btn.get_attribute("data-tip")
        assert tip == "已交软件解析", "结果提示没亮出来: %r" % (tip,)
        assert "ok" in (btn.get_attribute("class") or ""), "状态类没加上"
        print("  OK 点一下投递 vdl-grab，回执「已交软件解析」直接显示")
        pg.wait_for_timeout(2400)   # 等它从 ok 回到 idle

        # 2) 拖动：跟手移动、松手不触发下载、位置存进 storage
        cx, cy = box0["x"] + box0["width"] / 2, box0["y"] + box0["height"] / 2
        pg.mouse.move(cx, cy)
        pg.mouse.down()
        pg.mouse.move(cx - 200, cy - 150, steps=8)
        pg.mouse.up()
        pg.wait_for_timeout(200)
        box1 = btn.bounding_box()
        assert abs(box1["x"] - (box0["x"] - 200)) <= 3 and abs(box1["y"] - (box0["y"] - 150)) <= 3, \
            "拖动没跟手: %r -> %r" % (box0, box1)
        msgs = pg.evaluate("() => window.__msgs.slice()")
        assert len(msgs) == 1, "拖完松手误触发了一次下载: %r" % (msgs,)
        stored = pg.evaluate("() => window.__stored")
        assert stored.get("grabPos") and abs(stored["grabPos"]["x"] - box1["x"]) <= 2, stored
        print("  OK 可拖动跟手，松手不误触下载，位置已存:", stored["grabPos"])

        # 3) 拖完再点：仍然正常投递
        btn.click()
        pg.wait_for_timeout(150)
        msgs = pg.evaluate("() => window.__msgs.slice()")
        assert len(msgs) == 2, "拖完后再点没投递: %r" % (msgs,)
        print("  OK 拖完再点一下仍照常投递")
        pg.wait_for_timeout(2400)

        # 4) 不能拖出屏幕：往右下猛拖会被夹在视口里
        b2 = btn.bounding_box()
        pg.mouse.move(b2["x"] + 20, b2["y"] + 20)
        pg.mouse.down()
        pg.mouse.move(2000, 2000, steps=10)
        pg.mouse.up()
        pg.wait_for_timeout(200)
        box2 = btn.bounding_box()
        assert box2["x"] + box2["width"] <= 1000 and box2["y"] + box2["height"] <= 700, box2
        assert abs(box2["x"] - (1000 - 40 - 6)) <= 2, "没夹在右边缘: %r" % (box2,)
        print("  OK 拖不出屏幕，自动夹在边缘:", box2)

        # 5) 下次打开恢复上次位置，贴左边时气泡换到右侧
        pg2 = b.new_page(viewport={"width": 1000, "height": 700})
        pg2.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8",
                                               body=PAGE.replace("window.__seedPos || undefined",
                                                                 "{x: 100, y: 120}")))
        pg2.goto("https://www.douyin.com/video/7715041363360228772", wait_until="load")
        pg2.add_script_tag(content=CT)
        pg2.wait_for_timeout(300)
        b3 = pg2.locator('[data-vdl="grab"] .g')
        bb = b3.bounding_box()
        assert abs(bb["x"] - 100) <= 2 and abs(bb["y"] - 120) <= 2, "没恢复上次拖到的位置: %r" % (bb,)
        assert "edge-l" in (b3.get_attribute("class") or ""), "贴左边时气泡没换边"
        print("  OK 重开恢复上次位置，贴左边缘气泡换到右侧")
        b.close()

    print("全部通过：5 项")


if __name__ == "__main__":
    main()
