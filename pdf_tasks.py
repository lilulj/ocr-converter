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
    if not sources or (kind != "images_pdf" and len(sources) != 1):
        raise ValueError("请选择所需数量的文件。")
    allowed = IMAGE_SUFFIXES if kind == "images_pdf" else {".pdf"}
    for source in sources:
        if not source.is_file() or source.suffix.lower() not in allowed:
            raise ValueError(f"文件不存在或格式不支持：{source.name}")


def _selected_pages(value: str, page_count: int) -> list[int]:
    if not value.strip():
        return list(range(page_count))
    pages: set[int] = set()
    for token in value.split(","):
        match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", token)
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


def run(kind: str, sources: list[Path], output: Path, emit: Emit, options: dict | None = None) -> dict:
    _validate(kind, sources)
    options = options or {}
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output}")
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
        doc = pymupdf.open()
        page_count = 0
        try:
            for index, source in enumerate(sources, 1):
                with Image.open(source) as image:
                    for frame_index in range(getattr(image, "n_frames", 1)):
                        image.seek(frame_index)
                        content, width, height = _image_bytes(image)
                        page = doc.new_page(width=width, height=height)
                        page.insert_image(page.rect, stream=content)
                        page_count += 1
                emit(round(index / len(sources) * 90), f"已加入 {index}/{len(sources)} 张图片")
            emit(95, "正在保存 PDF…")
            _save_pdf(doc, output)
        finally:
            doc.close()
        return {"pages": page_count, "files": len(sources)}

    with _open_pdf(sources[0]) as doc:
        with tempfile.TemporaryDirectory(prefix="ocr-pages-", dir=output.parent) as temp:
            pending = Path(temp) / output.name
            pending.mkdir()
            for index, page in enumerate(doc, 1):
                if kind == "pdf_images":
                    scale = min(150 / 72, 5000 / max(page.rect.width, page.rect.height))
                    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                    pix.save(pending / f"第{index:04d}页.png")
                    message = f"已导出 {index}/{doc.page_count} 页图片"
                else:
                    raise ValueError("不支持的操作。")
                emit(round(index / doc.page_count * 95), message)
            os.replace(pending, output)
        return {"pages": doc.page_count, "files": len(sources)}
