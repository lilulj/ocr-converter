const { app, BrowserWindow, clipboard, dialog, ipcMain, shell } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const IMAGES = new Set(['.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.webp']);
const ALLOWED = new Set(['.pdf', ...IMAGES]);
const MODES = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'images_pdf', 'pdf_images', 'extract_pdf', 'insert_images', 'document_enhance']);
const BATCHABLE = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'pdf_images', 'document_enhance']);
const MARKER = '@@OCR_PROGRESS@@';
const READY_MARKER = '@@OCR_READY@@';
const JOB_DONE_MARKER = '@@OCR_JOB_DONE@@';

let window = null;
let workerProc = null;
let currentJob = null;
let nextJobId = 1;
let lastTextOutput = '';
let closeBehavior = 'quit';
let forceQuit = false;

function rootDir() {
  return process.env.OCR_APP_ROOT || path.dirname(process.execPath);
}

function resolveWorkerPaths() {
  if (process.env.OCR_DEV_SOURCE && process.env.OCR_DEV_PYTHON) {
    const source = path.resolve(process.env.OCR_DEV_SOURCE);
    const runtime = path.resolve(process.env.OCR_DEV_PYTHON);
    const script = path.join(source, 'worker_cli.py');
    return fs.existsSync(runtime) && fs.existsSync(script) ? { cwd: source, runtime, script } : null;
  }
  const root = rootDir();
  const installedRuntime = path.join(root, 'runtime', 'python.exe');
  const installedScript = path.join(root, 'app', 'worker_cli.py');
  if (fs.existsSync(installedRuntime) && fs.existsSync(installedScript)) {
    return { cwd: root, runtime: installedRuntime, script: installedScript };
  }
  const devRoot = path.resolve(__dirname, '..');
  const devRuntime = path.join(devRoot, 'runtime_seed', 'python.exe');
  const devScript = path.join(devRoot, 'worker_cli.py');
  if (fs.existsSync(devRuntime) && fs.existsSync(devScript)) {
    return { cwd: devRoot, runtime: devRuntime, script: devScript };
  }
  return null;
}

if (process.env.OCR_DEV_SOURCE && process.env.OCR_DEV_DATA) {
  app.setPath('userData', path.join(process.env.OCR_DEV_DATA, 'preferences'));
}

function killWorkerProcess() {
  if (!workerProc) return;
  const proc = workerProc;
  const job = currentJob?.proc === proc ? currentJob : null;
  workerProc = null;
  if (process.platform === 'win32' && proc.pid) {
    try {
      const killer = spawn('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      killer.once('close', code => {
        if (code === 0) cleanupJob(job);
        else {
          proc.once('close', () => cleanupJob(job));
          try { proc.kill(); } catch { cleanupJob(job); }
        }
      });
      killer.once('error', () => {
        proc.once('close', () => cleanupJob(job));
        try { proc.kill(); } catch { cleanupJob(job); }
      });
      return;
    } catch { /* Fall back to proc.kill() below. */ }
  }
  proc.once('close', () => cleanupJob(job));
  try { proc.kill(); } catch { cleanupJob(job); }
}

function cleanupJob(job) {
  if (!job) return;
  for (const [target, parent, prefix] of [[job.workDir, job.workRoot, 'ocr-job-'], [job.stagingDir, job.outputRoot, '.ocr-output-']]) {
    if (!target || !parent || path.dirname(path.resolve(target)) !== path.resolve(parent) || !path.basename(target).startsWith(prefix)) continue;
    try { fs.rmSync(target, { recursive: true, force: true, maxRetries: 4, retryDelay: 100 }); } catch { /* A still-closing file handle must not abort a result. */ }
  }
}

function nextOutput(source, suffix, extension, reserved = new Set(), targetDir = '') {
  const parsed = path.parse(source);
  const dir = targetDir || parsed.dir;
  const base = path.join(dir, parsed.name + suffix);
  let output = base + extension;
  for (let n = 2; fs.existsSync(output) || reserved.has(output.toLowerCase()); n += 1) output = `${base}_${n}${extension}`;
  return output;
}

function notify(payload) {
  if (window && !window.isDestroyed()) window.webContents.send('ocr:event', payload);
}

