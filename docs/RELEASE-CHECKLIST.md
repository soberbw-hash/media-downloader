# 发版清单

目标：**用户能确认自己下载的是官方包、能验证包没坏，出问题能撤回。**

每项都要能复核，打勾前先看到实际输出，不能只写一句「已发布」。

真实耗时参考（230MB 的 Windows 包，公司网络）：构建 3 分钟、上传 37 分钟、Mac 构建 1 分钟。
所以**先上传再干别的**，别等到最后卡在上传上。

---

## 1. 版本号（三处必须一致）

```bash
cd /tmp/vdl-src
cat version.txt                       # 1.24.x
grep -m1 'APP_VERSION' server.py      # APP_VERSION = "1.24.x"
```

- [ ] 两处号码相同，且比上一版大（只增不减，修复走 patch 位）。
- [ ] 桌面便携版的这两个文件也已同步（`D:\Desktop\音视频下载器\程序\`），否则打出来的包版本号会回退。
- [ ] 同步前先备份：`cp core.py core.py.bak-<日期>-<原因>`（server.py / version.txt 同理）。

## 2. 构建

```bash
cd /tmp/vdl-src
python tools/make_clean_copy.py \
  --dst "C:/Users/7478/AppData/Local/Temp/vdl-build/音视频下载器" \
  --src "D:/Desktop/音视频下载器"
```

- [ ] 源码目录里要有 `config.json` 和 `history.json`（仓库不跟踪，缺了会报「源码里少」）。
      缺的话从便携版拷一份 `config.json`，`history.json` 写 `[]` 即可。
- [ ] 输出末尾有 `自检通过：N 个代码文件齐全` 和 `zip 完成：… MB`。
- [ ] **忽略「没找到 Electron 运行时」这句提示**。它是误报：底包里的
      `electron/` 和 `electron-dist/` 会被 copy_base 带进包里（73 个文件），
      构建脚本只检查源码目录，所以看不到。

## 3. 包内冒烟（不冒烟不发）

```bash
cd "/tmp/vdl-build/音视频下载器"
cat 程序/version.txt && grep -m1 'APP_VERSION' 程序/server.py
for d in 程序/electron 程序/electron-dist 程序/bin 程序/runtime 程序/web; do
  printf "%-22s " "$d"; [ -d "$d" ] && echo "OK $(find "$d" -type f|wc -l)" || echo "缺失"
done
printf "cookies: "; find 程序/cookies -type f 2>/dev/null | wc -l
cat 程序/history.json; find 下载的文件 -type f 2>/dev/null | wc -l
程序/bin/ffmpeg.exe -version | head -1
```

- [ ] 版本号是新的（不是上一版）。
- [ ] 五个目录都在，Electron 约 73 个文件。
- [ ] **隐私三项全空**：cookies 0 个、history 是 `[]`、下载的文件 0 个。
- [ ] ffmpeg 能打印版本。

再起一次真实服务（隔离实例，别抢用户正在用的 8765）：

```bash
export VDL_FORCE_NEW=1 VDL_PORT_FILE=/tmp/vdl-port.txt
程序/runtime/python.exe 程序/server.py server &
# 等 /tmp/vdl-port.txt 出现，读端口
curl -s "http://127.0.0.1:$PORT/api/state" | head -c 200
curl -s -o /dev/null -w "%{http_code}\n" "http://127.0.0.1:$PORT/"
curl -s -o /dev/null -w "%{http_code}\n" "http://127.0.0.1:$PORT/api/touch"
kill %1
```

- [ ] 三个请求都是 200，`/api/state` 里的 `out_dir` 指向**包内**的 `下载的文件`。

## 4. 生成校验值

给用户一个核对手段：下完 230MB 的包，能确认没下坏、没被替换。

**上传前先算本地的 zip**（发现文件损坏用）：

```bash
cd /tmp/vdl-src
python tools/sums.py "/tmp/vdl-build/VideoDL-<版本>-Windows.zip"
```

**上传后再从 GitHub 拿官方摘要**（dmg 是 Mac CI 构建的，本地没有，只能这样拿）：

```bash
gh api repos/soberbw-hash/media-downloader/releases/tags/v<版本> \
  --jq '.assets[] | "\(.name)|\(.size)|\(.digest)"'
