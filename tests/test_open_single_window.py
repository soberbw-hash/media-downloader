# -*- coding: utf-8 -*-
"""点「打开」只开一个资源管理器窗口，并选中目标文件/文件夹。

实测（2026-12）：旧实现先 explorer 文件夹、再列表传参 /select,"路径"，
等于两个窗口；列表里的内嵌引号还会被 Python 再转义一层，explorer 认不出
就退回打开「文档」。现在优先原生 SHOpenFolderAndSelectItems（右键
「在文件夹中显示」同一 API），失败才退回整串命令行、只调一次 explorer。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server      # noqa: E402
import login       # noqa: E402

calls = []
native = []
real_popen = login.subprocess.Popen
saved_win = server.IS_WIN
saved_mac = server.IS_MAC
saved_native = login._win_show_in_folder


def fake_popen(args, *a, **k):
    calls.append(args)


def fake_native(target):
    native.append(target)
    return True


try:
    login.subprocess.Popen = fake_popen     # login.subprocess 与 server.subprocess 同一模块
    server.IS_WIN = True
    saved_platform = sys.platform
    d = tempfile.mkdtemp(prefix="vdl open ")
    f = os.path.join(d, "视频 文件 (1).mp4")
    with open(f, "wb") as fh:
        fh.write(b"x")

    # 1) 走原生 API：一次调用，且不另外弹 explorer 进程
    login._win_show_in_folder = fake_native
    native.clear()
    calls.clear()
    server._reveal_file(f)
    assert native == [os.path.abspath(f)], native
    assert calls == [], "原生成功时不应再起 explorer: %r" % (calls,)

    # 2) 原生失败：退回整串命令行，只调一次
    login._win_show_in_folder = lambda t: False
    calls.clear()
    server._reveal_file(f)
    assert len(calls) == 1, "应只开一个窗口，实际调用: %r" % (calls,)
    c = calls[0]
    assert isinstance(c, str), "必须整串命令行，列表传参会多开窗口: %r" % (c,)
    assert c.startswith('explorer.exe /select,"') and c.endswith('"'), c
    assert os.path.abspath(f) == c[len('explorer.exe /select,"'):-1], c

    # 3) 扩展文件夹也走同一条路（原生优先）
    login._win_show_in_folder = fake_native
    native.clear()
    calls.clear()
    os.environ.pop("VDL_NO_OPEN", None)
    ok, _ = login.open_ext_dir()
    assert ok and native == [os.path.abspath(login.EXT_DIR)] and calls == [], (ok, native, calls)

    # 4) 非 Windows（mac）走 open -R，仍只一次；Linux 走 xdg-open
    server.IS_WIN = False
    try:
        sys.platform = "darwin"
        server.IS_MAC = True
        calls.clear()
        server._reveal_file(f)
        assert calls == [["open", "-R", os.path.abspath(f)]], calls
        server.IS_MAC = False
        calls.clear()
        server._reveal_file(f)
        assert len(calls) == 1 and calls[0][0] == "xdg-open", calls
    finally:
        sys.platform = saved_platform

    print("OK open_single_window: 原生 SHOpenFolderAndSelectItems 选中 + explorer 整串兜底 + mac/Linux")
finally:
    server.IS_WIN = saved_win
    server.IS_MAC = saved_mac
    login.subprocess.Popen = real_popen
    login._win_show_in_folder = saved_native
