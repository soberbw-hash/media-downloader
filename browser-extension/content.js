/* 页面上的「下载这个小圆钮」
 *
 * 只在真的看到一个像样的视频时才冒出来，位置默认贴在播放器右下角；
 * 用户可以按住把它拖到任意位置（位置会记住）。
 * 点一下把地址交给后台：软件自己能解析的站直接送整页链接，其余送抓到的媒体地址。
 *
 * 三条克制原则：
 *  1. 不读页面内容、不改页面 DOM，只量 video 的位置；
 *  2. 抓不到地址时明说抓不到，不做假动作；
 *  3. 视觉跟主界面一套：米白底、墨绿字、克制阴影，不抢播放器自己的控件。
 */
(function () {
  'use strict';

  /* 顶层页和跨域 iframe（内嵌播放器）都要注入：全屏 / 嵌入页里的视频以前
     完全看不到圆钮。每个 frame 只在自己窗口里画一个钮（藏在 iframe 可视区内），
     消息监听只在顶层注册 —— tabs.sendMessage 默认会发给所有 frame，别再让
     iframe 抢答把整页列表换成 iframe 里的那一小份。 */
  var IS_TOP = window === window.top;
  if (window.__vdlGrab) return;
  window.__vdlGrab = true;

  var MIN_W = 160;      // 小于这个尺寸的多是背景 / 预加载 / 音频占位，不算视频
  var MIN_H = 88;
  var SIZE = 40;
  var EDGE = 12;        // 距播放器右下角的内缩
  var TICK = 250;       // DOM 变动很频繁，位置重算合并到这个间隔
  var POS_KEY = 'grabPos';   // 拖到哪儿记住：{x, y} 视口坐标

  var ICON_DOWN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4.5v9.5"/><path d="M7.5 10.5 12 15l4.5-4.5"/><path d="M4.5 19.5h15"/></svg>';
  var ICON_SPIN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 3.2a8.8 8.8 0 1 0 8.8 8.8"/></svg>';
  var ICON_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.4 4.4L19 7.2"/></svg>';
  var ICON_BAD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 6.5v7.2"/><circle cx="12" cy="18.2" r="1.15" fill="currentColor" stroke="none"/></svg>';

  var host = null, shadow = null, btn = null, iconBox = null;
  var video = null, state = 'idle', timer = 0, pending = 0, lastRun = 0;

  /* 鼠标位置（只记网页上的，不记小圆钮上的）。多视频瀑布流里靠它挑「鼠标压着的
     那张卡」，否则挑「最大的视频」会在几张一样大的卡片之间来回跳，看着就是闪烁。 */
  var lastPt = null;
  var overBtn = false;            // 鼠标正压在小圆钮上：这时别挪它，不然点不到
  var placedX = null, placedY = null;   // 上次真正摆到的位置（小幅抖动不再重摆）
  var lastVideo = null;

  /* 拖动：userPos 为 null 时自动跟随播放器右下角；拖过一次后就固定在用户放的位置 */
  var userPos = null;
  var edgeLeft = false;
  var dragging = false, dragMoved = false, dragStart = null, suppressClick = false;

  /* ---------- 界面 ---------- */
  function ensureUI() {
    if (host) {
      if (host.parentNode !== (document.fullscreenElement || document.body || document.documentElement)) {
        attachHostToFullscreen();
      }
      return true;
    }
    var parent = document.fullscreenElement || document.body || document.documentElement;
    if (!parent) return false;

    host = document.createElement('div');
    host.setAttribute('data-vdl', 'grab');
    // 外壳不接收鼠标，只有按钮本身接收：不挡住播放器自己的进度条和按钮
    host.style.cssText = 'position:fixed;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none;';
    shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML =
      '<style>' +
      '.g{position:relative;pointer-events:auto;display:inline-flex;align-items:center;justify-content:center;' +
        'width:' + SIZE + 'px;height:' + SIZE + 'px;padding:0;margin:0;box-sizing:border-box;' +
        'border:1px solid rgba(91,112,101,.24);border-radius:50%;' +
        'background:rgba(246,245,240,.94);color:#41504a;cursor:pointer;' +
        'touch-action:none;user-select:none;-webkit-user-select:none;' +
        'box-shadow:0 8px 22px -10px rgba(38,44,40,.46),0 1px 0 rgba(255,255,255,.92) inset;' +
        'transition:background .16s,box-shadow .16s,transform .1s;' +
        '-webkit-backdrop-filter:blur(7px) saturate(1.1);backdrop-filter:blur(7px) saturate(1.1);}' +
      '.g:hover{background:rgba(252,251,247,.99);box-shadow:0 10px 26px -10px rgba(38,44,40,.5),0 1px 0 rgba(255,255,255,1) inset;}' +
      '.g:active{transform:scale(.94);}' +
      /* 拖动中：别跟着按压缩放，也别做过渡，跟手 */
      '.g.dragging{transform:none;transition:none;cursor:grabbing;' +
        'box-shadow:0 12px 28px -8px rgba(38,44,40,.55),0 1px 0 rgba(255,255,255,.95) inset;}' +
      /* 「下载」不做成展开文字：展开会把圆撑成胶囊，尺寸一变就要重排。
         改成左侧小气泡，位置固定、随时能换文案（抓取中 / 已送出 / 没抓到）。 */
      '.g::after{content:attr(data-tip);position:absolute;right:calc(100% + 8px);top:50%;' +
        'transform:translateY(-50%);background:rgba(38,44,40,.93);color:#f6f5f0;' +
        'font:500 12px/1 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;' +
        'letter-spacing:.3px;white-space:nowrap;padding:7px 9px;border-radius:7px;' +
        'opacity:0;pointer-events:none;transition:opacity .15s;}' +
      '.g:hover::after{opacity:1;}' +
      /* 拖到屏幕左边时气泡改到右侧，别被屏幕边缘切掉 */
      '.g.edge-l::after{right:auto;left:calc(100% + 8px);}' +
      /* 点完的结果（已加入 / 已交解析 / 没抓到）直接亮出来，不用再悬停才知道 */
      '.g.ok::after,.g.bad::after{opacity:1;}' +
      '.i{display:flex;width:19px;height:19px;pointer-events:none;}' +
      '.i svg{width:100%;height:100%;display:block;}' +
      '.g.busy{color:#7c6a3f;}' +
      '.g.busy .i{animation:vdlspin .8s linear infinite;}' +
      '.g.ok{color:#3f7a58;border-color:rgba(63,122,88,.35);}' +
      '.g.bad{color:#a4563f;border-color:rgba(164,86,63,.35);}' +
      '@keyframes vdlspin{to{transform:rotate(360deg);}}' +
      '@media (prefers-reduced-motion:reduce){.g,.g::after{transition:none}.g.busy .i{animation:none}}' +
      '</style>' +
      '<button class="g" type="button" data-tip="按下拖动 · 点一下下载" aria-label="下载这个视频">' +
      '<span class="i">' + ICON_DOWN + '</span></button>';

    btn = shadow.querySelector('.g');
    iconBox = shadow.querySelector('.i');
    btn.addEventListener('click', onClick, true);
    // 别让站点把点击当成自己的控件（有的播放器会整块接管事件）
    ['pointerdown', 'mousedown', 'mouseup', 'touchstart'].forEach(function (ev) {
      btn.addEventListener(ev, function (e) { e.stopPropagation(); }, true);
    });
    // 拖动：按下记起点，移动超过 5px 才算拖，松手落位并存起来
    btn.addEventListener('pointerdown', onPointerDown, true);
    btn.addEventListener('pointermove', onPointerMove, true);
    btn.addEventListener('pointerup', function (e) { endDrag(e, false); }, true);
    btn.addEventListener('pointercancel', function (e) { endDrag(e, true); }, true);
    // 鼠标进到钮上：页面那张卡会判定「鼠标走了」而收起悬停态，这是正常的；
    // 我们这边把位置和目标冻住，不让钮跟着跳（之前点不动就是它在鼠标下挪走了）
    btn.addEventListener('pointerenter', function () { overBtn = true; });
    btn.addEventListener('pointerleave', function () { if (!dragging) overBtn = false; });
    window.addEventListener('blur', function () { if (dragging) endDrag(null, true); });

    parent.appendChild(host);
    return true;
  }

  function attachHostToFullscreen() {
    if (!host) return;
    var parent = document.fullscreenElement || document.body || document.documentElement;
    if (parent && host.parentNode !== parent) parent.appendChild(host);
  }

  function setState(s, text) {
    state = s;
    if (!btn) return;
    var label = text || (s === 'busy' ? '抓取中…' : s === 'ok' ? '已送出'
                         : s === 'bad' ? '没抓到' : '按下拖动 · 点一下下载');
    btn.className = 'g' + (s === 'idle' ? '' : ' ' + s)
                    + (edgeLeft ? ' edge-l' : '')
                    + (dragging && dragMoved ? ' dragging' : '');
    btn.setAttribute('data-tip', label);
    btn.setAttribute('aria-label', label);
    iconBox.innerHTML = s === 'busy' ? ICON_SPIN : s === 'ok' ? ICON_OK : s === 'bad' ? ICON_BAD : ICON_DOWN;
    if (s === 'ok' || s === 'bad') {
      clearTimeout(timer);
      timer = setTimeout(function () { setState('idle'); }, s === 'ok' ? 2200 : 3000);
    }
  }

  /* ---------- 拖动 ---------- */
  function clampPos(x, y) {
    var maxX = Math.max(6, window.innerWidth - SIZE - 6);
    var maxY = Math.max(6, window.innerHeight - SIZE - 6);
    return { x: Math.min(Math.max(6, Math.round(x)), maxX),
             y: Math.min(Math.max(6, Math.round(y)), maxY) };
  }

  function place(x, y) {
    placedX = Math.round(x);
    placedY = Math.round(y);
    host.style.left = placedX + 'px';
    host.style.top = placedY + 'px';
    if (btn) {
      edgeLeft = x < 130;
      btn.classList.toggle('edge-l', edgeLeft);
    }
  }

  function savePos() {
    try {
      if (userPos && window.chrome && chrome.storage && chrome.storage.local) {
        var o = {}; o[IS_TOP ? 'grabPos' : 'grabPosFrame'] = { x: userPos.x, y: userPos.y };
        chrome.storage.local.set(o);
      }
    } catch (e) {}
  }

  function onPointerDown(e) {
    if (e.button !== undefined && e.button !== 0) return;
    var r = btn.getBoundingClientRect();
    overBtn = true;
    dragging = true;
    dragMoved = false;
    dragStart = { px: e.clientX, py: e.clientY, x: r.left, y: r.top, id: e.pointerId };
    try { btn.setPointerCapture(e.pointerId); } catch (err) {}
  }

  function onPointerMove(e) {
    if (!dragging || !dragStart || e.pointerId !== dragStart.id) return;
    var dx = e.clientX - dragStart.px, dy = e.clientY - dragStart.py;
    if (!dragMoved) {
      if (dx * dx + dy * dy < 25) return;      // 手抖 5px 以内还算点击
      dragMoved = true;
      btn.classList.add('dragging');
    }
    var p = clampPos(dragStart.x + dx, dragStart.y + dy);
    userPos = { x: p.x, y: p.y };
    place(p.x, p.y);
    if (e.cancelable) e.preventDefault();
  }

  function endDrag(e, canceled) {
    if (!dragging) return;
    dragging = false;
    try { if (e && e.pointerId !== undefined) btn.releasePointerCapture(e.pointerId); } catch (err) {}
    btn.classList.remove('dragging');
    if (dragMoved) {
      suppressClick = true;                    // 拖完松手那一下不要当成「点下载」
      setTimeout(function () { suppressClick = false; }, 0);
      if (!canceled) savePos();
    }
    dragMoved = false;
    dragStart = null;
  }

  /* ---------- 找视频、摆位置 ---------- */
  function isShown(v) {
    var r;
    try { r = v.getBoundingClientRect(); } catch (e) { return null; }
    if (!r || r.width < MIN_W || r.height < MIN_H) return null;
    // 滚出视野的不算（播放器常在页面底部预加载一个）
    if (r.bottom < 12 || r.top > window.innerHeight - 12) return null;
    if (r.right < 12 || r.left > window.innerWidth - 12) return null;
    var cs;
    try { cs = window.getComputedStyle(v); } catch (e) { return null; }
    if (cs.visibility === 'hidden' || cs.display === 'none' || parseFloat(cs.opacity) < 0.05) return null;
    return r;
  }

  /* 视频所在的那张卡片（只包含这一个 video 的最近几层容器）：用来判断鼠标停在
     哪张卡上。不能拿整块列表比，也不能拿 video 本身 —— 瀑布流里鼠标常落在卡片
     的标题/留白上，按钮得跟着这张卡；而卡片通常只比视频大一圈。 */
  function cardBox(v, r) {
    var box = { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
    var el = v.parentElement, d = 0;
    while (el && el !== document.body && el !== document.documentElement && d < 6) {
      var vs = el.querySelectorAll ? el.querySelectorAll('video') : null;
      if (vs && vs.length > 1) break;           // 再往上就是整个信息流了
      var er = el.getBoundingClientRect();
      if (er.width <= 0 || er.height <= 0) break;
      if (er.width > Math.max(r.width * 2.2, 720)) break;
      if (er.height > Math.max(r.height * 3.2, 1100)) break;
      if (er.left < box.left) box.left = er.left;
      if (er.top < box.top) box.top = er.top;
      if (er.right > box.right) box.right = er.right;
      if (er.bottom > box.bottom) box.bottom = er.bottom;
      if (el.matches && el.matches('a[href], li, [data-e2e-vid], [data-e2e="feed-active-video"]')) break;
      el = el.parentElement; d++;
    }
    return box;
  }

  function inBox(box, p) {
    return p.x >= box.left && p.x <= box.right && p.y >= box.top && p.y <= box.bottom;
  }

  function pickVideo() {
    var list = document.querySelectorAll('video');
    var cand = [], i;
    for (i = 0; i < list.length; i++) {
      var r = isShown(list[i]);
      if (r) cand.push({ v: list[i], r: r, area: r.width * r.height });
    }
    if (!cand.length) return null;

    /* ① 鼠标停在网页上某张卡里：就选那张卡。几个视频一样大时以前轮流当选，
         按钮每 400ms 跳一次，就是用户看到的闪烁。 */
    if (lastPt && !overBtn && !dragging) {
      var hover = null, hoverArea = Infinity;
      for (i = 0; i < cand.length; i++) {
        var b = cardBox(cand[i].v, cand[i].r);
        if (!inBox(b, lastPt)) continue;
        var a = (b.right - b.left) * (b.bottom - b.top);
        if (a < hoverArea) { hoverArea = a; hover = cand[i].v; }
      }
      if (hover) return hover;
    }

    /* ② 鼠标压在小圆钮上、正在拖、或移到空白处：保持当前目标不变，别换人 */
    if (video) {
      for (i = 0; i < cand.length; i++) if (cand[i].v === video) return video;
    }

    /* ③ 单视频页 / 刚开始：取视野里最大的 */
    var best = null, bestArea = 0;
    for (i = 0; i < cand.length; i++) {
      if (cand[i].area > bestArea) { bestArea = cand[i].area; best = cand[i].v; }
    }
    return best;
  }

  function layout() {
    pending = 0;
    var v = pickVideo();
    video = v;
    if (!v) {
      if (host) host.style.display = 'none';
      lastVideo = null;
      return;
    }
    if (!ensureUI()) return;

    if (host.style.display === 'none') host.style.display = '';
    // 鼠标在钮上 / 拖着：位置绝对别动，不然按下和抬起不在同一个点上，click 就丢了
    if (overBtn || dragging) return;

    var x, y;
    if (userPos) {
      // 拖过就以用户的位置为准；窗口缩小时夹回屏幕里，别丢到外面找不到
      var up = clampPos(userPos.x, userPos.y);
      if (up.x !== userPos.x || up.y !== userPos.y) userPos = up;
      x = up.x; y = up.y;
    } else {
      var r = isShown(v) || v.getBoundingClientRect();
      /* 几乎所有播放器都把控件条压在画面底部（原生 video 是 48px 上下，
         各家自定义的也差不多）。钮直接贴右下角会盖住全屏键，所以往上让一档，
         落在控件条上方 —— 视觉上还是「右下角」，但不挡任何按钮。 */
      var lift = Math.min(56, Math.max(0, r.height - SIZE - 20));
      x = Math.min(Math.max(6, r.right - SIZE - EDGE), window.innerWidth - SIZE - 6);
      y = Math.min(Math.max(6, r.bottom - SIZE - EDGE - lift), window.innerHeight - SIZE - 6);
    }
    x = Math.round(x); y = Math.round(y);
    // 还是同一个视频，位置只差一丁点（悬停缩放动画 / 懒加载回流）：不动，免得抖
    if (placedX !== null && v === lastVideo &&
        Math.abs(x - placedX) < 24 && Math.abs(y - placedY) < 24) return;
    lastVideo = v;
    place(x, y);
  }

  /* 这里刻意不用 requestAnimationFrame：
     标签页在后台 / 窗口被遮住时 rAF 会被浏览器整个停掉，按钮就一直停在
     上一次的位置（甚至根本没被摆出来）。setTimeout 照样跑，切回来就是对的。 */
  function schedule(force) {
    if (pending) return;
    var wait = force ? 0 : Math.max(0, TICK - (Date.now() - lastRun));
    pending = setTimeout(function () {
      lastRun = Date.now();
      layout();
    }, wait);
  }

  /* ---------- 抓地址 ---------- */
  function mediaUrls(v) {
    var out = [];
    function add(u) {
      if (!u || typeof u !== 'string') return;
      if (!/^https?:\/\//i.test(u)) return;        // blob: / data: 拿不到真实文件，直接丢
      if (out.indexOf(u) !== -1) return;
      out.push(u);
    }
    try { add(v.currentSrc); add(v.getAttribute('src')); } catch (e) {}
    try {
      var srcs = v.querySelectorAll('source');
      for (var i = 0; i < srcs.length; i++) add(srcs[i].getAttribute('src'));
    } catch (e) {}
    // 页面自己加载过的媒体（有的站 video.src 是后来才塞的，这里先兜一层）。
    // 隔离世界里不一定看得到页面的资源列表，看不到就算了，后台还有请求监听那条路。
    try {
      var ents = window.performance.getEntriesByType('resource');
      for (var j = 0; j < ents.length; j++) {
        var n = ents[j].name || '';
        if (/\.(m3u8|mp4|webm|mov|flv|m4v|m4a|mp3)(\?|#|$)/i.test(n) ||
            /douyinvod\.com|\/video\/tos\/|mime_type=(?:video|audio)_/i.test(n)) add(n);
      }
    } catch (e) {}
    return out;
  }

  /* ---------- 这条视频自己的链接 ----------
     抖音推荐页 / 精选页 的地址只是 `/?recommend=1` 或 `/jingxuan`，不含作品 ID，
     整页交给软件只会得到「这是推荐页」。所以从视频所在的卡片里把**单条作品**
     的链接（或作品 ID）抠出来：卡片里的 <a>、抖音挂在容器上的 data-e2e-vid 等。 */
  function absHttp(u) {
    if (!u || typeof u !== 'string') return '';
    u = u.trim();
    if (!u || /^(javascript|data|blob|mailto|tel):/i.test(u)) return '';
    try {
      var x = new URL(u, location.href);
      return /^https?:$/i.test(x.protocol) ? x.href : '';
    } catch (e) { return ''; }
  }

  function looksLikeItem(href) {
    var u = absHttp(href);
    if (!u) return false;
    return /\/video\/\d+|\/note\/\d+|[?&](?:modal_id|aweme_id)=\d+/.test(u) ||
           /\/(?:explore|discovery\/item)\/[0-9A-Za-z_-]{8,}/.test(u) ||
           /\/status(?:es)?\/[0-9A-Za-z]+/.test(u) ||
           /\/short-video\/[\w-]+|\/photo\/[\w-]+/.test(u) ||
           /\/video\/(?:BV[0-9A-Za-z]{10}|av\d+)/i.test(u) ||
           /[?&]v=[\w-]{11}/.test(u);
  }

  function isDouyin() {
    try { return /(^|\.)douyin\.com$/i.test(location.hostname) || /(^|\.)iesdouyin\.com$/i.test(location.hostname); }
    catch (e) { return false; }
  }

  function awemeIdOf(el) {
    var attrs = ['data-e2e-vid', 'data-aweme-id', 'data-awemeid', 'data-item-id', 'data-video-id', 'data-id'];
    for (var i = 0; i < attrs.length; i++) {
      var val = '';
      try { val = el.getAttribute(attrs[i]) || ''; } catch (e) {}
      val = String(val).trim();
      if (/^\d{15,21}$/.test(val)) return val;
    }
    return '';
  }

  function itemLink(v) {
    // 1) 视频自己就在作品链接里（整张卡片是 <a>）
    try {
      var a = v.closest && v.closest('a[href]');
      if (a && looksLikeItem(a.getAttribute('href'))) return absHttp(a.getAttribute('href'));
    } catch (e) {}

    // 2) 抖音：data-e2e-vid 等属性挂在视频最近的容器上
    if (isDouyin()) {
      try {
        var holder = v.closest && v.closest('[data-e2e-vid], [data-aweme-id], [data-awemeid], [data-e2e="feed-active-video"]');
        if (holder) {
          var hid = awemeIdOf(holder);
          if (hid) return 'https://www.douyin.com/video/' + hid;
        }
      } catch (e) {}
    }

    // 3) 在当前视频的卡片范围里找：作品链接或作品 ID。往上爬到「包含多个 video」
    //    的容器就停，那是整个列表，会把别的视频的链接当成它的。
    var el = v, depth = 0;
    while (el && el !== document.body && el !== document.documentElement && depth < 10) {
      var vs = el.querySelectorAll ? el.querySelectorAll('video') : null;
      if (vs && vs.length > 1) break;

      if (isDouyin()) {
        var own = awemeIdOf(el);
        if (own) return 'https://www.douyin.com/video/' + own;
        var tagged = el.querySelectorAll ? el.querySelectorAll('[data-e2e-vid], [data-aweme-id], [data-awemeid], [data-video-id]') : null;
        for (var k = 0; tagged && k < tagged.length && k < 4; k++) {
          var kid = awemeIdOf(tagged[k]);
          if (kid) return 'https://www.douyin.com/video/' + kid;
        }
      }

      var as = el.querySelectorAll ? el.querySelectorAll('a[href]') : null;
      for (var i = 0; as && i < as.length && i < 16; i++) {
        var h = as[i].getAttribute('href');
        if (looksLikeItem(h)) return absHttp(h);
      }
      el = el.parentElement; depth++;
    }
    return '';
  }

  function onClick(e) {
    e.preventDefault();
    e.stopPropagation();
    // 拖完松手浏览器会紧跟一个 click：只吞掉这一次，之后正常点还是能下
    if (suppressClick) { suppressClick = false; return; }
    if (state === 'busy') return;

    var v = video || pickVideo();
    if (!v) { setState('bad', '没找到视频'); return; }

    setState('busy');
    // 能定位到单条作品就送单条（抖音推荐页整页解析不了）；否则还是送当前页。
    // iframe 里 location 是播放器/嵌入地址，document.referrer 跨域时只剩源站
    // （strict-origin-when-cross-origin），都不可用；留空让后台用 sender.tab.url
    // 补上真正的顶层页地址。
    var page = itemLink(v) || (IS_TOP ? location.href : '');
    var payload = {
      type: 'vdl-grab',
      page: page,
      title: (document.title || '').replace(/\s+/g, ' ').trim().slice(0, 120),
      srcs: mediaUrls(v),
      poster: (function () {
        var p = v.getAttribute('poster') || '';
        return /^https?:\/\//i.test(p) ? p : '';
      })()
    };

    try {
      chrome.runtime.sendMessage(payload, function (res) {
        if (chrome.runtime.lastError) { setState('bad', '扩展没响应'); return; }
        if (res && res.ok) setState('ok', res.tip || '已送出');
        else setState('bad', (res && res.tip) || '没抓到');
      });
    } catch (err) {
      setState('bad', '扩展没响应');
    }
  }

  /* ---------- 恢复上次拖到的位置 ---------- */
  try {
    if (window.chrome && chrome.storage && chrome.storage.local) {
      var pk = IS_TOP ? POS_KEY : POS_KEY + 'Frame';
      chrome.storage.local.get(pk, function (d) {
        var p = d && d[pk];
        if (p && isFinite(p.x) && isFinite(p.y)) {
          userPos = clampPos(+p.x, +p.y);
          schedule(true);
        }
      });
    }
  } catch (e) {}

  /* ---------- 盘点这一页的图片 / 视频 / 音频（弹窗列表用） ----------
     只读 DOM 里的媒体元素，不改任何东西；结果由弹窗打开时主动来问。 */
  function absUrl(u) {
    if (!u || typeof u !== 'string') return '';
    u = u.trim();
    if (!u || /^(data|blob|javascript):/i.test(u)) return '';
    try { return new URL(u, location.href).href; } catch (e) { return ''; }
  }

  function pickSrcset(ss) {
    if (!ss) return '';
    var parts = String(ss).split(',');
    var best = '', bestW = -1;
    for (var i = 0; i < parts.length; i++) {
      var seg = parts[i].trim();
      if (!seg) continue;
      var m = seg.split(/\s+/);
      var w = parseFloat(m[1]) || 0;
      if (w >= bestW) { bestW = w; best = m[0]; }
    }
    return best;
  }

  function collectPageMedia() {
    var items = [], seen = {};
    function add(it) {
      if (!it || !it.url) return;
      var old = seen[it.url];
      if (old) {
        if ((it.width || 0) * (it.height || 0) > (old.width || 0) * (old.height || 0)) {
          old.width = it.width || old.width;
          old.height = it.height || old.height;
        }
        if (!old.poster && it.poster) old.poster = it.poster;
        return;
      }
      seen[it.url] = it;
      items.push(it);
    }
    function rectOf(el) {
      try { return el.getBoundingClientRect(); } catch (e) { return null; }
    }
    var i, j;

    var vs = document.querySelectorAll('video');
    for (i = 0; i < vs.length && i < 200; i++) {
      var v = vs[i];
      var vu = absUrl(v.currentSrc || v.getAttribute('src') || v.src || '');
      if (!vu) {
        var ss = v.querySelectorAll('source');
        for (j = 0; j < ss.length && !vu; j++) {
          vu = absUrl(ss[j].getAttribute('src') || pickSrcset(ss[j].getAttribute('srcset')));
        }
      }
      if (!vu) continue;
      var vr = rectOf(v) || {};
      add({
        type: 'video', url: vu,
        poster: absUrl(v.getAttribute('poster') || ''),
        width: v.videoWidth || Math.round(vr.width || 0),
        height: v.videoHeight || Math.round(vr.height || 0),
        duration: isFinite(v.duration) && v.duration > 0 ? Math.round(v.duration * 10) / 10 : 0,
        label: ''
      });
    }

    var as = document.querySelectorAll('audio');
    for (i = 0; i < as.length && i < 100; i++) {
      var a = as[i];
      var au = absUrl(a.currentSrc || a.getAttribute('src') || a.src || '');
      if (!au) {
        var asrc = a.querySelectorAll('source');
        for (j = 0; j < asrc.length && !au; j++) au = absUrl(asrc[j].getAttribute('src'));
      }
      if (!au) continue;
      add({
        type: 'audio', url: au, poster: '', width: 0, height: 0,
        duration: isFinite(a.duration) && a.duration > 0 ? Math.round(a.duration * 10) / 10 : 0,
        label: (document.title || '').replace(/\s+/g, ' ').trim().slice(0, 60)
      });
    }

    var imgs = document.querySelectorAll('img');
    for (i = 0; i < imgs.length && i < 600; i++) {
      var im = imgs[i];
      var r = rectOf(im) || {};
      // 显示成图标的（小头像、表情、追踪像素）不收；图本身够大就行
      if (r.width && r.height && (r.width < MIN_IMG || r.height < MIN_IMG)) continue;
      var w = im.naturalWidth || Math.round(r.width || 0);
      var h = im.naturalHeight || Math.round(r.height || 0);
      if (w < MIN_IMG || h < MIN_IMG) continue;
      var iu = absUrl(im.currentSrc || im.getAttribute('src') || '');
      if (!iu) {
        iu = absUrl(im.getAttribute('data-src') || im.getAttribute('data-original') ||
                    im.getAttribute('data-lazy-src') ||
                    pickSrcset(im.getAttribute('srcset')) ||
                    pickSrcset(im.getAttribute('data-srcset')) || '');
      }
      if (!iu) continue;
      add({
        type: 'image', url: iu, poster: '', width: w, height: h, duration: 0,
        label: String(im.getAttribute('alt') || '').replace(/\s+/g, ' ').trim().slice(0, 80)
      });
    }

    // 行内背景图（大图才收，别把按钮纹理也算进来）
    var bgs = document.querySelectorAll('[style*="background"]');
    for (i = 0; i < bgs.length && i < 400; i++) {
      var el = bgs[i], br = rectOf(el) || {};
      if (br.width < 80 || br.height < 80) continue;
      var bg = '';
      try { bg = window.getComputedStyle(el).backgroundImage || ''; } catch (e) {}
      var re = /url\((['"]?)(.*?)\1\)/g, m;
      while ((m = re.exec(bg))) {
        var bu = absUrl(m[2]);
        if (bu) add({
          type: 'image', url: bu, poster: '',
          width: Math.round(br.width), height: Math.round(br.height),
          duration: 0, label: '背景图'
        });
      }
    }

    var vids = [], auds = [], pics = [];
    for (i = 0; i < items.length; i++) {
      if (items[i].type === 'video') vids.push(items[i]);
      else if (items[i].type === 'audio') auds.push(items[i]);
      else pics.push(items[i]);
    }
    pics.sort(function (x, y) {
      return (y.width * y.height) - (x.width * x.height);
    });
    return {
      ok: true,
      page: location.href,
      title: (document.title || '').replace(/\s+/g, ' ').trim().slice(0, 120),
      items: vids.slice(0, 40).concat(auds.slice(0, 20), pics.slice(0, 150))
    };
  }

  /* 弹窗点「解析整页」时问它要链接：列表页（抖音推荐/精选/热点榜）整页地址里没有
     作品 ID，软件解析不了。优先给「当前播放的视频」所在卡片的单条链接，其次视口里
     第一大视频，再不行找页面第一条作品链接，最后才退回整页地址。 */
  function pageItemLink() {
    var v = video;
    if (!v) { try { v = pickVideo(); } catch (e) {} }
    if (!v) {
      var vs = document.querySelectorAll('video');
      for (var i = 0; i < vs.length && i < 20; i++) {
        var r = vs[i].getBoundingClientRect();
        if (r.width >= MIN_W && r.height >= MIN_H) { v = vs[i]; break; }
      }
    }
    var link = '';
    if (v) link = itemLink(v);
    if (!link) {
      var as = document.querySelectorAll('a[href*="/video/"], a[href*="/note/"], a[href*="modal_id="]');
      for (var k = 0; k < as.length && k < 12; k++) {
        if (looksLikeItem(as[k].getAttribute('href'))) {
          link = absHttp(as[k].getAttribute('href'));
          if (link) break;
        }
      }
    }
    return link || location.href;
  }

  var MIN_IMG = 32;

  try {
    if (IS_TOP && window.chrome && chrome.runtime && chrome.runtime.onMessage) {
      chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
        if (msg && msg.type === 'vdl-collect') {
          try { sendResponse(collectPageMedia()); }
          catch (e) { sendResponse({ ok: false, items: [] }); }
          return false;
        }
        if (msg && msg.type === 'vdl-pagelink') {
          try {
            sendResponse({
              ok: true,
              page: pageItemLink(),
              title: (document.title || '').replace(/\s+/g, ' ').trim().slice(0, 120)
            });
          } catch (e) { sendResponse({ ok: false, page: '' }); }
          return false;
        }
        return false;
      });
    }
  } catch (e) {}

  /* 鼠标位置：只跟踪网页上的移动；移到小圆钮上的事件不更新 lastPt，也不触发换目标 */
  function onDocPointerMove(e) {
    if (host) {
      var path = e.composedPath ? e.composedPath() : null;
      if ((path && path.indexOf(host) !== -1) || e.target === host) { overBtn = true; return; }
    }
    overBtn = false;
    lastPt = { x: e.clientX, y: e.clientY };
    schedule();
  }
  window.addEventListener('pointermove', onDocPointerMove, true);

  /* ---------- 监听 ---------- */
  var mo = new MutationObserver(function () { schedule(); });
  try {
    mo.observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) {}

  window.addEventListener('scroll', function () { schedule(); }, { capture: true, passive: true });
  window.addEventListener('resize', function () {
    placedX = placedY = null;          // 尺寸变了：重新夹一次位置，别被 24px 死区卡住
    schedule(true);
  }, { passive: true });

  // 播放器换源 / 换分辨率时 video 会被替换或尺寸突变
  document.addEventListener('loadedmetadata', function (e) {
    if (e.target && e.target.tagName === 'VIDEO') schedule(true);
  }, true);
  document.addEventListener('play', function (e) {
    if (e.target && e.target.tagName === 'VIDEO') schedule(true);
  }, true);
  document.addEventListener('fullscreenchange', function () {
    attachHostToFullscreen();
    schedule(true);
  }, true);
  document.addEventListener('visibilitychange', function () { schedule(true); }, true);

  layout();                      // 首帧同步摆一次，不等任何调度
  schedule(true);
  // 首屏之后视频常常是异步插进来的，前 10 秒多看两眼
  var warm = 0;
  var warmTimer = setInterval(function () {
    schedule(true);
    if (++warm > 10) clearInterval(warmTimer);
  }, 1000);
})();
