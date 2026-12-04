"""Offline conversion worker. One JSON progress event per line."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

MARKER = "@@OCR_PROGRESS@@"
BATCHABLE = {"word", "excel", "ppt", "text", "searchable_pdf", "pdf_images"}


def next_reference_path(source: Path, folder: Path) -> Path:
    base = folder / f"{source.stem}_原样对照"
    target = Path(f"{base}.docx")
    index = 2
    while target.exists():
        target = Path(f"{base}_{index}.docx")
        index += 1
    return target


def emit(percent: int | None, message: str, **extra: object) -> None:
    print(MARKER + json.dumps({"percent": percent, "message": message, **extra},
                              ensure_ascii=False), flush=True)


def convert_one(kind: str, sources: list[Path], output: Path, progress, options: dict) -> dict:
    if kind in {"text", "searchable_pdf"}:
        from text_tasks import run
        return run(kind, sources[0], output, progress)
    if kind == "ppt":
        from ppt_tasks import run
        return run(sources[0], output, progress)
    if kind not in {"word", "excel"}:
        from pdf_tasks import run
        return run(kind, sources, output, progress, options)

    progress(None, "正在启动转换引擎…")
    from rebuild_mvp import convert, convert_to_excel
    work_dir = Path(os.environ.get("TEMP", tempfile.gettempdir()))
    with tempfile.TemporaryDirectory(prefix="input-", dir=work_dir) as input_tmp:
        source = sources[0]
        safe_source = source
        if not str(source).isascii():
            safe_source = Path(input_tmp) / ("input" + source.suffix.lower())
            shutil.copyfile(source, safe_source)
        if kind == "word":
            def editable_progress(percent, message):
                progress(None if percent is None else round(percent * 0.88), message)
            result = convert(safe_source, output, editable_progress)
            if "scan" in result.get("page_routes", []):
                result["needs_review"] = True
                reference = next_reference_path(source, output.parent)
                try:
                    from appearance_word import create_reference_word
                    create_reference_word(source, reference,
                        lambda index, total: progress(88 + round(index / total * 10),
                                                      f"正在生成原样对照版 {index}/{total} 页"))
                    result["reference_word"] = str(reference)
                except Exception as exc:
                    result["reference_error"] = f"{type(exc).__name__}: {exc}"
                    progress(98, "可编辑版已完成，原样对照版生成失败")
                result["note"] = "可编辑版供修改文字；原样对照版逐页嵌入原画面，页面图像不可编辑。请对照核对识别文字和布局。"
        else:
            result = convert_to_excel(safe_source, output, progress)
    result["source"] = str(source.resolve())
    output.with_suffix(".review.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    if len(sys.argv) not in {4, 5}:
        emit(None, "参数错误", error="需要操作类型、输入文件列表和输出位置")
        return 2
    kind = sys.argv[1]
    try:
        sources = [Path(item) for item in json.loads(sys.argv[2])]
    except (TypeError, ValueError):
        emit(None, "参数错误", error="输入文件列表无效")
        return 2
    output = Path(sys.argv[3])
    try:
        options = json.loads(sys.argv[4]) if len(sys.argv) == 5 else {}
        if not isinstance(options, dict):
            raise ValueError("选项必须是对象")
    except (TypeError, ValueError):
        emit(None, "参数错误", error="处理选项无效")
        return 2
    if not sources or any(not source.is_file() for source in sources):
        emit(None, "输入文件不存在", error="请选择存在的文件")
        return 2
    if kind not in {"word", "excel", "ppt", "text", "searchable_pdf", "images_pdf", "pdf_images", "extract_pdf"}:
        emit(None, "参数错误", error="不支持的操作")
        return 2
    if len(sources) > 1 and kind not in BATCHABLE | {"images_pdf"}:
        emit(None, "参数错误", error="此操作只能选择一个文件")
        return 2
    if kind in BATCHABLE and len(sources) > 1:
        outputs = options.get("outputs")
        if not isinstance(outputs, list) or len(outputs) != len(sources) or any(not isinstance(item, str) for item in outputs):
            emit(None, "参数错误", error="批量输出位置无效")
            return 2
        if any(not Path(item).parent.is_dir() for item in outputs):
            emit(None, "参数错误", error="批量输出目录不存在")
            return 2
    # The installer always carries local models. Block any fallback download.
    os.environ["OCR_OFFLINE_BUNDLE"] = "1"
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    common_data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "OCRConverter"
    cache_dir = common_data / "cache"
    work_dir = common_data / "work"
    cache_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PADDLE_PDX_CACHE_HOME"] = str(cache_dir)
    os.environ["TEMP"] = str(work_dir)
    os.environ["TMP"] = str(work_dir)
    tempfile.tempdir = str(work_dir)
    try:
        if kind in BATCHABLE and len(sources) > 1:
            successes = []
            failures = []
            for index, (source, target) in enumerate(zip(sources, options["outputs"])):
                def item_progress(percent, message, **_extra):
                    fraction = (max(0, min(100, percent)) / 100) if percent is not None else 0
                    overall = round((index + fraction) / len(sources) * 100)
                    emit(overall, f"第 {index + 1}/{len(sources)} 个 · {source.name}：{message}")
                try:
                    result = convert_one(kind, [source], Path(target), item_progress, {})
                    successes.append({"file": source.name, "output": target,
                                      "reference_word": result.get("reference_word"),
                                      "reference_error": result.get("reference_error"),
                                      "needs_review": bool(result.get("needs_review"))})
                except Exception as exc:
                    failures.append({"file": source.name, "error": f"{type(exc).__name__}: {exc}"})
                emit(round((index + 1) / len(sources) * 100), f"已处理 {index + 1}/{len(sources)} 个文件")
            if not successes:
                emit(None, "批量转换失败", error="所有文件均处理失败：" + "；".join(f"{item['file']}：{item['error']}" for item in failures))
                return 1
            summary = {"batch": True, "total": len(sources), "success": len(successes),
                       "failed": len(failures), "outputs": successes, "errors": failures,
                       "needs_review": any(item["needs_review"] for item in successes)}
            emit(100, "批量处理完成", result=summary)
            return 0
        result = convert_one(kind, sources, output, emit, options)
        emit(100, "处理完成", result=result)
        return 0
    except Exception as exc:
        emit(None, "转换失败", error=f"{type(exc).__name__}: {exc}", details=traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
