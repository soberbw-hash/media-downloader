# -*- coding: utf-8 -*-
"""本地接口来源校验回归：挡住恶意网页跨站往下载器写东西（CSRF / cookie 注入）。

跑法：python tests/test_origin_guard.py
"""
import http.client
import os
import socketserver
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VDL_FORCE_NEW", "1")
os.environ.setdefault("VDL_NO_AUTO_UPDATE", "1")
import server  # noqa: E402

ok = 0


def log(*a):
    print(*a, flush=True)


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    log("  OK", msg)


PORT = 18765

log("=== 1. 来源判定（纯函数） ===")
allow = lambda *a, **k: server.origin_allowed(*a, **k)[0]

# 本机界面：本机 host + 端口必须与服务一致
check(allow("http://127.0.0.1:8765", port=8765), "本机 127.0.0.1 同端口 → 放行")
check(allow("http://localhost:8765", port=8765), "localhost 同端口 → 放行")
check(not allow("http://127.0.0.1:9999", port=8765), "本机 host 但端口不对 → 拒绝")
check(not allow("http://evil.com:8765", port=8765), "外部域名 → 拒绝")
check(not allow("https://evil.com", port=8765), "https 外部域名 → 拒绝")

# 浏览器扩展
check(allow("chrome-extension://abcdef", port=8765), "Chrome 扩展 → 放行")
check(allow("moz-extension://abcdef", port=8765), "Firefox 扩展 → 放行")
check(allow("chrome-extension://abcdef", sec_fetch_site="cross-site", port=8765),
      "扩展的跨站标记不影响放行（扩展本来就是跨源调本机）")

# 无 Origin：原生调用 / curl
check(allow("", port=8765), "无 Origin 无站点标记 → 放行（curl / 书签）")
check(not allow("", "cross-site", 8765), "跨站请求即使藏了 Origin → 拒绝")
check(allow("", "same-origin", 8765), "同源 → 放行")

# 危险伪造源
check(not allow("null", port=8765), "Origin: null（sandbox iframe）→ 拒绝")
check(not allow("javascript:alert(1)", port=8765), "javascript: 伪协议 → 拒绝")
check(not allow("http://[::1]:8765@evil.com/", port=8765), "userinfo 伪装本机 → 拒绝")
check(not allow("http://127.0.0.1:abc", port=8765), "畸形端口 → 拒绝")
check(not allow("data:text/html,x", port=8765), "data: URL → 拒绝")

log("=== 2. CORS 回显只给可信来源 ===")
_, echo_local = server.origin_allowed("http://127.0.0.1:8765", port=8765)
_, echo_evil = server.origin_allowed("https://evil.com", port=8765)
check(echo_local == "http://127.0.0.1:8765", "本机来源回显具体 Origin")
check(echo_evil == "", "恶意来源没有可回显的 Origin（不会拿到 *）")

log("=== 3. 真实 HTTP：恶意来源被 403 ===")


class Srv(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_port = self.server_address[1]


srv = Srv(("127.0.0.1", 0), server.Handler)
port = srv.server_address[1]
th = threading.Thread(target=srv.serve_forever, daemon=True)
th.start()


def req(method, path, headers=None, body=""):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = dict(headers or {})
    if body and "Content-Type" not in h:
        h["Content-Type"] = "application/json"
    c.request(method, path, body=body.encode() if body else None, headers=h)
    r = c.getresponse()
    data = r.read().decode("utf-8", "replace")
    out = (r.status, dict(r.getheaders()), data)
    c.close()
    return out


try:
    payload = '{"blocks":[{"text":"https://example.com/x.mp4"}]}'

    status, hdrs, body = req("POST", "/api/add", {
        "Origin": "https://evil.com", "Sec-Fetch-Site": "cross-site"}, payload)
    check(status == 403, "恶意站点 POST /api/add → 403（实际 %d）" % status)
    check("来源不被允许" in body, "返回明确原因，不静默吞掉")

    status, hdrs, body = req("POST", "/api/add", {
        "Origin": "null", "Sec-Fetch-Site": "cross-site"}, payload)
    check(status == 403, "Origin: null → 403")

    status, hdrs, body = req("POST", "/api/add", {}, payload)
    check(status == 200, "无 Origin 的原生调用 → 正常通过")

    status, hdrs, body = req("OPTIONS", "/api/login/extension", {
        "Origin": "https://evil.com",
        "Access-Control-Request-Method": "POST"})
    check(status == 204 and hdrs.get("Access-Control-Allow-Origin") is None,
          "恶意站点预检 → 无 CORS 许可")

    status, hdrs, body = req("OPTIONS", "/api/login/extension", {
        "Origin": "chrome-extension://abcdef",
        "Access-Control-Request-Method": "POST"})
    check(hdrs.get("Access-Control-Allow-Origin") == "chrome-extension://abcdef",
          "扩展预检 → 回显自己的 Origin（不是 *）")

    status, hdrs, body = req("GET", "/api/ping", {"Origin": "https://evil.com"})
    check(status == 200, "只读的 ping 不受影响（扩展探活照常）")

    status, hdrs, body = req("GET", "/api/state?clear=1", {
        "Origin": "https://evil.com", "Sec-Fetch-Site": "cross-site"})
    check(status == 403, "跨站触发清记录 → 403")

    status, hdrs, body = req("GET", "/api/state", {"Origin": "https://evil.com"})
    check(status == 200, "只读的 state → 正常")
finally:
    srv.shutdown()
    srv.server_close()
    th.join(timeout=3)

log("")
log("全部通过：%d 项" % ok)
print("ALL PASS")
