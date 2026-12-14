# -*- coding: utf-8 -*-
"""电子书搜索「搜不到」回归：中文关键词、空结果缓存、失败原因提示。

现场：用户在电子书档搜「余华」，只看到两行「没搜到，换个关键词」，
其实是唯一的书源没连上 / 返回 0 条，后端 sources 里明明有人话原因，
前端却吞掉了；而且空结果还被缓存 10 分钟，越搜越死。

这里不连外网（公司网络不稳），用打桩 + 源码断言覆盖三件事：
  1. Open Library 的中文两字词补丁仍在（裸词 422，补空格才 200）
  2. 聚合搜索空结果不写缓存（网络恢复后能立刻重试）
  3. 前端单源失败时把后端 msg 显示出来，而不是千篇一律「换个关键词」

跑法：python tests/test_book_search.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("  OK", msg)


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


print("=== 1. Open Library 中文两字词补丁 ===")
sources_src = read("sources.py")
check("len(term) < 3" in sources_src and 'term += " "' in sources_src,
      "少于 3 字符补尾空格（'余华'/'三体' 裸词会被 Open Library 拒 422）")

import sources as sources_mod
import aggregate

# 用打桩替代真实网络：验证补空格确实发生、且能拿到结果
_orig = sources_mod._fetch_json
seen = {}


def fake_fetch(url, proxy=""):
    seen["url"] = url
    return {"docs": [{"key": "/works/OL1W", "title": "活着",
                      "author_name": ["余华"], "first_publish_year": 1993,
                      "cover_i": 123, "ia": ["huozhe"], "isbn": [],
                      "language": ["chi"]}]}


sources_mod._fetch_json = fake_fetch
try:
    rows = sources_mod._openlibrary("余华", 8, {}, "")
finally:
    sources_mod._fetch_json = _orig
check(len(rows) == 1 and rows[0]["title"] == "活着", "中文两字词能解析出书目")
check("%E4%BD%99%E5%8D%8E%20" in seen.get("url", "") or "+" in seen.get("url", ""),
      "查询尾部补了空格（绕开 422）")

print("=== 2. 空结果不缓存 ===")
# 直接读源码断言：只在有 items 时才写缓存；空结果要 pop 掉
agg_src = read("aggregate.py")
seg = agg_src[agg_src.index("out = _snapshot(state, kw, limit, token)"):
              agg_src.index("def more(token):")]
check("if out.get(\"items\"):" in seg and "_CACHE.pop(key, None)" in seg,
      "首屏空结果不写缓存，且会清掉旧缓存（下次能重试）")

# 行为验证：造一个必定返回 0 条的源，搜两次都应真的跑（不吃缓存）
calls = []


def empty_src(src, kw, limit, cfg, proxy):
    calls.append(kw)
    return []


orig_run = sources_mod.run_source
sources_mod.run_source = empty_src
try:
    aggregate.clear_cache()
    a = aggregate.search("zzzznomatch", limit=8, source_ids=["openlibrary"], cfg={})
    b = aggregate.search("zzzznomatch", limit=8, source_ids=["openlibrary"], cfg={})
finally:
    sources_mod.run_source = orig_run
    aggregate.clear_cache()
check(len(calls) == 2, "连续两次空结果都真跑了源（没被 10 分钟缓存挡住），调用 %d 次" % len(calls))
check(a.get("items") == [] and b.get("items") == [], "两次结果都是空（符合预期）")

print("=== 3. 前端把失败原因显示出来 ===")
app = read("web/app.js")
fn = app[app.index("function singleSourceProblem"):app.index("// 「全部」：先问后端这关键词")]
check("sourceIdsFor(lastMode)" in fn, "电子书/音效虽 vPlat=all，也按实际单源判断")
check("if (s.msg) return s.msg" in fn, "后端给的人话原因直接显示（如『Open Library 没找到符合条件的《…》』）")
check("mEmptyText = singleSourceProblem(r)" in app[app.index("async function pullMore"):],
      "慢源补完仍为空时也用真实原因，不写死『换个关键词』")

print("\n全部通过：%d 项" % ok)
