const $ = selector => document.querySelector(selector);
const images = new Set(['png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp']);
const supported = new Set(['pdf', ...images]);
const batchable = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'pdf_images', 'document_enhance']);
let sources = [];
let kind = 'word';
let running = false;
let output = '';
let customOutputDir = '';
let runStartedAt = 0;
let elapsedTimer = null;
let lastProgressBase = '准备就绪';
let showFileList = false;
const insertionSettings = new Map();

function shortTitle(value) {
  const text = String(value).replace(/\s+/g, ' ');
  return text.length > 40 ? text.slice(0, 39) + '…' : text;
}

function selectionStatus() {
  if (kind === 'insert_images') {
    if (!sources.some(item => extension(item) === 'pdf')) return '请添加一个原 PDF，再选择要插入的图片。';
    if (!sources.some(item => images.has(extension(item)))) return '请至少添加一张要插入的图片。';
  }
  return sources.length ? '文件已准备好，可以开始处理。' : '选择文件后开始处理';
}

function invalidateResult() {
  if (running) return;
  output = '';
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  $('#errorDetails').hidden = true;
  $('#errorDetails').open = false;
  setProgress(0, '准备就绪');
  setStatus(selectionStatus());
}

function refreshSelection() {
  $('#dropzone').hidden = sources.length > 0;
  $('#selectedFile').hidden = !sources.length;
  $('#startButton').disabled = running || !validForMode(sources);
  if (sources.length) {
    $('#fileType').textContent = sources.length > 1 ? String(sources.length) : extension(sources[0]).toUpperCase();
    $('#fileName').textContent = sources.length > 1 ? `已选择 ${sources.length} 个文件` : fileName(sources[0]);
    $('#fileDetails').textContent = sources.length > 1 ? sources.map(fileName).join(' → ') : sources[0];
    $('#fileDetails').title = shortTitle(sources.length > 1 ? `已选 ${sources.length} 个文件，请展开文件列表查看` : sources[0]);
  }
  if (kind === 'insert_images') renderInsertRows();
  renderFileList();
}

function renderFileList() {
  const available = sources.length > 1 && kind !== 'insert_images';
  if (!available) showFileList = false;
  $('#fileListToggle').hidden = !available;
  $('#fileListToggle').textContent = showFileList ? '收起文件列表' : `查看文件列表（${sources.length}）`;
  $('#fileListToggle').setAttribute('aria-expanded', String(showFileList));
  const list = $('#fileList');
  list.hidden = !showFileList;
  list.replaceChildren();
  if (!showFileList) return;
  sources.forEach((source, index) => {
    const row = document.createElement('li');
    const order = document.createElement('span'); order.className = 'file-order'; order.textContent = String(index + 1).padStart(2, '0');
    const name = document.createElement('span'); name.className = 'file-list-name'; name.textContent = fileName(source); name.title = shortTitle(source);
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '移除'; remove.disabled = running;
    remove.setAttribute('aria-label', `移除 ${fileName(source)}`);
    remove.addEventListener('click', () => {
      if (running) return;
      sources = sources.filter(item => item !== source);
      refreshSelection(); invalidateResult();
    });
    row.append(order, name, remove); list.append(row);
  });
}

function renderInsertRows() {
  const rows = $('#insertRows');
  rows.replaceChildren();
  const pdf = sources.find(item => extension(item) === 'pdf');
  if (pdf) {
    const row = document.createElement('div'); row.className = 'insert-row';
    const name = document.createElement('span'); name.textContent = `原 PDF：${fileName(pdf)}`; name.title = shortTitle(pdf);
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '移除 PDF';
    remove.addEventListener('click', () => {
      sources = sources.filter(item => item !== pdf); refreshSelection(); invalidateResult();
    });
    row.append(name, remove); rows.append(row);
  }
  for (const source of sources.filter(item => images.has(extension(item)))) {
    if (!insertionSettings.has(source)) insertionSettings.set(source, { position: 'end', page: 1 });
    const setting = insertionSettings.get(source);
    const row = document.createElement('div');
    row.className = 'insert-row';
    const name = document.createElement('span');
    name.textContent = fileName(source);
    name.title = shortTitle(source);
    const position = document.createElement('select');
    position.setAttribute('aria-label', `${fileName(source)} 插入位置`);
    for (const [value, label] of [['start', '第一页之前'], ['end', '最后一页之后'], ['before', '指定页之前'], ['after', '指定页之后']]) {
      const option = document.createElement('option'); option.value = value; option.textContent = label; position.append(option);
    }
    position.value = setting.position;
    const page = document.createElement('input');
    page.type = 'number'; page.min = '1'; page.step = '1'; page.value = setting.page;
    page.setAttribute('aria-label', `${fileName(source)} 对应原 PDF 页码`);
    page.hidden = ['start', 'end'].includes(setting.position);
    position.addEventListener('change', () => { setting.position = position.value; page.hidden = ['start', 'end'].includes(position.value); invalidateResult(); });
    page.addEventListener('input', () => { setting.page = Number(page.value); invalidateResult(); });
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '移除';
    remove.addEventListener('click', () => {
      sources = sources.filter(item => item !== source); insertionSettings.delete(source);
      refreshSelection(); invalidateResult();
    });
    row.append(name, position, page, remove); rows.append(row);
  }
}

