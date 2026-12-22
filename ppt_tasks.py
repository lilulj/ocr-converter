"""Create visually faithful slides with editable text over the source page image.

Uses lightweight 2-model PaddleOCR (det + rec) with parallel multi-page OCR on CPU.
"""

from __future__ import annotations

import io
import os
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt
from pdf_tasks import _image_bytes

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
MAX_OCR_EDGE = 2200


def _ocr_blocks_for_image(image_path: Path, cpu_threads: int = 0) -> list[dict]:
    """Top-level picklable OCR helper using fast 2-model PaddleOCR."""
    from rebuild_mvp import lightweight_ocr_pipeline

    with Image.open(image_path) as im:
        width, height = im.size
    if width < 1 or height < 1:
        return []
    pipeline = lightweight_ocr_pipeline(cpu_threads)
    result = next(iter(pipeline.predict(input=str(image_path))), None)
    if result is None:
        return []
    rec_texts = result.get("rec_texts") if hasattr(result, "get") else result["rec_texts"]
    rec_boxes = result.get("rec_boxes") if hasattr(result, "get") else result["rec_boxes"]
    if rec_texts is None or rec_boxes is None:
        return []
    blocks: list[dict] = []
    for text, box in zip(rec_texts, rec_boxes):
        clean = str(text).strip()
        coords = box.tolist() if hasattr(box, "tolist") else list(box)
        if clean and len(coords) == 4:
            blocks.append({"text": clean, "box": [float(v) for v in coords],
                           "width": float(width), "height": float(height), "size": None})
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


def _sample_bg_color(pixels: np.ndarray | None, box: list[float], src_w: float, src_h: float) -> tuple[RGBColor, RGBColor]:
    """Sample median edge color around a text box so colored headers/cards stay visually consistent."""
    if pixels is None or src_w <= 0 or src_h <= 0:
        return RGBColor(255, 255, 255), RGBColor(25, 30, 38)
    img_h, img_w = pixels.shape[:2]
    x0 = max(0, min(img_w - 1, int(box[0] / src_w * img_w)))
    y0 = max(0, min(img_h - 1, int(box[1] / src_h * img_h)))
    x1 = max(x0 + 1, min(img_w, int(box[2] / src_w * img_w)))
    y1 = max(y0 + 1, min(img_h, int(box[3] / src_h * img_h)))
    pad_x0, pad_y0 = max(0, x0 - 2), max(0, y0 - 2)
    pad_x1, pad_y1 = min(img_w, x1 + 2), min(img_h, y1 + 2)
    samples = []
    if pad_y0 < y1:
        samples.append(pixels[pad_y0:min(pad_y0 + 2, img_h), pad_x0:pad_x1].reshape(-1, 3))
    if pad_y1 > y0:
        samples.append(pixels[max(0, pad_y1 - 2):pad_y1, pad_x0:pad_x1].reshape(-1, 3))
    if not samples:
        return RGBColor(255, 255, 255), RGBColor(25, 30, 38)
    border = np.concatenate(samples, axis=0)
    if border.size == 0:
        return RGBColor(255, 255, 255), RGBColor(25, 30, 38)
    med = np.median(border, axis=0).astype(int)
    r, g, b = int(med[0]), int(med[1]), int(med[2])
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    fg = RGBColor(255, 255, 255) if luminance < 135 else RGBColor(25, 30, 38)
    return RGBColor(r, g, b), fg


