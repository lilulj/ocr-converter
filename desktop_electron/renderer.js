const $ = selector => document.querySelector(selector);
const images = new Set(['png', 'jpg', 'jpeg', 'tif', 'tiff', 'bmp', 'webp']);
const supported = new Set(['pdf', ...images]);
const batchable = new Set(['word', 'excel', 'ppt', 'text', 'searchable_pdf', 'pdf_images']);
let sources = [];
let kind = 'word';
let running = false;
let output = '';

function fileName(path) { return path.split(/[\\/]/).pop(); }
function extension(path) { return fileName(path).split('.').pop().toLowerCase(); }
const actionLabels = {
  word: '开始转为 Word', excel: '开始转为 Excel', ppt: '开始转为 PPT',
  text: '开始提取文字', images_pdf: '开始合成 PDF',
  pdf_images: '开始导出图片', searchable_pdf: '开始生成 PDF', extract_pdf: '开始处理 PDF',
};

function updateFilePrompt() {
  $('#chooseButton').textContent = kind === 'images_pdf' ? '选择图片' : ['pdf_images', 'extract_pdf'].includes(kind) ? '选择 PDF' : '选择文件';
  $('#sourceTypes').textContent = kind === 'images_pdf' ? 'PNG / JPG / TIFF / BMP / WEBP' : ['pdf_images', 'extract_pdf'].includes(kind) ? '仅支持 PDF' : 'PDF / PNG / JPG / TIFF / BMP / WEBP';
  $('#dropTitle').textContent = kind === 'images_pdf' ? '把图片拖到这里（可多张）' : ['pdf_images', 'extract_pdf'].includes(kind) ? '把 PDF 拖到这里' : '把 PDF 或图片拖到这里（可多选）';
  $('#dropHint').textContent = batchable.has(kind) ? '多个文件会分别输出；所有处理均在本机完成' : '也可以点击右侧按钮选择；文件仅在本机处理';
  $('#dropzone').setAttribute('aria-label', kind === 'images_pdf' ? '添加图片' : ['pdf_images', 'extract_pdf'].includes(kind) ? '添加 PDF' : '添加 PDF 或图片');
}

function updateActionLabel() {
  $('#startLabel').textContent = running ? '正在处理…' : kind === 'extract_pdf' ? ($('#splitEach').checked ? '开始拆分 PDF' : '开始提取 PDF 页') : actionLabels[kind];
}

function validForMode(paths) {
  if (!paths.length || paths.some(path => !supported.has(extension(path)))) return false;
  if (kind === 'images_pdf') return paths.every(path => images.has(extension(path)));
  if (!batchable.has(kind) && paths.length !== 1) return false;
  return !['pdf_images', 'extract_pdf'].includes(kind) || paths.every(path => extension(path) === 'pdf');
}

function setFiles(paths) {
  if (!paths?.length) return;
  if (!validForMode(paths)) {
    setStatus(kind === 'images_pdf' ? '请选择图片文件。' : ['pdf_images', 'extract_pdf'].includes(kind) ? '请选择 PDF 文件。' : '请选择 PDF 或图片文件。', 'error');
    return;
  }
  sources = [...paths].sort((a, b) => fileName(a).localeCompare(fileName(b), 'zh-CN', { numeric: true }));
  output = '';
  $('#dropzone').hidden = true;
  $('#selectedFile').hidden = false;
  $('#fileType').textContent = sources.length > 1 ? String(sources.length) : extension(sources[0]).toUpperCase();
  $('#fileName').textContent = sources.length > 1 ? `已选择 ${sources.length} ${kind === 'images_pdf' ? '张图片' : '个文件'}` : fileName(sources[0]);
  $('#fileDetails').textContent = sources.length > 1 ? sources.map(fileName).join(' → ') : sources[0];
  updateFilePrompt();
  $('#startButton').disabled = running;
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  setStatus('文件已准备好，可以开始处理。');
  setProgress(0, '准备就绪');
}

