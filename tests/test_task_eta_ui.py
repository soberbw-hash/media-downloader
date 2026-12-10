# -*- coding: utf-8 -*-
"""任务卡片「剩余时间 + 速度曲线」回归。

fmtEta 用真 node 跑一遍（不是只 grep 源码），其余是接线检查。
跑法：python tests/test_task_eta_ui.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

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


def grab_func(js, name):
    """从 app.js 里抠出一个函数（按花括号配平），拿去 node 里真跑。"""
    i = js.index("function %s(" % name)
    depth = 0
    for j in range(i, len(js)):
        if js[j] == "{":
            depth += 1
        elif js[j] == "}":
            depth -= 1
            if depth == 0:
                return js[i:j + 1]
    raise AssertionError("函数 %s 没配平" % name)


js = read("web/app.js")

log("=== 1. 剩余时间真的算得对（node 实跑） ===")
node = shutil.which("node")
assert node, "没装 node，没法验算；这条属于项目自身逻辑，不能跳过"
fn = grab_func(js, "fmtEta")
cases = [
    (0.4, "不到 1 秒"),
    (45, "45 秒"),
    (150, "2 分 30 秒"),
    (3725, "1 时 02 分"),
    (0, ""),
    (-3, ""),
]
script = fn + "\nconst cases = " + json.dumps([c[0] for c in cases]) + ";\n" + \
    "console.log(JSON.stringify(cases.map(fmtEta)));"
tmp = tempfile.mkdtemp(prefix="vdl_eta_")
try:
    p = os.path.join(tmp, "eta.js")
    with open(p, "w", encoding="utf-8") as f:
        f.write(script)
    out = subprocess.run([node, p], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, "node 跑挂了：%s" % (out.stderr or "")[:300]
    got = json.loads(out.stdout.strip())
    for (sec, want), have in zip(cases, got):
        check(have == want, "fmtEta(%s) = %r（期望 %r）" % (sec, have, want))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

log("=== 2. 卡片上真的显示了 ETA ===")
check("剩 ${eta}" in js, "状态行写成「剩 X 分 X 秒」")
check("t.size * (1 - pct / 100)" in js, "按剩余字节算，不是拿总时长瞎猜")
check("pct > 0 && pct < 100" in js, "刚起步 / 已 100% 不乱写剩余时间")
check("!wrapping" in js.split("const eta = fmtEta")[0][-160:],
      "合并 / 收尾阶段不显示剩余时间（那时候速度不能代表剩余量）")

log("=== 3. 速度曲线接线 ===")
check("const speedHist = new Map()" in js, "采样存在内存 Map 里")
check("speedHist.delete(t.id)" in js, "任务结束就丢样本，不留内存垃圾")
check("h.v.length > 26" in js, "只留最近 26 个点，长任务也不涨")
check("h.v.length < 5" in js, "点太少不画，免得一条抖动的线")
check("drawSpark(el, t)" in js, "每帧更新卡片时顺带重画")

css = read("web/style.css")
check(".status .spark" in css, "曲线样式挂在状态行上")
check("margin-left: auto" in css.split(".status .spark")[1][:220],
      "推到右端，不挤文字")
check("vector-effect: non-scaling-stroke" in css, "缩放后线宽不变细")

log("\n全部通过：%d 项" % ok)
