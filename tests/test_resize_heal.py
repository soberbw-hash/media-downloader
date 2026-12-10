# -*- coding: utf-8 -*-
"""「偶尔卡成左上角一小块」的回归：窗口尺寸和页面视图尺寸跟丢了。

现场（用户截图，1220×880 的窗口）：页面只画在左上角 820×620，
右边和下边一大片只剩窗口底色 #f4f3ee，看着像卡死。

原因：Chromium 的视图尺寸是异步跟窗口的，窗口在后台/被遮挡/最大化动画里
会被节流，那一帧尺寸更新丢了就停在旧尺寸；页面静态、没有动画，不会自己醒。
修法（electron/main.js）：关掉 backgroundThrottling；窗口状态一变就比一次
「网页自报的 innerWidth」和「窗口真实内容尺寸」，对不上就 invalidate 重绘，
再对不上就 1px 抖一下逼它重走 view resize。

跑法：python tests/test_resize_heal.py     （静态接线 + node 语法检查，秒级）
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OK = [0]
FAIL = []


def check(cond, name):
    if cond:
        OK[0] += 1
        print("  ok  " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name)


def read(p):
    with open(os.path.join(ROOT, p), "r", encoding="utf-8") as f:
        return f.read()


MAIN = read("electron/main.js")
PRE = read("electron/preload.js")
APP = read("web/app.js")

print("=== 1. 别让渲染被节流 ===")
check("backgroundThrottling: false" in MAIN,
      "webPreferences 关掉后台节流（不然那一帧尺寸更新会被丢掉）")
check("frame: false" in MAIN, "仍是无边框窗口，自绘标题栏不变")
check("minWidth" in MAIN and "minHeight" in MAIN, "最小尺寸还在，缩不到挤字")

print("=== 2. 尺寸跟丢了要能自愈 ===")
check("function healViewSize" in MAIN, "有自愈函数")
check("executeJavaScript('[window.innerWidth, window.innerHeight]'" in MAIN,
      "拿页面自报的视口尺寸做对照")
check("win.getContentSize()" in MAIN, "拿窗口真实内容尺寸做对照")
check(re.search(r"Math\.abs\(iw - cw\) <= 4", MAIN) is not None,
      "差值在 4px 内算正常（不因取整反复抖动）")
check("win.webContents.invalidate()" in MAIN, "对不上先强制整窗重绘")
check("win.setContentSize(cw - 1, ch)" in MAIN
      and "win.setContentSize(cw, ch)" in MAIN,
      "还对不上才 1px 抖一下，逼 Chromium 重走 view resize")
check("nudging" in MAIN, "抖动有锁，不会自己抖个没完")
check("if (now - lastHeal < 700) return;" in MAIN, "自愈本身有节流，不反复折腾")
check("if (win.webContents.isLoading()) return;" in MAIN, "加载中不去打扰")

print("=== 3. 该在哪些时刻检查 ===")
for ev in ("resize", "restore", "maximize", "unmaximize"):
    check("'%s'" % ev in MAIN, "窗口 %s 时会检查尺寸" % ev)
check("win.on('show'" in MAIN, "窗口再次显示时检查")
check("win.on('focus'" in MAIN, "切回窗口时也检查（只重绘，不动尺寸）")
check("did-finish-load" in MAIN, "页面加载完检查一次")
check("display-metrics-changed" in MAIN, "换屏 / 改缩放（DPI 变）时检查")
check("scheduleHeal" in MAIN and "clearTimeout(healTimer)" in MAIN,
      "连续 resize 走防抖，只在落定后查一次")

print("=== 4. 最大化状态要跟着系统走 ===")
check("const syncMaxState" in MAIN, "主进程有状态同步函数")
check("win.on('maximize', syncMaxState)" in MAIN
      and "win.on('unmaximize', syncMaxState)" in MAIN,
      "双击拖拽区 / Win+↑ 引起的变化也会同步")
check("win.webContents.send('win:max-state'" in MAIN, "把状态推给渲染进程")
check("onMaxState" in PRE and "onMaxState" in APP,
      "渲染进程订阅了这个事件")
check("const setMaxBtn" in APP and "setMaxBtn(maxBtn, mark === \"❐\")" in APP,
      "图标只在一处改，避免点一次变一次形")

print("=== 5. 主进程语法 ===")
r = subprocess.run(["node", "--check", os.path.join(ROOT, "electron", "main.js")],
                   capture_output=True, text=True)
check(r.returncode == 0, "electron/main.js 语法正确 %s" % (r.stderr.strip()[:120],))
r2 = subprocess.run(["node", "--check", os.path.join(ROOT, "web", "app.js")],
                    capture_output=True, text=True)
check(r2.returncode == 0, "web/app.js 语法正确 %s" % (r2.stderr.strip()[:120],))

print("\n=== %d 项通过，%d 项失败 ===" % (OK[0], len(FAIL)))
for f in FAIL:
    print("  - " + f)
sys.exit(1 if FAIL else 0)