function setKind(value) {
  if (running) return;
  kind = value;
  output = '';
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  setProgress(0, '准备就绪');
  const group = ['images_pdf', 'pdf_images', 'searchable_pdf', 'extract_pdf'].includes(value) ? 'pdf' : 'recognize';
  for (const button of document.querySelectorAll('.mode-tab')) {
    const selected = button.dataset.group === group;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
  }
  for (const panel of document.querySelectorAll('[data-group-panel]')) panel.hidden = panel.dataset.groupPanel !== group;
  $('#pageOptions').hidden = value !== 'extract_pdf';
  if (sources.length && !validForMode(sources)) {
    sources = [];
    $('#dropzone').hidden = false;
    $('#selectedFile').hidden = true;
    $('#startButton').disabled = true;
    setStatus('请为当前转换方式重新选择文件。');
  } else {
    $('#dropzone').hidden = sources.length > 0;
    setStatus(sources.length ? '文件已准备好，可以开始处理。' : '选择文件后开始处理');
  }
  $('#modeHint').textContent = {
    word: '扫描件会生成可编辑版与原样对照版；对照版整页图片不可编辑',
    excel: '图片转 Excel 已支持，适合有清晰表格的文件',
    ppt: 'PPT 文字框可编辑；表格和图形需人工核对',
    text: '识别后可预览、复制全部文字，也会保存 TXT',
    images_pdf: '可一次选多张图片，按文件名顺序合成',
    pdf_images: '每页导出一张 150 DPI 的 PNG',
    searchable_pdf: '保留原页面，添加可搜索的文字层',
    extract_pdf: '页码留空时处理全部页面；可拆成单页或提取为一个 PDF',
  }[value];
  updateFilePrompt();
  updateActionLabel();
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
    $('#progressPercent').textContent = label || '处理中';
  } else {
    track.classList.remove('indeterminate');
    const value = Math.max(0, Math.min(100, Number(percent) || 0));
    track.setAttribute('aria-valuenow', String(value));
    $('#progressFill').style.width = `${value}%`;
    $('#progressPercent').textContent = value === 0 ? (label || '准备就绪') : `${value}%`;
  }
}

async function chooseFile() {
  if (running) return;
  try { setFiles(await window.ocr.chooseFile(kind)); }
  catch (error) { setStatus(`选择文件失败：${error.message}`, 'error'); }
}

async function start() {
  if (!sources.length || running) return;
  running = true;
  updateActionLabel();
  $('#startButton').disabled = true;
  $('#chooseButton').disabled = true;
  $('#changeButton').disabled = true;
  for (const button of document.querySelectorAll('.format-option')) button.disabled = true;
  for (const button of document.querySelectorAll('.mode-tab')) button.disabled = true;
  $('#openButton').hidden = true;
  $('#reviewNote').hidden = true;
  $('#textResult').hidden = true;
  setStatus('正在启动处理任务…');
  setProgress(null, '正在启动');
  try {
    const options = kind === 'extract_pdf' ? { pages: $('#pageRange').value.trim(), split_each: $('#splitEach').checked } : {};
    const response = await window.ocr.convert(sources, kind, options);
    if (!response.ok) finishError(response.error);
  } catch (error) { finishError(error.message); }
}

function finishError(message) {
  running = false;
  updateActionLabel();
  $('#startButton').disabled = !sources.length;
  $('#chooseButton').disabled = false;
  $('#changeButton').disabled = false;
  for (const button of document.querySelectorAll('.format-option')) button.disabled = false;
  for (const button of document.querySelectorAll('.mode-tab')) button.disabled = false;
  setProgress(0, '转换失败');
  setStatus(message || '转换失败，请重试。', 'error');
}

