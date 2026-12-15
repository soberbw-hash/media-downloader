const $ = s => document.querySelector(s);

/* ---------- 小工具 ---------- */
function fmtDur(s) {
  if (!s || s < 1) return "";
  s = Math.round(s);
  const m = Math.floor(s / 60), r = s % 60;
  return m + ":" + String(r).padStart(2, "0");
}

function fileBase(u) {
  try {
    const p = u.split(/[?#]/)[0].split("/").pop() || "";
    return decodeURIComponent(p).slice(0, 48);
  } catch (e) {
    return "";
  }
}

function isPlayableVideo(u) {
  u = String(u || "");
  return /\.(mp4|webm|mov|m4v)([?#]|$)/i.test(u) ||
         /(?:douyinvod\.com|\/video\/tos\/|mime_type=video_mp4)/i.test(u);
}

function labelOf(it) {
  if (it.type === "image") return it.label || fileBase(it.url) || "图片";
  if (it.type === "audio") return it.label || fileBase(it.url) || "音频";
  if (it.net) {
    // 网络监听抓到的流：URL 尾巴通常是 media-video-hvc1 / xxx.mp4，加上前面那段
    // 媒体 id，多条视频才能区分开。
    const parts = it.url.split(/[?#]/)[0].split("/");
    const tail = parts.pop() || "";
    const prev = parts.pop() || "";
    const tag = /^[A-Za-z0-9_-]{12,}$/.test(prev) ? prev.slice(0, 8) + " " : "";
    return (it.label ? it.label + " · " : "") + tag + (tail || "媒体");
  }
  return it.label || (it.poster ? (pageTitle || "视频") : (fileBase(it.url) || pageTitle || "视频"));
}

function setOut(cls, text) {
  const el = $("#out");
  el.className = cls || "";
  el.textContent = text || "";
}

const ICON = {
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4.5v10"/><path d="m7.5 10.5 4.5 4.5 4.5-4.5"/><path d="M4.5 19.5h15"/></svg>',
  play: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l11-6.5z"/></svg>',
  video: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5.5" width="13" height="13" rx="2.5"/><path d="m16 10.2 4.5-2.4v8.4L16 13.8"/></svg>',
  audio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 17.5V6l9-2v11.5"/><circle cx="7" cy="17.5" r="2.5"/><circle cx="16" cy="15.5" r="2.5"/></svg>',
  image: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4.5" width="18" height="15" rx="2.5"/><circle cx="8.5" cy="10" r="1.6"/><path d="m4 17 5-4.5 4 3.5 3-2.5 4 3.5"/></svg>',
  empty: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="m4 16.5 5-4.5 4 3.5 3-2.5 4 3"/><path d="M8.5 9.5h.01"/></svg>'
};

function phIcon(kind) {
  const d = document.createElement("div");
  d.className = "ph";
  d.innerHTML = ICON[kind] || ICON.image;
  return d;
}

/* ---------- 顶部信息 ---------- */
async function render() {
  const d = await chrome.storage.local.get(["lastSync", "lastMsg", "auto",
                                             "updateState", "updateTip"]);
  $("#auto").checked = d.auto !== false;   // 没设置过 = 默认开
  if (d.lastSync) {
    const t = new Date(d.lastSync).toLocaleTimeString("zh-CN", {
      hour: "2-digit", minute: "2-digit"
    });
    $("#syncAt").textContent = t;
    $("#syncAt").title = "上次同步账号 · " + (d.lastMsg || "已同步");
  }
  const ver = chrome.runtime.getManifest().version;
  $("#ver").textContent = "v" + ver;
  const upd = $("#upd");
  if (d.updateState === "reloading") {
    upd.textContent = "发现新版本，正在自动更新…";
    upd.className = "on";
  } else if (d.updateState === "manual" && d.updateTip) {
    upd.textContent = d.updateTip;
    upd.className = "on";
  } else {
    upd.className = "";
  }
}

/* ---------- 媒体列表 ---------- */
let allItems = [], filter = "all", page = "", pageTitle = "", pvItem = null;

function updateCounts(items) {
  const n = { all: items.length, video: 0, audio: 0, image: 0 };
  for (const it of items) {
    const t = it.type === "image" || it.type === "audio" ? it.type : "video";
    n[t]++;
  }
  for (const k of Object.keys(n)) {
    const el = $("#c-" + k);
    if (el) el.textContent = n[k] ? n[k] : "";
  }
}

function renderGrid() {
  const box = $("#mediaList");
  box.textContent = "";
  const list = filter === "all" ? allItems : allItems.filter(x => (x.type || "video") === filter);
  if (!list.length) {
    const e = document.createElement("div");
    e.className = "empty";
    e.appendChild(phIcon("empty"));
    const t = document.createElement("div");
    t.textContent = allItems.length
      ? "这个分类下没有内容"
      : "这页没发现图片、视频或音频。先滚动或播放一下试试。";
    e.appendChild(t);
    box.appendChild(e);
    return;
  }

  for (const it of list) {
    const type = it.type === "image" || it.type === "audio" ? it.type : "video";
    const card = document.createElement("div");
    card.className = "card" + (type === "audio" ? " audio" : "");
    card.title = it.url;

    const thumb = document.createElement("div");
    thumb.className = "thumb";
    let media = null;
    if (type === "image") {
      media = document.createElement("img");
      media.loading = "lazy";
      media.referrerPolicy = "no-referrer";
      media.alt = "";
      media.src = it.url;
    } else if (type === "video" && it.poster) {
      // 有封面先看封面：比拉视频元数据快得多，也不吃带宽
      media = document.createElement("img");
      media.loading = "lazy";
      media.referrerPolicy = "no-referrer";
      media.alt = "";
      media.src = it.poster;
    } else if (type === "video" && isPlayableVideo(it.url)) {
      media = document.createElement("video");
      media.muted = true;
      media.preload = "metadata";
      media.playsInline = true;
      media.tabIndex = -1;
      media.src = it.url;
    }
    if (media) {
      media.addEventListener("error", () => {
        if (media.parentNode) media.parentNode.replaceChild(phIcon(type), media);
      });
      thumb.appendChild(media);
    } else {
      thumb.appendChild(phIcon(type));
    }
    if (type === "video") {
      const pl = document.createElement("div");
      pl.className = "play";
      const sp = document.createElement("span");
      sp.innerHTML = ICON.play;
      pl.appendChild(sp);
      thumb.appendChild(pl);
    }
    if (type !== "audio") {
      const badge = document.createElement("span");
      badge.className = "badge";
      if (type === "image") {
        badge.textContent = it.width && it.height ? it.width + "×" + it.height : "图片";
      } else {
        badge.textContent = fmtDur(it.duration) ||
          (it.height >= 720 ? it.height + "p" : "视频");
      }
      thumb.appendChild(badge);
    }

    const foot = document.createElement("div");
    foot.className = "foot";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = labelOf(it) + (type === "audio" && fmtDur(it.duration)
      ? " · " + fmtDur(it.duration) : "");
    const dl = document.createElement("button");
    dl.type = "button";
    dl.className = "dl";
    dl.title = "下载";
    dl.setAttribute("aria-label", "下载");
    dl.innerHTML = ICON.download;
    dl.onclick = (e) => {
      e.stopPropagation();
      downloadItem(it, dl);
    };
    foot.appendChild(name);
    foot.appendChild(dl);

    card.onclick = () => openPreview(it);
    card.appendChild(thumb);
    card.appendChild(foot);
    box.appendChild(card);
  }
}

async function renderMedia() {
  let d = null;
  try {
    d = await chrome.runtime.sendMessage({ type: "listall" });
  } catch (e) { d = null; }
  // 万一后台还是旧版（刚更新还没重载），退回老消息，只拿媒体请求缓存
  if (!d || !Array.isArray(d.items)) {
    try {
      const old = await chrome.runtime.sendMessage({ type: "listmedia" });
      if (old && Array.isArray(old.items)) {
        old.items = old.items.map(x => Object.assign({ type: "video", poster: "" }, x));
        d = old;
      }
    } catch (e) { d = null; }
  }
  page = (d && d.page) || "";
  pageTitle = (d && d.title) || "";
  allItems = ((d && d.items) || []).map(x => Object.assign({ poster: "", width: 0, height: 0, duration: 0 }, x));
  updateCounts(allItems);
  renderGrid();
}

$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab");
  if (!b) return;
  filter = b.getAttribute("data-f") || "all";
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("on", x === b));
  renderGrid();
});

/* ---------- 下载 ---------- */
async function downloadItem(it, btn) {
  if (!it) return false;
  if (btn) btn.disabled = true;
  setOut("busy", "正在交给下载器…");
  let ok = false;
  try {
    let r;
    if (it.type === "image") {
      // 图片交给浏览器自己下（软件只收视频/音乐链接）
      r = await chrome.runtime.sendMessage({ type: "dlmedia", url: it.url, page: page, title: pageTitle });
    } else {
      r = await chrome.runtime.sendMessage({ type: "graburl", url: it.url, referer: page, title: pageTitle });
    }
    ok = !!(r && r.ok);
    setOut(ok ? "ok" : "bad", (r && r.tip) ||
      (ok ? (it.type === "image" ? "已开始下载" : "已加入下载") : "没成功"));
  } catch (e) {
    setOut("bad", "扩展没响应");
  }
  if (btn) setTimeout(() => { btn.disabled = false; }, 900);
  return ok;
}

/* ---------- 预览 ---------- */
function showPreviewError(text, media) {
  const body = $("#pvBody");
  if (media && media.parentNode === body) {
    media.style.display = "none";
  } else {
    body.textContent = "";
  }
  const d = document.createElement("div");
  d.className = "pv-err";
  d.textContent = text;
  body.appendChild(d);
}

function openPreview(it) {
  pvItem = it;
  const pv = $("#pv"), body = $("#pvBody");
  $("#pvTitle").textContent = labelOf(it);
  $("#pvUrl").textContent = it.url;
  $("#pvDl").textContent = "下载";
  $("#pvDl").disabled = false;
  body.textContent = "";
  const type = it.type || "video";
  let node;
  if (type === "image") {
    node = document.createElement("img");
    node.referrerPolicy = "no-referrer";
    node.alt = "";
    node.src = it.url;
    node.onerror = () => showPreviewError("这张图不让外链预览，可以直接点「下载」。", node);
  } else if (type === "audio") {
    node = document.createElement("audio");
    node.controls = true;
    node.autoplay = true;
    node.onerror = () => showPreviewError("这个音频不让直接预览，可以直接点「下载」。", node);
    node.src = it.url;
  } else if (isPlayableVideo(it.url)) {
    node = document.createElement("video");
    node.controls = true;
    node.autoplay = true;
    node.playsInline = true;
    if (it.poster) node.poster = it.poster;
    node.onerror = () => showPreviewError("这条视频不让直接预览（站点要 Referer 或登录），可以直接点「下载」。", node);
    node.src = it.url;
  } else if (it.poster) {
    node = document.createElement("img");
    node.referrerPolicy = "no-referrer";
    node.alt = "";
    node.src = it.poster;
    node.onerror = () => showPreviewError("这是流媒体清单（m3u8 / 分片），不能直接预览，点「下载」交给软件处理。", node);
  } else {
    showPreviewError("这是流媒体清单（m3u8 / 分片），不能直接预览，点「下载」交给软件处理。");
  }
  if (node) body.appendChild(node);
  pv.classList.add("on");
  pv.setAttribute("aria-hidden", "false");
}

function closePreview() {
  const pv = $("#pv"), body = $("#pvBody");
  body.querySelectorAll("video, audio").forEach(x => {
    try { x.pause(); } catch (e) {}
  });
  body.textContent = "";
  pv.classList.remove("on");
  pv.setAttribute("aria-hidden", "true");
  pvItem = null;
}

$("#pvClose").onclick = closePreview;
$("#pv").addEventListener("click", (e) => {
  if (e.target === $("#pv")) closePreview();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closePreview();
});
$("#pvDl").onclick = async () => {
  if (!pvItem) return;
  const btn = $("#pvDl");
  btn.textContent = "…";
  const ok = await downloadItem(pvItem, btn);
  btn.textContent = ok ? "已开始" : "重试";
  setTimeout(() => { if (btn.textContent !== "…") btn.textContent = "下载"; }, 1600);
};

/* ---------- 解析整页 / 同步 / 检查更新 ---------- */
$("#parse").onclick = async () => {
  const b = $("#parse");
  b.disabled = true;
  setOut("", "正在让软件解析当前页…");
  try {
    const r = await chrome.runtime.sendMessage({ type: "parsepage" });
    setOut(r && r.ok ? "ok" : "bad",
           (r && r.tip) || (r && r.ok ? "已加入下载" : "这页没解析出视频"));
  } catch (e) {
    setOut("bad", "扩展没响应");
  }
  b.disabled = false;
};

async function doSync(showBtn) {
  if (showBtn) {
    $("#sync").disabled = true;
    setOut("", "正在同步账号…");
  }
  try {
    const r = await chrome.runtime.sendMessage({ type: "sync" });
    const ok = !!(r && r.ok);
    if (showBtn || !ok) {
      setOut(ok ? "ok" : "bad", (ok ? "✓ " : "✗ ") +
        ((r && r.msg) || (ok ? "同步完成" : "同步失败")));
    }
    if (ok) await render();
  } catch (e) {
    if (showBtn) setOut("bad", "✗ " + String(e));
  }
  $("#sync").disabled = false;
}

$("#sync").onclick = () => doSync(true);

$("#check").onclick = async () => {
  const btn = $("#check");
  btn.disabled = true;
  const upd = $("#upd");
  upd.textContent = "检查中…";
  upd.className = "on";
  try {
    await chrome.runtime.sendMessage({ type: "checkupdate" });
    // 结果由 background 写进 storage，重读一次把它显示出来
    await new Promise(r => setTimeout(r, 1200));
    await render();
    const d = await chrome.storage.local.get(["updateState", "updateTip"]);
    if (d.updateState !== "reloading" && d.updateState !== "manual") {
      upd.textContent = "已是最新版";
      upd.className = "on";
      setTimeout(() => { upd.className = ""; }, 2000);
    }
  } catch (e) {
    upd.textContent = "检查失败：" + String(e);
    upd.className = "on";
  }
  btn.disabled = false;
};

$("#auto").onchange = async e => {
  try {
    await chrome.runtime.sendMessage({ type: "auto", on: e.target.checked });
  } catch (err) {
    setOut("bad", "设置没保存");
  }
};

/* 点开图标就顺手同步一次：重载扩展之后不用再琢磨点哪个按钮。
   刚同步过 5 秒内的不重复跑，成功时也不刷提示，不抢媒体列表的视线。 */
async function autoSync() {
  const d = await chrome.storage.local.get(["auto", "lastSync"]);
  if (d.auto === false) return;
  if (d.lastSync && Date.now() - d.lastSync < 5000) return;
  await doSync(false);
}

render().then(() => { renderMedia(); autoSync(); });
