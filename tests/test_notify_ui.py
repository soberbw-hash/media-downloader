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
check("appControls.notifyDone(n)" in js, "Electron 壳走自绘通知卡片")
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
check("countdown" in html and "6.4s" in html, "底部进度条会退去，暗示自动消失")
check("prefers-color-scheme: dark" in html, "深色模式另有一档配色")

log("=== 3. 主进程接线 ===")
main = read("electron/main.js")
check("'notify:show'" in main and "showNotify" in main, "主进程能收到显示通知的请求")
check("getDisplayMatching" in main, "卡片贴到主窗口所在屏幕，不是永远右下角主屏")
check("alwaysOnTop: true" in main, "卡片浮在最上层")
check("focusable: false" in main, "弹通知不抢输入焦点")
check("showInactive" in main, "显示时也不激活窗口")
check("webContents.send('notify:open-dir')" in main, "点卡片能把打开目录的指令送回页面")
check("setTimeout(hideNotify, 6400)" in main, "6 秒多自动收起，跟卡片进度条对齐")

pre = read("electron/preload.js")
check("notifyDone: (n)" in pre, "preload 暴露通知入口")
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
