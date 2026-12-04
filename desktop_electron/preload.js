const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('ocr', {
  chooseFile: (kind) => ipcRenderer.invoke('ocr:choose-file', kind),
  convert: (sources, kind, options = {}) => ipcRenderer.invoke('ocr:convert', { sources, kind, options }),
  openOutput: (output) => ipcRenderer.invoke('ocr:open-output', output),
  copyText: () => ipcRenderer.invoke('ocr:copy-text'),
  windowControl: (action) => ipcRenderer.send('ocr:window-control', action),
  setCloseBehavior: (value) => ipcRenderer.send('ocr:set-close-behavior', value),
  pathForFile: (file) => webUtils.getPathForFile(file),
  onEvent: (callback) => {
    const handler = (_event, payload) => callback(payload);
    ipcRenderer.on('ocr:event', handler);
    return () => ipcRenderer.removeListener('ocr:event', handler);
  },
});
