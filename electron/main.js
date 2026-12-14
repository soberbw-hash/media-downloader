const { app, BrowserWindow, ipcMain, shell, nativeImage, screen } = require('electron');
const { pathToFileURL } = require('url');
const path = require('path');
const fs = require('fs');

let win = null;
let notifyWin = null;
let notifyTimer = null;
let notifyDir = "";      // 这一批下到哪个目录，点卡片时直接开它

function appUrl() {
  const args = process.argv.slice(app.isPackaged ? 1 : 2);
  const url = args.find((a) => /^https?:\/\//.test(a)) || process.env.VDL_URL || 'http://127.0.0.1:8765/';
  return url + (url.includes('?') ? '&' : '?') + 'shell=electron';
}

/* ---------- 窗口变大/还原后，页面尺寸偶尔不跟手 ----------
   现象（用户截图）：窗口已经是 1220×880，页面却还画在左上角 820×620，
   右边和下边一大片只有窗口底色，看着像卡死。
   原因：Chromium 的视图尺寸是异步跟窗口的。窗口在后台、被遮挡、或正在
   最大化动画里时，渲染会被节流，那一帧尺寸更新丢掉之后就一直停在旧尺寸——
   除非有东西逼它重画。页面本身是静态的，没有动画，不会自己醒。
   做法：窗口状态一变，等它落定，再比一次「网页自报的 innerWidth/Height」
   和「窗口真实内容尺寸」。对不上就强制整窗重绘；还对不上就 1px 抖一下，
   把视图尺寸顶回去（只抖一次，用户看不出来，也不会来回闪）。 */
let healTimer = null;
let lastHeal = 0;
let nudging = false;

function healViewSize(allowNudge) {
  if (!win || win.isDestroyed()) return;
  if (win.webContents.isLoading()) return;
  const now = Date.now();
  if (now - lastHeal < 700) return;     // 连着触发时别反复折腾
  lastHeal = now;

  const [cw, ch] = win.getContentSize();
  win.webContents
    .executeJavaScript('[window.innerWidth, window.innerHeight]', true)
    .then((size) => {
      const [iw, ih] = size || [];
      if (!win || win.isDestroyed() || !iw || !ih) return;
      if (Math.abs(iw - cw) <= 4 && Math.abs(ih - ch) <= 4) return;  // 尺寸是对的
      try { win.webContents.invalidate(); } catch (e) {}
      if (!allowNudge || nudging) return;
      nudging = true;
      setTimeout(() => {
        nudging = false;
        if (!win || win.isDestroyed()) return;
        try {
          win.setContentSize(cw - 1, ch);   // 抖一下，逼 Chromium 重走 view resize
          win.setContentSize(cw, ch);
        } catch (e) {}
      }, 120);
    })
    .catch(() => {});
}

function scheduleHeal(allowNudge) {
  clearTimeout(healTimer);
  healTimer = setTimeout(() => healViewSize(allowNudge !== false), 90);
}

function createWindow() {
  win = new BrowserWindow({
    width: 1220,
    height: 880,
    minWidth: 860,
    minHeight: 600,
    frame: false,               // 没有系统标题栏，也没有系统边框
    // 和页面壁纸同一个米黄，加载完成前不会闪一下别的颜色
    backgroundColor: '#f4f3ee',
    show: false,
    icon: nativeImage.createFromPath(path.join(__dirname, '..', 'web', 'img', 'favicon-64.png')),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
      // 窗口被别的窗口压住 / 最小化时，Chromium 默认会「节流」渲染。
      // 这时候如果正好在改窗口大小，它可能只画了一半就停住：
      // 页面还是旧的 820×620，右边和下边只剩窗口底色 —— 就是「卡成一小块」。
      backgroundThrottling: false,
    },
  });

  win.once('ready-to-show', () => {
    win.show();
    healViewSize();
  });
  /* 主窗关掉就必须退进程。下载通知是隐藏的 BrowserWindow，
     它不关的话 window-all-closed 永远不触发，进程就变成没窗口的空壳，
     还占着单实例锁 —— 再点图标只会把新进程转交给这个空壳，什么都看不见。 */
  win.on('closed', () => {
    win = null;
    clearTimeout(healTimer);
    if (notifyWin && !notifyWin.isDestroyed()) notifyWin.close();
    app.quit();
  });
  win.loadURL(appUrl());

  // 站外链接交给系统浏览器；登录本来就在 Chrome 里做，扩展照常同步 cookie
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  // 尺寸可能跟丢的几个时刻：拖边缘、最大化/还原、从最小化回来、换屏（DPI 变）、重新激活
  ['resize', 'restore', 'maximize', 'unmaximize', 'enter-full-screen', 'leave-full-screen']
    .forEach((ev) => win.on(ev, () => scheduleHeal(true)));
  win.on('show', () => scheduleHeal(true));
  win.on('focus', () => scheduleHeal(false));   // 回到窗口时只重绘，不动尺寸
  win.webContents.on('did-finish-load', () => scheduleHeal(true));
  // 双击拖拽区 / Win+↑ / 贴边分屏 也会最大化，这时按钮图标得跟着变
  const syncMaxState = () => {
    if (!win || win.isDestroyed()) return;
    win.webContents.send('win:max-state', win.isMaximized() ? '❐' : '□');
  };
  win.on('maximize', syncMaxState);
  win.on('unmaximize', syncMaxState);
  try {
    screen.on('display-metrics-changed', () => scheduleHeal(true));
  } catch (e) {}
}