function saveLog(lines, meta = null) {
  try {
    const folder = path.join(app.getPath('userData'), 'logs');
    fs.mkdirSync(folder, { recursive: true });
    const header = meta
      ? `[OCR] start=${meta.startedIso} end=${meta.endedIso} elapsed=${(meta.elapsedMs / 1000).toFixed(2)}s kind=${meta.kind} status=${meta.status}\n`
      : '';
    fs.writeFileSync(path.join(folder, 'last-run.log'), header + lines.slice(-400).join(''), 'utf8');
  } catch { /* Conversion result must not depend on diagnostics. */ }
}

function prefsPath() {
  return path.join(app.getPath('userData'), 'prefs.json');
}

function readPrefs() {
  try {
    const raw = fs.readFileSync(prefsPath(), 'utf8');
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function writePrefs(patch) {
  try {
    const allowed = {
      theme: Object.keys(THEME_BG), dpi: ['150', '200', '300'], wordLayout: ['exact', 'flow'],
      closeAction: ['minimize', 'quit', ''], paper: ['a4_portrait', 'a4_landscape'], enhanceStyle: ['color', 'bw'],
    };
    const next = readPrefs();
    for (const [key, values] of Object.entries(allowed)) {
      if (values.includes(patch[key])) next[key] = patch[key];
    }
    fs.mkdirSync(app.getPath('userData'), { recursive: true });
    const pending = prefsPath() + '.tmp';
    fs.writeFileSync(pending, JSON.stringify(next, null, 2), 'utf8');
    fs.renameSync(pending, prefsPath());
    closeBehavior = next.closeAction === 'minimize' ? 'minimize' : 'quit';
  } catch { /* Ignore disk write errors */ }
}

function settleCurrentJob(code, spawnError = null, expectedProc = null) {
  const job = currentJob;
  if (!job || job.settled) return;
  if (expectedProc && job.proc && job.proc !== expectedProc) return;
  job.settled = true;
  currentJob = null;

  const endedAt = Date.now();
  const elapsedMs = Math.max(0, endedAt - job.startedAt);
  const meta = {
    startedIso: new Date(job.startedAt).toISOString(),
    endedIso: new Date(endedAt).toISOString(),
    elapsedMs,
    kind: job.kind,
    status: job.cancelled ? 'cancelled' : (spawnError || code !== 0 || !fs.existsSync(job.output)) ? 'error' : 'done',
  };
  saveLog(job.logs, meta);
  if (!job.cancelled) cleanupJob(job);

  if (job.cancelled) {
    notify({ type: 'cancelled', message: '已取消转换。', elapsedMs });
    return;
  }
  if (spawnError || code !== 0 || !fs.existsSync(job.output)) {
    notify({ type: 'error', message: job.lastError || spawnError?.message || `转换失败（退出码 ${code}）。`, elapsedMs });
    return;
  }
  if (job.kind === 'text' && !job.batch) lastTextOutput = job.output;
  notify({ type: 'done', output: job.output, result: job.result, elapsedMs });
}

function handleWorkerLine(proc, rawLine) {
  if (workerProc !== proc) return;
  const line = rawLine.trim();
  if (!line || line === READY_MARKER) return;
  if (line.startsWith(JOB_DONE_MARKER)) {
    let payload = { code: 1 };
    try { payload = JSON.parse(line.slice(JOB_DONE_MARKER.length)); } catch { /* ignore */ }
    if (!currentJob || currentJob.proc !== proc || payload.id !== currentJob.id) return;
    settleCurrentJob(payload.code, null, proc);
    return;
  }
  if (line.startsWith(MARKER)) {
    try {
      const event = JSON.parse(line.slice(MARKER.length));
      if (currentJob && currentJob.proc === proc) {
        if (event.error) currentJob.lastError = event.error;
        if (event.result) currentJob.result = event.result;
        if (!currentJob.cancelled) notify({ type: 'progress', ...event });
      }
      return;
    } catch { /* fall through to log */ }
  }
  if (currentJob && currentJob.proc === proc) currentJob.logs.push(line + '\n');
}

function ensureWarmWorker(worker) {
  if (workerProc && !workerProc.killed && workerProc.exitCode === null && workerProc.stdin && !workerProc.stdin.destroyed) {
    return workerProc;
  }
  let procBuffer = '';
  const proc = spawn(worker.runtime, ['-u', worker.script, '--serve'], {
    cwd: worker.cwd,
    windowsHide: true,
    env: { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  workerProc = proc;
  proc.stdout.setEncoding('utf8');
  proc.stderr.setEncoding('utf8');
  proc.stdout.on('data', chunk => {
    if (workerProc !== proc) return;
    procBuffer += chunk;
    let end;
    while ((end = procBuffer.indexOf('\n')) >= 0) {
      const line = procBuffer.slice(0, end);
      procBuffer = procBuffer.slice(end + 1);
      handleWorkerLine(proc, line);
    }
  });
  proc.stderr.on('data', chunk => {
    if (workerProc === proc && currentJob && currentJob.proc === proc) currentJob.logs.push(chunk);
  });
  proc.once('error', error => {
    if (workerProc === proc) {
      if (procBuffer.trim()) {
        handleWorkerLine(proc, procBuffer);
        procBuffer = '';
      }
      workerProc = null;
    }
    settleCurrentJob(-1, error, proc);
  });
  proc.once('close', code => {
    if (workerProc === proc) {
      if (procBuffer.trim()) {
        handleWorkerLine(proc, procBuffer);
        procBuffer = '';
      }
      workerProc = null;
    }
    settleCurrentJob(code ?? -1, null, proc);
  });
  return proc;
}

const THEME_BG = {
  classic: '#f5f6f8', sage: '#e9f2ec', sand: '#f3e9df', mist: '#e5eff3',
  lavender: '#eee9f6', rose: '#f5e7eb', night: '#141b27', graphite: '#191b20',
  pine: '#14211d', plum: '#211923',
};

function createWindow() {
  const savedTheme = readPrefs().theme;
  window = new BrowserWindow({
    width: 1050,
    height: 720,
    minWidth: 820,
    minHeight: 600,
    show: true,
    frame: false,
    backgroundColor: THEME_BG[savedTheme] || '#f5f6f8',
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
    if (forceQuit) {
      if (currentJob) {
        currentJob.cancelled = true;
        killWorkerProcess();
      }
      return;
    }
    if (closeBehavior === 'minimize') {
      event.preventDefault();
      window.minimize();
      return;
    }
    if (currentJob) {
      const choice = dialog.showMessageBoxSync(window, {
        type: 'warning', buttons: ['继续转换', '退出并中止'], defaultId: 0, cancelId: 0,
        title: '转换正在进行', message: '退出程序会中止当前转换。',
      });
      if (choice === 0) event.preventDefault();
      else {
        currentJob.cancelled = true;
        killWorkerProcess();
      }
    }
  });
}

const ownsInstance = app.requestSingleInstanceLock();
if (!ownsInstance) app.quit();
else app.whenReady().then(() => {
  app.setAppUserModelId('cn.llmood.ocrconverter');
  closeBehavior = readPrefs().closeAction === 'minimize' ? 'minimize' : 'quit';
  createWindow();
});
app.on('second-instance', () => {
  if (window && !window.isDestroyed()) {
    if (window.isMinimized()) window.restore();
    window.show();
    window.focus();
  }
});
app.on('before-quit', () => killWorkerProcess());
app.on('window-all-closed', () => {
  killWorkerProcess();
  app.quit();
});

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
ipcMain.handle('ocr:get-prefs', () => readPrefs());
ipcMain.handle('ocr:set-prefs', (_event, patch) => {
  if (patch && typeof patch === 'object') writePrefs(patch);
  return { ok: true };
});
ipcMain.handle('ocr:get-close-preference', () => {
  const val = readPrefs().closeAction;
  return val === 'minimize' ? 'minimize' : 'quit';
});
ipcMain.handle('ocr:close-action', (_event, payload) => {
  const action = payload?.action === 'minimize' ? 'minimize' : 'quit';
  const remember = Boolean(payload?.remember);
  // Flush synchronously to disk BEFORE closing the window so quit never loses the setting.
  writePrefs({ closeAction: remember ? action : '' });
  if (!window || window.isDestroyed()) return { ok: true };
  if (action === 'minimize') {
    window.minimize();
  } else {
    forceQuit = true;
    try { window.close(); } finally { forceQuit = false; }
  }
  return { ok: true };
});

ipcMain.handle('ocr:choose-file', async (_event, kind) => {
  if (!MODES.has(kind)) return null;
  const imageOnly = ['images_pdf', 'document_enhance'].includes(kind);
  const pdfOnly = kind === 'pdf_images' || kind === 'extract_pdf';
  const multi = imageOnly || kind === 'insert_images' || BATCHABLE.has(kind);
  const result = await dialog.showOpenDialog(window, {
    title: imageOnly ? '选择图片（可多选）' : pdfOnly ? '选择 PDF' : '选择 PDF 或图片（可多选）',
    properties: multi ? ['openFile', 'multiSelections'] : ['openFile'],
    filters: [{ name: imageOnly ? '图片' : pdfOnly ? 'PDF' : 'PDF 和图片',
      extensions: imageOnly ? ['png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp']
        : pdfOnly ? ['pdf'] : ['pdf', 'png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp'] }],
  });
  return result.canceled ? null : result.filePaths;
});

ipcMain.handle('ocr:choose-output-dir', async () => {
  const result = await dialog.showOpenDialog(window, {
    title: '选择结果保存目录',
    properties: ['openDirectory', 'createDirectory'],
  });
  return result.canceled || !result.filePaths.length ? null : result.filePaths[0];
});

ipcMain.handle('ocr:open-output', async (_event, output) => {
  if (typeof output !== 'string' || !fs.existsSync(output)) return false;
  if (fs.statSync(output).isDirectory()) {
    const err = await shell.openPath(output);
    return !err;
  }
  shell.showItemInFolder(output);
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

ipcMain.handle('ocr:cancel', () => {
  if (!currentJob) return { ok: false };
  currentJob.cancelled = true;
  killWorkerProcess();
  settleCurrentJob(-1);
  return { ok: true };
});

ipcMain.handle('ocr:convert', (_event, request) => {
  if (currentJob) return { ok: false, error: '已有文件正在转换，请等待完成。' };
  const sources = request?.sources;
  const kind = request?.kind;
  const options = request?.options || {};
  const batchInput = Array.isArray(sources) && sources.length > 1 && BATCHABLE.has(kind);
  if (!Array.isArray(sources) || !sources.length || sources.some(source =>
    typeof source !== 'string' || (!batchInput && !fs.existsSync(source))
    || (fs.existsSync(source) && !fs.statSync(source).isFile())
    || !ALLOWED.has(path.extname(source).toLowerCase()))) {
    return { ok: false, error: '请选择 PDF、PNG、JPG、TIFF、BMP 或 WEBP 文件。' };
  }
  if (!MODES.has(kind)) return { ok: false, error: '请选择输出格式。' };
  if (!['images_pdf', 'insert_images'].includes(kind) && !BATCHABLE.has(kind) && sources.length !== 1) return { ok: false, error: '此操作只能选择一个文件。' };
  if (kind === 'insert_images' && (sources.length < 2 || path.extname(sources[0]).toLowerCase() !== '.pdf'
    || sources.slice(1).some(source => !IMAGES.has(path.extname(source).toLowerCase()))
    || !Array.isArray(options.insertions) || options.insertions.length !== sources.length - 1
    || options.insertions.some(item => !item || !['start', 'end', 'before', 'after'].includes(item.position)
      || (['before', 'after'].includes(item.position) && (!Number.isSafeInteger(item.page) || item.page < 1)))))
    return { ok: false, error: '请选择一个 PDF 和至少一张图片，并检查各图片的插入页码。' };
  if (['images_pdf', 'document_enhance'].includes(kind) && sources.some(source => !IMAGES.has(path.extname(source).toLowerCase())))
    return { ok: false, error: '此操作只能选择图片。' };
  if (['pdf_images', 'extract_pdf'].includes(kind) && sources.some(source => path.extname(source).toLowerCase() !== '.pdf'))
    return { ok: false, error: '此操作需要选择 PDF 文件。' };
  if (kind === 'extract_pdf' && (typeof options.pages !== 'string' || options.pages.length > 200 || typeof options.split_each !== 'boolean'))
    return { ok: false, error: '请检查页码和保存方式。' };

  const customOutDir = typeof options.output_dir === 'string' && options.output_dir.trim() ? options.output_dir.trim() : '';
  if (customOutDir && (!fs.existsSync(customOutDir) || !fs.statSync(customOutDir).isDirectory())) {
    return { ok: false, error: '自定义保存目录不存在，请重新选择或恢复默认。' };
  }

  const worker = resolveWorkerPaths();
  if (!worker) {
    return { ok: false, error: '安装文件不完整，请重新安装。' };
  }

  const batch = sources.length > 1 && BATCHABLE.has(kind);
  const ordered = kind === 'images_pdf' || batch ? [...sources].sort((a, b) =>
    path.basename(a).localeCompare(path.basename(b), 'zh-CN', { numeric: true })) : sources;
  if (batch && !customOutDir && ordered.some(source => path.dirname(source).toLowerCase() !== path.dirname(ordered[0]).toLowerCase()))
    return { ok: false, error: '批量转换请从同一文件夹选择文件，或先指定统一保存目录。' };

  const suffix = { word: '', excel: '', ppt: '', text: '',
    searchable_pdf: '_可搜索', images_pdf: '_合成', document_enhance: '_扫描增强', insert_images: '_插入图片', pdf_images: '_图片',
    extract_pdf: options.split_each ? '_拆分' : '_提取' }[kind];
  const extension = { word: '.docx', excel: '.xlsx', ppt: '.pptx', text: '.txt',
    searchable_pdf: '.pdf', images_pdf: '.pdf', document_enhance: '.png', insert_images: '.pdf', pdf_images: '',
    extract_pdf: options.split_each ? '' : '.pdf' }[kind];
  const reserved = new Set();
  const outputs = batch ? ordered.map(source => {
    const target = nextOutput(source, suffix, extension, reserved, customOutDir);
    reserved.add(target.toLowerCase());
    return target;
  }) : [];
  const output = batch ? (customOutDir || path.dirname(ordered[0])) : nextOutput(ordered[0], suffix, extension, reserved, customOutDir);

  const workerOptions = {};
  if (['images_pdf', 'searchable_pdf'].includes(kind)) {
    const paper = options.paper ?? 'a4_portrait';
    if (!['a4_portrait', 'a4_landscape'].includes(paper)) return { ok: false, error: '请选择 A4 纵向或 A4 横向。' };
    workerOptions.paper = paper;
  }
  if (kind === 'document_enhance') {
    if (!['color', 'bw'].includes(options.enhance_style)) return { ok: false, error: '请选择文档增强效果。' };
    workerOptions.enhance_style = options.enhance_style;
  }
  if (kind === 'insert_images') workerOptions.insertions = options.insertions.map(item => ({ page: item.page, position: item.position }));
  if (batch) workerOptions.outputs = outputs;
  if (kind === 'extract_pdf') {
    workerOptions.pages = options.pages;
    workerOptions.split_each = options.split_each;
  }
  if (kind === 'pdf_images' && Number.isFinite(Number(options.dpi))) {
    workerOptions.dpi = Math.max(72, Math.min(300, Math.round(Number(options.dpi))));
  }
  if (kind === 'word' && ['exact', 'flow'].includes(options.layout_mode)) {
    workerOptions.layout_mode = options.layout_mode;
  }

  lastTextOutput = '';
  const workRoot = path.join(process.env.OCR_DEV_DATA || path.join(process.env.PROGRAMDATA || 'C:\\ProgramData', 'OCRConverter'), 'work');
  const outputRoot = batch ? output : path.dirname(output);
  let workDir, stagingDir;
  try {
    fs.mkdirSync(workRoot, { recursive: true });
    workDir = fs.mkdtempSync(path.join(workRoot, 'ocr-job-'));
    stagingDir = fs.mkdtempSync(path.join(outputRoot, '.ocr-output-'));
  } catch (error) {
    cleanupJob({ workDir, workRoot, stagingDir, outputRoot });
    return { ok: false, error: `无法创建结果文件，请检查目录写入权限：${error.message}` };
  }
  workerOptions._job_work = workDir;
  workerOptions._staging_root = stagingDir;
  const jobId = nextJobId++;
  currentJob = {
    id: jobId,
    kind,
    batch,
    output,
    startedAt: Date.now(),
    logs: [],
    lastError: '',
    result: null,
    cancelled: false,
    settled: false,
    workDir, workRoot, stagingDir, outputRoot,
  };

  try {
    const proc = ensureWarmWorker(worker);
    currentJob.proc = proc;
    const payload = JSON.stringify({ id: jobId, kind, sources: ordered, output, options: workerOptions }) + '\n';
    proc.stdin.write(payload, 'utf8');
    return { ok: true, output };
  } catch (error) {
    cleanupJob(currentJob);
    currentJob = null;
    killWorkerProcess();
    return { ok: false, error: error.message };
  }
});
