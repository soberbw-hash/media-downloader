/* 音视频下载器 · 浏览器扩展（后台）
 *
 * 两件事：
 *  ① 把浏览器里已登录的账号同步到本机软件（原来的活，没动）；
 *  ② 网页上点了小圆钮之后，把抓到的那条视频地址投给本机软件；
 *     软件没开就先拽起来，起来之后再投。
 *
 * 全程只跟本机 127.0.0.1 说话，不上传、不落盘到别处。
 * 服务端口在 8765~8785 里挑，实际在跑的那个会记下来，下次先试它。
 */

const EXT_VERSION = "1.2.10";   // 兜底用；真正判断一律以浏览器实际加载的 manifest 为准
const MY_VERSION = (typeof chrome !== "undefined" && chrome.runtime &&
                    chrome.runtime.getManifest && chrome.runtime.getManifest().version)
                   || EXT_VERSION;

const PLATFORMS = [
  { id: "xiaohongshu",   domains: ["xiaohongshu.com"] },
  { id: "instagram",     domains: ["instagram.com"] },
  { id: "douyin",        domains: ["douyin.com"] },
  { id: "kuaishou",      domains: ["kuaishou.com"] },
  { id: "bilibili",      domains: ["bilibili.com"] },
  { id: "weibo",         domains: ["weibo.com", "weibo.cn"] },
  { id: "music_netease", domains: ["music.163.com"] },
  { id: "music_qqmusic", domains: ["qq.com"] },
  { id: "suno",          domains: ["suno.com", "suno.ai"] },
  /* 元宝：hy_token / hy_user 是视频号本地解析的登录态。实测这两个 cookie
     挂在父域 .tencent.com 下，只按 yuanbao.tencent.com 取会漏。 */
  { id: "yuanbao",       domains: ["yuanbao.tencent.com"],
    parent: { domain: "tencent.com", names: ["hy_token", "hy_user"] } },
  /* 网盘：cookie 名各站不同，但都很长一串；只在本机存，用来取分享直链 */
  { id: "baidu",         domains: ["baidu.com"] },
  { id: "quark",         domains: ["quark.cn"] },
  { id: "uc",            domains: ["uc.cn"] },
  { id: "xunlei",        domains: ["xunlei.com"] },
  { id: "123pan",        domains: ["123pan.com", "123865.com", "123684.com", "123pan.cn"] },
  { id: "pan115",        domains: ["115.com", "115cdn.com"] },
  { id: "c139",          domains: ["139.com"] },
  { id: "guangya",       domains: ["guangyapan.com", "guangyapan.cn"] }
];

const PORT_MIN = 8765;
const PORT_MAX = 8785;
const ALARM = "vdl-sync";
const UPDATE_ALARM = "vdl-update";   // 跟账号同步分开：关掉同步也得继续查新版本
const MAX_PER_SITE = 400;
const PROTO_LINK = "videodl://open";

/* ---------------- 自更新 ----------------
   软件热更新会把新版扩展文件盖到磁盘上，但 Chrome/Edge 里「加载未打包」的那份
   不会跟着变，得 reload 一次才生效。这里让扩展自己去比对：探活时后端把磁盘上
   的版本随 ping 一起带回来（ext_version），比自己新就 reload —— reload 会重新
   从磁盘读文件，于是用户不用再手动去 chrome://extensions 点刷新。

   几点边界：
   - 版本按数字段比，别用字符串（1.10.0 得比 1.9.9 大）；
   - 只在空闲时 reload，别把正在投递的下载和同步打断；
   - 用户正开着弹窗时先不 reload（弹窗会突然关掉、看着像崩了），等弹窗收起再补；
   - reload 后版本就追上了，不会再触发；同一版连试两次还追不上就停手，留手动提示，
     别没完没了地重启自己。 */

/* a > b 返回 1，a < b 返回 -1，相等 0。只认数字段，忽略后缀。 */
function verCmp(a, b) {
  const pa = String(a || "").split(".").map(x => parseInt(x, 10) || 0);
  const pb = String(b || "").split(".").map(x => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const x = pa[i] || 0, y = pb[i] || 0;
    if (x > y) return 1;
    if (x < y) return -1;
  }
  return 0;
}

let busy = 0;                       // 正在投递 / 同步时不 reload
let lastCheckAt = 0;

/* 弹窗现在是开着的吗？Chrome 116+ 有 runtime.getContexts，老浏览器拿不到就当没开。 */
async function popupIsOpen() {
  try {
    if (!chrome.runtime.getContexts) return false;
    const cs = await chrome.runtime.getContexts({ contextTypes: ["POPUP"] });
    return !!(cs && cs.length);
  } catch (e) {
    return false;
  }
}

