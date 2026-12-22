"""Offline conversion worker. One JSON progress event per line.

Supports both one-shot CLI mode and persistent warm daemon mode (--serve)
so loaded OCR models stay warm in RAM across consecutive conversions.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

MARKER = "@@OCR_PROGRESS@@"
READY_MARKER = "@@OCR_READY@@"
JOB_DONE_MARKER = "@@OCR_JOB_DONE@@"
BATCHABLE = {"word", "excel", "ppt", "text", "searchable_pdf", "pdf_images", "document_enhance"}
ALL_KINDS = BATCHABLE | {"images_pdf", "extract_pdf", "insert_images"}


def emit(percent: int | None, message: str, **extra: object) -> None:
    print(MARKER + json.dumps({"percent": percent, "message": message, **extra},
                              ensure_ascii=False), flush=True)


def setup_offline_env() -> None:
    # The installer always carries local models. Block any fallback download.
    os.environ["OCR_OFFLINE_BUNDLE"] = "1"
    os.environ["PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK"] = "True"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    common_data = (Path(os.environ["OCR_DEV_DATA"]) if os.environ.get("OCR_DEV_DATA")
                   else Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "OCRConverter")
    cache_dir = common_data / "cache"
    work_dir = common_data / "work"
    cache_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    os.environ["PADDLE_PDX_CACHE_HOME"] = str(cache_dir)
    os.environ["TEMP"] = str(work_dir)
    os.environ["TMP"] = str(work_dir)
    tempfile.tempdir = str(work_dir)


def convert_one(kind: str, sources: list[Path], output: Path, progress, options: dict) -> dict:
    if any(not source.is_file() for source in sources):
        raise FileNotFoundError("输入文件已被移动或删除，请重新选择。")
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output.name}")
    if any(output.resolve() == source.resolve() for source in sources):
        raise ValueError("结果不能覆盖原文件。")
    output.parent.mkdir(parents=True, exist_ok=True)
    configured = options.get("_staging_root")
    if configured:
        staging = Path(configured).resolve()
        if staging.parent != output.parent.resolve() or not staging.name.startswith(".ocr-output-"):
            raise ValueError("临时输出目录无效。")
        staging.mkdir(exist_ok=True)
        return _stage_conversion(kind, sources, output, staging / output.name, progress, options)
    with tempfile.TemporaryDirectory(prefix=".ocr-output-", dir=output.parent) as temp:
        return _stage_conversion(kind, sources, output, Path(temp) / output.name, progress, options)


def _stage_conversion(kind, sources, output, pending, progress, options):
    def pending_progress(percent, message, **extra):
        progress(None if percent is None else min(98, percent), message, **extra)
    result = _convert_one(kind, sources, pending, pending_progress, options)
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output.name}")
    os.rename(pending, output)  # Same-volume staging; on Windows this also refuses a competing destination.
    if isinstance(result, dict):
        for key, value in result.items():
            if isinstance(value, str) and value == str(pending.resolve()):
                result[key] = str(output.resolve())
    return result


def _convert_one(kind: str, sources: list[Path], output: Path, progress, options: dict) -> dict:
    if kind == "document_enhance":
        from document_enhance import run
        return run(sources[0], output, progress, options)
    if kind in {"text", "searchable_pdf"}:
        from text_tasks import run
        return run(kind, sources[0], output, progress, options)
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
            layout_mode = options.get("layout_mode", "exact")
            if layout_mode not in {"exact", "flow"}:
                layout_mode = "exact"
            result = convert(safe_source, output, progress, layout_mode=layout_mode)
            if "scan" in result.get("page_routes", []):
                result["needs_review"] = True
                result["note"] = "扫描件识别结果已输出为单个可编辑 Word，请核对关键数字与排版。"
        else:
            result = convert_to_excel(safe_source, output, progress)
    result["source"] = str(source.resolve())
    return result


def execute_job(kind: str, sources: list[Path], output: Path, options: dict) -> int:
    base = (Path(os.environ["OCR_DEV_DATA"]) if os.environ.get("OCR_DEV_DATA")
            else Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "OCRConverter") / "work"
    base.mkdir(parents=True, exist_ok=True)
    configured = options.get("_job_work")
    if configured:
        root = Path(configured).resolve()
        if root.parent != base.resolve() or not root.name.startswith("ocr-job-"):
            emit(None, "参数错误", error="任务临时目录无效")
            return 2
        root.mkdir(exist_ok=True)
    else:
        root = Path(tempfile.mkdtemp(prefix="ocr-job-", dir=base))
    old_temp = tempfile.tempdir
    old_env = {key: os.environ.get(key) for key in ("TEMP", "TMP")}
    try:
        tempfile.tempdir = str(root)
        os.environ["TEMP"] = os.environ["TMP"] = str(root)
        return _execute_job(kind, sources, output, options)
    finally:
        tempfile.tempdir = old_temp
        for key, value in old_env.items():
            if value is None: os.environ.pop(key, None)
            else: os.environ[key] = value
        shutil.rmtree(root, ignore_errors=True)


def _execute_job(kind: str, sources: list[Path], output: Path, options: dict) -> int:
    started = time.perf_counter()
    batch = kind in BATCHABLE and len(sources) > 1
    if not sources or (not batch and any(not source.is_file() for source in sources)):
        emit(None, "输入文件不存在", error="请选择存在的文件")
        return 2
    if kind not in ALL_KINDS:
        emit(None, "参数错误", error="不支持的操作")
        return 2
    if len(sources) > 1 and kind not in BATCHABLE | {"images_pdf", "insert_images"}:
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
        targets = [os.path.normcase(str(Path(item).resolve())) for item in outputs]
        inputs = {os.path.normcase(str(source.resolve())) for source in sources}
        if len(set(targets)) != len(targets) or inputs.intersection(targets):
            emit(None, "参数错误", error="批量输出不能重名或覆盖任何原文件")
            return 2

    try:
        if kind in BATCHABLE and len(sources) > 1:
            successes = []
            failures = []
            item_options = {k: v for k, v in options.items() if k != "outputs"}
            for index, (source, target) in enumerate(zip(sources, options["outputs"])):
                def item_progress(percent, message, **_extra):
                    fraction = (max(0, min(100, percent)) / 100) if percent is not None else 0
                    overall = round((index + fraction) / len(sources) * 100)
                    emit(overall, f"第 {index + 1}/{len(sources)} 个 · {source.name}：{message}")
                try:
                    result = convert_one(kind, [source], Path(target), item_progress, item_options)
                    successes.append({"file": source.name, "output": target,
                                      "needs_review": bool(result.get("needs_review"))})
                except Exception as exc:
                    failures.append({"file": source.name, "error": f"{type(exc).__name__}: {exc}"})
                emit(round((index + 1) / len(sources) * 100), f"已处理 {index + 1}/{len(sources)} 个文件")
            if not successes:
                emit(None, "批量转换失败", error="所有文件均处理失败：" + "；".join(f"{item['file']}：{item['error']}" for item in failures))
                return 1
            summary = {"batch": True, "total": len(sources), "success": len(successes),
                       "failed": len(failures), "outputs": successes, "errors": failures,
                       "elapsed_seconds": round(time.perf_counter() - started, 2),
                       "needs_review": any(item["needs_review"] for item in successes)}
            emit(100, "批量处理完成", result=summary)
            return 0
        result = convert_one(kind, sources, output, emit, options)
        if isinstance(result, dict) and "elapsed_seconds" not in result:
            result["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        emit(100, "处理完成", result=result)
        return 0
    except Exception as exc:
        emit(None, "转换失败", error=f"{type(exc).__name__}: {exc}", details=traceback.format_exc())
        return 1


def serve_loop() -> int:
    setup_offline_env()
    print(READY_MARKER, flush=True)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        job_id = None
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("任务请求无效")
            job_id = req.get("id")
            if req.get("command") == "quit":
                return 0
            kind = str(req.get("kind", ""))
            sources = [Path(item) for item in req.get("sources", [])]
            output = Path(str(req.get("output", "")))
            options = req.get("options") if isinstance(req.get("options"), dict) else {}
            code = execute_job(kind, sources, output, options)
        except Exception as exc:
            emit(None, "参数错误", error=f"{type(exc).__name__}: {exc}")
            code = 2
        print(JOB_DONE_MARKER + json.dumps({"id": job_id, "code": code}, ensure_ascii=False), flush=True)
    return 0


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--serve":
        return serve_loop()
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
    setup_offline_env()
    return execute_job(kind, sources, output, options)


if __name__ == "__main__":
    raise SystemExit(main())
