"""Create a page-accurate visual reference DOCX for scans and images.

Each Word page contains one anchored page image. This is intentionally a visual
reference, not an editable replacement for the OCR-produced DOCX.
"""

from __future__ import annotations

import io
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Callable

import pymupdf
from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from PIL import Image, ImageOps


def _fit_page(width_pt: float, height_pt: float) -> tuple[float, float]:
    """Word limits either page dimension to 22 inches."""
    longest = max(1.0, width_pt, height_pt)
    scale = min(1.0, 1584.0 / longest)
    return max(1.0, width_pt) * scale, max(1.0, height_pt) * scale


def _page_images(source: Path):
    if source.suffix.lower() == ".pdf":
        with pymupdf.open(source) as pdf:
            if pdf.needs_pass:
                raise ValueError("加密 PDF 无法生成原样对照版。")
            total = pdf.page_count
            for page in pdf:
                pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
                yield pix.tobytes("png"), page.rect.width, page.rect.height, total
        return
    with Image.open(source) as image:
        total = getattr(image, "n_frames", 1)
        for index in range(total):
            image.seek(index)
            frame = ImageOps.exif_transpose(image).convert("RGB")
            if frame.width < 1 or frame.height < 1:
                continue
            width_pt, height_pt = _fit_page(595.0, 595.0 * frame.height / frame.width)
            stream = io.BytesIO()
            frame.save(stream, format="PNG")
            yield stream.getvalue(), width_pt, height_pt, total


def _anchor_page_image(paragraph, content: bytes, width_pt: float, height_pt: float, index: int) -> None:
    shape = paragraph.add_run().add_picture(io.BytesIO(content), width=Pt(width_pt), height=Pt(height_pt))
    inline = shape._inline
    anchor = OxmlElement("wp:anchor")
    for name, value in {"distT": "0", "distB": "0", "distL": "0", "distR": "0",
                        "simplePos": "0", "relativeHeight": "0", "behindDoc": "0",
                        "locked": "1", "layoutInCell": "1", "allowOverlap": "1"}.items():
        anchor.set(name, value)
    simple_pos = OxmlElement("wp:simplePos")
    simple_pos.set("x", "0")
    simple_pos.set("y", "0")
    anchor.append(simple_pos)
    for direction in ("H", "V"):
        position = OxmlElement(f"wp:position{direction}")
        position.set("relativeFrom", "page")
        offset = OxmlElement("wp:posOffset")
        offset.text = "0"
        position.append(offset)
        anchor.append(position)
    anchor.append(deepcopy(inline.extent))
    anchor.append(OxmlElement("wp:wrapNone"))
    doc_pr = deepcopy(inline.docPr)
    doc_pr.set("descr", f"原文件第 {index} 页的完整画面；此页为图像对照，文字请在可编辑版中修改")
    anchor.append(doc_pr)
    frame_properties = inline.find(qn("wp:cNvGraphicFramePr"))
    if frame_properties is not None:
        anchor.append(deepcopy(frame_properties))
    anchor.append(deepcopy(inline.graphic))
    inline.getparent().replace(inline, anchor)


def create_reference_word(source: Path, output: Path, progress: Callable[[int, int], None] | None = None) -> int:
    if output.exists():
        raise FileExistsError(f"原样对照版已存在：{output}")
    doc = Document()
    count = 0
    for count, (content, raw_width, raw_height, total) in enumerate(_page_images(source), 1):
        section = doc.sections[0] if count == 1 else doc.add_section(WD_SECTION_START.NEW_PAGE)
        width_pt, height_pt = _fit_page(raw_width, raw_height)
        section.page_width = Pt(width_pt)
        section.page_height = Pt(height_pt)
        section.left_margin = section.right_margin = Pt(0)
        section.top_margin = section.bottom_margin = Pt(0)
        section.header_distance = section.footer_distance = Pt(0)
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.line_spacing = Pt(1)
        _anchor_page_image(paragraph, content, width_pt, height_pt, count)
        if progress:
            progress(count, total)
    if count == 0:
        raise ValueError("原文件没有可用页面。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-reference-", dir=output.parent) as temp:
        pending = Path(temp) / output.name
        doc.save(pending)
        os.replace(pending, output)
    return count
