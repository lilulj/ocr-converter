"""Create visually faithful slides with editable text over the source page image."""

from __future__ import annotations

import io
import json
import os
import tempfile
from pathlib import Path

import pymupdf
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt
from pdf_tasks import _image_bytes

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


def _ocr_blocks(image_path: Path, pipeline, folder: Path) -> list[dict]:
    result = next(iter(pipeline.predict(input=str(image_path))), None)
    if result is None:
        return []
    parsed_path = folder / "parse.json"
    result.save_to_json(save_path=str(parsed_path))
    parsed = json.loads(parsed_path.read_text(encoding="utf-8"))
    width, height = parsed.get("width"), parsed.get("height")
    if not width or not height:
        return []
    ocr = parsed.get("overall_ocr_res") or {}
    lines = [
        {"text": str(text).strip(), "box": box, "width": width, "height": height, "size": None}
        for text, box in zip(ocr.get("rec_texts", []), ocr.get("rec_boxes", []))
        if str(text).strip() and len(box) == 4
    ]
    if lines:
        return lines
    blocks = []
    for item in parsed.get("parsing_res_list", []):
        if item.get("block_label") in {"table", "image", "chart", "formula"}:
            continue
        text = str(item.get("block_content", "")).strip()
        box = item.get("block_bbox")
        if text and isinstance(box, list) and len(box) == 4:
            blocks.append({"text": text, "box": box, "width": width, "height": height, "size": None})
    return blocks


def _native_blocks(page) -> list[dict]:
    blocks = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "").strip()
                if text:
                    blocks.append({"text": text, "box": span["bbox"],
                                   "width": page.rect.width, "height": page.rect.height,
                                   "size": span.get("size", 12)})
    return blocks


def _slide(presentation, picture: bytes, width: float, height: float, blocks: list[dict]) -> int:
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    factor = min(presentation.slide_width / width, presentation.slide_height / height)
    placed_w, placed_h = round(width * factor), round(height * factor)
    left = round((presentation.slide_width - placed_w) / 2)
    top = round((presentation.slide_height - placed_h) / 2)
    slide.shapes.add_picture(io.BytesIO(picture), left, top, width=placed_w, height=placed_h)
    count = 0
    for item in blocks:
        x0, y0, x1, y1 = item["box"]
        if x1 <= x0 or y1 <= y0:
            continue
        box_left = left + round(x0 / item["width"] * placed_w)
        box_top = top + round(y0 / item["height"] * placed_h)
        box_w = max(Inches(0.08), round((x1 - x0) / item["width"] * placed_w) + Inches(0.04))
        box_h = max(Inches(0.08), round((y1 - y0) / item["height"] * placed_h) + Inches(0.03))
        shape = slide.shapes.add_textbox(box_left, box_top, box_w, box_h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor(255, 255, 255)
        shape.line.fill.background()
        frame = shape.text_frame
        frame.margin_left = frame.margin_right = 0
        frame.margin_top = frame.margin_bottom = 0
        frame.word_wrap = True
        frame.text = item["text"]
        size = item["size"]
        if size is None:
            lines = max(1, item["text"].count("\n") + 1)
            size = min(24, max(7, ((y1 - y0) / lines) * 0.7))
        else:
            size *= placed_w / Inches(1) * 72 / item["width"]
        for paragraph in frame.paragraphs:
            for run in paragraph.runs:
                run.font.size = Pt(max(6, min(40, size)))
                run.font.color.rgb = RGBColor(25, 30, 38)
        count += 1
    return count


def run(source: Path, output: Path, emit) -> dict:
    if source.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}:
        raise ValueError("PPT 只支持 PDF 或常见图片。")
    if output.exists():
        raise FileExistsError(f"输出文件已存在：{output}")
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    text_count = 0
    scanned = 0
    with tempfile.TemporaryDirectory(prefix="ocr-ppt-") as temp:
        folder = Path(temp)
        pipeline = None
        if source.suffix.lower() == ".pdf":
            with pymupdf.open(source) as doc:
                if doc.needs_pass:
                    raise ValueError("PDF 已加密，请先解除密码保护。")
                if doc.page_count == 0:
                    raise ValueError("PDF 没有可处理的页面。")
                for index, page in enumerate(doc, 1):
                    scale = min(150 / 72, 5000 / max(page.rect.width, page.rect.height))
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    picture = pix.tobytes("png")
                    area = page.rect.width * page.rect.height
                    largest_image = max((pymupdf.Rect(item["bbox"]).get_area() / area
                                         for item in page.get_image_info()), default=0)
                    if len(page.get_text("text").strip()) >= 50 and largest_image < 0.6:
                        blocks = _native_blocks(page)
                    else:
                        if pipeline is None:
                            emit(None, "正在加载 OCR 模型…")
                            from rebuild_mvp import paddle_pipeline

                            pipeline = paddle_pipeline(False)
                        scan_path = folder / f"page-{index}.png"
                        scan_path.write_bytes(picture)
                        blocks = _ocr_blocks(scan_path, pipeline, folder)
                        scanned += 1
                    text_count += _slide(presentation, picture, page.rect.width, page.rect.height, blocks)
                    emit(round(index / doc.page_count * 90), f"已生成 {index}/{doc.page_count} 页幻灯片")
        else:
            emit(None, "正在加载 OCR 模型…")
            from rebuild_mvp import paddle_pipeline

            pipeline = paddle_pipeline(False)
            with Image.open(source) as image:
                total = getattr(image, "n_frames", 1)
                for index in range(total):
                    image.seek(index)
                    picture, width, height = _image_bytes(image)
                    scan_path = folder / f"page-{index}.png"
                    scan_path.write_bytes(picture)
                    blocks = _ocr_blocks(scan_path, pipeline, folder)
                    text_count += _slide(presentation, picture, width, height, blocks)
                    scanned += 1
                    emit(round((index + 1) / total * 90),
                         f"已生成 {index + 1}/{total} 页幻灯片")
        emit(95, "正在保存 PPT…")
        pending = folder / output.name
        presentation.save(pending)
        os.replace(pending, output)
    return {"pages": len(presentation.slides), "editable_text_blocks": text_count,
            "needs_review": bool(scanned or not text_count),
            "note": "文字框可编辑；表格、图形和未识别内容保留为页面图片，请核对文字位置与数字。"}
