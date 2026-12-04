const { app, BrowserWindow, clipboard, dialog, ipcMain, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const IMAGES = new Set(['.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.webp']);
const ALLOWED = new Set(['.pdf', ...IMAGES]);
const MODES = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'images_pdf', 'pdf_images', 'extract_pdf']);
const BATCHABLE = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'pdf_images']);
const MARKER = '@@OCR_PROGRESS@@';
let window = null;
let active = null;
let lastTextOutput = '';
let closeBehavior = 'quit';
let forceQuit = false;

function rootDir() {
  return process.env.OCR_APP_ROOT || path.dirname(process.execPath);
}

function nextOutput(source, suffix, extension, reserved = new Set()) {
  const parsed = path.parse(source);
  const base = path.join(parsed.dir, parsed.name + suffix);
  let output = base + extension;
  for (let n = 2; fs.existsSync(output) || reserved.has(output.toLowerCase()); n += 1) output = `${base}_${n}${extension}`;
  return output;
}

function notify(payload) {
  if (window && !window.isDestroyed()) window.webContents.send('ocr:event', payload);
}

function saveLog(lines) {
  try {
    const folder = path.join(app.getPath('userData'), 'logs');
    fs.mkdirSync(folder, { recursive: true });
    fs.writeFileSync(path.join(folder, 'last-run.log'), lines.slice(-400).join(''), 'utf8');
  } catch { /* Conversion result must not depend on diagnostics. */ }
}