function finishSuccess(event) {
  running = false;
  updateActionLabel();
  output = event.output;
  $('#startButton').disabled = false;
  $('#chooseButton').disabled = false;
  $('#changeButton').disabled = false;
  for (const button of document.querySelectorAll('.format-option')) button.disabled = false;
  for (const button of document.querySelectorAll('.mode-tab')) button.disabled = false;
  $('#openButton').hidden = false;
  setProgress(100, '完成');
  setStatus(event.result?.batch
    ? `批量完成：成功 ${event.result.success}/${event.result.total} 个${event.result.failed ? `，失败 ${event.result.failed} 个` : ''}。`
    : event.result?.reference_word ? '已保存可编辑版和原样对照版 Word。' : `已保存：${fileName(output)}`, 'success');
  if (event.result?.batch && (event.result.failed || event.result.needs_review)) {
    const errors = (event.result.errors || []).map(item => `${item.file}：${item.error}`).join('；');
    $('#reviewNote').textContent = errors || (kind === 'word'
      ? '扫描件同时生成原样对照版（整页图像）；请以它核对可编辑版的文字、表格和版式。'
      : '部分识别结果需要核对数字、表格和版式。');
    $('#reviewNote').hidden = false;
  }
  if (kind === 'text' && event.result?.preview) {
    $('#textPreview').textContent = event.result.preview;
    $('#textPreviewHint').textContent = event.result.characters > 1200 ? '只显示前 1200 字；复制按钮会复制全部内容。' : `共 ${event.result.characters} 字。`;
    $('#textResult').hidden = false;
    $('#textResult').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  if (!event.result?.batch && event.result?.needs_review) {
    $('#reviewNote').textContent = kind === 'word' && event.result.reference_word
      ? '原样对照版为整页图像，可用于核对外观；请在可编辑版修改文字，并核对关键数字与表格。'
      : kind === 'word' && event.result.reference_error
      ? `可编辑版已保存，但原样对照版未生成：${event.result.reference_error}`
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
  else if (event.type === 'error') finishError(event.message);
});

for (const button of document.querySelectorAll('[data-window]')) {
  button.addEventListener('click', () => window.ocr.windowControl(button.dataset.window));
}
const closeBehaviorSelect = $('#closeBehavior');
function applyCloseBehavior(value) {
  const behavior = ['minimize', 'quit'].includes(value) ? value : 'quit';
  closeBehaviorSelect.value = behavior;
  localStorage.setItem('ocr-close-behavior', behavior);
  window.ocr.setCloseBehavior(behavior);
}
applyCloseBehavior(localStorage.getItem('ocr-close-behavior'));
closeBehaviorSelect.addEventListener('change', () => applyCloseBehavior(closeBehaviorSelect.value));
$('#quitButton').addEventListener('click', () => window.ocr.windowControl('quit'));
$('#chooseButton').addEventListener('click', event => { event.stopPropagation(); chooseFile(); });
$('#changeButton').addEventListener('click', chooseFile);
$('#dropzone').addEventListener('click', chooseFile);
$('#dropzone').addEventListener('dragover', event => { event.preventDefault(); $('#dropzone').classList.add('dragging'); });
$('#dropzone').addEventListener('dragleave', () => $('#dropzone').classList.remove('dragging'));
$('#dropzone').addEventListener('drop', event => {
  event.preventDefault(); $('#dropzone').classList.remove('dragging');
  if (running || !event.dataTransfer.files.length) return;
  setFiles(Array.from(event.dataTransfer.files, file => window.ocr.pathForFile(file)));
});
for (const button of document.querySelectorAll('.format-option')) button.addEventListener('click', () => setKind(button.dataset.kind));
for (const button of document.querySelectorAll('.mode-tab')) button.addEventListener('click', () => {
  if (button.classList.contains('selected')) return;
  const next = button.dataset.group === 'pdf'
    ? (sources.length === 1 && extension(sources[0]) === 'pdf' ? 'pdf_images' : 'images_pdf')
    : 'word';
  setKind(next);
});
$('#startButton').addEventListener('click', start);
$('#splitEach').addEventListener('change', updateActionLabel);
$('#openButton').addEventListener('click', () => window.ocr.openOutput(output));
$('#copyButton').addEventListener('click', async () => {
  const result = await window.ocr.copyText();
  setStatus(result.ok ? '全部识别文字已复制到剪贴板。' : result.error, result.ok ? 'success' : 'error');
});
updateFilePrompt();
updateActionLabel();

const theme = window.WorkbenchTheme;
const themeDialog = $('#themeDialog');
const themeOptions = $('#themeOptions');
function applyTheme(value) {
  const key = theme.normalize(value);
  document.body.dataset.workbenchTheme = key;
  $('#currentTheme').textContent = theme.labels[key];
  for (const button of themeOptions.children) button.setAttribute('aria-pressed', String(button.dataset.theme === key));
  localStorage.setItem('ocr-theme', key);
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
  button.addEventListener('click', () => applyTheme(key));
  themeOptions.append(button);
}
applyTheme(localStorage.getItem('ocr-theme'));
$('#themeButton').addEventListener('click', () => themeDialog.showModal());
$('#themeClose').addEventListener('click', () => themeDialog.close());
themeDialog.addEventListener('click', event => { if (event.target === themeDialog) themeDialog.close(); });
