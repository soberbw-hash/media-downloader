# -*- coding: utf-8 -*-
"""下载一份 aria2c.exe 放到 bin/ 里，给 BT / 磁力用。

为什么不在仓库里直接放二进制：5MB 的 exe 进 git 会把仓库撑肿，而且
Windows / macOS 各要一份。跟 bin/ffmpeg.exe 一样，打包时现取。

跑法：
    python tools/fetch_aria2.py            # 下到 bin/aria2c.exe
    python tools/fetch_aria2.py --force    # 已经有了也重下

只用标准库，走 GitHub release 官方包（aria2 1.37.0 Win-64bit）。
"""
import io
import os
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
TARGET = os.path.join(BIN, "aria2c.exe")

# 官方 release 资产（aria2 是 GPLv2，随包分发保留 LICENSE 即可）
RELEASE = "release-1.37.0"
ASSET = "aria2-1.37.0-win-64bit-build1.zip"
URLS = [
    "https://github.com/aria2/aria2/releases/download/%s/%s" % (RELEASE, ASSET),
    "https://ghfast.top/https://github.com/aria2/aria2/releases/download/%s/%s" % (RELEASE, ASSET),
    "https://gh-proxy.com/https://github.com/aria2/aria2/releases/download/%s/%s" % (RELEASE, ASSET),
]

MIN_SIZE = 2 * 1024 * 1024      # 正常 aria2c.exe 在 4~6MB，小于 2MB 肯定不对


def _download(url, timeout=90):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch(force=False):
    if os.path.isfile(TARGET) and not force:
        size = os.path.getsize(TARGET)
        if size >= MIN_SIZE:
            print("已有 aria2c.exe（%.1f MB），跳过。要重下加 --force" % (size / 1048576.0))
            return TARGET
    os.makedirs(BIN, exist_ok=True)
    last = None
    for u in URLS:
        try:
            print("下载:", u)
            blob = _download(u)
            zf = zipfile.ZipFile(io.BytesIO(blob))
            name = next((n for n in zf.namelist()
                         if os.path.basename(n).lower() == "aria2c.exe"), "")
            if not name:
                last = "包里没有 aria2c.exe"
                continue
            data = zf.read(name)
            if len(data) < MIN_SIZE:
                last = "解出来的 exe 太小（%d 字节）" % len(data)
                continue
            with open(TARGET, "wb") as f:
                f.write(data)
            print("已写入: %s（%.1f MB）" % (TARGET, len(data) / 1048576.0))
            return TARGET
        except Exception as e:                      # noqa: BLE001 —— 换镜像继续
            last = "%s: %s" % (type(e).__name__, str(e)[:120])
            print("失败:", last)
    print("!! 全部下载失败:", last)
    print("   手动办法：下载 %s，把里面的 aria2c.exe 放到 %s" % (ASSET, BIN))
    return ""


if __name__ == "__main__":
    p = fetch(force="--force" in sys.argv)
    sys.exit(0 if p else 1)