function createWindow() {
  window = new BrowserWindow({
    width: 1050,
    height: 720,
    minWidth: 820,
    minHeight: 600,
    show: true,
    frame: false,
    backgroundColor: '#f5f6f8',
    icon: path.join(__dirname, 'assets', 'ocr-icon.ico'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });
  window.loadFile(path.join(__dirname, 'index.html'));
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.on('will-navigate', (event) => event.preventDefault());
  window.on('close', (event) => {
    if (!forceQuit && closeBehavior === 'minimize') {
      event.preventDefault();
      window.minimize();
      return;
    }
    if (active) {
      const choice = dialog.showMessageBoxSync(window, {
        type: 'warning', buttons: ['继续转换', '退出并中止'], defaultId: 0, cancelId: 0,
        title: '转换正在进行', message: '退出程序会中止当前转换。',
      });
      if (choice === 0) event.preventDefault();
      else active.kill();
    }
  });
}

app.whenReady().then(() => {
  app.setAppUserModelId('cn.llmood.ocrconverter');
  createWindow();
});
app.on('window-all-closed', () => app.quit());

ipcMain.on('ocr:window-control', (_event, action) => {
  if (!window || window.isDestroyed()) return;
  if (action === 'minimize') window.minimize();
  else if (action === 'maximize') window.isMaximized() ? window.unmaximize() : window.maximize();
  else if (action === 'close') window.close();
  else if (action === 'quit') {
    forceQuit = true;
    try { window.close(); } finally { forceQuit = false; }
  }
});
ipcMain.on('ocr:set-close-behavior', (_event, value) => {
  if (['minimize', 'quit'].includes(value)) closeBehavior = value;
});

ipcMain.handle('ocr:choose-file', async (_event, kind) => {
  if (!MODES.has(kind)) return null;
  const imageOnly = kind === 'images_pdf';
  const pdfOnly = kind === 'pdf_images' || kind === 'extract_pdf';
  const multi = imageOnly || BATCHABLE.has(kind);
  const result = await dialog.showOpenDialog(window, {
    title: imageOnly ? '选择图片（可多选）' : pdfOnly ? '选择 PDF' : '选择 PDF 或图片（可多选）',
    properties: multi ? ['openFile', 'multiSelections'] : ['openFile'],
    filters: [{ name: imageOnly ? '图片' : pdfOnly ? 'PDF' : 'PDF 和图片',
      extensions: imageOnly ? ['png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp']
        : pdfOnly ? ['pdf'] : ['pdf', 'png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp'] }],
  });
  return result.canceled ? null : result.filePaths;
});

ipcMain.handle('ocr:open-output', async (_event, output) => {
  if (typeof output !== 'string' || !fs.existsSync(output)) return false;
  if (fs.statSync(output).isDirectory()) await shell.openPath(output);
  else shell.showItemInFolder(output);
  return true;
});

ipcMain.handle('ocr:copy-text', async () => {
  if (!lastTextOutput || !fs.existsSync(lastTextOutput)) return { ok: false, error: '没有可复制的识别结果。' };
  try {
    const content = await fs.promises.readFile(lastTextOutput, 'utf8');
    clipboard.writeText(content);
    return { ok: true };
  } catch (error) { return { ok: false, error: error.message }; }
});

ipcMain.handle('ocr:convert', (_event, request) => {
  if (active) return { ok: false, error: '已有文件正在转换，请等待完成。' };
  const sources = request?.sources;
  const kind = request?.kind;
  const options = request?.options || {};
  if (!Array.isArray(sources) || !sources.length || sources.some(source =>
    typeof source !== 'string' || !fs.existsSync(source) || !fs.statSync(source).isFile()
    || !ALLOWED.has(path.extname(source).toLowerCase()))) {
    return { ok: false, error: '请选择 PDF、PNG、JPG、TIFF、BMP 或 WEBP 文件。' };
  }
  if (!MODES.has(kind)) return { ok: false, error: '请选择输出格式。' };
  if (kind !== 'images_pdf' && !BATCHABLE.has(kind) && sources.length !== 1) return { ok: false, error: '此操作只能选择一个文件。' };
  if (kind === 'images_pdf' && sources.some(source => !IMAGES.has(path.extname(source).toLowerCase())))
    return { ok: false, error: '图片合成 PDF 只能选择图片。' };
  if (['pdf_images', 'extract_pdf'].includes(kind) && sources.some(source => path.extname(source).toLowerCase() !== '.pdf'))
    return { ok: false, error: '此操作需要选择 PDF 文件。' };
  if (kind === 'extract_pdf' && (typeof options.pages !== 'string' || options.pages.length > 200 || typeof options.split_each !== 'boolean'))
    return { ok: false, error: '请检查页码和保存方式。' };
  const root = rootDir();
  const runtime = path.join(root, 'runtime', 'python.exe');
  const script = path.join(root, 'app', 'worker_cli.py');
  if (!fs.existsSync(runtime) || !fs.existsSync(script)) {
    return { ok: false, error: '安装文件不完整，请重新安装。' };
  }
  const batch = sources.length > 1 && BATCHABLE.has(kind);
  const ordered = kind === 'images_pdf' || batch ? [...sources].sort((a, b) =>
    path.basename(a).localeCompare(path.basename(b), 'zh-CN', { numeric: true })) : sources;
  if (batch && ordered.some(source => path.dirname(source).toLowerCase() !== path.dirname(ordered[0]).toLowerCase()))
    return { ok: false, error: '批量转换请从同一文件夹选择文件。' };
  const suffix = { word: '_可编辑', excel: '_可编辑', ppt: '_幻灯片', text: '_文字',
    searchable_pdf: '_可搜索', images_pdf: '_合成', pdf_images: '_图片',
    extract_pdf: options.split_each ? '_拆分' : '_提取' }[kind];
  const extension = { word: '.docx', excel: '.xlsx', ppt: '.pptx', text: '.txt',
    searchable_pdf: '.pdf', images_pdf: '.pdf', pdf_images: '',
    extract_pdf: options.split_each ? '' : '.pdf' }[kind];
  const reserved = new Set();
  const outputs = batch ? ordered.map(source => {
    const target = nextOutput(source, suffix, extension, reserved);
    reserved.add(target.toLowerCase());
    return target;
  }) : [];
  const output = batch ? path.dirname(ordered[0]) : nextOutput(ordered[0], suffix, extension);
  const workerOptions = batch ? { outputs } : kind === 'extract_pdf' ? { pages: options.pages, split_each: options.split_each } : {};
  lastTextOutput = '';
  const logs = [];
  let lastError = '';
  let result = null;
  let buffer = '';
  let ended = false;
  const finish = (code, spawnError = null) => {
    if (ended) return;
    ended = true;
    active = null;
    saveLog(logs);
    if (spawnError || code !== 0 || !fs.existsSync(output)) {
      notify({ type: 'error', message: lastError || spawnError?.message || `转换失败（退出码 ${code}）。` });
    } else {
      if (kind === 'text' && !batch) lastTextOutput = output;
      notify({ type: 'done', output, result });
    }
  };
  try {
    const child = spawn(runtime, ['-u', script, kind, JSON.stringify(ordered), output, JSON.stringify(workerOptions)], {
      cwd: root, windowsHide: true,
      env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    active = child;
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', chunk => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, end).trim();
        buffer = buffer.slice(end + 1);
        if (line.startsWith(MARKER)) {
          try {
            const event = JSON.parse(line.slice(MARKER.length));
            if (event.error) lastError = event.error;
            if (event.result) result = event.result;
            notify({ type: 'progress', ...event });
          } catch { logs.push(line + '\n'); }
        } else if (line) logs.push(line + '\n');
      }
    });
    child.stderr.on('data', chunk => logs.push(chunk));
    child.once('error', error => finish(-1, error));
    child.once('close', code => finish(code));
    return { ok: true, output };
  } catch (error) {
    active = null;
    return { ok: false, error: error.message };
  }
});