async function checkUpdate() {
  const now = Date.now();
  if (now - lastCheckAt < 5000) return;   // 别频繁打扰后端
  lastCheckAt = now;

  const port = await findPort();
  if (!port) return;                       // 软件没开，等下次

  let diskVer = "";
  try {
    const r = await fetch(`http://127.0.0.1:${port}/api/ping`, {
      cache: "no-store"
    });
    if (r.ok) {
      const d = await r.json();
      diskVer = d && d.ext_version ? String(d.ext_version) : "";
    }
  } catch (e) {
    return;
  }
  if (!diskVer || verCmp(diskVer, MY_VERSION) <= 0) {
    // 已经追上了（或没新版）：把上次试 reload 的记录清掉
    try { await chrome.storage.local.remove("reloadTry"); } catch (e) {}
    return;  // 一样或更旧，不动
  }

  if (busy > 0) {
    // 手上有活，等这一轮忙完再补一次检查，别把下载投到一半打断
    setTimeout(() => { lastCheckAt = 0; checkUpdate(); }, 15000);
    return;
  }

  // 用户正在看弹窗：这会儿 reload 弹窗会直接消失，体验很差。隔几秒再看
  if (await popupIsOpen()) {
    setTimeout(() => { lastCheckAt = 0; checkUpdate(); }, 3000);
    return;
  }

  // 同一版最多试两次 reload。浏览器没从磁盘重新读（或磁盘上文件没换成）
  // 时，重试也追不上，再刷只会让用户觉得扩展老在重启 —— 停手，留手动提示。
  let tries = 0;
  try {
    const d = await chrome.storage.local.get("reloadTry");
    const rt = d && d.reloadTry;
    tries = (rt && rt.ver === diskVer && rt.n) ? (rt.n | 0) : 0;
  } catch (e) {}
  if (tries >= 2) {
    await chrome.storage.local.set({
      updateState: "manual",
      updateTip: "扩展已更新到 " + diskVer + "，去 chrome://extensions 点一次刷新"
    });
    return;
  }

  try {
    await chrome.storage.local.set({
      updateState: "reloading",
      reloadTry: { ver: diskVer, n: tries + 1, at: Date.now() }
    });
    chrome.runtime.reload();
  } catch (e) {
    // reload 走不通就留个提示，让人自己去扩展页点一下
    await chrome.storage.local.set({
      updateState: "manual",
      updateTip: "扩展已更新到 " + diskVer + "，去 chrome://extensions 点一次刷新"
    });
  }
}

/* ---------------- 端口探测 ---------------- */

