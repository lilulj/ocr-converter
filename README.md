# OCR 转换器

Windows 10/11 x64 离线桌面工具。将 PDF、扫描件和图片转换为可编辑的 Word、Excel、PPT、TXT，另提供图片合成 PDF、PDF 导出图片、可搜索 PDF 和 PDF 页面提取。安装包内含运行时与 OCR 模型，使用时无需互联网。

## 下载与使用

### 本地开发测试（无需安装）

当前开发机可直接双击根目录的 `启动本地测试.cmd`。它使用已有的 Electron 桌面壳、本机 Python 依赖和离线模型运行源码，不执行安装或生成安装包。修改代码后关闭测试窗口，再双击启动即可。测试数据和偏好使用 `%LOCALAPPDATA%\OCRConverterDev`，与正式安装版分开。

其他开发机需先按 `dev.example.json` 创建 `dev.local.json`，填写 Python 环境和 OCR 模型目录；还需准备 `desktop_dist/OCRConverterWorkbench` 桌面壳。因此源码目录并非可直接发给任意空白电脑使用的免安装包。可运行 `powershell -File scripts/start-dev.ps1 -CheckOnly` 只检查运行环境。客户交付仍可使用离线安装包；开发测试完成后再打包。

新增“图片插入 PDF”：在“PDF / 图片工具”中选择该功能，添加一个 PDF 和图片，可为每张图片指定原 PDF 的某一页之前/之后，或放在开头/结尾。图片作为新页面加入，等比例居中，结果另存为新 PDF。

本地测试版已统一图片/PDF 排版：图片合成 PDF 默认所有页面均为 A4 纵向，也可统一选择横向；插入已有 PDF 时匹配指定原页面大小。两处共用等比例缩放、居中和留白规则，不拉伸、不裁剪。不同像素尺寸的图片不再生成忽大忽小的 PDF 页面。图片本身的清晰度仍取决于原图。

“拍照文档增强”：用于手机拍纸张偏暗、阴影不均的问题，提亮纸面并淡化底色。可选彩色增强（保留印章/标记）或黑白扫描，离线批量输出 PNG。插入 PDF 时仍自动适配原页面尺寸。

安装包放在 [Releases](https://github.com/lilulj/ocr-converter/releases)。安装时可选择盘符和目录，但安装路径请使用英文、数字等 ASCII 字符。详细操作见 [使用说明](README_交付.md)。

> 扫描件转 Word 同时输出可编辑版和原样对照版。前者方便修改，需核对 OCR 文字与版式；后者逐页保留画面，整页图像不可逐项编辑。程序无法同时保证扫描件的内容完全正确、外观完全一致且所有元素均可编辑。

## 项目结构

- `desktop_electron/`：桌面界面、进度显示、批量任务调度和图标。
- `worker_cli.py`：离线 Python 转换入口，通过标准输出发送进度事件。
- `rebuild_mvp.py`、`layout_rebuild.py`、`appearance_word.py`：PDF/图片到 Word、Excel 和对照版 Word。
- `ppt_tasks.py`、`text_tasks.py`、`pdf_tasks.py`：其他转换功能。
- `installer.iss`：Inno Setup 安装脚本。
- [`docs/交接文档.md`](docs/交接文档.md)：构建输入、发布步骤、验收范围、故障定位与待办。

源码仓库不包含约 1.3 GB 的安装包、Python 运行时、第三方库、OCR 模型和构建缓存。安装包作为 Release 附件单独发布。公开源码不等于授予再分发许可；第三方依赖按各自许可证使用，商业分发前尤其要核对 PyMuPDF 与 Inno Setup 的授权。
