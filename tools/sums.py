# -*- coding: utf-8 -*-
"""算发布包的 SHA-256，生成能直接贴进发布说明的表格。

用法：
    python tools/sums.py /tmp/vdl-build/*.zip /tmp/vdl-build/*.dmg

做两件事：
    1. 终端打印一张 markdown 表格（复制进 Release 说明）
    2. 在同目录写 SHA256SUMS.txt（标准 sha256sum 格式，用户可自行核对）

为什么要有这个：用户下完 230MB 的包，需要一个办法确认没下坏、没被替换。
哈希贴在发布说明里，他本地跑一次 sha256sum 一比就知道。
"""

import hashlib
import os
import sys


def sha256_of(path, bufsize=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(bufsize)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0


def main(argv):
    paths = [p for p in argv if not p.startswith("-")]
    if not paths:
        print(__doc__)
        return 1

    rows = []
    for p in paths:
        if not os.path.isfile(p):
            print("跳过（不是文件）：%s" % p)
            continue
        print("算 %s ..." % os.path.basename(p), flush=True)
        rows.append((p, os.path.getsize(p), sha256_of(p)))

    if not rows:
        print("没有可处理的文件")
        return 1

    print("\n贴进 Release 说明：\n")
    print("| 文件 | 大小 | SHA-256 |")
    print("|---|---|---|")
    for p, size, digest in rows:
        print("| `%s` | %s | `%s` |" % (os.path.basename(p), human(size), digest))

    out = os.path.join(os.path.dirname(os.path.abspath(rows[0][0])), "SHA256SUMS.txt")
    try:
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            for p, size, digest in rows:
                f.write("%s  %s\n" % (digest, os.path.basename(p)))
        print("\n已写：%s" % out)
    except OSError as e:
        print("\n写 SHA256SUMS.txt 失败（不影响上面的表格）：%s" % e)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