/* ---------- 下载完成通知：自己画一张卡片，不用系统 toast ----------
   浏览器 Notification API 在 Electron 里会以 electron.app.Electron 的名义弹，
   灰底白框、字形也跟软件不搭。这里用无边框小窗，视觉跟主界面同一套。 */
const NOTIFY_CARD_W = 354;      // 卡片本体，跟 notify.html 的 .card 一致
const NOTIFY_CARD_H = 88;
const NOTIFY_PAD_L = 20;        // 窗口比卡片多出来的透明留白，专门给阴影用
const NOTIFY_PAD_R = 20;
const NOTIFY_PAD_T = 13;
const NOTIFY_PAD_B = 27;
const NOTIFY_W = NOTIFY_CARD_W + NOTIFY_PAD_L + NOTIFY_PAD_R;   // 394
const NOTIFY_H = NOTIFY_CARD_H + NOTIFY_PAD_T + NOTIFY_PAD_B;   // 128
const NOTIFY_GAP = 8;           // 窗口贴屏幕边的距离（卡片实际离边 28px）

function hideNotify() {
  if (!notifyWin || notifyWin.isDestroyed()) return;
  clearTimeout(notifyTimer);
  notifyWin.webContents.send('notify:hide');
  notifyTimer = setTimeout(() => {
    if (notifyWin && !notifyWin.isDestroyed()) notifyWin.hide();
  }, 320);                       // 等淡出动画走完再隐形，别硬切
}

function showNotify(n, dir) {
  const count = Math.max(1, Number(n) || 1);
  notifyDir = typeof dir === "string" ? dir : "";

  if (!notifyWin || notifyWin.isDestroyed()) {
    notifyWin = new BrowserWindow({
      width: NOTIFY_W,
      height: NOTIFY_H,
      frame: false,
      transparent: true,
      hasShadow: false,          // 阴影由页面自己画，系统再叠一层会脏
      resizable: false,
      movable: false,
      minimizable: false,
      maximizable: false,
      alwaysOnTop: true,
      skipTaskbar: true,
      focusable: false,          // 弹通知不抢正在打字的光标
      show: false,
      webPreferences: {
        preload: path.join(__dirname, 'notify-preload.js'),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    notifyWin.on('closed', () => {
      notifyWin = null;
      clearTimeout(notifyTimer);
    });
  }

  // 贴在主窗口所在屏幕的右下角；主窗口没了就用主屏。
  // 窗口比卡片大，所以按「卡片右下角离屏幕 28px」反推窗口位置。
  const ref = win && !win.isDestroyed() ? win.getBounds() : { x: 0, y: 0, width: 1, height: 1 };
  const area = screen.getDisplayMatching(ref).workArea;
  notifyWin.setBounds({
    x: area.x + area.width - NOTIFY_W - NOTIFY_GAP,
    y: area.y + area.height - NOTIFY_H - NOTIFY_GAP,
    width: NOTIFY_W,
    height: NOTIFY_H,
  });

  const url = pathToFileURL(path.join(__dirname, 'notify.html'));
  url.searchParams.set('n', String(count));
  notifyWin.loadURL(url.href);
  notifyWin.showInactive();

  clearTimeout(notifyTimer);
  notifyTimer = setTimeout(hideNotify, 6400);
}

ipcMain.on('notify:show', (_, n, dir) => showNotify(n, dir));
ipcMain.on('notify:close', hideNotify);
ipcMain.on('notify:open', () => {
  hideNotify();
  /* 文件夹直接在壳里打开，不再绕回页面去点「下载目录」：
     ① 页面没回话、或它正忙着渲染时，点了也不会有反应；
     ② 原来紧跟着 win.focus() 会把主窗口顶到前面，资源管理器反而开在它后面，
        用户看到的就是「点了没跳转」。
     壳里开完就完事，主窗口该最小化就让它最小化。 */
  if (notifyDir && fs.existsSync(notifyDir)) {
    shell.openPath(notifyDir).then((err) => {
      if (err && win && !win.isDestroyed()) win.webContents.send('notify:open-dir');
    });
    return;
  }
  // 老页面没带目录过来时，退回原来的路子
  if (win && !win.isDestroyed()) {
    win.webContents.send('notify:open-dir');
    if (win.isMinimized()) win.restore();
    win.focus();
  }
});

ipcMain.on('win:min', (e) => e.sender.getOwnerBrowserWindow()?.minimize());
ipcMain.on('win:max', (e) => {
  const w = e.sender.getOwnerBrowserWindow();
  if (!w) return;
  if (w.isMaximized()) w.unmaximize();
  else w.maximize();
  e.reply('win:max-state', w.isMaximized() ? '❐' : '□');
});
ipcMain.on('win:close', (e) => e.sender.getOwnerBrowserWindow()?.close());
ipcMain.on('win:max-state', (e) => e.sender.getOwnerBrowserWindow()?.isMaximized());

/* 只允许一个实例。
   浏览器扩展用 videodl:// 唤起软件时，系统会再起一个进程；那个进程只负责
   把已经在跑的窗口顶到前面然后自己退出。不加这把锁的话，会开出第二个窗口，
   两个窗口对着同一个后端，用户看着就像软件被开重了。 */
const gotLock = app.requestSingleInstanceLock();

if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    // 万一还是留下了空壳进程，再来一次启动就重建窗口，别再静默返回
    if (!win || win.isDestroyed()) { createWindow(); return; }
    if (win.isMinimized()) win.restore();
    if (!win.isVisible()) win.show();
    win.focus();
  });

  app.whenReady().then(createWindow);
  app.on('window-all-closed', () => app.quit());
}