```

- [ ] 拿到的 `digest` 与上传前本地算的 zip 哈希**一致**；不一致说明上传过程坏了，重传。
- [ ] 把两个 asset 的完整 64 位哈希（去掉 `sha256:` 前缀）写进发布说明，别省略。
- [ ] 说明里给用户一行核对命令：
      Windows `certutil -hashfile <包> SHA256`、macOS `shasum -a 256 <包>`。

## 5. 发布

先建页再上传（顺序不能反：Mac workflow 靠 tag 触发，tag 必须先在远端存在）。

```bash
cd /tmp/vdl-src
gh release create v<版本> --title "音视频下载器 v<版本> · Windows + Mac" \
  --notes-file /tmp/vdl-build/notes.md --repo soberbw-hash/media-downloader
gh release upload v<版本> "/tmp/vdl-build/VideoDL-<版本>-Windows.zip" \
  --repo soberbw-hash/media-downloader --clobber      # 后台跑，约 40 分钟
```

- [ ] 上传放后台（`run_in_background`），不要占着会话干等。
- [ ] 上传期间等 Mac workflow：`gh run list -R soberbw-hash/media-downloader`
- [ ] Mac workflow 跑完会产生 dmg，**它会把发布说明覆盖成模板**。

## 6. 补回发布说明（容易忘）

```bash
gh release edit v<版本> -R soberbw-hash/media-downloader --notes-file /tmp/vdl-build/notes.md
gh release view v<版本> -R soberbw-hash/media-downloader --json body -q '.body' | head -6
```

- [ ] 说明开头是「这一版改了什么」，不是 workflow 的模板文案。
- [ ] 说明里的功能与实际行为一致，不写没做的功能。
- [ ] **存档到仓库**：`cp /tmp/vdl-build/notes.md docs/releases/v<版本>.md`

  为什么要存：GitHub 上的旧 release 迟早会被删（只留最新），说明会跟着消失。
  1.24.12~1.24.15 就是这么丢的。存进仓库后，翻 git 历史还能查到每版改了什么。

## 7. 校验（发完必须验，不能只看上传成功）

```bash
gh release view v<版本> -R soberbw-hash/media-downloader --json assets \
  -q '.assets[] | "\(.name)  \((.size/1048576*10|floor)/10) MB  \(.state)"'
for n in "VideoDL-<版本>-Windows.zip" "VideoDL-<版本>-Apple-M-Mac.dmg"; do
  curl -sIL -m 25 -o /dev/null -w "%{http_code}  $n\n" \
    "https://github.com/soberbw-hash/media-downloader/releases/download/v<版本>/$n"
done
gh release list -R soberbw-hash/media-downloader --limit 5     # Latest 要指向新版本
```

- [ ] 两个资产都是 `uploaded`，大小与本地一致（Windows 约 230MB、Mac 约 64MB）。
- [ ] 两个下载链接都返回 200。
- [ ] Latest 标记在新版本上。

- [ ] 自动更新认得出版：拿上一版去 check，应返回 `has_update=true` 且资产名是新的。

```bash
cd "D:/Desktop/音视频下载器/程序"
runtime/python.exe -c "import sys;sys.path.insert(0,'.');import updater,json;print(json.dumps(updater.check('<上一版>'),ensure_ascii=False)[:300])"
```

- [ ] tag 指向与本地 HEAD 一致：`gh api repos/soberbw-hash/media-downloader/git/ref/tags/v<版本> --jq .object.sha`。

## 8. 清理（留一个版本就够）

- [ ] 旧 release 与 tag 删掉，只留最新：
      `gh release delete v<旧版> -R ... --yes --cleanup-tag`
- [ ] 本地临时产物走回收站（`%TEMP%\vdl-build` 里的副本和 zip，约 1GB）。
- [ ] 桌面只留一个便携版文件夹 + 一个快捷方式，没有散落的 zip。
- [ ] 工作日志追加一条：版本、资产大小、校验结果、踩了什么坑。

## 回滚

- 发现严重回归时，不要改版本号重发，直接把新 release 标成 prerelease 并在说明顶部写清问题，
  然后从上一版 tag 重新发一版（patch 号 +1）。
- Windows 包上传慢，回滚成本高，所以**第 3 步的冒烟不能省**。