async function probe(port) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 260);
  try {
    const r = await fetch(`http://127.0.0.1:${port}/api/ping`, {
      signal: ctl.signal, cache: "no-store"
    });
    if (!r.ok) return false;
    const d = await r.json();
    return !!(d && d.ok === true);
  } catch (e) {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/* 21 个端口串着试，最坏要等十几秒 —— 点一下下载不能等那么久。
   先试上次记住的那个，没命中就全部并行探一遍，整体三四百毫秒出结果。 */
async function findPort() {
  try {
    const saved = await chrome.storage.local.get("port");
    if (saved && saved.port && (await probe(saved.port))) return saved.port;
  } catch (e) { /* 读不到就往下走 */ }

  const jobs = [];
  for (let p = PORT_MIN; p <= PORT_MAX; p++) {
    jobs.push(probe(p).then((ok) => (ok ? p : 0)));
  }
  const hits = await Promise.all(jobs);
  const port = hits.find(Boolean) || 0;
  if (port) {
    try { await chrome.storage.local.set({ port: port }); } catch (e) {}
  }
  return port;
}

/* ---------------- 登录态同步 ---------------- */

async function collect() {
  const items = [];
  const missing = [];          // 浏览器里一项 cookie 都没有的平台：同步时也要报给软件，面板才说得清为什么未登录
  for (const s of PLATFORMS) {
    const seen = new Set();
    const list = [];
    for (const dom of s.domains) {
      // 按域取一次、再按站点 URL 取一次：百度这类登录态挂在 .baidu.com 上，
      // 单靠 domain 查询在个别版本上会漏，两种查法合起来最稳
      for (const q of [{ domain: dom }, { url: `https://${dom}/` }]) {
        try {
          const cs = await chrome.cookies.getAll(q);
          for (const c of cs || []) {
            const key = c.name + "|" + c.domain + "|" + c.path;
            if (seen.has(key)) continue;
            seen.add(key);
            list.push({
              name: c.name,
              value: c.value,
              domain: c.domain,
              path: c.path,
              secure: !!c.secure,
              expirationDate: c.expirationDate || 0
            });
          }
        } catch (e) {
          // 某个站点没授权 / 没登录，跳过就行，别让整批失败
        }
      }
    }
    // 有些登录态挂在父域上（如元宝的 hy_token 在 .tencent.com），子域查询取不到，
    // 按名字在父域里再精确捞一遍
    if (s.parent) {
      for (const nm of (s.parent.names || [])) {
        try {
          const cs = await chrome.cookies.getAll({ domain: s.parent.domain, name: nm });
          for (const c of cs || []) {
            const key = c.name + "|" + c.domain + "|" + c.path;
            if (seen.has(key)) continue;
            seen.add(key);
            list.push({
              name: c.name,
              value: c.value,
              domain: c.domain,
              path: c.path,
              secure: !!c.secure,
              expirationDate: c.expirationDate || 0
            });
          }
        } catch (e) { /* 没授权/没登录，跳过 */ }
      }
    }
    if (!list.length) { missing.push(s.id); continue; }
    items.push({ platform: s.id, cookies: list.slice(0, MAX_PER_SITE) });
  }
  return { items, missing };
}

async function syncAll() {
  busy++;
  try {
    return await syncAllInner();
  } finally {
    busy--;
  }
}

async function syncAllInner() {
  const port = await findPort();
  if (!port) {
    const out = { ok: false, msg: "没找到正在运行的下载器，先把它打开", results: [] };
    await chrome.storage.local.set({ lastSync: Date.now(), lastMsg: out.msg });
    return out;
  }
  const { items, missing } = await collect();
  let out;
  try {
    const r = await fetch(`http://127.0.0.1:${port}/api/login/extension`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-VDL-Ext": "1" },
      body: JSON.stringify({
        ext_version: MY_VERSION,
        platforms: PLATFORMS.map(p => p.id),
        items, missing
      })
    });
    out = await r.json();
  } catch (e) {
    out = { ok: false, msg: "连不上下载器：" + String(e), results: [] };
  }
  await chrome.storage.local.set({
    lastSync: Date.now(),
    lastMsg: out.msg || (out.ok ? "同步完成" : "同步失败")
  });
  return out;
}

/* ---------------- 网页抓地址 ---------------- */

/* 只按后缀认媒体，不按 MIME：不少 CDN 的 m3u8 响应头是 text/plain。
   但抖音/头条的 CDN 视频流地址没有 .mp4 后缀（见下），只靠后缀会全漏。 */
