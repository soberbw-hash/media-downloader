# -*- coding: utf-8 -*-
"""一条命令跑完仓库里的测试。

用法（都在仓库根目录执行）：

    python tests/run_all.py              # 只跑离线组（不需要外网、不开窗口）
    python tests/run_all.py --core       # 最小核心集，十几秒，CI 每次跑这个
    python tests/run_all.py --all        # 全跑，包括需要外网/浏览器的
    python tests/run_all.py --only seg   # 只跑文件名含 seg 的
    python tests/run_all.py --list       # 看看有哪些、怎么分组

判定规则（按顺序）：

    1. 超时 → TIMEOUT
    2. 输出里有明确成功标记（ALL PASS / 全部通过 / 结果: N 通过 / 0 失败 / SELFTEST_OK）
       → PASS（测试自己会打印预期内的异常堆栈，比如故意断线，不能当失败）
    3. 退出码不是 0 → FAIL
    4. 输出里出现 FAIL / AssertionError / Traceback → FAIL
    5. 缺第三方库（ModuleNotFoundError）→ SKIP，附上要装什么

结束时会打印一行固定标记，方便 CI 和脚本 grep：

    SELFTEST_OK passed=N
    SELFTEST_FAILED count=N passed=M

退出码：0 = 全过，1 = 有失败。
"""

import argparse
import io
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
DEFAULT_TIMEOUT = 180

# 最小核心集：纯逻辑、不联网、不开窗口、十几秒跑完。CI 每次 push 跑这个。
CORE = [
    "test_intent.py",
    "test_engines.py",
    "test_seg_download.py",
    "test_etag_resume.py",
    "test_zip_gbk.py",
    "test_updater_icon.py",
    "test_ext_guide.py",
    "test_icon_once.py",
    "test_suno_aes.py",
    "test_notify_ui.py",
    "test_task_eta_ui.py",
    "test_bookfilter_gap.py",
    "test_book_search.py",
    "test_resize_heal.py",
    "test_bt.py",
    "test_cms.py",
    "test_music_alt.py",
    "test_settings_layout.py",
    "test_grab_ext.py",
    "test_origin_guard.py",
    "test_sph_yuanbao.py",
    "test_properties.py",
]

# 离线组：不联网、不开浏览器、不弹窗。比核心集多一个图标测试（要 Pillow）。
OFFLINE = CORE + [
    "test_icon_brand.py",
]

# 明确不适合放进自动跑的原因（列表里有就说明为什么不在离线组）
SKIP_REASON = {
    "test_bili_e2e.py": "连真实 B 站",
    "test_bili_web.py": "连真实 B 站",
    "test_books.py": "连外网书库",
    "test_e2e.py": "端到端，需要真实源",
    "test_movie_search.py": "真连豆瓣 + B站影视区",
    "test_movie_e2e.py": "真下载落盘（慢，且依赖外网站点）",
    "test_weibo.py": "连真实微博",
    "test_xhs_parse.py": "连真实小红书",
    "test_video_search.py": "连外网搜索",
    "test_netdisk.py": "需要真实网盘账号",
    "test_netdisk_login.py": "需要真实账号登录",
    "test_login_expire.py": "需要真实登录态",
    "test_music_resume.py": "连真实音乐源",
    "test_ytdlp_resume.py": "连真实视频源",
    "test_mac_compat.py": "只在 mac 上有意义",
}

BAD = re.compile(r"(?m)^\s*(FAIL\b|AssertionError|Traceback \(most recent call last\))")
# 测试自己会打印「预期内的异常」（比如故意断线），所以先认成功标记
GOOD = re.compile(r"(ALL PASS|全部通过|SELFTEST_OK|结果:\s*\d+\s*通过\s*/\s*0\s*失败)")
MISSING = re.compile(r"ModuleNotFoundError: No module named '([^']+)'")

# 只有这几个第三方包没装才可以「跳过」。项目自己的模块（core / engines / intent…）
# 找不到一律算失败 —— 那说明路径写错、文件没提交、或环境不对，跳过就是假绿。
OPTIONAL_PKGS = {
    "PIL", "cv2", "yaml", "numpy", "requests", "bs4",
    "playwright", "yt_dlp", "shazamio", "moviepy",
}


def discover():
    names = sorted(
        n for n in os.listdir(TESTS)
        if n.startswith("test_") and n.endswith(".py")
    )
    return names


