const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('appControls', {
  minimize: () => ipcRenderer.send('win:min'),
  toggleMax: () => new Promise((resolve) => {
    ipcRenderer.once('win:max-state', (_, mark) => resolve(mark));
    ipcRenderer.send('win:max');
  }),
  close: () => ipcRenderer.send('win:close'),
  onMaxState: (cb) => ipcRenderer.on('win:max-state', (_, mark) => cb(mark)),

  // 下载完成 → 自绘通知卡片（取代浏览器 Notification，那个会挂 electron.app.Electron）
  notifyDone: (n) => ipcRenderer.send('notify:show', n),
  onOpenDir: (cb) => ipcRenderer.on('notify:open-dir', () => cb()),
});
