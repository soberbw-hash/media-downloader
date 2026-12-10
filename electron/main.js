const { app, BrowserWindow, ipcMain, shell, nativeImage, screen } = require('electron');
const { pathToFileURL } = require('url');
const path = require('path');

let win = null;
let notifyWin = null;
let notifyTimer = null;

function appUrl() {
  const args = process.argv.slice(app.isPackaged ? 1 : 2);
  const url = args.find((a) => /^https?:\/\//.test(a)) || process.env.VDL_URL || 'http://127.0.0.1:8765/';
  return url + (url.includes('?') ? '&' : '?') + 'shell=electron';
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
    },
  });

  win.once('ready-to-show', () => win.show());
  win.loadURL(appUrl());

  // 站外链接交给系统浏览器；登录本来就在 Chrome 里做，扩展照常同步 cookie
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });
}

/* ---------- 下载完成通知：自己画一张卡片，不用系统 toast ----------
   浏览器 Notification API 在 Electron 里会以 electron.app.Electron 的名义弹，
   灰底白框、字形也跟软件不搭。这里用无边框小窗，视觉跟主界面同一套。 */
const NOTIFY_W = 372;
const NOTIFY_H = 108;

function hideNotify() {
  if (!notifyWin || notifyWin.isDestroyed()) return;
  clearTimeout(notifyTimer);
  notifyWin.webContents.send('notify:hide');
  notifyTimer = setTimeout(() => {
    if (notifyWin && !notifyWin.isDestroyed()) notifyWin.hide();
  }, 320);                       // 等淡出动画走完再隐形，别硬切
}

function showNotify(n) {
  const count = Math.max(1, Number(n) || 1);

  if (!notifyWin || notifyWin.isDestroyed()) {
    notifyWin = new BrowserWindow({
      width: NOTIFY_W,
      height: NOTIFY_H,
      frame: false,
      transparent: true,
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

  // 贴在主窗口所在屏幕的右下角；主窗口没了就用主屏
  const ref = win && !win.isDestroyed() ? win.getBounds() : { x: 0, y: 0, width: 1, height: 1 };
  const area = screen.getDisplayMatching(ref).workArea;
  const gap = 16;
  notifyWin.setBounds({
    x: area.x + area.width - NOTIFY_W - gap,
    y: area.y + area.height - NOTIFY_H - gap,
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

ipcMain.on('notify:show', (_, n) => showNotify(n));
ipcMain.on('notify:close', hideNotify);
ipcMain.on('notify:open', () => {
  hideNotify();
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

app.whenReady().then(createWindow);
app.on('window-all-closed', () => app.quit());