def _slide(presentation, picture: bytes, width: float, height: float, blocks: list[dict]) -> int:
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    safe_w, safe_h = max(1.0, width), max(1.0, height)
    factor = min(presentation.slide_width / safe_w, presentation.slide_height / safe_h)
    placed_w, placed_h = round(safe_w * factor), round(safe_h * factor)
    left = round((presentation.slide_width - placed_w) / 2)
    top = round((presentation.slide_height - placed_h) / 2)
    slide.shapes.add_picture(io.BytesIO(picture), left, top, width=placed_w, height=placed_h)

    pixels = None
    if blocks:
        try:
            with Image.open(io.BytesIO(picture)) as img:
                pixels = np.asarray(img.convert("RGB"))
        except Exception:
            pixels = None

    placed_h_pt = placed_h / Pt(1)
    placed_w_pt = placed_w / Pt(1)
    count = 0
    for item in blocks:
        x0, y0, x1, y1 = item["box"]
        src_w, src_h = item["width"], item["height"]
        if x1 <= x0 or y1 <= y0 or src_w <= 0 or src_h <= 0:
            continue
        box_left = left + round(x0 / src_w * placed_w)
        box_top = top + round(y0 / src_h * placed_h)
        box_w = max(Inches(0.08), round((x1 - x0) / src_w * placed_w) + Inches(0.04))
        box_h = max(Inches(0.08), round((y1 - y0) / src_h * placed_h) + Inches(0.03))
        shape = slide.shapes.add_textbox(box_left, box_top, box_w, box_h)
        bg_color, fg_color = _sample_bg_color(pixels, item["box"], src_w, src_h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = bg_color
        shape.line.fill.background()
        frame = shape.text_frame
        frame.margin_left = frame.margin_right = 0
        frame.margin_top = frame.margin_bottom = 0
        frame.word_wrap = True
        frame.text = item["text"]
        size = item["size"]
        if size is None:
            lines = max(1, item["text"].count("\n") + 1)
            box_h_pt = ((y1 - y0) / src_h) * placed_h_pt
            size = (box_h_pt / lines) * 0.72
        else:
            size = size * (placed_w_pt / src_w)
        clamped_size = Pt(max(6.0, min(40.0, float(size))))
        for paragraph in frame.paragraphs:
            for run in paragraph.runs:
                run.font.name = "Microsoft YaHei"
                run.font.size = clamped_size
                run.font.color.rgb = fg_color
        count += 1
    return count


def _run_ocr_slides(scan_items: list[tuple[int, Path]], emit, total_pages: int, base_done: int) -> dict[int, list[dict]]:
    from rebuild_mvp import _worker_init, optimal_cpu_threads, parallel_worker_count

    if not scan_items:
        return {}
    workers = parallel_worker_count(len(scan_items), heavy_structure=False)
    results: dict[int, list[dict]] = {}
    done = base_done

    if workers <= 1:
        emit(None, "正在加载轻量 OCR 模型…")
        threads = optimal_cpu_threads(1)
        for idx, scan_path in scan_items:
            results[idx] = _ocr_blocks_for_image(scan_path, threads)
            done += 1
            emit(round(done / max(1, total_pages) * 85), f"已识别 {done}/{total_pages} 页幻灯片")
        return results

    threads = optimal_cpu_threads(workers)
    emit(round(done / max(1, total_pages) * 85), f"正在并行识别幻灯片（{workers} 路并行，共 {len(scan_items)} 页）…")
    app_dir = str(Path(__file__).resolve().parent)
    with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(app_dir, threads)) as pool:
        future_map = {pool.submit(_ocr_blocks_for_image, scan_path, threads): idx for idx, scan_path in scan_items}
        for future in as_completed(future_map):
            idx = future_map[future]
            results[idx] = future.result()
            done += 1
            emit(round(done / max(1, total_pages) * 85), f"已识别 {done}/{total_pages} 页幻灯片")
    return results


def run(source: Path, output: Path, emit) -> dict:
    started = time.perf_counter()
    if source.suffix.lower() not in IMAGE_SUFFIXES | {".pdf"}:
        raise ValueError("PPT 只支持 PDF 或常见图片。")
    if output.exists():
        raise FileExistsError(f"输出文件已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    text_count = 0
    scanned = 0
    with tempfile.TemporaryDirectory(prefix="ocr-ppt-") as temp:
        folder = Path(temp)
        # Collect page images and native blocks first, then OCR all scanned pages in parallel.
        page_entries: list[tuple[bytes, float, float, list[dict] | None]] = []
        scan_items: list[tuple[int, Path]] = []

        if source.suffix.lower() == ".pdf":
            with pymupdf.open(source) as doc:
                if doc.needs_pass:
                    raise ValueError("PDF 已加密，请先解除密码保护。")
                if doc.page_count == 0:
                    raise ValueError("PDF 没有可处理的页面。")
                for idx, page in enumerate(doc):
                    longest = max(1.0, page.rect.width, page.rect.height)
                    scale = min(150.0 / 72.0, MAX_OCR_EDGE / longest)
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    picture = pix.tobytes("png")
                    area = page.rect.width * page.rect.height
                    largest_image = (
                        max((pymupdf.Rect(item["bbox"]).get_area() / area for item in page.get_image_info()), default=0.0)
                        if area > 0 else 0.0
                    )
                    if len(page.get_text("text").strip()) >= 50 and largest_image < 0.6:
                        page_entries.append((picture, page.rect.width, page.rect.height, _native_blocks(page)))
                    else:
                        scan_path = folder / f"page-{idx + 1:04d}.png"
                        scan_path.write_bytes(picture)
                        scan_items.append((idx, scan_path))
                        page_entries.append((picture, page.rect.width, page.rect.height, None))
        else:
            with Image.open(source) as image:
                total = max(1, int(getattr(image, "n_frames", 1)))
                for idx in range(total):
                    image.seek(idx)
                    picture, width, height = _image_bytes(image)
                    scan_path = folder / f"page-{idx + 1:04d}.png"
                    scan_path.write_bytes(picture)
                    scan_items.append((idx, scan_path))
                    page_entries.append((picture, width, height, None))

        scanned = len(scan_items)
        ocr_map = _run_ocr_slides(scan_items, emit, len(page_entries), len(page_entries) - scanned)

        for idx, (picture, width, height, native_blocks) in enumerate(page_entries):
            blocks = native_blocks if native_blocks is not None else ocr_map[idx]
            text_count += _slide(presentation, picture, width, height, blocks)

        emit(95, "正在保存 PPT…")
        with tempfile.TemporaryDirectory(prefix="ocr-ppt-out-", dir=output.parent) as out_temp:
            pending = Path(out_temp) / output.name
            presentation.save(pending)
            os.replace(pending, output)

    elapsed = round(time.perf_counter() - started, 2)
    return {"pages": len(presentation.slides), "editable_text_blocks": text_count,
            "elapsed_seconds": elapsed,
            "needs_review": bool(scanned or not text_count),
            "note": "文字框可编辑；表格、图形和未识别内容保留为页面图片，请核对文字位置与数字。"}
