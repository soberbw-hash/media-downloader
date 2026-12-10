# -*- coding: utf-8 -*-
"""下载完成通知回归：Electron 里不许再用浏览器 Notification。

    python tests/test_notify_ui.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ok = 0


def log(*a):
    print(*a, flush=True)


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    log("  OK", msg)


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


log("=== 1. 页面不再走浏览器 Notification ===")
js = read("web/app.js")
check("new Notification(" not in js, "没有 new Notification，不会弹 electron.app.Electron 的丑通知")
check("Notification.permission" not in js, "也不去读权限，不再向用户讨授权")
check("appControls.notifyDone(n, " in js, "Electron 壳走自绘通知卡片")
check('shell === "electron"' in js, "只在 Electron 里走原生通知，浏览器模式保留页内提示")
check("label: \"打开文件夹\"" in js, "浏览器模式仍留一键打开文件夹（老回归不断）")

log("=== 2. 自绘通知的视觉与交互 ===")
html = read("electron/notify.html")
check("HarmonyOS_Sans_SC_Regular.woff2" in html, "通知卡片用同一套鸿蒙字体")
check("--card: rgba(251, 250, 246" in html, "米白玻璃底，跟主界面一套")
check("backdrop-filter: blur" in html, "卡片带毛玻璃")
check("border-radius: 14px" in html, "圆角跟主界面一致")
check("项已下好" in html and 'id="num"' in html, "完成数量单独强调")
check('id="act"' in html and "打开" in html, "卡片带打开按钮")
check('id="x"' in html and "关闭" in html, "卡片带关闭按钮，不逼人等它消失")
check('card.addEventListener("click"' in html and 'closest("#x")' in html,
      "整张卡片都能点开目录（× 除外），不用瞄准某一行")
check("countdown" in html and "6.4s" in html, "底部进度条会退去，暗示自动消失")
check("prefers-color-scheme: dark" in html, "深色模式另有一档配色")
check("--gloss:" in html and "var(--gloss)" in html,
      "顶部高光走 --gloss，深色下压到几乎没有（不然就是一条白边）")
check("<svg" in html and "favicon-64.png" not in html,
      "图标是画的，不是贴 png（png 自带浅色方块会露第二个框）")

log("=== 3. 主进程接线 ===")
main = read("electron/main.js")
check("'notify:show'" in main and "showNotify" in main, "主进程能收到显示通知的请求")
check("shell.openPath(notifyDir)" in main,
      "点卡片时直接在壳里开文件夹，不依赖页面回话")
check("notifyDir = typeof dir" in main, "页面把下载目录一起交过来")
check("win.focus()" in main and "if (win.isMinimized()) win.restore();\n    win.focus();" in main,
      "只有走兜底路子时才抢焦点，正常开文件夹不打断资源管理器")

# 窗口留白必须够阴影扩散，否则阴影被窗口边界切掉，就只剩底边一道
import re
pad = re.search(r"padding:\s*(\d+)px\s+(\d+)px\s+(\d+)px", html)
pt, px_, pb = (int(v) for v in pad.groups())
con = {k: int(re.search(k + r"\s*=\s*(\d+);", main).group(1))
       for k in ("NOTIFY_PAD_T", "NOTIFY_PAD_L", "NOTIFY_PAD_B", "NOTIFY_CARD_W", "NOTIFY_CARD_H")}
check(pt == con["NOTIFY_PAD_T"] and px_ == con["NOTIFY_PAD_L"] and pb == con["NOTIFY_PAD_B"],
      "卡片留白（上 %d / 左右 %d / 下 %d）和主进程算窗口尺寸用的数一致" % (pt, px_, pb))
check(re.search(r"NOTIFY_W = NOTIFY_CARD_W \+ NOTIFY_PAD_L \+ NOTIFY_PAD_R", main) is not None
      and re.search(r"NOTIFY_H = NOTIFY_CARD_H \+ NOTIFY_PAD_T \+ NOTIFY_PAD_B", main) is not None,
      "窗口尺寸 = 卡片 + 留白，不是写死的数")
check(px_ >= 18 and pb >= 24,
      "左右留白 ≥18px、下留白 ≥24px（阴影从卡片边缘扩散到窗口外才不会被切）")
check("getDisplayMatching" in main, "卡片贴到主窗口所在屏幕，不是永远右下角主屏")
check("alwaysOnTop: true" in main, "卡片浮在最上层")
check("focusable: false" in main, "弹通知不抢输入焦点")
check("showInactive" in main, "显示时也不激活窗口")
check("webContents.send('notify:open-dir')" in main, "点卡片能把打开目录的指令送回页面")
check("setTimeout(hideNotify, 6400)" in main, "6 秒多自动收起，跟卡片进度条对齐")

pre = read("electron/preload.js")
check("notifyDone: (n, dir)" in pre, "preload 暴露通知入口，并把下载目录带过去")
check("onOpenDir" in pre, "preload 暴露打开目录回调")

npre = read("electron/notify-preload.js")
check("contextBridge.exposeInMainWorld('vdlNotify'" in npre, "通知页只暴露受限的 vdlNotify")
check("ipcRenderer.send('notify:open')" in npre and "ipcRenderer.send('notify:close')" in npre,
      "通知页只有打开 / 关闭两个动作")
check("onHide" in npre, "收起前先播淡出")

log("=== 4. 打包目录没漏文件 ===")
for rel in ("electron/notify.html", "electron/notify-preload.js"):
    check(os.path.isfile(os.path.join(ROOT, rel)), "%s 存在" % rel)
build = read("tools/build_portable.py")
check('CODE_DIRS = ["web", "browser-extension", "electron"]' in build,
      "整个 electron 目录都进便携包，新卡片自动跟着走")

log("\n全部通过：%d 项" % ok)
