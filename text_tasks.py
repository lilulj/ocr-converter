"""Offline OCR text extraction and searchable PDF generation."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image

from pdf_tasks import IMAGE_SUFFIXES, _image_bytes


def _ocr_lines(pipeline, image_path: Path, folder: Path) -> tuple[list[tuple[str, list[int]]], int, int]:
    result = next(iter(pipeline.predict(input=str(image_path))), None)
    if result is None:
        return [], 0, 0
    parsed_path = folder / "parse.json"
    result.save_to_json(save_path=str(parsed_path))
    parsed = json.loads(parsed_path.read_text(encoding="utf-8"))
    ocr = parsed.get("overall_ocr_res") or {}
    lines = [
        (str(text).strip(), box)
        for text, box in zip(ocr.get("rec_texts", []), ocr.get("rec_boxes", []))
        if str(text).strip() and len(box) == 4
    ]
    return lines, int(parsed.get("width") or 0), int(parsed.get("height") or 0)


def _raster_page(page, folder: Path, index: int) -> Path:
    scale = min(150 / 72, 5000 / max(page.rect.width, page.rect.height))
    target = folder / f"page-{index:04d}.png"
    page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save(target)
    return target


def _insert_layer(page, lines: list[tuple[str, list[int]]], width: int, height: int) -> int:
    if width < 1 or height < 1:
        return 0
    count = 0
    for text, box in lines:
        x0, y0, x1, y1 = box
        if x1 <= x0 or y1 <= y0:
            continue
        px = x0 / width * page.rect.width
        py = min(page.rect.height - 0.5, y1 / height * page.rect.height)
        box_width = (x1 - x0) / width * page.rect.width
        box_height = (y1 - y0) / height * page.rect.height
        unit_width = pymupdf.get_text_length(text, fontname="china-s", fontsize=1)
        size = min(24, max(2, box_height * 0.8))
        if unit_width > 0:
            size = min(size, max(1, box_width / unit_width))
        page.insert_text((px, py), text, fontname="china-s", fontsize=size,
                         render_mode=3, overlay=True)
        count += 1
    return count


def _pipeline():
    from rebuild_mvp import paddle_pipeline

    return paddle_pipeline(False)


def _usable_native_text(page) -> str:
    text = page.get_text("text").strip()
    if not text:
        return ""
    area = page.rect.width * page.rect.height
    largest_image = max((pymupdf.Rect(item["bbox"]).get_area() / area
                         for item in page.get_image_info()), default=0)
    return text if len(text) >= 50 or largest_image < 0.6 else ""


def run(kind: str, source: Path, output: Path, emit) -> dict:
    if kind not in {"text", "searchable_pdf"}:
        raise ValueError("不支持的 OCR 操作。")
    if not source.is_file() or source.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}:
        raise ValueError("请选择 PDF 或常见图片。")
    if output.exists():
        raise FileExistsError(f"输出文件已存在：{output}")
    with tempfile.TemporaryDirectory(prefix="ocr-text-") as temp:
        folder = Path(temp)
        pipeline = None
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
                for index, page in enumerate(doc, 1):
                    native = _usable_native_text(page)
                    if native:
                        texts.append(native)
                    else:
                        if pipeline is None:
                            emit(None, "正在加载 OCR 模型…")
                            pipeline = _pipeline()
                        image_path = _raster_page(page, folder, index)
                        lines, width, height = _ocr_lines(pipeline, image_path, folder)
                        texts.append("\n".join(text for text, _ in lines))
                        if kind == "searchable_pdf":
                            line_count += _insert_layer(page, lines, width, height)
                        ocr_pages += 1
                    emit(round(index / total * 90), f"已处理 {index}/{total} 页")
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
            emit(None, "正在加载 OCR 模型…")
            pipeline = _pipeline()
            doc = pymupdf.open() if kind == "searchable_pdf" else None
            try:
                with Image.open(source) as image:
                    total = getattr(image, "n_frames", 1)
                    for index in range(total):
                        image.seek(index)
                        content, width, height = _image_bytes(image)
                        image_path = folder / f"page-{index + 1:04d}.png"
                        image_path.write_bytes(content)
                        lines, parsed_width, parsed_height = _ocr_lines(pipeline, image_path, folder)
                        texts.append("\n".join(text for text, _ in lines))
                        if doc is not None:
                            page = doc.new_page(width=width, height=height)
                            page.insert_image(page.rect, stream=content)
                            line_count += _insert_layer(page, lines, parsed_width, parsed_height)
                        ocr_pages += 1
                        emit(round((index + 1) / total * 90), f"已识别 {index + 1}/{total} 页")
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
        if kind == "searchable_pdf":
            return {"pages": len(texts), "ocr_pages": ocr_pages,
                    "recognized_lines": line_count, "needs_review": bool(ocr_pages),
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
                "preview": combined[:1200], "needs_review": bool(ocr_pages)}
