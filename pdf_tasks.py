"""Small offline PDF and image utilities used by the desktop worker."""

from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path
from typing import Callable

import pymupdf
from PIL import Image, ImageOps

Emit = Callable[..., None]
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


def _validate(kind: str, sources: list[Path]) -> None:
    if kind == "insert_images":
        if (len(sources) < 2 or sources[0].suffix.lower() != ".pdf"
                or any(p.suffix.lower() not in IMAGE_SUFFIXES for p in sources[1:])
                or any(not p.is_file() for p in sources)):
            raise ValueError("请选择一个 PDF 和至少一张图片。")
        return
    if not sources or (kind != "images_pdf" and len(sources) != 1):
        raise ValueError("请选择所需数量的文件。")
    allowed = IMAGE_SUFFIXES if kind == "images_pdf" else {".pdf"}
    for source in sources:
        if not source.is_file() or source.suffix.lower() not in allowed:
            raise ValueError(f"文件不存在或格式不支持：{source.name}")


def _selected_pages(value: str, page_count: int) -> list[int]:
    # Normalize common Chinese full-width separators/dashes for friendlier input.
    normalized = re.sub(r"[，、；;]+", ",", value or "")
    normalized = re.sub(r"[~～—–－]+", "-", normalized).strip()
    if not normalized:
        return list(range(page_count))
    pages: set[int] = set()
    tokens = [token.strip() for token in normalized.split(",") if token.strip()]
    if not tokens:
        return list(range(page_count))
    for token in tokens:
        match = re.fullmatch(r"(\d+)\s*(?:-\s*(\d+))?", token)
        if not match:
            raise ValueError("页码格式不正确，请输入 1-3,5 这样的页码。")
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if first < 1 or last < first or last > page_count:
            raise ValueError(f"页码必须在 1 到 {page_count} 之间，且范围从小到大。")
        pages.update(range(first - 1, last))
    return sorted(pages)


def _open_pdf(source: Path):
    doc = pymupdf.open(source)
    if doc.needs_pass:
        doc.close()
        raise ValueError(f"{source.name} 已加密，请先解除密码保护。")
    if doc.page_count == 0:
        doc.close()
        raise ValueError(f"{source.name} 没有可处理的页面。")
    return doc


