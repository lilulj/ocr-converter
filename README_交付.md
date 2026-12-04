# OCR 转换器（Windows 离线桌面版）

## 给使用者

适用系统：Windows 10/11 64 位。双击 `OCR转换器-离线安装包-1.4.1.exe`，在安装向导中选择安装位置，按提示完成安装；首次安装需要管理员权限。安装位置可以选在其他盘，例如 `D:\OCRConverter`。OCR 引擎暂不支持中文安装路径，向导会提示重新选择。安装包已含 Python、转换依赖、OCR 模型和 Microsoft Visual C++ 运行库，不需要联网或另装 Python。若要把已安装的旧版从 C 盘迁走，请先卸载旧版，再在新版向导里选择目标盘。

打开桌面上的“OCR转换器”，先在“识别与编辑”或“PDF／图片工具”中选择用途，再点击“选择文件”（也可拖入文件），最后点击文件区下方的“开始转为 Word”等操作按钮。界面提供八种方式：PDF／图片转 Word、Excel、PPT、TXT，图片合成 PDF，PDF 导出图片，生成可搜索 PDF，以及拆分／提取 PDF 页。提取文字完成后可在界面预览，并点击“复制全部文字”；完整文字也会保存为 UTF-8 TXT。可搜索 PDF 保留原页面画面，给扫描页添加不可见文字层，方便查找和复制。图片合成 PDF 可以一次选多张，按文件名中的数字顺序排列。PDF 导出图片会为每页生成一张 150 DPI 的 PNG，放在原文件旁的“_图片”文件夹。所有输出都保存在原文件旁边，不覆盖已有结果。Word、Excel、PPT、TXT、可搜索 PDF 和 PDF 导出图片支持一次选择多个同文件夹中的文件，程序逐个处理，并显示总体进度；每个文件分别输出，某个文件失败不会中断其余文件。左下角“界面主题”可切换 10 套配色。

拆分／提取 PDF 页时，页码可留空表示全部，或输入 `1-3,5` 这样的范围；勾选“每页单独保存”会生成一个文件夹，取消勾选会将所选页合为一个 PDF。

左下角“点击 × 时”可选“直接退出”或“最小化到任务栏”，默认直接退出，选择会自动保存。选“最小化”后，可使用同处的“退出程序”按钮真正关闭程序。转换进行中若选择退出，会先提示中止当前任务。

支持 PDF、PNG、JPG、JPEG、TIFF、BMP、WEBP。Word、Excel 文件可编辑。图片及扫描版 PDF 转 Word 时还会生成一份“原样对照版” Word：它逐页保留原画面和页面尺寸，供核对外观，整页图像不能像文字段落那样编辑；请在“可编辑版”中修改文字。可编辑版会尽量按源页尺寸和边距重建，但扫描件的识别文字、表格和版式仍需人工核对。PPT 以原页面为底图，叠加可编辑的文字框；表格、图形和未识别的内容仍属于底图。打开和修改这些文件需要 Office 或兼容软件，转换器本身不需要 Office。扫描件首次加载 OCR 模型可能需要约一分钟；进度条随后显示已完成页数。

请核对重要数字、表格错列和复杂版式。程序会标出部分数量×单价不符、编号中 O/0 混淆等问题，但无法自动发现所有识别错误，也无法保证扫描件的 Word 外观与原件完全相同。Excel 只提取识别到的表格；没有表格时会提示失败。PPT 的文字位置、TXT 内容及可搜索 PDF 的隐藏文字层也需要人工核对。

## 给维护者

桌面入口为 `desktop_electron` 中的 Electron 应用，后台为 `worker_cli.py`、`rebuild_mvp.py`、`layout_rebuild.py`、`pdf_tasks.py`、`ppt_tasks.py`、`text_tasks.py` 和 `appearance_word.py`。模型从所选安装目录的 `app\models\official_models` 加载，缓存和临时文件位于 `C:\ProgramData\OCRConverter`。安装目录可更改，但必须使用英文路径，避免 Paddle 底层在 Windows 上打不开中文路径。原文件如含中文路径，会先复制到英文临时目录再识别；结果仍写回原文件目录。图标资源位于 `desktop_electron\assets`，十套主题沿用工作台的 `workbench-theme.css` 与 `workbench-theme.js`。

安装包构建脚本为 `installer.iss`。构建时通过 `-dPackageSource` 和 `-dModelSource` 指定本机的 Python 依赖和模型目录；它们是构建输入，不是客户机运行依赖。完整步骤见 `docs/交接文档.md`，客户机只需要安装包。

当前仍需在真实业务文件及一台干净的 Windows 电脑上验收。若用于商业分发，请先处理 PyMuPDF（AGPL 或商业许可）及 Inno Setup 编译器的商业授权，再交付客户。

## 扫描件转 Word 的版式方案依据

PDF 主要记录页面上文字和图形的位置，通常没有 Word 所需的段落、表格等结构；Microsoft 说明 PDF 转 Word 可能无法与原页完全一致，扫描件尤其需要校对。ABBYY 的文档也将“外观更接近但编辑受限”和“更易编辑但版式可能变化”列为两种保存方式。因此本程序对扫描件分别输出可编辑版和原样对照版，避免把整页图片误称为可编辑文字。

- Microsoft：<https://support.microsoft.com/en-us/word/opening-pdfs-in-word>
- ABBYY：<https://help.abbyy.com/en-us/finereader/14/user_guide/docx_settings/>