const MEDIA_RE = /\.(m3u8|m3u|mp4|webm|mov|flv|m4v|m4s|m4a|mp3)(?:[?#]|$)/i;

/* 字节系 CDN 的分离流（抖音网页版/精选/热点榜都在用）：
     https://v11-weba.douyinvod.com/<sig>/<ts>/video/tos/cn/tos-cn-ve-15/<id>/media-video-hvc1/?a=...&mime_type=video_mp4
     https://v11-weba.douyinvod.com/<sig>/<ts>/video/tos/cn/tos-cn-ve-15/<id>/media-audio-und-mp4a/?a=...&mime_type=video_mp4
   路径里没有 .mp4，只能靠域名 / 路径 / mime_type 参数认。CocoCut 之类能抓到就是
   因为它们按响应 Content-Type 判断，而 onBeforeRequest 读不到响应头。 */
function isMediaUrl(u) {
  const s = String(u || "");
  if (MEDIA_RE.test(s)) return true;
  try {
    const h = new URL(s).hostname.toLowerCase();
    if (h === "douyinvod.com" || h.endsWith(".douyinvod.com")) return true;
    if (/\.byte(vcloudapi|img|tc)\.com$/i.test(h) && /\/video\/tos\//i.test(s)) return true;
  } catch (e) { /* 非法地址 */ }
  return /mime_type=(video|audio)_[a-z0-9]+/i.test(s) || /media-(video|audio)-[a-z0-9]+/i.test(s);
}

/* tabId → Map(url → 时间戳)。内存里有一份，storage 里再落一份：
   MV3 的 service worker 闲一会儿就会被系统回收，只放内存的话，用户看完视频
   再点图标，列表就空了 —— 跟 CocoCut 那种「点开就有」的体验差一截。 */
const mediaByTab = new Map();
const MEDIA_STORE = "mediaByTab";
const MAX_PER_TAB = 40;
const MEDIA_TTL = 15 * 60 * 1000;
let mediaFlushTimer = 0;

function flushMedia() {
  if (mediaFlushTimer) return;
  mediaFlushTimer = setTimeout(() => {
    mediaFlushTimer = 0;
    try {
      const now = Date.now();
      const all = {};
      for (const [tab, m] of mediaByTab) {
        const clean = {};
        for (const [u, ts] of m) if (now - ts <= MEDIA_TTL) clean[u] = ts;
        if (Object.keys(clean).length) all[String(tab)] = clean;
      }
      chrome.storage.local.set({ [MEDIA_STORE]: all });
    } catch (e) { /* 存不下就算了，内存那份还在 */ }
  }, 700);
}

chrome.webRequest.onBeforeRequest.addListener(
  (d) => {
    if (d.tabId < 0 || !isMediaUrl(d.url)) return;
    let m = mediaByTab.get(d.tabId);
    if (!m) {
      m = new Map();
      mediaByTab.set(d.tabId, m);
    }
    // 重新插入，让它排到末尾（后面按时间淘汰最老的那条）
    if (m.has(d.url)) m.delete(d.url);
    m.set(d.url, Date.now());
    while (m.size > MAX_PER_TAB) m.delete(m.keys().next().value);
    flushMedia();
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other"] }
);

chrome.tabs.onRemoved.addListener((tabId) => {
  mediaByTab.delete(tabId);
  flushMedia();
});

/* popup 打开时读：内存 + storage 合并，按清晰度排序，分片单独报个数。 */
function mediaKind(url) {
  const u = String(url || "").toLowerCase();
  if (/\.m3u8?([?#]|$)/.test(u)) return "HLS 清单";
  if (/media-audio|mime_type=audio|audio-und|\.(m4a|mp3)([?#]|$)/.test(u)) return "音频";
  if (/\.mp4([?#]|$)/.test(u)) return "MP4";
  if (/\.(webm|mov|flv|m4v)([?#]|$)/.test(u)) return "视频流";
  if (isMediaUrl(u)) return "视频流";          // 抖音 CDN 的无后缀视频流
  return "媒体";
}

/* 给标签页里的内容脚本发消息。扩展自动 reload 之后，之前就开着的标签页里没有
   新的内容脚本（Chrome 不会往旧页面补注入），这里补一次 scripting.executeScript
   再重试 —— content.js 自带 window.__vdlGrab 防重复注入，不会多出第二个按钮。 */
async function askContent(tabId, message) {
  if (tabId === undefined || tabId < 0) return null;
  try {
    return await chrome.tabs.sendMessage(tabId, message);
  } catch (e) {
    try {
      if (chrome.scripting && chrome.scripting.executeScript) {
        await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
        return await chrome.tabs.sendMessage(tabId, message);
      }
    } catch (e2) { /* 页面禁止注入（chrome:// 等）就放弃 */ }
    return null;
  }
}

async function mediaFor(tabId) {
  const now = Date.now();
  const merged = new Map();
  try {
    const d = await chrome.storage.local.get(MEDIA_STORE);
    const saved = d && d[MEDIA_STORE] && d[MEDIA_STORE][String(tabId)];
    if (saved) {
      for (const k of Object.keys(saved)) {
        if (now - saved[k] <= MEDIA_TTL) merged.set(k, saved[k]);
      }
    }
  } catch (e) { /* 读不到就只用内存那份 */ }
  const live = mediaByTab.get(tabId);
  if (live) {
    for (const [u, ts] of live) if (now - ts <= MEDIA_TTL) merged.set(u, ts);
  }
  const all = Array.from(merged, ([url, ts]) => ({ url, ts, score: rank(url) }));
  return {
    items: all.filter(x => x.score > 10)
      .sort((a, b) => b.score - a.score || b.ts - a.ts)
      .slice(0, 12)
      .map(x => ({ url: x.url, kind: mediaKind(x.url), score: x.score })),
    segments: all.filter(x => x.score <= 10).length
  };
}

/* 地址优先级：能挑清晰度的清单 > 完整文件 > 分片。
   mpd 不参与：后端的直链引擎明确不支持 DASH 清单，选了也是白报错。 */
function rank(url) {
  const u = String(url).toLowerCase();
  if (/\.m3u8?([?#]|$)/.test(u)) return 100;
  if (/\.mp4([?#]|$)/.test(u)) return 80;
  if (/\.(webm|mov|flv|m4v)([?#]|$)/.test(u)) return 70;
  if (/\.(m4a|mp3)([?#]|$)/.test(u)) return 50;
  if (/\.(m4s|ts)([?#]|$)/.test(u)) return 10;
  // 抖音 CDN 分离流：视频流比音频流靠前；带 avc1 的比 hvc1 兼容性好，排前面
  if (/media-audio|mime_type=audio|audio-und/.test(u)) return 48;
  if (/media-video-avc1|media-video/.test(u)) return /avc1/.test(u) ? 78 : 74;
  if (/douyinvod\.com|\/video\/tos\/|mime_type=video_mp4/.test(u)) return 72;
  return 0;
}

function clipTip(s) {
  const t = String(s || "").replace(/\s+/g, " ").trim();
  return t.length > 14 ? t.slice(0, 14) + "…" : t || "没加成";
}

/* 唤起软件：注册过的 videodl:// 交给系统去开。
   第一次会弹一次「是否允许打开」，允许之后就不再问了。 */
function launchApp() {
  return new Promise((resolve) => {
    try {
      chrome.tabs.create({ url: PROTO_LINK, active: false }, (tab) => {
        const failed = !!chrome.runtime.lastError;
        if (tab && tab.id) {
          // 协议被系统接走之后，这个标签页只是个空壳，收掉
          setTimeout(() => {
            chrome.tabs.remove(tab.id, () => { void chrome.runtime.lastError; });
          }, 2600);
        }
        resolve(!failed);
      });
    } catch (e) {
      resolve(false);
    }
  });
}

async function waitPort(ms) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    const p = await findPort();
    if (p) return p;
    await new Promise((r) => setTimeout(r, 600));
  }
  return 0;
}

async function sendToApp(item) {
  busy++;
  try {
    return await sendToAppInner(item);
  } finally {
    busy--;
  }
}

async function sendToAppInner(item) {
  let port = await findPort();
  if (!port) {
    await launchApp();
    port = await waitPort(15000);      // 冷启动要起 Python + 壳，十几秒算宽裕
    if (!port) return { ok: false, tip: "软件没起来" };
    await chrome.storage.local.set({ port: port });
  }

  try {
    const r = await fetch(`http://127.0.0.1:${port}/api/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-VDL-Ext": "1" },
      body: JSON.stringify({
        blocks: [{
          text: item.url,
          referer: item.referer || "",
          title: item.title || ""
        }]
      })
    });
    const d = await r.json();
    if (d && d.ok) return { ok: true, tip: "已加入下载" };
    const why = d && d.skipped && d.skipped[0] && d.skipped[0].reason;
    return { ok: false, tip: why ? clipTip(why) : "这条没加成" };
  } catch (e) {
    return { ok: false, tip: "连不上下载器" };
  }
}

/* 软件自己能解析整页链接的站点：小圆钮优先送整页链接（画质最全、不依赖 CDN
   签名），抓到的直链只当兜底。抖音/B站这类 blob 播放页在小圆钮这边本来就
   抓不到完整地址，以前直接回「没抓到」，用户点了像没反应。 */
const PARSER_HOSTS = [
  "douyin.com", "iesdouyin.com", "bilibili.com", "b23.tv",
  "xiaohongshu.com", "xhslink.com", "xhslink.cn",
  "kuaishou.com", "gif.kuaishou.com", "kwai.com", "chenzhongtech.com",
  "weibo.com", "weibo.cn", "ixigua.com", "acfun.cn", "xinpianchang.com",
  "tiktok.com", "instagram.com", "youtube.com", "youtu.be",
  "twitter.com", "x.com", "vimeo.com", "twitch.tv", "reddit.com",
  "channels.weixin.qq.com", "weixin.qq.com"
];

function pageParsable(url) {
  try {
    const h = new URL(url).hostname.toLowerCase();
    return PARSER_HOSTS.some(d => h === d || h.endsWith("." + d));
  } catch (e) {
    return false;
  }
}

async function handleGrab(msg, sender) {
  const tabId = sender && sender.tab ? sender.tab.id : -1;
  const tabPage = (sender && sender.tab && sender.tab.url) || "";
  // 内容脚本会从卡片里找出「这条视频自己的链接」（抖音推荐页的整页地址不含
  // 作品 ID，交给软件只会被当成推荐页拒掉），有就以它为准；没有才退回标签页地址。
  const msgPage = (msg && typeof msg.page === "string") ? msg.page : "";
  const page = /^https?:\/\//i.test(msgPage) ? msgPage : tabPage;
  const referer = /^https?:\/\//i.test(tabPage) ? tabPage : page;
  const pageOk = /^https?:\/\//i.test(page);

  const seen = new Set();
  const list = [];
  const push = (u) => {
    if (!u || typeof u !== "string") return;
    if (!/^https?:\/\//i.test(u)) return;
    if (seen.has(u)) return;
    seen.add(u);
    list.push(u);
  };

  // 页面自己报上来的（video.src、<source>）先收，再补上后台监听到的请求。
  // 后者才是 B 站 / 抖音这类 blob 播放的关键 —— 它们页面上根本没有真实地址。
  (msg.srcs || []).forEach(push);
  const heard = tabId >= 0 ? mediaByTab.get(tabId) : null;
  if (heard) {
    const now = Date.now();
    for (const [u, ts] of heard) {
      if (now - ts > MEDIA_TTL) continue;
      push(u);
    }
  }

  let direct = "";
  if (list.length) {
    list.sort((a, b) => rank(b) - rank(a));
    if (rank(list[0]) > 10) direct = list[0];     // 只剩 .m4s/.ts 分片不算可用地址
  }

  const sendPage = async () => {
    if (!pageOk) return { ok: false, tip: "这页没抓到地址" };
    const r = await sendToApp({ url: page, referer: page, title: msg.title || "" });
    if (r && r.ok) return { ok: true, tip: "已交软件解析" };
    return r || { ok: false, tip: "这页没抓到地址" };
  };
  const sendDirect = () => sendToApp({ url: direct, referer: referer, title: msg.title || "" });

  // ① 软件自己能解析的站（抖音、B 站、小红书……）：整页链接最稳，解析器会按
  //    登录态和站点接口取最好的一路；整页没被收下再退回直链试一次。
  if (pageParsable(page)) {
    const r = await sendPage();
    if (r && r.ok) return r;
    if (direct) {
      const d = await sendDirect();
      if (d && d.ok) return d;
      return d || r;
    }
    return r;
  }

  // ② 其他站：抓到完整地址就直接投，没抓到（或只有分片）就把整页交给软件解析
  if (!direct) return sendPage();
  const r = await sendDirect();
  if (r && r.ok) return r;
  // 直链投不进去（很常见：CDN 要页内签名 / 只认页面播放器）→ 退一步整页解析
  if (pageOk && page !== direct) {
    const p = await sendPage();
    if (p && p.ok) return p;
  }
  return r;
}

/* ---------------- 定时与事件 ---------------- */

function schedule() {
  chrome.alarms.create(ALARM, { delayInMinutes: 1, periodInMinutes: 15 });
}
function unschedule() {
  chrome.alarms.clear(ALARM);
}
/* 更新检查单独挂一个闹钟：用户关掉账号同步时也照样查新版本。 */
function scheduleUpdate() {
  // 5 分钟探一次本机软件：软件在后台把自己和扩展文件都换成新版后，
  // 这里很快就能发现磁盘版本变了并 reload，不用等用户真去点「检查更新」
  chrome.alarms.create(UPDATE_ALARM, { delayInMinutes: 1, periodInMinutes: 5 });
}

/* 默认就开着自动同步：装上即生效，不用先点一次图标。
   用户明确关掉过才关（存的是 false）。 */
async function autoOn() {
  const d = await chrome.storage.local.get("auto");
  return d.auto !== false;
}

chrome.runtime.onInstalled.addListener(async () => {
  // reload 完自己是新版了，之前留的「手动刷新」提示和重试记录作废
  await chrome.storage.local.set({ updateState: "", updateTip: "" });
  try { await chrome.storage.local.remove("reloadTry"); } catch (e) {}
  // 只在从没设过时才给默认值，升级时不覆盖用户手动关掉的选择
  const d = await chrome.storage.local.get("auto");
  if (d.auto === undefined) await chrome.storage.local.set({ auto: true });
  schedule();
  scheduleUpdate();
  syncAll();                    // 装完立刻送一次登录态
  checkUpdate();                // 顺手看看磁盘有没有更新的扩展
});
chrome.runtime.onStartup.addListener(async () => {
  // 浏览器开起来时扩展会 reload 一次，同样清掉旧的手动提示
  await chrome.storage.local.set({ updateState: "", updateTip: "" });
  try { await chrome.storage.local.remove("reloadTry"); } catch (e) {}
  if (await autoOn()) {
    schedule();
    syncAll();
  }
  scheduleUpdate();             // 跟自动同步无关，关掉同步也要能自更新
  checkUpdate();
});
chrome.alarms.onAlarm.addListener(a => {
  if (a.name === ALARM) {
    syncAll();
    checkUpdate();              // 老版本留下来的闹钟也顺带查一次
  }
  if (a.name === UPDATE_ALARM) checkUpdate();
});

/* 登录完就自动送过来：不用用户回来点「同步」，也不用等 15 分钟的定时器。
   登录成功的那一刻 cookie 会变，站点页面加载完也会触发；合并 4 秒内的抖动，
   两次同步至少隔 15 秒，免得频繁扫 cookie——但这波变化不能丢，到点补跑。 */
let syncTimer = null;
let lastSyncAt = 0;

function isWatched(domain) {
  const d = (domain || "").toLowerCase().replace(/^\./, "");
  return PLATFORMS.some(p => p.domains.some(x => d === x || d.endsWith("." + x)));
}

function queueSync() {
  if (syncTimer) clearTimeout(syncTimer);
  syncTimer = setTimeout(runSync, 4000);
}

async function runSync() {
  syncTimer = null;
  if (!(await autoOn())) return;
  const wait = lastSyncAt ? (15000 - (Date.now() - lastSyncAt)) : 0;
  if (wait > 0) {
    // 刚同步过没多久：到点再补一次，别把这波 cookie 变化吞掉
    syncTimer = setTimeout(runSync, wait);
    return;
  }
  lastSyncAt = Date.now();
  await syncAll();
}

chrome.cookies.onChanged.addListener(info => {
  if (info && info.cookie && isWatched(info.cookie.domain)) queueSync();
});
chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.status !== "complete" || !tab || !tab.url) return;
  try {
    if (isWatched(new URL(tab.url).hostname)) queueSync();
  } catch (e) { /* 不是网页地址，忽略 */ }
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg) return;
  if (msg.type === "sync") {
    syncAll().then(reply).catch(e => reply({ ok: false, msg: String(e) }));
    return true;                    // 保持异步通道
  }
  if (msg.type === "checkupdate") {
    lastCheckAt = 0;                // 手动点检查，跳过节流
    checkUpdate().then(() => reply({ ok: true }))
      .catch(e => reply({ ok: false, msg: String(e) }));
    return true;
  }
  if (msg.type === "auto") {
    if (msg.on) schedule(); else unschedule();
    chrome.storage.local.set({ auto: !!msg.on });
    reply({ ok: true });
    return;
  }
  if (msg.type === "listmedia") {
    // 点图标就把这页抓到的地址列出来：播放器被 iframe 挡住、按钮没冒出来时也能下
    (async () => {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      let tab = tabs && tabs[0];
      let got = tab && tab.id >= 0 ? await mediaFor(tab.id) : { items: [], segments: 0 };
      // 当前标签页没抓到（比如弹窗被当成标签页打开、或焦点在 chrome:// 页），
      // 就去别的标签页找最近有媒体的那个，别让用户对着空列表发呆。
      if (!got.items.length && !got.segments) {
        const all = await chrome.tabs.query({ lastFocusedWindow: true });
        for (const t of (all || []).slice().reverse()) {
          if (!t || t.id < 0 || t.id === (tab && tab.id)) continue;
          const g = await mediaFor(t.id);
          if (g.items.length || g.segments) { tab = t; got = g; break; }
        }
      }
      const page = (tab && tab.url) || "";
      return { ok: true, page: page, title: (tab && tab.title) || "",
               items: got.items, segments: got.segments };
    })().then(reply).catch((e) => reply({ ok: false, items: [], tip: String(e) }));
    return true;
  }
  if (msg.type === "listall") {
    // 弹窗列表：页面 DOM 里的图片/视频/音频 + 后台监听到的媒体请求，合成一份
    (async () => {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      const tab = tabs && tabs[0];
      const page = (tab && tab.url) || "";
      const title = (tab && tab.title) || "";
      if (!tab || tab.id === undefined || tab.id < 0 || !/^https?:\/\//i.test(page)) {
        return { ok: false, page: page, title: title, items: [], segments: 0,
                 tip: "这页不能读取" };
      }
      const items = [], seen = new Set();
      const push = (it) => {
        if (!it || !it.url || !/^https?:\/\//i.test(it.url)) return;
        if (seen.has(it.url)) return;
        seen.add(it.url);
        items.push(it);
      };
      try {
        const dom = await askContent(tab.id, { type: "vdl-collect" });
        for (const it of (dom && dom.items) || []) push(it);
      } catch (e) { /* 页面还没注入脚本时，靠下面的请求缓存兜底 */ }
      let segments = 0;
      try {
        const got = await mediaFor(tab.id);
        segments = got.segments || 0;
        for (const m of got.items || []) {
          const audio = /音频/.test(m.kind || "");
          push({ url: m.url, type: audio ? "audio" : "video", poster: "",
                 width: 0, height: 0, duration: 0, label: m.kind || "", net: true });
        }
      } catch (e) { /* 读不到缓存就只看 DOM */ }
      return { ok: true, page: page, title: title, items: items, segments: segments };
    })().then(reply).catch((e) => reply({ ok: false, items: [], segments: 0, tip: String(e) }));
    return true;
  }
  if (msg.type === "dlmedia") {
    // 图片等普通素材：软件那边只认视频/音乐链接，直接在浏览器里下载
    (async () => {
      if (!chrome.downloads || !chrome.downloads.download) {
        return { ok: false, tip: "浏览器不支持直接下载" };
      }
      if (!msg.url || !/^https?:\/\//i.test(String(msg.url))) {
        return { ok: false, tip: "地址不对" };
      }
      return await new Promise((resolve) => {
        try {
          chrome.downloads.download(
            { url: String(msg.url), conflictAction: "uniquify", saveAs: false },
            (id) => {
              const err = chrome.runtime.lastError;
              if (err || !id) resolve({ ok: false, tip: "下载没开始" });
              else resolve({ ok: true, tip: "已开始下载", id: id });
            }
          );
        } catch (e) {
          resolve({ ok: false, tip: "下载没开始" });
        }
      });
    })().then(reply).catch((e) => reply({ ok: false, tip: "出错：" + clipTip(String(e)) }));
    return true;
  }
  if (msg.type === "graburl") {
    // popup 里直接点某一条，跟小圆钮走同一个投递入口。
    // 抖音 CDN 的分离流只有画面或只有声音（media-video / media-audio 两条），
    // 单独下会缺音轨 —— 如果当前页是抖音，改投「这条视频的作品页链接」，
    // 让软件自己的抖音解析器取带声音的完整视频；拿不到作品链接才退回流地址。
    (async () => {
      let url = String(msg.url || "");
      if (/douyinvod\.com|\/video\/tos\//i.test(url)) {
        try {
          const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
          const tab = tabs && tabs[0];
          const host = tab && tab.url ? new URL(tab.url).hostname.toLowerCase() : "";
          if (tab && tab.id >= 0 && (host === "douyin.com" || host.endsWith(".douyin.com"))) {
            const r = await askContent(tab.id, { type: "vdl-pagelink" });
            if (r && r.ok && /\/video\/\d+|\/note\/\d+/.test(r.page || "")) url = r.page;
          }
        } catch (e) { /* 拿不到单条链接就下流地址 */ }
      }
      return await sendToApp({ url: url, referer: msg.referer || "", title: msg.title || "" });
    })().then(reply).catch((e) => reply({ ok: false, tip: "出错：" + clipTip(String(e)) }));
    return true;
  }
  if (msg.type === "parsepage") {
    // 兜底：抓不到媒体地址就把页面链接交给软件自己的解析器（CocoCut 的「强力下载」）。
    // 抖音推荐/精选/热点榜这类列表页不含作品 ID，软件解析不了 —— 先问内容脚本要
    // 「当前视频/第一条视频」的单条作品链接，没有才退回整页地址。
    (async () => {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      const tab = tabs && tabs[0];
      const page = (tab && tab.url) || "";
      if (!/^https?:\/\//i.test(page)) return { ok: false, tip: "当前页不是网页" };
      let target = page;
      if (tab && tab.id >= 0 && pageParsable(page)) {
        try {
          const r = await askContent(tab.id, { type: "vdl-pagelink" });
          if (r && r.ok && /^https?:\/\//i.test(r.page || "")) target = r.page;
        } catch (e) { /* 页面还没注入内容脚本，退回整页 */ }
      }
      return await sendToApp({ url: target, referer: page, title: msg.title || "" });
    })().then(reply).catch((e) => reply({ ok: false, tip: "出错：" + clipTip(String(e)) }));
    return true;
  }
  if (msg.type === "vdl-grab") {
    // 可能要起软件、等端口，十几秒都有，必须把消息通道留着
    handleGrab(msg, sender)
      .then(reply)
      .catch((e) => reply({ ok: false, tip: "出错：" + clipTip(String(e)) }));
    return true;
  }
});
