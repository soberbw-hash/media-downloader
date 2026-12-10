const { contextBridge, ipcRenderer } = require('electron');

/* 通知卡片只暴露两个动作：打开下载目录 / 关掉自己。
   不开放任意 IPC，避免页面里的一段脚本能替主进程干别的。 */
contextBridge.exposeInMainWorld('vdlNotify', {
  open: () => ipcRenderer.send('notify:open'),
  close: () => ipcRenderer.send('notify:close'),
  onHide: (cb) => ipcRenderer.on('notify:hide', () => cb()),
});
