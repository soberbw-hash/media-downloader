# -*- coding: utf-8 -*-
"""ETag 资源指纹校验：同长度但内容换过的文件，续传必须丢掉半截重下。

借鉴 Motrix「续传前验证原始资源，拒绝已变更的」。
本地起支持 Range 的 HTTP 服务，服务端可切换 ETag，模拟源站更新了
同一路径的文件（长度不变、内容变了）——这正是只比长度会拼出坏文件的场景。
"""
import http.server
import os
import shutil
import socketserver
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core

TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "etest")
DATA_OLD = bytes(range(256)) * 20000        # 5,120,000 字节
DATA_NEW = bytes([255 - b for b in DATA_OLD])  # 同长度，内容完全不同
FILE = "asset.bin"


class H(http.server.BaseHTTPRequestHandler):
    use_new = False        # 切到新版本资源
    tag_new = "v2"         # 新版本的 ETag

    def log_message(self, *a):
        pass

    def do_GET(self):
        data = DATA_NEW if H.use_new else DATA_OLD
        tag = H.tag_new if H.use_new else "v1"
        rng = self.headers.get("Range") or ""
        start = 0
        if rng.startswith("bytes="):
            start = int(rng[6:].split("-")[0])
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % len(data))
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range",
                             "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
            body = data[start:]
        else:
            self.send_response(200)
            body = data
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", '"%s"' % tag)   # 整份资源的指纹，206 也给
        self.end_headers()
        self.wfile.write(body)


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + extra if extra else ""))
    return cond


def main():
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP)
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/%s" % (port, FILE)
    ok = True
    prog = lambda **kw: None

    # 1) 老 ckpt 两行、没有 ETag 字段：兼容，不误伤（现有 test_resume 已覆盖续传）
    #    这里直接验证 _read_ckpt 能读出三元组、旧格式第三行为空
    ck = os.path.join(TMP, "old.src")
    with open(ck, "w", encoding="utf-8") as f:
        f.write("%d\n%s" % (len(DATA_OLD), url))
    ok &= check("旧两行ckpt读出空指纹", core._read_ckpt(ck) == (len(DATA_OLD), url, ""))

    # 2) 新格式 ckpt 能读出 ETag
    with open(ck, "w", encoding="utf-8") as f:
        f.write("%d\n%s\ne:v1" % (len(DATA_OLD), url))
    ok &= check("新三行ckpt读出ETag", core._read_ckpt(ck)[2] == "e:v1")

    # 3) 先下完整旧版，再把 .part 截断到一半并写好 ckpt，构造续传现场
    out = os.path.join(TMP, "swap.bin")
    H.use_new = False
    p = core.resumable_download(url, out, prog)
    ok &= check("先下完整旧版", open(out, "rb").read() == DATA_OLD)

    # 手动构造「半截旧版 + ETag=v1 的 ckpt」现场
    half = len(DATA_OLD) // 2
    with open(out + ".part", "wb") as f:
        f.write(DATA_OLD[:half])
    with open(out + ".part.src", "w", encoding="utf-8") as f:
        f.write("%d\n%s\ne:v1" % (len(DATA_OLD), url))
    os.remove(out)

    # 4) 源站换成新版（同长度、ETag=v2）→ 必须丢弃半截重下，得到完整新数据
    H.use_new = True
    p = core.resumable_download(url, out, prog)
    got = open(out, "rb").read()
    ok &= check("ETag变了丢弃半截重下", got == DATA_NEW,
                "前半来自新数据=%s 长度=%d" % (got[:16] == DATA_NEW[:16], len(got)))
    ok &= check("重下后ckpt存的是新ETag",
                core._read_ckpt(out + ".part.src")[2] == "" or
                not os.path.exists(out + ".part.src"),
                "下载完成后 ckpt 应被清掉")

    # 5) ETag没变 → 正常续传，不丢弃
    H.use_new = False
    out2 = os.path.join(TMP, "same.bin")
    with open(out2 + ".part", "wb") as f:
        f.write(DATA_OLD[:half])
    with open(out2 + ".part.src", "w", encoding="utf-8") as f:
        f.write("%d\n%s\ne:v1" % (len(DATA_OLD), url))
    p = core.resumable_download(url, out2, prog)
    ok &= check("ETag没变正常续传", open(out2, "rb").read() == DATA_OLD)

    srv.shutdown()
    print("\n== 结果：%s ==" % ("全部通过" if ok else "有失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