def _save_pdf(doc, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-pdf-", dir=output.parent) as temp:
        pending = Path(temp) / output.name
        doc.save(pending, garbage=3, deflate=True)
        os.replace(pending, output)


def _image_bytes(frame: Image.Image) -> tuple[bytes, float, float]:
    frame = ImageOps.exif_transpose(frame)
    if frame.mode == "RGBA" or "transparency" in frame.info:
        rgba = frame.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
    else:
        rgb = frame.convert("RGB")
    width, height = rgb.size
    if width < 1 or height < 1:
        raise ValueError("图片尺寸无效。")
    scale = min(1, 14400 / max(width, height))
    buffer = io.BytesIO()
    rgb.save(buffer, format="PNG")
    return buffer.getvalue(), width * scale, height * scale


def _paper_size(paper: str) -> tuple[float, float]:
    if paper not in {"a4_portrait", "a4_landscape"}:
        raise ValueError("请选择 A4 纵向或 A4 横向。")
    size = 210 * 72 / 25.4, 297 * 72 / 25.4
    return size if paper == "a4_portrait" else size[::-1]


def _append_image_page(doc, content: bytes, width: float, height: float):
    """All image-to-PDF paths share aspect-preserving placement and a 5 mm margin."""
    page = doc.new_page(width=width, height=height)
    # Very small source PDF pages still need a positive placement rectangle.
    margin = min(5 * 72 / 25.4, width * 0.05, height * 0.05)
    area = pymupdf.Rect(margin, margin, width - margin, height - margin)
    xref = page.insert_image(area, stream=content, keep_proportion=True)
    return page, page.get_image_rects(xref)[0]


def run(kind: str, sources: list[Path], output: Path, emit: Emit, options: dict | None = None) -> dict:
    _validate(kind, sources)
    options = options or {}
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    if kind == "insert_images":
        insertions = options.get("insertions")
        if not isinstance(insertions, list) or len(insertions) != len(sources) - 1:
            raise ValueError("请为每张图片指定插入位置。")
        with _open_pdf(sources[0]) as doc:
            original_pages = doc.page_count
            jobs = []
            for index, (image, item) in enumerate(zip(sources[1:], insertions)):
                if not isinstance(item, dict):
                    raise ValueError("图片插入位置无效。")
                position = item.get("position")
                page = item.get("page")
                if position in {"start", "end"}:
                    slot = 0 if position == "start" else original_pages
                    size_page = 0 if position == "start" else original_pages - 1
                elif (position in {"before", "after"} and type(page) is int
                      and 1 <= page <= original_pages):
                    slot = page - 1 if position == "before" else page
                    size_page = page - 1
                else:
                    raise ValueError(f"{image.name}：页码必须在 1 到 {original_pages} 之间。")
                # Read the original page dimensions before inserting any new pages.
                rect = doc[size_page].rect
                jobs.append((slot, index, image, rect.width, rect.height))
            added = 0
            for done, (slot, _, image_path, width, height) in enumerate(sorted(jobs), 1):
                with Image.open(image_path) as image, pymupdf.open() as part:
                    for frame_index in range(max(1, int(getattr(image, "n_frames", 1)))):
                        image.seek(frame_index)
                        content, _, _ = _image_bytes(image)
                        _append_image_page(part, content, width, height)
                    doc.insert_pdf(part, start_at=slot + added)
                    added += part.page_count
                emit(round(done / len(jobs) * 90), f"已插入 {done}/{len(jobs)} 张图片")
            emit(95, "正在保存合并后的 PDF…")
            _save_pdf(doc, output)
        return {"pages": original_pages + added, "inserted_pages": added, "source_pages": original_pages}
    if kind == "extract_pdf":
        with _open_pdf(sources[0]) as source:
            source_page_count = source.page_count
            pages = _selected_pages(str(options.get("pages", "")), source_page_count)
            if options.get("split_each"):
                with tempfile.TemporaryDirectory(prefix="ocr-split-", dir=output.parent) as temp:
                    pending = Path(temp) / output.name
                    pending.mkdir()
                    for index, page_index in enumerate(pages, 1):
                        with pymupdf.open() as part:
                            part.insert_pdf(source, from_page=page_index, to_page=page_index)
                            part.save(pending / f"第{page_index + 1:04d}页.pdf", garbage=3, deflate=True)
                        emit(round(index / len(pages) * 95), f"已拆分 {index}/{len(pages)} 页")
                    os.replace(pending, output)
            else:
                with pymupdf.open() as extracted:
                    for index, page_index in enumerate(pages, 1):
                        extracted.insert_pdf(source, from_page=page_index, to_page=page_index)
                        emit(round(index / len(pages) * 90), f"已提取 {index}/{len(pages)} 页")
                    emit(95, "正在保存 PDF…")
                    _save_pdf(extracted, output)
        return {"pages": len(pages), "source_pages": source_page_count, "split_each": bool(options.get("split_each"))}
    if kind == "images_pdf":
        paper = options.get("paper", "a4_portrait")
        # PDF uses points, not pixels. Every input frame must share one paper size.
        page_width, page_height = _paper_size(paper)
        doc = pymupdf.open()
        page_count = 0
        try:
            for index, source in enumerate(sources, 1):
                with Image.open(source) as image:
                    for frame_index in range(max(1, int(getattr(image, "n_frames", 1)))):
                        image.seek(frame_index)
                        content, _, _ = _image_bytes(image)
                        _append_image_page(doc, content, page_width, page_height)
                        page_count += 1
                emit(round(index / len(sources) * 90), f"已加入 {index}/{len(sources)} 张图片")
            emit(95, "正在保存 PDF…")
            _save_pdf(doc, output)
        finally:
            doc.close()
        return {"pages": page_count, "files": len(sources), "paper": paper}

    try:
        dpi = int(options.get("dpi", 150))
    except (TypeError, ValueError):
        dpi = 150
    dpi = max(72, min(300, dpi))
    max_edge = 5000 if dpi <= 150 else 7500

    with _open_pdf(sources[0]) as doc:
        with tempfile.TemporaryDirectory(prefix="ocr-pages-", dir=output.parent) as temp:
            pending = Path(temp) / output.name
            pending.mkdir()
            for index, page in enumerate(doc, 1):
                if kind == "pdf_images":
                    longest = max(1.0, page.rect.width, page.rect.height)
                    scale = min(dpi / 72, max_edge / longest)
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    pix.save(pending / f"第{index:04d}页.png")
                    message = f"已导出 {index}/{doc.page_count} 页图片（{dpi} DPI）"
                else:
                    raise ValueError("不支持的操作。")
                emit(round(index / doc.page_count * 95), message)
            os.replace(pending, output)
        return {"pages": doc.page_count, "files": len(sources), "dpi": dpi}