def run_one(name, timeout):
    path = os.path.join(TESTS, name)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    # 别让测试实例去抢用户正在用的端口
    env.setdefault("VDL_FORCE_NEW", "1")

    t0 = time.time()
    try:
        p = subprocess.run(
            [sys.executable, path],
            cwd=ROOT, env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        out = p.stdout.decode("utf-8", "replace")
        code = p.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        return time.time() - t0, "TIMEOUT", "超过 %ds 没跑完" % timeout, out
    except Exception as e:
        return time.time() - t0, "ERROR", repr(e)[:120], ""

    took = time.time() - t0
    # 先认成功标记：测试常故意触发断线/异常并把堆栈打出来，不能当失败
    if GOOD.search(out):
        return took, "PASS", "", out
    m = MISSING.search(out)
    if m and m.group(1) in OPTIONAL_PKGS:
        mod = m.group(1)
        pkg = {"PIL": "Pillow", "cv2": "opencv-python", "yaml": "PyYAML",
               "bs4": "beautifulsoup4", "yt_dlp": "yt-dlp"}.get(mod, mod)
        return took, "SKIP", "缺 %s（pip install %s）" % (mod, pkg), out
    if m:
        # 找不到项目自己的模块：这是真问题，不能跳过
        return took, "FAIL", "导不到模块 %r（路径或文件不对）%s" % (
            m.group(1), lines_of_interest(out)), out
    if code != 0:
        return took, "FAIL", "退出码 %d%s" % (code, lines_of_interest(out)), out
    if BAD.search(out):
        return took, "FAIL", "输出里有失败标记" + lines_of_interest(out), out
    return took, "PASS", "", out


def lines_of_interest(out):
    """从输出里挑出最能说明问题的一行，附在备注里。"""
    for line in reversed(out.splitlines()):
        s = line.strip()
        if not s:
            continue
        if re.match(r"^(FAIL|AssertionError|.*Error:|.*Exception)", s):
            return " | " + s[:140]
    return ""


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--all", action="store_true", help="全跑")
    ap.add_argument("--core", action="store_true", help="最小核心集（CI 用）")
    ap.add_argument("--only", default="", help="只跑文件名含这个词的")
    ap.add_argument("--list", action="store_true", help="只看清单")
    ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = ap.parse_args()

    names = discover()
    if args.only:
        picked = [n for n in names if args.only in n]
        mode = "匹配 %r" % args.only
    elif args.all:
        picked = names
        mode = "全部"
    elif args.core:
        picked = [n for n in CORE if n in names]
        mode = "核心集"
    else:
        picked = [n for n in OFFLINE if n in names]
        mode = "离线组"

    if args.list:
        print("共 %d 个测试文件\n" % len(names))
        for n in names:
            if n in CORE:
                mark = "核心（CI）"
            elif n in OFFLINE:
                mark = "离线"
            else:
                mark = "跳过：" + SKIP_REASON.get(n, "需要外网或 GUI")
            print("  %-36s %s" % (n, mark))
        return 0

    if not picked:
        print("没有匹配的测试。用 --list 看看有哪些。")
        return 1

    print("跑 %s，共 %d 个，单个超时 %ds\n" % (mode, len(picked), args.timeout))
    rows = []
    for i, n in enumerate(picked, 1):
        took, state, note, out = run_one(n, args.timeout)
        rows.append((n, state, took, note, out))
        print("[%d/%d] %-36s %-7s %5.1fs %s" % (i, len(picked), n, state, took, note))

    bad = [r for r in rows if r[1] in ("FAIL", "TIMEOUT", "ERROR")]
    skipped = [r for r in rows if r[1] == "SKIP"]
    ok = len(rows) - len(bad) - len(skipped)

    if bad:
        print("\n--- 失败明细 " + "-" * 40)
        for n, state, took, note, out in bad:
            print("\n### %s  [%s]  %s" % (n, state, note))
            tail = [l for l in out.splitlines() if l.strip()][-12:]
            for l in tail:
                print("    " + l[:180])

    if skipped:
        print("\n--- 缺依赖，跳过 " + "-" * 36)
        for n, state, took, note, out in skipped:
            print("  %-36s %s" % (n, note))

    print("\n" + "=" * 56)
    if bad:
        print("SELFTEST_FAILED count=%d passed=%d skip=%d total=%d"
              % (len(bad), ok, len(skipped), len(rows)))
        print("失败： " + ", ".join(r[0] for r in bad))
        return 1
    print("SELFTEST_OK passed=%d skip=%d total=%d" % (ok, len(skipped), len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
