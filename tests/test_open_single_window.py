# -*- coding: utf-8 -*-
"""点「打开」只开一个资源管理器窗口，并选中文件。

实测（2026-12）：旧实现先 explorer 文件夹、再列表传参 /select,"路径"，
等于两个窗口；列表里的内嵌引号还会被 Python 再转义一层，explorer 认不出
就退回打开「文档」。现在只调一次、整串命令行。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server      # noqa: E402
import login       # noqa: E402

calls = []
real_popen = login.subprocess.Popen
saved_win = server.IS_WIN
real_login_popen = login.subprocess.Popen


def fake(args, *a, **k):
    calls.append(args)


try:
    login.subprocess.Popen = fake          # login.subprocess 与 server.subprocess 同一模块
    server.IS_WIN = True
    d = tempfile.mkdtemp(prefix="vdl open ")
    f = os.path.join(d, "视频 文件.mp4")
    with open(f, "wb") as fh:
        fh.write(b"x")

    calls.clear()
    server._reveal_file(f)
    assert len(calls) == 1, "应只开一个窗口，实际调用: %r" % (calls,)
    c = calls[0]
    assert isinstance(c, str), "必须整串命令行，列表传参会多开窗口: %r" % (c,)
    assert c.startswith('explorer.exe /select,"') and c.endswith('"'), c
    assert os.path.abspath(f) == c[len('explorer.exe /select,"'):-1], c

    # 扩展文件夹也走同一条整串路径
    calls.clear()
    ok, _ = login.open_ext_dir()
    assert ok and isinstance(calls[-1], str) and '"' in calls[-1], calls

    # 非 Windows（mac / Linux）走 open -R / xdg-open，仍只一次
    server.IS_WIN = False
    calls.clear()
    orig_platform = sys.platform
    saved_mac = server.IS_MAC
    try:
        sys.platform = "darwin"
        server.IS_MAC = True
        server._reveal_file(f)
        assert len(calls) == 1 and calls[0] == ["open", "-R", os.path.abspath(f)], calls
    finally:
        sys.platform = orig_platform
        server.IS_MAC = saved_mac

    print("OK open_single_window: 单次 explorer /select 整串调用 + mac open -R")
finally:
    server.IS_WIN = saved_win
    login.subprocess.Popen = real_popen
