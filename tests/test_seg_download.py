# -*- coding: utf-8 -*-
"""分片下载的确定性验证：正确性、回退、续传、提速。全部本地，不依赖外网。"""
import hashlib
import http.server
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core

SIZE = 20 * 1024 * 1024
DATA = os.urandom(SIZE)
SHA = hashlib.sha256(DATA).hexdigest()
CHUNK = 64 * 1024
SLOW_SLEEP = 0.012          # 每 64KB 睡一下 → 单连接约 5MB/s 封顶


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        raw = self.headers.get("Range") or ""
        start, end, partial = 0, SIZE - 1, False
        if raw and path != "/norange":
            m = re.match(r"bytes\s*=\s*(\d*)\s*-\s*(\d*)", raw)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(SIZE - 1, int(m.group(2)))
                partial = True
                if start > end or start >= SIZE:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % SIZE)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
        body_len = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(body_len))
        self.send_header("Accept-Ranges", "none" if path == "/norange" else "bytes")
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, SIZE))
        self.end_headers()
        pos = start
        while pos <= end:
            n = min(CHUNK, end - pos + 1)
            try:
                self.wfile.write(DATA[pos:pos + n])
            except (BrokenPipeError, ConnectionResetError):
                return
            pos += n
            if path == "/slow":
                time.sleep(SLOW_SLEEP)


class Srv(http.server.ThreadingHTTPServer):
    daemon_threads = True


def start():
    s = Srv(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, s.server_address[1]


class Stop(Exception):
    pass


def run(port, path, out, segments=None, stop_at=None):
    hit = {"n": 0}

    def prog(**kw):
        if stop_at and kw.get("done", 0) >= stop_at:
            raise Stop()

    t0 = time.time()
    try:
        core.resumable_download("http://127.0.0.1:%d%s" % (port, path), out, prog,
                                timeout=60, segments=segments)
        return time.time() - t0, True
    except Stop:
        return time.time() - t0, False


def sha_of(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def segs_exist(out):
    return os.path.exists(out + ".part.seg") or os.path.exists(out + ".part.seg.map")


ok, bad = 0, 0


def check(name, cond, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  PASS  %s %s" % (name, extra))
    else:
        bad += 1
        print("  FAIL  %s %s" % (name, extra))


def main():
    srv, port = start()
    tmp = tempfile.mkdtemp(prefix="segtest-")
    try:
        print("== 1. 分片下载正确性（20MB，6 连接）==")
        out = os.path.join(tmp, "a.bin")
        dt, done = run(port, "/fast", out, segments=4)
        check("下完", done)
        check("大小", os.path.getsize(out) == SIZE, "%d" % os.path.getsize(out))
        check("内容一致", sha_of(out) == SHA)
        check("清理现场", not segs_exist(out))
        print("     耗时 %.2fs" % dt)

        print("== 2. 服务端不支持 Range → 自动退回单连接 ==")
        out = os.path.join(tmp, "b.bin")
        dt, done = run(port, "/norange", out)
        check("下完", done)
        check("内容一致", sha_of(out) == SHA)
        check("没留分片垃圾", not segs_exist(out))
        print("     耗时 %.2fs" % dt)

        print("== 3. 单连接限速下，分片是否真提速 ==")
        out = os.path.join(tmp, "c1.bin")
        dt1, d1 = run(port, "/slow", out, segments=1)
        check("单连接下完", d1 and sha_of(out) == SHA, "%.2fs" % dt1)
        out = os.path.join(tmp, "c2.bin")
        dt2, d2 = run(port, "/slow", out, segments=4)
        check("分片下完", d2 and sha_of(out) == SHA, "%.2fs" % dt2)
        ratio = dt1 / dt2 if dt2 else 0
        check("分片更快", dt1 > dt2 * 1.5,
              "单连接 %.2fs → 分片 %.2fs（%.1f 倍）" % (dt1, dt2, ratio))

        print("== 4. 中断后续传 ==")
        out = os.path.join(tmp, "d.bin")
        dt, done = run(port, "/slow", out, segments=4, stop_at=6 * 1024 * 1024)
        check("确实中断了", not done)
        check("留下了续传现场", segs_exist(out))
        seg = out + ".part.seg"
        check("分片文件在", os.path.exists(seg) and os.path.getsize(seg) == SIZE)
        mp = out + ".part.seg.map"
        if os.path.exists(mp):
            import json
            with open(mp, encoding="utf-8") as f:
                m = json.load(f)
            print("     中断时已完成块: %s / 共 %d 块，耗时 %.2fs"
                  % (sorted(m.get("done") or []), len(core._seg_blocks(SIZE)), dt))
        else:
            print("     中断时还没有块完成，耗时 %.2fs" % dt)
        dt2, done2 = run(port, "/slow", out, segments=4)
        check("续传下完", done2)
        check("续传内容一致", sha_of(out) == SHA)
        check("续传后清理现场", not segs_exist(out))
        print("     续传耗时 %.2fs" % dt2)

        print("== 5. 环境变量强制单连接 ==")
        os.environ["VDL_SEGMENTS"] = "1"
        try:
            out = os.path.join(tmp, "e.bin")
            dt, done = run(port, "/fast", out)
            check("下完", done and sha_of(out) == SHA)
            check("没产生分片文件", not segs_exist(out))
        finally:
            os.environ.pop("VDL_SEGMENTS", None)

        print("== 6. 小文件不分片 ==")
        Q = "https://dl.pds.quark.cn/f/x"
        C = "https://cdn.example.com/f/x"
        check("网盘 64MB → 4 连接", core._seg_want(64 * 1024 * 1024, None, Q) == 4)
        check("普通 CDN 64MB → 单连接", core._seg_want(64 * 1024 * 1024, None, C) == 1)
        check("网盘小文件 → 单连接", core._seg_want(5 * 1024 * 1024, None, Q) == 1)
        check("显式指定优先", core._seg_want(64 * 1024 * 1024, 8, C) == 8)
        out = os.path.join(tmp, "g.bin")
        dt, done = run(port, "/fast", out)
        check("普通地址默认不走分片", done and sha_of(out) == SHA and not segs_exist(out))

        print("== 7. 取消要及时收手（不能有线程继续写盘）==")
        out = os.path.join(tmp, "f.bin")
        dt, done = run(port, "/slow", out, segments=4, stop_at=512 * 1024)
        check("确实取消了", not done)
        check("取消后立刻返回", dt < 1.5, "%.2fs" % dt)
        mp = out + ".part.seg.map"
        n_done = 0
        if os.path.exists(mp):
            import json
            with open(mp, encoding="utf-8") as f:
                n_done = len(json.load(f).get("done") or [])
        check("没有假完成", n_done < 5, "%d 块标记完成" % n_done)
        seg7 = out + ".part.seg"
        m1 = os.path.getmtime(seg7) if os.path.exists(seg7) else 0
        d1 = os.path.exists(mp) and os.path.getmtime(mp) or 0
        time.sleep(1.0)
        m2 = os.path.getmtime(seg7) if os.path.exists(seg7) else 0
        d2 = os.path.exists(mp) and os.path.getmtime(mp) or 0
        check("取消后不再写盘", m1 == m2 and d1 == d2)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果: %d 通过 / %d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
