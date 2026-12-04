"""Conservative layout repair for PaddleOCR Word exports.

Uses only high-confidence page geometry: page margins, table cell boxes, and a
uniform full-width header band. All text remains editable Word content.
"""

from __future__ import annotations

import io
import json
from difflib import SequenceMatcher
from pathlib import Path

import fitz
import numpy as np
from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.enum.section import WD_ORIENT
from PIL import Image


def _source_image(path: Path, page_index: int) -> Image.Image:
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as pdf:
            pix = pdf[page_index].get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    return Image.open(path).convert("RGB")


def _banner(image: Image.Image) -> tuple[str, float] | None:
    pixels = np.asarray(image.resize((240, 360)).convert("RGB"), dtype=np.int16)
    dark_rows = []
    for row in pixels[:95]:
        median = np.median(row, axis=0)
        uniform = np.mean(np.max(np.abs(row - median), axis=1) < 25)
        dark_rows.append(bool(np.mean(median) < 185 and uniform > 0.78))
    if not all(dark_rows[:3]):
        return None
    end = 0
    for dark in dark_rows:
        if not dark:
            break
        end += 1
    if end < 15:
        return None
    color = np.median(pixels[min(end // 2, 90)], axis=0).astype(int)
    return "".join(f"{int(v):02X}" for v in color), end / 360


def _set_cell_fill(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), color)


def _set_table_indent(table, twips: int) -> None:
    tbl_pr = table._tbl.tblPr
    indent = tbl_pr.find(qn("w:tblInd"))
    if indent is None:
        indent = OxmlElement("w:tblInd")
        tbl_pr.append(indent)
    indent.set(qn("w:w"), str(twips))
    indent.set(qn("w:type"), "dxa")


def _table_rows(boxes: list[list[float]]) -> list[list[list[float]]]:
    if not boxes:
        return []
    heights = [box[3] - box[1] for box in boxes]
    tolerance = max(8.0, float(np.median(heights)) * 0.35)
    groups: list[list[list[float]]] = []
    for box in sorted(boxes, key=lambda item: (item[1] + item[3]) / 2):
        center = (box[1] + box[3]) / 2
        if groups and abs(center - np.mean([(item[1] + item[3]) / 2 for item in groups[-1]])) <= tolerance:
            groups[-1].append(box)
        else:
            groups.append([box])
    for group in groups:
        group.sort(key=lambda item: item[0])
    return groups


def _table_geometry(doc, parsed: dict, image: Image.Image) -> None:
    image_width, image_height = parsed["width"], parsed["height"]
    page_height = doc.sections[0].page_height.inches
    content_width = doc.sections[0].page_width.inches - doc.sections[0].left_margin.inches - doc.sections[0].right_margin.inches
    pixels = np.asarray(image)
    for table, info in zip(doc.tables, parsed.get("table_res_list", [])):
        groups = _table_rows(info.get("cell_box_list", []))
        if not groups:
            continue
        full_row = max(groups, key=len)
        if len(full_row) != len(table.columns):
            continue
        edges = [(box[0], box[2]) for box in full_row]
        source_widths = [max(1.0, right - left) for left, right in edges]
        scale = content_width / sum(source_widths)
        table.autofit = False
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for col_index, width in enumerate(source_widths):
            size = Inches(width * scale)
            table.columns[col_index].width = size
            for row in table.rows:
                row.cells[col_index].width = size
        if len(groups) == len(table.rows):
            for row, group in zip(table.rows, groups):
                height = np.median([box[3] - box[1] for box in group]) / image_height * page_height
                row.height = Inches(max(0.25, min(0.85, float(height))))
                row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        heading_index = 1 if len(table.rows) > 1 and table.cell(0, 0).text.strip() and all(not table.cell(0, c).text.strip() for c in range(1, len(table.columns))) else 0
        if heading_index < len(groups):
            group = groups[heading_index]
            x0 = int(min(box[0] for box in group) / image_width * pixels.shape[1])
            x1 = int(max(box[2] for box in group) / image_width * pixels.shape[1])
            y0 = int(min(box[1] for box in group) / image_height * pixels.shape[0])
            y1 = int(max(box[3] for box in group) / image_height * pixels.shape[0])
            crop = pixels[max(0, y0 + 5):min(pixels.shape[0], y1 - 5), max(0, x0 + 5):min(pixels.shape[1], x1 - 5)]
            if crop.size:
                median = np.median(crop.reshape(-1, 3), axis=0).astype(int)
                if np.mean(median) < 248:
                    fill = "".join(f"{int(v):02X}" for v in median)
                    for cell in table.rows[heading_index].cells:
                        _set_cell_fill(cell, fill)
        for row in table.rows:
            for cell in row.cells:
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                for para in cell.paragraphs:
                    para.paragraph_format.space_before = Pt(0)
                    para.paragraph_format.space_after = Pt(0)
                    for run in para.runs:
                        run.font.size = Pt(10.5)


def _align_same_line_text(doc, parsed: dict) -> None:
    blocks = [block for block in parsed.get("parsing_res_list", []) if block["block_label"] == "text"]
    if len(blocks) < 2:
        return
    first, second = blocks[:2]
    a, b = first["block_bbox"], second["block_bbox"]
    if abs((a[1] + a[3]) / 2 - (b[1] + b[3]) / 2) > max(a[3] - a[1], b[3] - b[1]) * 0.5:
        return
    paragraphs = [p for p in doc.paragraphs if p.text.strip()]
    left = next((p for p in paragraphs if p.text.strip() == first["block_content"].strip()), None)
    right = next((p for p in paragraphs if p.text.strip() == second["block_content"].strip()), None)
    if left is None or right is None or left is right:
        return
    section = doc.sections[0]
    tab_x = b[0] / parsed["width"] * section.page_width.inches - section.left_margin.inches
    if tab_x <= 0:
        return
    left.paragraph_format.tab_stops.add_tab_stop(Inches(tab_x), WD_TAB_ALIGNMENT.LEFT)
    left.add_run("\t" + right.text)
    right._element.getparent().remove(right._element)


def _apply_vertical_gaps(doc, parsed: dict, banner_fraction: float | None) -> None:
    blocks = [b for b in parsed.get("parsing_res_list", []) if b["block_label"] in {"text", "paragraph_title", "table"}]
    if not blocks:
        return
    page_height = doc.sections[0].page_height.inches
    source_height = parsed["height"]
    prev = None
    if banner_fraction is not None:
        prev = {"block_label": "header", "block_bbox": [0, 0, 0, banner_fraction * source_height]}
    paragraphs = [p for p in doc.paragraphs if p.text.strip()]

    def find_paragraph(block):
        target = "".join(block["block_content"].split())
        if not target:
            return None
        matches = [(SequenceMatcher(None, target, "".join(p.text.split())).ratio(), p) for p in paragraphs]
        score, paragraph = max(matches, key=lambda item: item[0])
        return paragraph if score >= 0.68 else None

    for block in blocks:
        if prev is not None:
            gap = (block["block_bbox"][1] - prev["block_bbox"][3]) / source_height * page_height
            if gap >= 0.25:
                desired = Inches(max(0, min(0.65, gap - 0.12)))
                if block["block_label"] == "table":
                    before = find_paragraph(prev) if prev["block_label"] in {"text", "paragraph_title"} else None
                    if before is not None:
                        before.paragraph_format.space_after = desired
                elif block["block_label"] in {"text", "paragraph_title"}:
                    current = find_paragraph(block)
                    if current is not None:
                        current.paragraph_format.space_before = desired
        if prev is None or block["block_bbox"][1] > prev["block_bbox"][1] + 8:
            prev = block
        elif block["block_bbox"][3] > prev["block_bbox"][3]:
            prev = block


def _insert_banner(doc, title: str, color: str, height_fraction: float) -> None:
    section = doc.sections[0]
    title_para = next((p for p in doc.paragraphs if p.text.strip() == title.strip()), None)
    if title_para is None:
        return
    banner = doc.add_table(rows=1, cols=1)
    banner.autofit = False
    banner.columns[0].width = section.page_width
    banner.rows[0].height = Inches(max(0.7, min(1.5, height_fraction * section.page_height.inches)))
    banner.rows[0].height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
    banner.cell(0, 0).vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    banner.cell(0, 0).text = title
    _set_cell_fill(banner.cell(0, 0), color)
    p = banner.cell(0, 0).paragraphs[0]
    p.paragraph_format.left_indent = Inches(section.left_margin.inches)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    for run in p.runs:
        run.font.name = "Microsoft YaHei"
        run.font.size = Pt(25)
        run.font.bold = True
        run.font.color.rgb = RGBColor(255, 255, 255)
    _set_table_indent(banner, -int(section.left_margin.inches * 1440))
    doc.element.body.remove(banner._element)
    doc.element.body.insert(0, banner._element)
    title_para._element.getparent().remove(title_para._element)


def improve_scan_docx(docx_path: Path, json_path: Path, source: Path, page_index: int) -> None:
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    image = _source_image(source, page_index)
    doc = Document(docx_path)
    section = doc.sections[0]
    if source.suffix.lower() == ".pdf":
        with fitz.open(source) as pdf:
            page_width, page_height = pdf[page_index].rect.width, pdf[page_index].rect.height
    else:
        page_width, page_height = 595.0, 595.0 * image.height / image.width
    scale = min(1.0, 1584.0 / max(page_width, page_height))
    page_width, page_height = page_width * scale, page_height * scale
    section.orientation = WD_ORIENT.LANDSCAPE if page_width > page_height else WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_width)
    section.page_height = Pt(page_height)
    blocks = [b for b in parsed.get("parsing_res_list", []) if b["block_label"] not in {"header", "footer", "number"}]
    if blocks:
        left = min(b["block_bbox"][0] for b in blocks) / parsed["width"] * section.page_width.inches
        right = (parsed["width"] - max(b["block_bbox"][2] for b in blocks)) / parsed["width"] * section.page_width.inches
        top = min(b["block_bbox"][1] for b in blocks) / parsed["height"] * section.page_height.inches
        bottom = (parsed["height"] - max(b["block_bbox"][3] for b in blocks)) / parsed["height"] * section.page_height.inches
        section.left_margin = Inches(max(0.25, min(1.5, left)))
        section.right_margin = Inches(max(0.25, min(1.5, right)))
        section.top_margin = Inches(max(0.2, min(1.5, top)))
        section.bottom_margin = Inches(max(0.2, min(1.5, bottom)))
    _align_same_line_text(doc, parsed)
    _table_geometry(doc, parsed, image)
    header = next((b for b in parsed.get("parsing_res_list", []) if b["block_label"] == "header"), None)
    band = _banner(image)
    _apply_vertical_gaps(doc, parsed, band[1] if band else None)
    if band and header:
        section.top_margin = Inches(0)
        section.header_distance = Inches(0)
        for reference in list(section._sectPr.findall(qn("w:headerReference"))):
            section._sectPr.remove(reference)
        _insert_banner(doc, header["block_content"], band[0], band[1])
    doc.save(docx_path)
