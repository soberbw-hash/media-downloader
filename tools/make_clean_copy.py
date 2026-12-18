# -*- coding: utf-8 -*-
r"""一键生成「干净副本」：能直接发给别人的那一份。

以桌面上那份便携版为底（runtime / ffmpeg 都在里头，不用重打），
再把代码刷新到最新，最后清掉不该外传的东西：

  1. 不带 cookies\            —— 登录态是你自己的账号，不能跟文件一起发出去
  2. 不带 下载的文件\          —— 你下的视频是你的素材，不外传（空目录保留）
  3. history.json 清空        —— 你的下载记录不外传
  3b. 程序\downloads\ 清空     —— 开发机上下的歌/素材，跟 cookies 一样不能外传
  4. config.json 的下载目录指向副本自己的「下载的文件」，别人一开就能用
  5. 入口用相对路径的 音视频下载器-公司.bat —— .lnk 存的是本机绝对路径，
     拷到别人电脑上就是死链，不进分发包（自己的桌面版仍保留 .lnk）
  6. 确认包里带着 音视频下载器.exe —— 底包里缺了就从 tools/dist 补一份

用法：
    python tools/make_clean_copy.py                        # 默认放桌面
    python tools/make_clean_copy.py --dst "D:\Desktop\某目录"
    python tools/make_clean_copy.py --no-zip               # 只出文件夹，不压 zip
    python tools/make_clean_copy.py --src "D:\Desktop\音视频下载器"

默认产物：桌面\音视频下载器-副本\  和  桌面\音视频下载器-副本.zip
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# downloads 是程序运行时的默认落盘目录（paths.downloads_dir），开发机上攒着
# 自己下过的歌和素材；跟 cookies 一样属于「我的东西」，不能跟着包发出去
COPY_SKIP = {"cookies", "下载的文件", "downloads", "__pycache__", "logs"}
PRIVATE_QUEUE = {"queue.json", "queue.json.tmp", "history.json.tmp"}


def default_desktop():
    """桌面在哪：先问注册表（可能被重定向到 D 盘），拿不到就用用户目录下的 Desktop。"""
    if os.name == "nt":
        try:
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders")
            v, _ = winreg.QueryValueEx(k, "Desktop")
            p = os.path.expandvars(v)
            if os.path.isdir(p):
                return p
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def is_dev_leftover(name):
    """开发机上攒下来的东西，不能进发布包。

    便携版目录是「就地改、就地备份」的（*.bak-日期-备注、图标刷新标记、
    __pycache__），跟着底包一起拷就会把几年前的改版痕迹发给别人。
    体积不大但没意义，而且暴露内部迭代过程。
    """
    low = name.lower()
    return (".bak" in low or low.endswith((".pyc", ".tmp", ".swp", ".orig"))
            or low.startswith(".icon_refresh") or low in ("thumbs.db", "desktop.ini", ".runtime-port"))


def copy_base(src, dst):
    """把现有便携版整份拷过来，去掉登录态、下载的文件和开发残留。"""
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs
                   if d not in COPY_SKIP and d != "__pycache__" and not is_dev_leftover(d)]
        rel = os.path.relpath(root, src)
        target = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(target, exist_ok=True)
        for f in files:
            if f.lower() in PRIVATE_QUEUE or is_dev_leftover(f):
                continue
            shutil.copy2(os.path.join(root, f), os.path.join(target, f))
    os.makedirs(os.path.join(dst, "下载的文件"), exist_ok=True)


def refresh_code(dst):
    """用源码目录把副本里的代码刷成最新。runtime/exe/ffmpeg 是拷来的，不动。"""
    cmd = [sys.executable, os.path.join(BASE, "tools", "build_portable.py"),
           "--dst", dst, "--no-exe", "--reset-data"]
    r = subprocess.run(cmd, check=False)
    return r.returncode == 0


def ensure_exe(src, dst):
    """分发包里必须有启动器 exe；底包缺了就从 tools/dist 兜底补。"""
    name = "音视频下载器.exe"
    have = os.path.join(dst, name)
    if os.path.isfile(have):
        return True
    for cand in (os.path.join(src, name),
                 os.path.join(BASE, "tools", "dist", name)):
        if os.path.isfile(cand):
            shutil.copy2(cand, have)
            print("已补进启动器：%s -> %s" % (os.path.basename(cand), name))
            return True
    print("!! 包里没有 %s（底包和 tools/dist 都找不到），先打一份 exe 再打包" % name)
    return False


def clean(dst):
    """把副本里的账号痕迹和私人记录清掉，配置改成指向自己。"""
    app = os.path.join(dst, "程序")
    for junk in (".runtime-port",):
        try:
            os.remove(os.path.join(app, junk))
        except OSError:
            pass
    # 扩展同步记录里带着自己账号的平台/失败原因，清成全新状态
    es = os.path.join(app, "ext_state.json")
    try:
        with open(es, "w", encoding="utf-8") as f:
            f.write("{}")
    except OSError:
        pass
    # 1) 登录态一个字节都不能带出去（刷新代码那步会把开发机的 cookies 拷进来）
    ck = os.path.join(app, "cookies")
    if os.path.isdir(ck):
        shutil.rmtree(ck, ignore_errors=True)
        print("已清空 cookies（登录态不外传）")
    # 2) 下载记录清空
    hist = os.path.join(app, "history.json")
    try:
        with open(hist, "w", encoding="utf-8") as f:
            f.write("[]")
        print("已清空下载历史")
    except OSError as e:
        print("!! 历史没清成：", e)
    # 3) 下载目录写相对路径：server.py 会按包根目录解析。
    #    写死绝对路径的话，对方解压到别的盘就会把文件下到莫名其妙的地方。
    cfg = os.path.join(app, "config.json")
    data = {}
    if os.path.isfile(cfg):
        try:
            with open(cfg, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data["out_dir"] = "下载的文件"
    data["out_dir_set"] = True
    data.pop("music_dir", None)
    data["cookies_file"] = ""
    # 外发包的默认值：跟开发机 config.json 解耦，别人拿到手就是这个状态
    data["name_tpl"] = "{date}_{platform}_{author}_{title}"
    data["save_cover"] = False
    data["down_subs"] = False
    data["save_danmaku"] = False
    data["save_desc"] = False
    os.makedirs(os.path.join(dst, "下载的文件"), exist_ok=True)
    tmp = cfg + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, cfg)
    print("下载目录已指向包内的：", data["out_dir"])


def make_zip(dst, zip_path, arc_root="音视频下载器"):
    """整包压成 zip。

    文件名按 GBK 存（好压/360/资源管理器这些中文解压工具直接认，不会乱码），
    同时在 0x7075 扩展字段里带上 UTF-8 名，Python 的 zipfile 能读回正确的名字。
    arc_root 是 zip 里的顶层目录名，跟本地文件夹名解耦。
    """
    import struct
    import zipfile
    import zlib

    class GbkZipInfo(zipfile.ZipInfo):
        """文件名写 GBK 字节、不置 UTF-8 标志位的 ZipInfo。"""

        def _encodeFilenameFlags(self):
            try:
                return self.filename.encode("ascii"), self.flag_bits & ~0x800
            except UnicodeEncodeError:
                return self.filename.encode("gbk"), self.flag_bits & ~0x800

    base = os.path.abspath(dst)
    if os.path.exists(zip_path):
        os.remove(zip_path)
    print("正在压缩（包不小，几分钟）…")

    # 转成 DOS 时间元组；早于 1980 的（Windows 会显示成 1899-12-30）压到 1980-01-01
    def dos_time(path):
        t = time.localtime(os.path.getmtime(path))
        if t.tm_year < 1980:
            return (1980, 1, 1, 0, 0, 0)
        return t[:6]

    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        # 显式写目录条目，并带上真实时间戳。
        # 只写文件的话，Windows 资源管理器预览 zip 时目录会显示成 1899-12-30。
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            rel = os.path.relpath(dirpath, base).replace(os.sep, "/")
            arc = (arc_root + "/" + rel + "/") if rel != "." else (arc_root + "/")
            zi = GbkZipInfo(arc)
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = 0o40775 << 16 | 0x10  # Unix 目录位 + DOS directory 标记
            zi.date_time = dos_time(dirpath)
            u8 = arc.encode("utf-8")
            zi.extra = (struct.pack("<HH", 0x7075, 5 + len(u8)) + bytes([1])
                        + struct.pack("<I", zlib.crc32(arc.encode("gbk"))) + u8)
            z.writestr(zi, b"")

        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            filenames.sort()
            for fn in filenames:
                if fn.lower() in PRIVATE_QUEUE:
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                arcname = arc_root + "/" + rel
                zi = GbkZipInfo(arcname)
                zi.compress_type = zipfile.ZIP_DEFLATED
                # 0x7075 Info-ZIP Unicode Path：主名是 GBK 字节，这里补 UTF-8 正名
                u8 = arcname.encode("utf-8")
                zi.extra = (struct.pack("<HH", 0x7075, 5 + len(u8)) + bytes([1])
                            + struct.pack("<I", zlib.crc32(arcname.encode("gbk"))) + u8)
                with open(full, "rb") as f:
                    z.writestr(zi, f.read())
                count += 1
    mb = os.path.getsize(zip_path) / 1048576.0
    print("zip 完成：%d 个文件，%.1f MB -> %s" % (count, mb, zip_path))
    return zip_path


def main():
    ap = argparse.ArgumentParser(description="生成一份干净的、可以发给别人的副本")
    ap.add_argument("--dst", default="", help="副本放到哪（默认：桌面\\音视频下载器-副本）")
    ap.add_argument("--src", default="",
                    help="以哪份便携版为底（默认：桌面\\音视频下载器）")
    ap.add_argument("--no-zip", action="store_true", help="只出文件夹，不压 zip")
    a = ap.parse_args()

    desk = default_desktop()
    dst = (a.dst or "").strip().strip('"') or os.path.join(desk, "音视频下载器-副本")
    dst = os.path.abspath(dst)
    src = (a.src or "").strip().strip('"') or os.path.join(desk, "音视频下载器")
    src = os.path.abspath(src)

    if not os.path.isdir(os.path.join(src, "程序")):
        print("!! 没找到便携版：", src)
        print("   先做一份再生成副本：python tools/build_portable.py --dst \"%s\"" % src)
        return 1
    if os.path.abspath(dst) == src:
        print("!! 副本不能跟源目录是同一个")
        return 1

    print("底包：", src)
    copy_base(src, dst)
    print("已复制（不含 cookies / 下载的文件）")

    if not ensure_exe(src, dst):
        return 1
    if not refresh_code(dst):
        print("!! 刷新代码失败，副本可能是旧版。看上面的报错。")
        return 1
    clean(dst)

    # 入口：发给别人的包不能带 .lnk（它存的是这台机器的绝对路径，换台电脑就是死链）。
    # 根目录放一份相对路径的 bat，同事双击就能起；公司拦 exe 时也走它。
    if os.name == "nt":
        try:
            lnk = os.path.join(dst, "音视频下载器-公司.lnk")
            if os.path.isfile(lnk):
                os.remove(lnk)
            src_bat = os.path.join(dst, "程序", "音视频下载器-公司.bat")
            if os.path.isfile(src_bat):
                shutil.copy2(src_bat, os.path.join(dst, "音视频下载器-公司.bat"))
        except OSError as e:
            print("!! 生成通用入口失败：", e)
        subprocess.run(["attrib", "+h", os.path.join(dst, "程序")], check=False)

    total = sum(os.path.getsize(os.path.join(r_, f))
                for r_, _, fs in os.walk(dst) for f in fs)
    print("副本完成：%.1f MB -> %s" % (total / 1048576.0, dst))

    if not a.no_zip:
        make_zip(dst, dst + ".zip", arc_root="音视频下载器")
    print("\n把 %s（或那个 zip）发给对方，解压后双击「音视频下载器.exe」；" % os.path.basename(dst))
    print("公司电脑拦 exe 就双击「音视频下载器-公司.bat」。什么都不用装。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
