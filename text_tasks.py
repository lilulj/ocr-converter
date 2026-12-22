"""Offline OCR text extraction and searchable PDF generation.

Uses lightweight 2-model PaddleOCR (det + rec) with optional multi-process
parallel OCR across scanned pages for fast CPU throughput.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pymupdf
from PIL import Image

from pdf_tasks import IMAGE_SUFFIXES, _image_bytes, _append_image_page, _paper_size

MAX_OCR_EDGE = 2200


def _ocr_image_lines(image_path: Path, cpu_threads: int = 0) -> tuple[list[tuple[str, list[float]]], int, int]:
    """Top-level picklable OCR helper for single or multi-process execution."""
    from rebuild_mvp import lightweight_ocr_pipeline

    with Image.open(image_path) as im:
        width, height = im.size
    pipeline = lightweight_ocr_pipeline(cpu_threads)
    result = next(iter(pipeline.predict(input=str(image_path))), None)
    if result is None:
        return [], width, height

    rec_texts = result.get("rec_texts") if hasattr(result, "get") else result["rec_texts"]
    rec_boxes = result.get("rec_boxes") if hasattr(result, "get") else result["rec_boxes"]
    if rec_texts is None or rec_boxes is None:
        return [], width, height

    lines: list[tuple[str, list[float]]] = []
    for text, box in zip(rec_texts, rec_boxes):
        clean = str(text).strip()
        coords = box.tolist() if hasattr(box, "tolist") else list(box)
        if clean and len(coords) == 4:
            lines.append((clean, [float(v) for v in coords]))
    return lines, int(width), int(height)


def _raster_page(page, folder: Path, index: int) -> Path:
    longest = max(1.0, page.rect.width, page.rect.height)
    scale = min(150.0 / 72.0, MAX_OCR_EDGE / longest)
    target = folder / f"page-{index:04d}.png"
    page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save(target)
    return target


def _insert_layer(page, lines: list[tuple[str, list[float]]], width: int, height: int, area=None) -> int:
    if width < 1 or height < 1 or page.rect.width <= 0 or page.rect.height <= 0:
        return 0
    count = 0
    area = area if area is not None else page.rect
    for raw_text, box in lines:
        text = re.sub(r"[\r\n]+", " ", raw_text).strip()
        if not text:
            continue
        x0, y0, x1, y1 = box
        if x1 <= x0 or y1 <= y0:
            continue
        box_width = (x1 - x0) / width * area.width
        box_height = (y1 - y0) / height * area.height
        unit_width = pymupdf.get_text_length(text, fontname="china-s", fontsize=1)
        size = min(24.0, max(2.0, box_height * 0.8))
        if unit_width > 0:
            size = min(size, max(1.0, box_width / unit_width))
        px = max(0.0, min(page.rect.width - 1.0, area.x0 + x0 / width * area.width))
        py = max(size, min(page.rect.height - 0.5, area.y0 + y1 / height * area.height))
        point = pymupdf.Point(px, py) * page.derotation_matrix
        page.insert_text(point, text, fontname="china-s", fontsize=size,
                         render_mode=3, overlay=True, rotate=page.rotation)
        count += 1
    return count


def _usable_native_text(page) -> str:
    text = page.get_text("text").strip()
    if not text:
        return ""
    area = page.rect.width * page.rect.height
    largest_image = (
        max((pymupdf.Rect(item["bbox"]).get_area() / area for item in page.get_image_info()), default=0.0)
        if area > 0 else 0.0
    )
    return text if len(text) >= 50 or largest_image < 0.6 else ""


def _run_ocr_batch(items: list[tuple[int, Path]], emit, total_pages: int, base_done: int) -> dict[int, tuple[list[tuple[str, list[float]]], int, int]]:
    from rebuild_mvp import _worker_init, optimal_cpu_threads, parallel_worker_count

    if not items:
        return {}
    workers = parallel_worker_count(len(items), heavy_structure=False)
    results: dict[int, tuple[list[tuple[str, list[float]]], int, int]] = {}
    done = base_done

    if workers <= 1:
        emit(None, "正在加载轻量 OCR 模型…")
        threads = optimal_cpu_threads(1)
        for idx, image_path in items:
            results[idx] = _ocr_image_lines(image_path, threads)
            done += 1
            emit(round(done / max(1, total_pages) * 90), f"已识别 {done}/{total_pages} 页")
        return results

    threads = optimal_cpu_threads(workers)
    emit(round(done / max(1, total_pages) * 90), f"正在并行识别文字（{workers} 路并行，共 {len(items)} 页）…")
    app_dir = str(Path(__file__).resolve().parent)
    with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(app_dir, threads)) as pool:
        future_map = {pool.submit(_ocr_image_lines, image_path, threads): idx for idx, image_path in items}
        for future in as_completed(future_map):
            idx = future_map[future]
            results[idx] = future.result()
            done += 1
            emit(round(done / max(1, total_pages) * 90), f"已识别 {done}/{total_pages} 页")
    return results


def run(kind: str, source: Path, output: Path, emit, options: dict | None = None) -> dict:
    started = time.perf_counter()
    options = options or {}
    if kind not in {"text", "searchable_pdf"}:
        raise ValueError("不支持的 OCR 操作。")
    if not source.is_file() or source.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}:
        raise ValueError("请选择 PDF 或常见图片。")
    if output.exists():
        raise FileExistsError(f"输出文件已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-text-") as temp:
        folder = Path(temp)
        texts: list[str] = []
        ocr_pages = 0
        line_count = 0

        if source.suffix.lower() == ".pdf":
            doc = pymupdf.open(source)
            if doc.needs_pass:
                doc.close()
                raise ValueError("PDF 已加密，请先解除密码保护。")
            if doc.page_count == 0:
                doc.close()
                raise ValueError("PDF 没有可处理的页面。")
            try:
                total = doc.page_count
                native_texts: dict[int, str] = {}
                scan_items: list[tuple[int, Path]] = []
                for idx, page in enumerate(doc):
                    native = _usable_native_text(page)
                    if native:
                        native_texts[idx] = native
                    else:
                        scan_items.append((idx, _raster_page(page, folder, idx + 1)))

                ocr_map = _run_ocr_batch(scan_items, emit, total, len(native_texts))
                ocr_pages = len(scan_items)
                for idx in range(total):
                    if idx in native_texts:
                        texts.append(native_texts[idx])
                    else:
                        lines, width, height = ocr_map[idx]
                        texts.append("\n".join(text for text, _ in lines))
                        if kind == "searchable_pdf":
                            line_count += _insert_layer(doc[idx], lines, width, height)

                if kind == "searchable_pdf":
                    if not any(text.strip() for text in texts):
                        raise ValueError("未识别到文字，无法生成可搜索 PDF。")
                    emit(95, "正在保存可搜索 PDF…")
                    with tempfile.TemporaryDirectory(prefix="ocr-output-", dir=output.parent) as out_temp:
                        pending = Path(out_temp) / output.name
                        doc.save(pending, garbage=3, deflate=True)
                        os.replace(pending, output)
            finally:
                doc.close()
        else:
            doc = pymupdf.open() if kind == "searchable_pdf" else None
            try:
                frame_records: list[tuple[int, Path, bytes, float, float]] = []
                with Image.open(source) as image:
                    total = max(1, int(getattr(image, "n_frames", 1)))
                    for index in range(total):
                        image.seek(index)
                        content, width, height = _image_bytes(image)
                        image_path = folder / f"page-{index + 1:04d}.png"
                        image_path.write_bytes(content)
                        frame_records.append((index, image_path, content, width, height))

                ocr_map = _run_ocr_batch([(idx, p) for idx, p, *_ in frame_records], emit, len(frame_records), 0)
                ocr_pages = len(frame_records)
                for idx, _p, content, width, height in frame_records:
                    lines, parsed_width, parsed_height = ocr_map[idx]
                    texts.append("\n".join(text for text, _ in lines))
                    if doc is not None:
                        page_width, page_height = _paper_size(options.get("paper", "a4_portrait"))
                        page, area = _append_image_page(doc, content, page_width, page_height)
                        line_count += _insert_layer(page, lines, parsed_width, parsed_height, area)

                if doc is not None:
                    if not any(text.strip() for text in texts):
                        raise ValueError("未识别到文字，无法生成可搜索 PDF。")
                    emit(95, "正在保存可搜索 PDF…")
                    with tempfile.TemporaryDirectory(prefix="ocr-output-", dir=output.parent) as out_temp:
                        pending = Path(out_temp) / output.name
                        doc.save(pending, garbage=3, deflate=True)
                        os.replace(pending, output)
            finally:
                if doc is not None:
                    doc.close()

        elapsed = round(time.perf_counter() - started, 2)
        if kind == "searchable_pdf":
            return {"pages": len(texts), "ocr_pages": ocr_pages,
                    "recognized_lines": line_count, "elapsed_seconds": elapsed,
                    "needs_review": bool(ocr_pages),
                    "note": "页面外观保持原样，搜索层文字来自 OCR；关键内容请核对。"}
        combined = "\n\n".join(
            f"【第{index}页】\n{text}" if len(texts) > 1 else text
            for index, text in enumerate(texts, 1)
        ).strip()
        if not combined or not any(text.strip() for text in texts):
            raise ValueError("未识别到文字，请检查图片清晰度或文件内容。")
        emit(95, "正在保存文字…")
        with tempfile.TemporaryDirectory(prefix="ocr-output-", dir=output.parent) as out_temp:
            pending = Path(out_temp) / output.name
            pending.write_text(combined + "\n", encoding="utf-8")
            os.replace(pending, output)
        return {"pages": len(texts), "characters": len(combined),
                "elapsed_seconds": elapsed,
                "preview": combined[:1200], "needs_review": bool(ocr_pages)}