function formatClock(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function formatHumanDuration(ms) {
  const totalSec = Math.max(0.1, ms / 1000);
  if (totalSec < 60) return `${totalSec < 10 ? totalSec.toFixed(1) : Math.round(totalSec)} 秒`;
  const m = Math.floor(totalSec / 60);
  const s = Math.round(totalSec % 60);
  return s > 0 ? `${m} 分 ${s} 秒` : `${m} 分钟`;
}

function startElapsedTimer() {
  stopElapsedTimer();
  runStartedAt = Date.now();
  elapsedTimer = setInterval(() => {
    if (!running) return;
    $('#progressPercent').textContent = `${lastProgressBase} · 已用 ${formatClock(Date.now() - runStartedAt)}`;
  }, 500);
}

function stopElapsedTimer() {
  if (elapsedTimer) {
    clearInterval(elapsedTimer);
    elapsedTimer = null;
  }
}

function fileName(filePath) { return filePath.split(/[\\/]/).pop(); }
function extension(filePath) {
  const name = fileName(filePath);
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : '';
}

const actionLabels = {
  insert_images: '开始插入并保存 PDF', document_enhance: '开始文档增强',
  word: '开始转为 Word', excel: '开始转为 Excel', ppt: '开始转为 PPT',
  text: '开始提取文字', images_pdf: '开始合成 PDF',
  pdf_images: '开始导出图片', searchable_pdf: '开始生成可搜索 PDF', extract_pdf: '开始处理 PDF',
};

function updateFilePrompt() {
  $('#imagesPdfOptions').hidden = !(kind === 'images_pdf' || (kind === 'searchable_pdf' && sources.some(item => images.has(extension(item)))));
  $('#chooseButton').textContent = ['images_pdf', 'document_enhance'].includes(kind) ? '选择图片' : ['pdf_images', 'extract_pdf'].includes(kind) ? '选择 PDF' : '选择文件';
  $('#sourceTypes').textContent = ['images_pdf', 'document_enhance'].includes(kind) ? 'PNG / JPG / TIFF / BMP / WEBP' : ['pdf_images', 'extract_pdf'].includes(kind) ? '仅支持 PDF' : 'PDF / PNG / JPG / TIFF / BMP / WEBP';
  $('#dropTitle').textContent = ['images_pdf', 'document_enhance'].includes(kind) ? '把图片拖到这里（可多张）' : ['pdf_images', 'extract_pdf'].includes(kind) ? '把 PDF 拖到这里' : '把 PDF 或图片拖到这里（可多选）';
  $('#dropHint').textContent = batchable.has(kind) ? '多个文件会分别输出；所有处理均在本机完成' : '也可以点击右侧按钮选择；文件仅在本机处理';
  $('#dropzone').setAttribute('aria-label', ['images_pdf', 'document_enhance'].includes(kind) ? '添加图片' : ['pdf_images', 'extract_pdf'].includes(kind) ? '添加 PDF' : '添加 PDF 或图片');
}

function updateActionLabel() {
  $('#startLabel').textContent = running ? '正在处理…' : kind === 'extract_pdf' ? ($('#splitEach').checked ? '开始拆分 PDF' : '开始提取 PDF 页') : actionLabels[kind];
}

function updateOutputDirDisplay() {
  if (customOutputDir) {
    $('#outputHint').textContent = `保存到：${customOutputDir}`;
    $('#outputHint').title = shortTitle(customOutputDir);
    $('#resetDirButton').hidden = false;
  } else {
    $('#outputHint').textContent = '结果保存在原文件旁边，不覆盖原件';
    $('#outputHint').title = '';
    $('#resetDirButton').hidden = true;
  }
}

function validForMode(paths) {
  if (!paths.length || paths.some(item => !supported.has(extension(item)))) return false;
  if (['images_pdf', 'document_enhance'].includes(kind)) return paths.every(item => images.has(extension(item)));
  if (kind === 'insert_images') return paths.filter(item => extension(item) === 'pdf').length === 1 && paths.some(item => images.has(extension(item)));
  if (!batchable.has(kind) && paths.length !== 1) return false;
  return !['pdf_images', 'extract_pdf'].includes(kind) || paths.every(item => extension(item) === 'pdf');
}

function setControlsDisabled(disabled) {
  $('#startButton').disabled = disabled || !sources.length;
  $('#chooseButton').disabled = disabled;
  $('#changeButton').disabled = disabled;
  $('#pageRange').disabled = disabled;
  $('#splitEach').disabled = disabled;
  $('#imageDpi').disabled = disabled;
  $('#imagesPaper').disabled = disabled;
  $('#wordLayout').disabled = disabled;
  $('#enhanceStyle').disabled = disabled;
  $('#outputDirButton').disabled = disabled;
  $('#resetDirButton').disabled = disabled;
  for (const control of $('#insertOptions').querySelectorAll('button,input,select')) control.disabled = disabled;
  for (const control of $('#fileList').querySelectorAll('button')) control.disabled = disabled;
  if (!disabled && kind === 'insert_images') $('#startButton').disabled = !validForMode(sources);
  $('#cancelButton').hidden = !disabled;
  $('#cancelButton').disabled = false;
  for (const button of document.querySelectorAll('.format-option')) button.disabled = disabled;
  for (const button of document.querySelectorAll('.mode-tab')) button.disabled = disabled;
}

function setFiles(paths) {
  let clean = (paths || []).filter(Boolean);
  if (!clean.length) return;
  if (kind === 'insert_images') clean = [...new Set([...sources, ...clean])];
  const partialInsert = kind === 'insert_images' && clean.every(item => supported.has(extension(item))) && clean.filter(item => extension(item) === 'pdf').length <= 1;
  if (!validForMode(clean) && !partialInsert) {
    if (kind === 'insert_images') { setStatus('请选择一个 PDF 和图片；更换 PDF 前请先移除已选 PDF。', 'error'); return; }
    setStatus(['images_pdf', 'document_enhance'].includes(kind) ? '请选择图片文件（PNG / JPG / TIFF / BMP / WEBP）。'
      : ['pdf_images', 'extract_pdf'].includes(kind) ? (kind === 'extract_pdf' && clean.length > 1 ? '拆分/提取 PDF 每次仅支持选择一个 PDF 文件。' : '请选择 PDF 文件。')
      : '请选择 PDF 或图片文件。', 'error');
    return;
  }
  sources = [...clean].sort((a, b) => fileName(a).localeCompare(fileName(b), 'zh-CN', { numeric: true }));
  if (kind === 'insert_images') sources.sort((a, b) => Number(extension(b) === 'pdf') - Number(extension(a) === 'pdf'));
  refreshSelection();
  invalidateResult();
  updateFilePrompt();
}

function setKind(value) {
  if (running) return;
  if (kind === 'insert_images' || value === 'insert_images') {
    sources = []; insertionSettings.clear(); $('#selectedFile').hidden = true; $('#startButton').disabled = true;
  }
  kind = value;
  $('#taskTitle').textContent = actionLabels[value]?.replace(/^开始/, '') || '文件转换';
  output = '';
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  $('#errorDetails').hidden = true;
  setProgress(0, '准备就绪');
  const group = ['images_pdf', 'pdf_images', 'searchable_pdf', 'extract_pdf', 'insert_images', 'document_enhance'].includes(value) ? 'pdf' : 'recognize';
  for (const button of document.querySelectorAll('.mode-tab')) {
    const selected = button.dataset.group === group;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  for (const panel of document.querySelectorAll('[data-group-panel]')) panel.hidden = panel.dataset.groupPanel !== group;
  $('#wordOptions').hidden = value !== 'word';
  $('#insertOptions').hidden = value !== 'insert_images';
  $('#pageOptions').hidden = value !== 'extract_pdf';
  $('#dpiOptions').hidden = value !== 'pdf_images';
  $('#imagesPdfOptions').hidden = !['images_pdf', 'searchable_pdf'].includes(value);
  $('#enhanceOptions').hidden = value !== 'document_enhance';
  if (sources.length && !validForMode(sources)) {
    sources = [];
    $('#dropzone').hidden = false;
    $('#selectedFile').hidden = true;
    $('#startButton').disabled = true;
    setStatus('请为当前转换方式重新选择文件。');
  } else {
    $('#dropzone').hidden = sources.length > 0;
    if (sources.length > 1) {
      $('#fileName').textContent = `已选择 ${sources.length} ${value === 'images_pdf' ? '张图片' : '个文件'}`;
    }
    setStatus(sources.length ? '文件已准备好，可以开始处理。' : '选择文件后开始处理');
  }
  $('#modeHint').textContent = {
    document_enhance: '手机拍的纸张偏黑、有阴影？自动提亮纸面、淡化灰底；彩色模式保留印章，黑白模式突出文字',
    insert_images: '每张图片新增一页，匹配指定原页面的纸张尺寸；等比例缩放居中，不拉伸、不裁剪，四周留白',
    word: '原生 PDF 保留原版式；扫描件/图片默认「原版精排」，仅输出 1 份高保真可编辑 Word',
    excel: '图片转 Excel 已支持，适合有清晰表格的文件',
    ppt: 'PPT 文字框可编辑；表格和图形需人工核对',
    text: '识别后可预览、复制全部文字，也会保存 TXT',
    images_pdf: '图片统一为 A4 页面，按文件名顺序排列；等比例缩放居中，不拉伸、不裁剪。可选纵向或横向',
    pdf_images: '每页导出一张 PNG，可在下方选择 150 / 200 / 300 DPI',
    searchable_pdf: 'PDF 保留原页面；图片统一为所选 A4 纸张。添加可搜索文字层，画面内容不裁剪',
    extract_pdf: '页码留空时处理全部页面；可拆成单页或提取为一个 PDF',
  }[value];
  updateFilePrompt();
  updateActionLabel();
  renderFileList();
  for (const button of document.querySelectorAll('.format-option')) {
    const selected = button.dataset.kind === value;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
}

function setStatus(message, state = '') {
  $('#statusText').textContent = message;
  $('#statusText').dataset.state = state;
}

function setProgress(percent, label) {
  const track = $('#progressTrack');
  if (percent == null) {
    track.classList.add('indeterminate');
    track.removeAttribute('aria-valuenow');
    lastProgressBase = label || '处理中';
  } else {
    track.classList.remove('indeterminate');
    const value = Math.max(0, Math.min(100, Number(percent) || 0));
    track.setAttribute('aria-valuenow', String(value));
    $('#progressFill').style.width = `${value}%`;
    lastProgressBase = value === 0 ? (label || '准备就绪') : `${value}%`;
  }
  $('#progressPercent').textContent = running && runStartedAt
    ? `${lastProgressBase} · 已用 ${formatClock(Date.now() - runStartedAt)}`
    : lastProgressBase;
}

async function chooseFile() {
  if (running) return;
  try { setFiles(await window.ocr.chooseFile(kind)); }
  catch (error) { setStatus(`选择文件失败：${error.message}`, 'error'); }
}

async function start() {
  if (!sources.length || running) return;
  running = true;
  startElapsedTimer();
  updateActionLabel();
  setControlsDisabled(true);
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  $('#errorDetails').hidden = true;
  $('#errorDetails').open = false;
  setStatus('正在启动处理任务…');
  setProgress(null, '正在启动');
  $('#progressHeading').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  try {
    const options = {};
    if (['images_pdf', 'searchable_pdf'].includes(kind)) options.paper = $('#imagesPaper').value;
    if (kind === 'document_enhance') options.enhance_style = $('#enhanceStyle').value;
    if (kind === 'insert_images') options.insertions = sources.slice(1).map(source => insertionSettings.get(source));
    if (customOutputDir) options.output_dir = customOutputDir;
    if (kind === 'word') {
      options.layout_mode = $('#wordLayout').value === 'flow' ? 'flow' : 'exact';
    } else if (kind === 'extract_pdf') {
      options.pages = $('#pageRange').value.trim();
      options.split_each = $('#splitEach').checked;
    } else if (kind === 'pdf_images') {
      options.dpi = Number($('#imageDpi').value) || 150;
    }
    const response = await window.ocr.convert(sources, kind, options);
    if (!response.ok) finishError(response.error);
  } catch (error) { finishError(error.message); }
}

async function cancelConversion() {
  if (!running) return;
  $('#cancelButton').disabled = true;
  setStatus('正在中止转换…');
  try { await window.ocr.cancel(); } catch { /* Close handler will settle UI. */ }
}

function finishCancelled(message) {
  stopElapsedTimer();
  running = false;
  updateActionLabel();
  setControlsDisabled(false);
  setProgress(0, '已取消');
  setStatus(message || '已取消转换。');
}

function finishError(message) {
  stopElapsedTimer();
  running = false;
  updateActionLabel();
  setControlsDisabled(false);
  setProgress(0, '转换失败');
  const detail = String(message || '转换失败，未提供详细原因。');
  let description = detail.replace(/^\w*(?:Error|Exception):\s*/, '');
  if (/No handler registered|Error invoking remote method/i.test(detail)) description = '程序接口尚未加载，请完全关闭后重新打开本地测试版。';
  else if (/没有找到.*表格/.test(detail)) description = '未识别到可提取的表格，请检查原文件是否有清晰表格。';
  else if (/已加密|password/i.test(detail)) description = 'PDF 受密码保护，请先使用可正常访问的版本。';
  else if (/模型.*缺|缺少.*模型/.test(detail)) description = '本地识别模型不完整，请检查安装或本地测试环境。';
  else if (/MemoryError|ResourceExhausted|out of memory/i.test(detail)) description = '可用内存不足，请关闭其他程序或减少一次处理的页数后重试。';
  else if (!/[\u4e00-\u9fff]/.test(description)) description = '处理未完成，请检查文件或保存目录。下方可查看详细原因。';
  $('#errorTechnical').textContent = detail;
  $('#errorDetails').open = false;
  $('#errorDetails').hidden = false;
  setStatus(description, 'error');
}

function finishSuccess(event) {
  stopElapsedTimer();
  const elapsedMs = typeof event.elapsedMs === 'number' ? event.elapsedMs : Math.max(0, Date.now() - runStartedAt);
  const durationNote = `（耗时 ${formatHumanDuration(elapsedMs)}）`;
  running = false;
  updateActionLabel();
  output = event.output;
  setControlsDisabled(false);
  $('#openButton').hidden = false;
  setProgress(100, '完成');
  $('#progressPercent').textContent = `100% · ${formatClock(elapsedMs)}`;
  setStatus((event.result?.batch
    ? `批量完成：成功 ${event.result.success}/${event.result.total} 个${event.result.failed ? `，失败 ${event.result.failed} 个` : ''}`
    : `已保存：${fileName(output)}`) + durationNote, 'success');
  if (event.result?.batch && (event.result.failed || event.result.needs_review)) {
    const parts = [];
    if (event.result.failed) {
      parts.push((event.result.errors || []).map(item => `${item.file}：${item.error}`).join('；'));
    }
    if (event.result.needs_review) {
      parts.push('部分识别结果来自 OCR，请核对关键数字、表格和版式。');
    }
    $('#reviewNote').textContent = parts.join(' ');
    $('#reviewNote').hidden = false;
  }
  if (kind === 'text' && event.result?.preview) {
    $('#textPreview').textContent = event.result.preview;
    $('#textPreviewHint').textContent = event.result.characters > 1200 ? '只显示前 1200 字；复制按钮会复制全部内容。' : `共 ${event.result.characters} 字。`;
    $('#textResult').hidden = false;
    $('#textResult').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  if (!event.result?.batch && event.result?.needs_review) {
    $('#reviewNote').textContent = kind === 'word'
      ? (event.result.layout_fallback ? '部分页面未能使用原版精排，已改用流式排版。请核对这些页面的版式和内容。' : '扫描件文字与表格来自 OCR，请核对关键数字与排版。')
      : kind === 'ppt'
      ? 'PPT 的文字框可以编辑；表格、图形和未识别部分保留为页面图片。请核对文字位置与关键数字。'
      : kind === 'searchable_pdf' ? '搜索层文字来自 OCR，关键数字和名称请核对。原页面画面保持不变。'
      : kind === 'text' ? '扫描件文字来自 OCR，请核对关键数字和名称。'
      : '识别结果含需核对项。请打开文件，检查高亮单元格、编号及关键数字。';
    $('#reviewNote').hidden = false;
  }
}

window.ocr.onEvent(event => {
  if (event.type === 'progress') {
    if (event.error) return;
    setProgress(event.percent, event.message);
    setStatus(event.message);
  } else if (event.type === 'done') finishSuccess(event);
  else if (event.type === 'cancelled') finishCancelled(event.message);
  else if (event.type === 'error') finishError(event.message);
});

for (const button of document.querySelectorAll('[data-window]')) {
  button.addEventListener('click', () => {
    if (button.dataset.window === 'close') handleCloseClick(false);
    else window.ocr.windowControl(button.dataset.window);
  });
}

const closeDialog = $('#closeDialog');
const rememberClose = $('#rememberClose');
let rememberedCloseAction = 'quit';

function openCloseModal() {
  rememberClose.checked = ['minimize', 'quit'].includes(rememberedCloseAction);
  $('#closeBusyWarning').hidden = !running;
  $('#chooseQuitLabel').textContent = running ? '中止并退出' : '直接退出程序';
  $('#chooseQuitHint').textContent = running ? '立即停止当前转换并关闭软件' : '关闭窗口并释放后台转换引擎';
  closeDialog.showModal();
}

async function handleCloseClick(forcePrompt) {
  if (!forcePrompt) {
    try {
      const fresh = await window.ocr.getClosePreference();
      rememberedCloseAction = fresh === 'minimize' ? 'minimize' : 'quit';
    } catch { /* use cached */ }
  }
  if (!forcePrompt && !running && rememberedCloseAction === 'minimize') {
    window.ocr.windowControl('minimize');
    return;
  }
  if (!forcePrompt && !running && rememberedCloseAction === 'quit') {
    window.ocr.windowControl('quit');
    return;
  }
  openCloseModal();
}

async function executeCloseChoice(action) {
  const remember = rememberClose.checked;
  rememberedCloseAction = remember ? action : 'quit';
  closeDialog.close();
  await window.ocr.closeAction(action, remember);
}

$('#closeWindowButton').addEventListener('contextmenu', event => {
  event.preventDefault();
  openCloseModal();
});
$('#chooseMinimize').addEventListener('click', () => executeCloseChoice('minimize'));
$('#chooseQuit').addEventListener('click', () => executeCloseChoice('quit'));
$('#closeDialogCancel').addEventListener('click', () => closeDialog.close());
closeDialog.addEventListener('click', event => { if (event.target === closeDialog) closeDialog.close(); });

$('#imageDpi').addEventListener('change', () => {
  localStorage.setItem('ocr-pdf-image-dpi', $('#imageDpi').value);
  window.ocr.setPrefs({ dpi: $('#imageDpi').value });
  invalidateResult();
});

$('#wordLayout').addEventListener('change', () => {
  localStorage.setItem('ocr-word-layout', $('#wordLayout').value);
  window.ocr.setPrefs({ wordLayout: $('#wordLayout').value });
  invalidateResult();
});

$('#imagesPaper').addEventListener('change', () => { window.ocr.setPrefs({ paper: $('#imagesPaper').value }); invalidateResult(); });
$('#enhanceStyle').addEventListener('change', () => { window.ocr.setPrefs({ enhanceStyle: $('#enhanceStyle').value }); invalidateResult(); });

$('#chooseButton').addEventListener('click', event => { event.stopPropagation(); chooseFile(); });
$('#addInsertFiles').addEventListener('click', chooseFile);
$('#fileListToggle').addEventListener('click', () => { showFileList = !showFileList; renderFileList(); });
$('#changeButton').addEventListener('click', chooseFile);
$('#dropzone').addEventListener('click', chooseFile);

// Prevent browser default drop navigation anywhere in the window, and allow dropping files on the whole source card.
document.addEventListener('dragover', event => event.preventDefault());
document.addEventListener('drop', event => event.preventDefault());
const sourceCard = $('#sourceCard');
sourceCard.addEventListener('dragover', event => {
  event.preventDefault();
  if (!running) {
    $('#dropzone').classList.add('dragging');
    sourceCard.classList.add('dragging');
  }
});
sourceCard.addEventListener('dragleave', event => {
  if (!sourceCard.contains(event.relatedTarget)) {
    $('#dropzone').classList.remove('dragging');
    sourceCard.classList.remove('dragging');
  }
});
sourceCard.addEventListener('drop', event => {
  event.preventDefault();
  $('#dropzone').classList.remove('dragging');
  sourceCard.classList.remove('dragging');
  if (running || !event.dataTransfer.files.length) return;
  setFiles(Array.from(event.dataTransfer.files, file => window.ocr.pathForFile(file)));
});

$('#outputDirButton').addEventListener('click', async () => {
  if (running) return;
  const chosen = await window.ocr.chooseOutputDir();
  if (chosen) {
    customOutputDir = chosen;
    invalidateResult(); updateOutputDirDisplay();
  }
});
$('#resetDirButton').addEventListener('click', () => {
  if (running) return;
  customOutputDir = '';
  invalidateResult(); updateOutputDirDisplay();
});

for (const button of document.querySelectorAll('.format-option')) button.addEventListener('click', () => setKind(button.dataset.kind));
for (const button of document.querySelectorAll('.mode-tab')) button.addEventListener('click', () => {
  if (button.classList.contains('selected')) return;
  const next = button.dataset.group === 'pdf'
    ? (sources.length > 0 && sources.every(item => extension(item) === 'pdf') ? 'pdf_images' : 'images_pdf')
    : 'word';
  setKind(next);
});
$('#startButton').addEventListener('click', start);
$('#cancelButton').addEventListener('click', cancelConversion);
$('#splitEach').addEventListener('change', () => { updateActionLabel(); invalidateResult(); });
$('#pageRange').addEventListener('input', () => invalidateResult());
$('#openButton').addEventListener('click', async () => {
  const ok = await window.ocr.openOutput(output);
  if (!ok) setStatus('结果文件已被移动或删除，无法打开。', 'error');
});
$('#copyButton').addEventListener('click', async () => {
  const result = await window.ocr.copyText();
  setStatus(result.ok ? '全部识别文字已复制到剪贴板。' : result.error, result.ok ? 'success' : 'error');
});

updateOutputDirDisplay();
setKind('word');

const theme = window.WorkbenchTheme;
const themeDialog = $('#themeDialog');
const themeOptions = $('#themeOptions');
function applyTheme(value, persist = true) {
  const key = theme.normalize(value);
  document.body.dataset.workbenchTheme = key;
  $('#currentTheme').textContent = theme.labels[key];
  for (const button of themeOptions.children) button.setAttribute('aria-pressed', String(button.dataset.theme === key));
  if (persist) {
    localStorage.setItem('ocr-theme', key);
    window.ocr.setPrefs({ theme: key });
  }
}
for (const [key, label] of Object.entries(theme.labels)) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'theme-option';
  button.dataset.theme = key;
  button.setAttribute('aria-label', label);
  const sample = document.createElement('span');
  sample.className = 'theme-sample';
  sample.dataset.workbenchTheme = key;
  const name = document.createElement('span');
  name.className = 'theme-name';
  const labelNode = document.createElement('span');
  labelNode.textContent = label;
  const check = document.createElement('span');
  check.className = 'theme-check';
  check.textContent = '✓';
  name.append(labelNode, check);
  button.append(sample, name);
  button.addEventListener('click', () => applyTheme(key, true));
  themeOptions.append(button);
}

// Load all persisted preferences synchronously from disk-backed prefs.json (with localStorage fallback).
applyTheme(localStorage.getItem('ocr-theme'), false);
window.ocr.getPrefs().then(prefs => {
  if (!prefs || typeof prefs !== 'object') return;
  if (prefs.theme) applyTheme(prefs.theme, false);
  const dpi = String(prefs.dpi || localStorage.getItem('ocr-pdf-image-dpi') || '');
  if (['150', '200', '300'].includes(dpi)) $('#imageDpi').value = dpi;
  const layout = prefs.wordLayout || localStorage.getItem('ocr-word-layout');
  if (['exact', 'flow'].includes(layout)) $('#wordLayout').value = layout;
  if (['a4_portrait', 'a4_landscape'].includes(prefs.paper)) $('#imagesPaper').value = prefs.paper;
  if (['color', 'bw'].includes(prefs.enhanceStyle)) $('#enhanceStyle').value = prefs.enhanceStyle;
  if (['minimize', 'quit'].includes(prefs.closeAction)) rememberedCloseAction = prefs.closeAction;
}).catch(() => {});
$('#themeButton').addEventListener('click', () => themeDialog.showModal());
$('#themeClose').addEventListener('click', () => themeDialog.close());
themeDialog.addEventListener('click', event => { if (event.target === themeDialog) themeDialog.close(); });
