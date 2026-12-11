# -*- coding: utf-8 -*-
r"""音视频下载器 - 启动器（被打包成 音视频下载器.exe）

只做一件事：找到同目录下的 程序\runtime\python.exe，用无窗口方式拉起
程序\server.py --app，然后自己退出。

videodl:// 协议的注册放在 server.py 里做：公司电脑这条线是用 bat 直接起
python 的，根本没有 exe 可注册，只有 server 这边两条启动路径都会经过。

找不到运行时或者启动失败时弹一个中文提示框，而不是默默没反应。
"""
import ctypes
import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000

TITLE = "音视频下载器"
PROTO = "videodl"


def say(msg):
    try:
        ctypes.windll.user32.MessageBoxW(None, msg, TITLE, 0x00000040)
    except Exception:
        pass


def find_app(here):
    """按顺序找 程序 目录：exe 旁边 → exe 下一层 → 桌面上的标准安装位置。

    这样同一个 exe 既能放在安装目录里当主入口，也能单独放桌面当图标。
    """
    cands = [
        os.path.join(here, "程序"),
        os.path.join(here, "音视频下载器", "程序"),
        r"D:\Desktop\音视频下载器\程序",
    ]
    for c in cands:
        if os.path.isfile(os.path.join(c, "server.py")):
            return c
    return None


def main():
    # PyInstaller 单文件模式下 sys.executable 是 exe 自身，取它所在目录
    here = os.path.dirname(os.path.abspath(sys.executable))
    app = find_app(here)

    if app is None:
        say("没找到程序本体（程序 文件夹）。\n\n"
            "如果你把这个图标单独拖到了别处，请把它放回\n"
            "D:\\Desktop\\音视频下载器\\\n"
            "或者直接把整个文件夹一起复制。")
        return 1

    py = os.path.join(app, "runtime", "python.exe")
    entry = os.path.join(app, "server.py")

    if not os.path.isfile(py):
        say("没找到运行环境：\n%s\n\n这个文件夹应该是完整复制过来的，"
            "别单独把 exe 拖走。" % py)
        return 1
    if not os.path.isfile(entry):
        say("没找到程序本体：\n%s" % entry)
        return 1

    # 扩展用 videodl:// 唤起时，这条链接会以参数形式跟过来。
    # 只挑协议链接往下传，别的参数（比如用户拖文件到图标上）一律不管。
    links = [a for a in sys.argv[1:] if a.strip().lower().startswith(PROTO + "://")]

    subprocess.Popen(
        [py, "server.py", "--app"] + links,
        cwd=app,
        creationflags=CREATE_NO_WINDOW,
        close_fds=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
