# -*- coding: utf-8 -*-
"""电子书筛选条「两排挤在一起」的回归。

现场：类型排（全部/音乐/…/电子书）是 .mplats，没有下边距；
筛选排 .bookfilter 当年是 margin-top: 0、行距 9px，且胶囊比上一排矮 3px。
结果两排几乎贴住（实测像素间隙 ≈ 0），看着像一整块糊在一起。

这里不靠肉眼：把 style.css 里两个选择器的声明真解析出来算数——
上下间距够不够、两排胶囊是不是同高、换行（窄窗）时行距还在不在。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OK = [0]
FAIL = []


def check(cond, name, detail=""):
    if cond:
        OK[0] += 1
        print("  ok  " + name)
    else:
        FAIL.append(name + (" (%s)" % detail if detail else ""))
        print("  FAIL " + name + ("  <- %s" % detail if detail else ""))


def read(p):
    with open(os.path.join(ROOT, p), "r", encoding="utf-8") as f:
        return f.read()


CSS = re.sub(r"/\*.*?\*/", "", read("web/style.css"), flags=re.S)


def decls(selector):
    """取某个选择器的声明块，解析成 dict（只认顶层单层块，够用）。"""
    m = re.search(re.escape(selector) + r"\s*\{([^{}]*)\}", CSS)
    if not m:
        return None
    out = {}
    for part in m.group(1).split(";"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        out[k.strip().lower()] = v.strip()
    return out


def px(val, default=None):
    m = re.match(r"^\s*(-?[\d.]+)px\s*$", val or "")
    if m:
        return float(m.group(1))
    if (val or "").strip() in ("0",):
        return 0.0
    return default


def gap_row(val):
    """gap: 12px / gap: 12px 22px → 行距（flex 的第一值是 row-gap）。"""
    parts = (val or "").split()
    if not parts:
        return None
    return px(parts[0])


print("=== 1. 筛选条与上一排之间的间距 ===")
bf = decls(".bookfilter")
check(bf is not None, ".bookfilter 样式存在")
if bf:
    margin = (bf.get("margin") or "").split()
    top = px(margin[0]) if margin else None
    bottom = px(margin[2]) if len(margin) >= 3 else (px(margin[0]) if margin else None)
    check(top is not None and top >= 10,
          "筛选排有足够的 margin-top（当前 %s）" % bf.get("margin"), bf.get("margin"))
    check(bottom is not None and bottom >= 8,
          "筛选排与下方提示留了空隙（当前 %s）" % bf.get("margin"), bf.get("margin"))
    r = gap_row(bf.get("gap"))
    check(r is not None and r >= 10,
          "窄窗换行时的行距够（当前 gap: %s）" % bf.get("gap"), bf.get("gap"))
    check("wrap" in (bf.get("flex-wrap") or ""), "宽屏放不下时可以整组换行")
    check(bf.get("align-items") == "center", "整排按中线对齐，不上下错位")

print("=== 2. 两排胶囊必须同高 ===")
plat = decls(".plat")
bfp = decls(".bookfilter .bf")
check(plat is not None and bfp is not None, "两排胶囊样式都存在")
if plat and bfp:
    hp, hb = px(plat.get("height")), px(bfp.get("height"))
    check(hp is not None, ".plat 有固定高度（当前 %s）" % plat.get("height"))
    check(hb is not None, ".bf 改成固定高度，不再靠 padding 撑（当前 %s）"
          % bfp.get("height"))
    check(hp and hb and abs(hp - hb) < 0.5,
          "两排胶囊等高（%.0f vs %.0f）" % ((hp or -1), (hb or -1)))
    check("inline-flex" in (bfp.get("display") or "")
          and (bfp.get("align-items") or "") == "center",
          "胶囊内文字垂直居中，不靠 line-height 撞运气")
    check("padding" in bfp and "0 11px" in (bfp.get("padding") or "").replace("  ", " "),
          "左右内距与类型胶囊一致（当前 %s）" % bfp.get("padding"))

print("=== 3. 窄窗不叠字的老约束还在 ===")
grp = decls(".bf-group")
check(grp is not None, ".bf-group 样式存在")
if grp:
    check("nowrap" in (grp.get("white-space") or ""), "组内不折行")
    check((grp.get("flex") or "").startswith("0 0 auto"), "组不允许被压缩")
if bfp:
    check((bfp.get("flex") or "").startswith("0 0 auto"), "胶囊不允许被压扁")
    check("nowrap" in (bfp.get("white-space") or ""), "胶囊文字不折行")
    check(px(bfp.get("height")) and px(bfp.get("height")) >= 24,
          "胶囊高度没被压到挤字（当前 %s）" % bfp.get("height"))

print("=== 4. 实测算一遍：两排之间的净间距 ===")
if plat and bfp and bf:
    hp = px(plat.get("height")) or 0
    hb = px(bfp.get("height")) or 0
    margin = (bf.get("margin") or "").split()
    top = px(margin[0]) if margin else 0
    # .mplats 自己没有下边距（只有 margin-top），所以净间距就是筛选排的 margin-top
    plat_d = decls(".mplats") or {}
    pm = (plat_d.get("margin") or plat_d.get("margin-bottom") or "").split()
    plat_bottom = px(pm[0]) if pm else 0
    net = (top or 0) + (plat_bottom or 0) + max(0.0, hb - hp) / 2.0
    print("  类型排胶囊 %.0fpx / 筛选排胶囊 %.0fpx / 净间距 ≈ %.1fpx" % (hp, hb, net))
    check(net >= 12, "上下两排净间距 >= 12px（当前 %.1fpx）" % net, "%.1f" % net)
    check(hb >= hp - 0.5, "筛选胶囊不比类型胶囊矮（矮了会显得塌）")

print("\n=== %d 项通过，%d 项失败 ===" % (OK[0], len(FAIL)))
for f in FAIL:
    print("  - " + f)
sys.exit(1 if FAIL else 0)
