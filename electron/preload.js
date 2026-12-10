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
  // 顺带把下载目录交过去，点卡片时壳里就能直接开，不用回来问页面
  notifyDone: (n, dir) => ipcRenderer.send('notify:show', n, dir),
  onOpenDir: (cb) => ipcRenderer.on('notify:open-dir', () => cb()),
});
