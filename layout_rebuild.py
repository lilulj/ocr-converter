"""High-fidelity layout repair and exact-layout Word builder for OCR outputs.

Supports two editable Word modes for scanned PDFs and images:
- flow  (improve_scan_docx): Flowing editable paragraphs + real merged Word tables
        with repaired page size, margins, alignments, indents, colors, font sizes,
        same-line tab stops, column widths, row heights, borders and shading.
- exact (build_exact_scan_docx): Visually faithful editable Word page using a
        text-cleaned background image (preserving logos, graphics, stamps, lines)
        with exact-positioned editable DrawingML textboxes and real merged Word
        tables placed at original coordinates.
"""

from __future__ import annotations

import io
import json
import re
from copy import deepcopy
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path

import fitz
import numpy as np
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageOps

DEFAULT_FONT = "Microsoft YaHei"
EMU_PER_PT = 12700


# ---------------------------------------------------------------------------
# Shared XML / Typography / Image Sampling Utilities
# ---------------------------------------------------------------------------

def _source_image(path: Path, page_index: int) -> Image.Image:
    if path.suffix.lower() == ".pdf":
        with fitz.open(path) as pdf:
            idx = min(max(0, page_index), max(0, pdf.page_count - 1))
            pix = pdf[idx].get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    with Image.open(path) as img:
        return ImageOps.exif_transpose(img).convert("RGB")


def _fit_page_pt(source: Path, page_index: int, image: Image.Image,
                 page_size_pt: tuple[float, float] | None = None) -> tuple[float, float]:
    if page_size_pt is not None:
        page_width, page_height = page_size_pt
    elif source.suffix.lower() == ".pdf":
        with fitz.open(source) as pdf:
            idx = min(max(0, page_index), max(0, pdf.page_count - 1))
            page_width, page_height = pdf[idx].rect.width, pdf[idx].rect.height
    else:
        page_width = 595.0
        page_height = 595.0 * max(1, image.height) / max(1, image.width)
    longest = max(1.0, page_width, page_height)
    scale = min(1.0, 1584.0 / longest)
    return max(72.0, page_width * scale), max(72.0, page_height * scale)


def _set_run_font(run, font_name: str = DEFAULT_FONT, size_pt: float | None = None,
                  bold: bool | None = None, color: tuple[int, int, int] | None = None) -> None:
    run.font.name = font_name
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), font_name)
    r_fonts.set(qn("w:hAnsi"), font_name)
    r_fonts.set(qn("w:eastAsia"), font_name)
    r_fonts.set(qn("w:cs"), font_name)
    if size_pt is not None:
        run.font.size = Pt(max(6.5, min(36.0, float(size_pt))))
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = RGBColor(int(color[0]), int(color[1]), int(color[2]))


def _configure_default_styles(doc: Document) -> None:
    try:
        normal = doc.styles["Normal"]
        normal.font.name = DEFAULT_FONT
        normal.font.size = Pt(10.5)
        r_pr = normal.element.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.insert(0, r_fonts)
        for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            r_fonts.set(qn(attr), DEFAULT_FONT)
    except Exception:
        pass


def _set_cell_fill(cell, hex_color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)


def _set_cell_width_dxa(cell, dxa: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.insert(0, tc_w)
    tc_w.set(qn("w:w"), str(max(120, int(dxa))))
    tc_w.set(qn("w:type"), "dxa")


def _set_table_indent(table, twips: int) -> None:
    tbl_pr = table._tbl.tblPr
    indent = tbl_pr.find(qn("w:tblInd"))
    if indent is None:
        indent = OxmlElement("w:tblInd")
        tbl_pr.append(indent)
    indent.set(qn("w:w"), str(int(twips)))
    indent.set(qn("w:type"), "dxa")


def _configure_table_xml(table, col_widths_dxa: list[int], total_dxa: int,
                         bordered: bool = True, border_color: str = "333333",
                         center: bool = True) -> None:
    """Apply fixed table layout, explicit tblGrid, crisp borders, and balanced cell margins."""
    tbl = table._tbl
    tbl_pr = tbl.tblPr
    for tag in ("w:tblW", "w:jc", "w:tblBorders", "w:tblLayout", "w:tblCellMar"):
        existing = tbl_pr.find(qn(tag))
        if existing is not None:
            tbl_pr.remove(existing)

    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(max(240, int(total_dxa))))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    if center:
        jc = OxmlElement("w:jc")
        jc.set(qn("w:val"), "center")
        tbl_pr.append(jc)

    borders = OxmlElement("w:tblBorders")
    val = "single" if bordered else "none"
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:val"), val)
        if bordered:
            el.set(qn("w:sz"), "4")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), border_color)
        borders.append(el)
    tbl_pr.append(borders)

    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)

    cell_mar = OxmlElement("w:tblCellMar")
    for side, amount in (("top", "40"), ("left", "85"), ("bottom", "40"), ("right", "85")):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), amount)
        el.set(qn("w:type"), "dxa")
        cell_mar.append(el)
    tbl_pr.append(cell_mar)

    tbl_grid = tbl.find(qn("w:tblGrid"))
    if tbl_grid is not None:
        tbl.remove(tbl_grid)
    new_grid = OxmlElement("w:tblGrid")
    for w in col_widths_dxa:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(max(120, int(w))))
        new_grid.append(gc)
    tbl_pr.addnext(new_grid)


def _scale_box_to_pixels(box: list[float], parsed_w: float, parsed_h: float,
                         img_w: int, img_h: int) -> tuple[int, int, int, int]:
    x0 = max(0, min(img_w - 1, int(round(box[0] / parsed_w * img_w))))
    y0 = max(0, min(img_h - 1, int(round(box[1] / parsed_h * img_h))))
    x1 = max(x0 + 1, min(img_w, int(round(box[2] / parsed_w * img_w))))
    y1 = max(y0 + 1, min(img_h, int(round(box[3] / parsed_h * img_h))))
    return x0, y0, x1, y1


def _sample_ring_bg(pixels: np.ndarray, x0: int, y0: int, x1: int, y1: int,
                    inset: bool = False) -> tuple[int, int, int]:
    """Sample median background RGB from the perimeter ring of a box (ignoring text interior)."""
    img_h, img_w = pixels.shape[:2]
    if inset:
        ix0, iy0 = min(x1 - 1, x0 + 3), min(y1 - 1, y0 + 3)
        ix1, iy1 = max(ix0 + 1, x1 - 3), max(iy0 + 1, y1 - 3)
        strips = [
            pixels[iy0:min(iy0 + 3, iy1), ix0:ix1].reshape(-1, 3),
            pixels[max(iy0, iy1 - 3):iy1, ix0:ix1].reshape(-1, 3),
            pixels[iy0:iy1, ix0:min(ix0 + 3, ix1)].reshape(-1, 3),
            pixels[iy0:iy1, max(ix0, ix1 - 3):ix1].reshape(-1, 3),
        ]
    else:
        ox0, oy0 = max(0, x0 - 3), max(0, y0 - 3)
        ox1, oy1 = min(img_w, x1 + 3), min(img_h, y1 + 3)
        strips = []
        if oy0 < y0:
            strips.append(pixels[oy0:y0, ox0:ox1].reshape(-1, 3))
        if y1 < oy1:
            strips.append(pixels[y1:oy1, ox0:ox1].reshape(-1, 3))
        if ox0 < x0:
            strips.append(pixels[y0:y1, ox0:x0].reshape(-1, 3))
        if x1 < ox1:
            strips.append(pixels[y0:y1, x1:ox1].reshape(-1, 3))
        if not strips:
            strips.append(pixels[y0:y1, x0:x1].reshape(-1, 3))

    non_empty = [s for s in strips if s.size > 0]
    if not non_empty:
        return (255, 255, 255)
    sample = np.concatenate(non_empty, axis=0)
    med = np.median(sample, axis=0).astype(int)
    return int(med[0]), int(med[1]), int(med[2])


def _luminance(rgb: tuple[int, int, int]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _sample_ink_color(pixels: np.ndarray, x0: int, y0: int, x1: int, y1: int,
                      bg_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    """Detect prominent ink color (red titles, blue headings, white on dark, or charcoal)."""
    if _luminance(bg_rgb) < 135:
        return (255, 255, 255)
    crop = pixels[y0:y1, x0:x1]
    if crop.size == 0:
        return (24, 24, 24)
    flat = crop.reshape(-1, 3).astype(np.int16)
    bg = np.array(bg_rgb, dtype=np.int16)
    dist = np.max(np.abs(flat - bg), axis=1)
    fg = flat[dist > 45]
    if len(fg) < 8:
        return (24, 24, 24)
    # Focus on the strongest ink strokes (top 40% farthest from background).
    order = np.argsort(dist[dist > 45])
    strong = fg[order[int(len(order) * 0.6):]]
    med = np.median(strong, axis=0).astype(int)
    r, g, b = int(med[0]), int(med[1]), int(med[2])
    # Snap near-black/near-gray dark ink cleanly to crisp dark charcoal to avoid noisy tints.
    if max(r, g, b) < 95 and (max(r, g, b) - min(r, g, b)) < 28:
        return (24, 24, 24)
    return (r, g, b)


def _ocr_items(parsed: dict) -> list[tuple[str, list[float]]]:
    ocr = parsed.get("overall_ocr_res") or {}
    items: list[tuple[str, list[float]]] = []
    for text, box in zip(ocr.get("rec_texts", []), ocr.get("rec_boxes", [])):
        clean = str(text).strip()
        if clean and isinstance(box, list) and len(box) == 4 and box[2] > box[0] and box[3] > box[1]:
            items.append((clean, [float(v) for v in box]))
    return items


def _ocr_boxes_in_rect(items: list[tuple[str, list[float]]], rect: list[float], pad: float = 4.0) -> list[tuple[str, list[float]]]:
    rx0, ry0, rx1, ry1 = rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad
    matched = []
    for text, box in items:
        cx = (box[0] + box[2]) / 2
        cy = (box[1] + box[3]) / 2
        if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
            matched.append((text, box))
    return matched


def _estimate_font_pt(ocr_boxes: list[tuple[str, list[float]]], parsed_h: float, page_h_pt: float,
                      default_pt: float = 10.5, min_pt: float = 7.5, max_pt: float = 28.0) -> float:
    if not ocr_boxes or parsed_h <= 0:
        return default_pt
    heights = [box[3] - box[1] for _, box in ocr_boxes if box[3] > box[1]]
    if not heights:
        return default_pt
    med_px = float(np.median(heights))
    pt = (med_px / parsed_h) * page_h_pt * 0.72
    return max(min_pt, min(max_pt, round(pt * 2) / 2))


# ---------------------------------------------------------------------------
# HTML Table Parser & Real Merged Word Table Builder (colspan / rowspan)
# ---------------------------------------------------------------------------

class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[tuple[int, int, str, bool]]] = []
        self._in_row = False
        self._in_cell = False
        self._cell_rs = 1
        self._cell_cs = 1
        self._cell_is_th = False
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_row = True
            self.rows.append([])
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell_is_th = t == "th"
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                self._cell_rs = max(1, int(attr_map.get("rowspan") or 1))
            except ValueError:
                self._cell_rs = 1
            try:
                self._cell_cs = max(1, int(attr_map.get("colspan") or 1))
            except ValueError:
                self._cell_cs = 1
            self._chunks = []
        elif t == "br" and self._in_cell:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            text = re.sub(r"[ \t]+", " ", "".join(self._chunks)).strip()
            if self.rows:
                self.rows[-1].append((self._cell_rs, self._cell_cs, text, self._cell_is_th))
            self._in_cell = False
        elif t == "tr":
            self._in_row = False


def parse_html_table(html: str) -> tuple[int, int, list[tuple[int, int, int, int, str, bool]]]:
    """Parse HTML table into (n_rows, n_cols, cells[(r, c, rowspan, colspan, text, is_th)])."""
    parser = _HtmlTableParser()
    parser.feed(html or "")
    raw_rows = [row for row in parser.rows if row]
    if not raw_rows:
        return 0, 0, []
    occupied: set[tuple[int, int]] = set()
    cells: list[tuple[int, int, int, int, str, bool]] = []
    max_r = len(raw_rows)
    max_c = 0
    for r_idx, row in enumerate(raw_rows):
        c_idx = 0
        for rs, cs, text, is_th in row:
            while (r_idx, c_idx) in occupied:
                c_idx += 1
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r_idx + dr, c_idx + dc))
            cells.append((r_idx, c_idx, rs, cs, text, is_th))
            max_r = max(max_r, r_idx + rs)
            max_c = max(max_c, c_idx + cs)
            c_idx += cs
    return max_r, max_c, cells


def _table_rows(boxes: list[list[float]]) -> list[list[list[float]]]:
    valid = [box for box in boxes if isinstance(box, list) and len(box) == 4 and box[2] > box[0] and box[3] > box[1]]
    if not valid:
        return []
    heights = [box[3] - box[1] for box in valid]
    tolerance = max(8.0, float(np.median(heights)) * 0.35)
    groups: list[list[list[float]]] = []
    for box in sorted(valid, key=lambda item: (item[1] + item[3]) / 2):
        center = (box[1] + box[3]) / 2
        if groups and abs(center - np.mean([(item[1] + item[3]) / 2 for item in groups[-1]])) <= tolerance:
            groups[-1].append(box)
        else:
            groups.append([box])
    for group in groups:
        group.sort(key=lambda item: item[0])
    return groups


def _infer_grid_edges(cell_boxes: list[list[float]], table_bbox: list[float] | None,
                      n_rows: int, n_cols: int) -> tuple[list[float], list[float]]:
    """Infer column X edges (len n_cols+1) and row Y edges (len n_rows+1) in parsed coordinates."""
    groups = _table_rows(cell_boxes)
    if table_bbox and len(table_bbox) == 4 and table_bbox[2] > table_bbox[0] and table_bbox[3] > table_bbox[1]:
        tx0, ty0, tx1, ty1 = [float(v) for v in table_bbox]
    elif groups:
        all_b = [b for g in groups for b in g]
        tx0 = min(b[0] for b in all_b)
        ty0 = min(b[1] for b in all_b)
        tx1 = max(b[2] for b in all_b)
        ty1 = max(b[3] for b in all_b)
    else:
        return ([float(i) for i in range(n_cols + 1)], [float(i) for i in range(n_rows + 1)])

    # Column edges: prefer median of rows that have exact n_cols detected cells.
    full_rows = [g for g in groups if len(g) == n_cols]
    col_edges: list[float] = []
    if full_rows:
        col_edges.append(min(tx0, float(np.median([g[0][0] for g in full_rows]))))
        for c in range(n_cols - 1):
            mid = float(np.median([(g[c][2] + g[c + 1][0]) / 2 for g in full_rows]))
            col_edges.append(mid)
        col_edges.append(max(tx1, float(np.median([g[-1][2] for g in full_rows]))))
    else:
        # Cluster all X boundaries from cell boxes.
        raw_x = sorted([tx0, tx1] + [b[0] for g in groups for b in g] + [b[2] for g in groups for b in g])
        tol = max(6.0, (tx1 - tx0) * 0.025)
        clustered: list[list[float]] = []
        for x in raw_x:
            if clustered and abs(x - np.mean(clustered[-1])) <= tol:
                clustered[-1].append(x)
            else:
                clustered.append([x])
        centers = [float(np.mean(c)) for c in clustered]
        if len(centers) == n_cols + 1:
            col_edges = centers
        else:
            step = (tx1 - tx0) / max(1, n_cols)
            col_edges = [tx0 + step * i for i in range(n_cols + 1)]

    # Ensure strictly increasing column edges.
    for i in range(1, len(col_edges)):
        if col_edges[i] <= col_edges[i - 1] + 2.0:
            step = (tx1 - tx0) / max(1, n_cols)
            col_edges = [tx0 + step * k for k in range(n_cols + 1)]
            break

    # Row edges.
    row_edges: list[float] = []
    if len(groups) == n_rows:
        row_edges.append(min(ty0, float(np.median([b[1] for b in groups[0]]))))
        for r in range(n_rows - 1):
            bottom = float(np.median([b[3] for b in groups[r]]))
            top = float(np.median([b[1] for b in groups[r + 1]]))
            row_edges.append((bottom + top) / 2)
        row_edges.append(max(ty1, float(np.median([b[3] for b in groups[-1]]))))
    else:
        step = (ty1 - ty0) / max(1, n_rows)
        row_edges = [ty0 + step * i for i in range(n_rows + 1)]

    for i in range(1, len(row_edges)):
        if row_edges[i] <= row_edges[i - 1] + 2.0:
            step = (ty1 - ty0) / max(1, n_rows)
            row_edges = [ty0 + step * k for k in range(n_rows + 1)]
            break

    return col_edges, row_edges


def _detect_cell_alignment(cell_ocr: list[tuple[str, list[float]]],
                           cx0: float, cx1: float, text: str) -> WD_ALIGN_PARAGRAPH:
    cell_w = cx1 - cx0
    if not cell_ocr or cell_w <= 4:
        return WD_ALIGN_PARAGRAPH.LEFT
    tx0 = min(b[0] for _, b in cell_ocr)
    tx1 = max(b[2] for _, b in cell_ocr)
    text_w = tx1 - tx0
    if text_w >= cell_w * 0.80:
        return WD_ALIGN_PARAGRAPH.LEFT
    left_gap = max(0.0, tx0 - cx0)
    right_gap = max(0.0, cx1 - tx1)
    if abs(left_gap - right_gap) <= max(6.0, cell_w * 0.12) and left_gap >= cell_w * 0.08:
        return WD_ALIGN_PARAGRAPH.CENTER
    if right_gap <= max(10.0, cell_w * 0.14) and left_gap >= cell_w * 0.25:
        return WD_ALIGN_PARAGRAPH.RIGHT
    return WD_ALIGN_PARAGRAPH.LEFT


def _populate_merged_table(doc: Document, html: str, cell_boxes: list[list[float]],
                           table_bbox: list[float] | None, target_width_in: float,
                           page_h_pt: float, parsed_w: float, parsed_h: float,
                           pixels: np.ndarray, ocr_items: list[tuple[str, list[float]]],
                           center_table: bool = True, exact_row_height: bool = False):
    """Build a brand-new Word table with real colspan/rowspan, exact widths, shading, and alignment."""
    n_rows, n_cols, cells = parse_html_table(html)
    if n_rows < 1 or n_cols < 1 or not cells:
        return None

    col_edges, row_edges = _infer_grid_edges(cell_boxes, table_bbox, n_rows, n_cols)
    src_col_w = [max(1.0, col_edges[i + 1] - col_edges[i]) for i in range(n_cols)]
    total_src_w = sum(src_col_w)
    total_dxa = max(600, int(round(target_width_in * 1440)))
    raw_dxa = [max(240, int(round(w / total_src_w * total_dxa))) for w in src_col_w]
    # Keep column sum tightly equal to total_dxa.
    diff = total_dxa - sum(raw_dxa)
    if raw_dxa:
        widest = int(np.argmax(raw_dxa))
        raw_dxa[widest] = max(240, raw_dxa[widest] + diff)

    table = doc.add_table(rows=n_rows, cols=n_cols)
    table.autofit = False
    if center_table:
        table.alignment = WD_TABLE_ALIGNMENT.CENTER

    # Apply colspan / rowspan merges first so XML gridSpan and vMerge are clean.
    for r, c, rs, cs, _text, _is_th in cells:
        end_r = min(n_rows - 1, r + rs - 1)
        end_c = min(n_cols - 1, c + cs - 1)
        if end_r > r or end_c > c:
            table.cell(r, c).merge(table.cell(end_r, end_c))

    _configure_table_xml(table, raw_dxa, total_dxa, bordered=True, border_color="333333", center=center_table)

    # Row heights proportional to source geometry.
    for r in range(n_rows):
        h_pt = ((row_edges[r + 1] - row_edges[r]) / max(1.0, parsed_h)) * page_h_pt
        h_in = max(0.20, min(1.8, h_pt / 72.0))
        table.rows[r].height = Inches(h_in)
        table.rows[r].height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST if not exact_row_height else WD_ROW_HEIGHT_RULE.AT_LEAST

    img_h, img_w = pixels.shape[:2]
    table_rect = [col_edges[0], row_edges[0], col_edges[-1], row_edges[-1]]
    table_ocr = _ocr_boxes_in_rect(ocr_items, table_rect, pad=6.0)
    table_default_pt = _estimate_font_pt(table_ocr, parsed_h, page_h_pt, default_pt=9.5, min_pt=7.5, max_pt=14.0)

    is_first_row_title = any(r == 0 and cs >= n_cols and n_cols > 1 for r, _c, _rs, cs, _t, _th in cells)

    for r, c, rs, cs, text, is_th in cells:
        end_r = min(n_rows - 1, r + rs - 1)
        end_c = min(n_cols - 1, c + cs - 1)
        cell = table.cell(r, c)
        span_dxa = sum(raw_dxa[c:end_c + 1])
        _set_cell_width_dxa(cell, span_dxa)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER

        cx0, cx1 = col_edges[c], col_edges[end_c + 1]
        cy0, cy1 = row_edges[r], row_edges[end_r + 1]
        px0, py0, px1, py1 = _scale_box_to_pixels([cx0, cy0, cx1, cy1], parsed_w, parsed_h, img_w, img_h)
        bg_rgb = _sample_ring_bg(pixels, px0, py0, px1, py1, inset=True)
        bg_lum = _luminance(bg_rgb)
        has_fill = not (bg_lum >= 244 and (max(bg_rgb) - min(bg_rgb)) < 14)
        if has_fill:
            _set_cell_fill(cell, f"{bg_rgb[0]:02X}{bg_rgb[1]:02X}{bg_rgb[2]:02X}")

        cell_ocr = _ocr_boxes_in_rect(table_ocr, [cx0, cy0, cx1, cy1], pad=3.0)
        font_pt = _estimate_font_pt(cell_ocr, parsed_h, page_h_pt, default_pt=table_default_pt, min_pt=7.5, max_pt=18.0)
        align = _detect_cell_alignment(cell_ocr, cx0, cx1, text)
        ink_rgb = _sample_ink_color(pixels, px0, py0, px1, py1, bg_rgb)
        is_title_cell = (r == 0 and is_first_row_title)
        is_header_cell = is_th or is_title_cell or (has_fill and bg_lum < 235 and r <= 1)

        # Populate paragraph cleanly without stray empty paragraphs.
        p = cell.paragraphs[0]
        p.clear()
        p.alignment = align
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.05
        if text:
            run = p.add_run(text)
            _set_run_font(run, DEFAULT_FONT, size_pt=font_pt, bold=is_header_cell, color=ink_rgb)

    return table


# ---------------------------------------------------------------------------
# Mode 1: Flowing Editable Word Repair (improve_scan_docx)
# ---------------------------------------------------------------------------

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


def _match_paragraph(block_text: str, paragraphs: list, used: set[int]):
    target = "".join((block_text or "").split())
    if not target or not paragraphs:
        return None
    best_score = 0.0
    best_para = None
    for p in paragraphs:
        if id(p._element) in used:
            continue
        cand = "".join(p.text.split())
        if not cand:
            continue
        if cand == target:
            return p
        score = SequenceMatcher(None, target, cand).ratio()
        if score > best_score:
            best_score = score
            best_para = p
    return best_para if best_score >= 0.65 else None


def _replace_tables_with_merged(doc: Document, parsed: dict, pixels: np.ndarray,
                                ocr_items: list[tuple[str, list[float]]],
                                parsed_w: float, parsed_h: float, page_h_pt: float) -> None:
    section = doc.sections[0]
    content_w_in = max(1.0, section.page_width.inches - section.left_margin.inches - section.right_margin.inches)

    table_blocks = [
        b for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") == "table"
    ]
    table_infos = parsed.get("table_res_list", [])
    existing_tables = list(doc.tables)

    for idx, old_table in enumerate(existing_tables):
        block = table_blocks[idx] if idx < len(table_blocks) else None
        info = table_infos[idx] if idx < len(table_infos) else {}
        html = (info.get("pred_html") if isinstance(info, dict) else None) or (block.get("block_content") if block else "")
        if not html or "<tr" not in html.lower():
            continue
        cell_boxes = info.get("cell_box_list", []) if isinstance(info, dict) else []
        bbox = block.get("block_bbox") if block else None
        if bbox and len(bbox) == 4 and parsed_w > 0:
            frac = min(1.0, max(0.35, (bbox[2] - bbox[0]) / parsed_w))
            target_w_in = min(content_w_in, max(content_w_in * 0.5, section.page_width.inches * frac))
        else:
            target_w_in = content_w_in

        new_table = _populate_merged_table(
            doc, html, cell_boxes, bbox, target_w_in, page_h_pt,
            parsed_w, parsed_h, pixels, ocr_items, center_table=True,
        )
        if new_table is None:
            continue
        old_el = old_table._element
        new_el = new_table._element
        doc.element.body.remove(new_el)
        old_el.addnext(new_el)
        old_el.getparent().remove(old_el)


def _align_all_same_line_pairs(doc: Document, parsed: dict, parsed_w: float) -> None:
    """Merge ALL consecutive text blocks sitting on the same visual line using accurate tab stops."""
    if parsed_w <= 0:
        return
    blocks = [
        b for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") in {"text", "paragraph_title", "doc_title", "footer"}
        and isinstance(b.get("block_bbox"), list) and len(b["block_bbox"]) == 4
    ]
    if len(blocks) < 2:
        return
    section = doc.sections[0]
    content_w_in = max(1.0, section.page_width.inches - section.left_margin.inches - section.right_margin.inches)
    used: set[int] = set()
    i = 0
    while i < len(blocks) - 1:
        a_blk, b_blk = blocks[i], blocks[i + 1]
        a, b = a_blk["block_bbox"], b_blk["block_bbox"]
        cy_a, cy_b = (a[1] + a[3]) / 2, (b[1] + b[3]) / 2
        h_max = max(a[3] - a[1], b[3] - b[1])
        # Same horizontal baseline and non-overlapping left-to-right.
        if abs(cy_a - cy_b) <= h_max * 0.45 and b[0] >= a[2] - 10:
            paragraphs = [p for p in doc.paragraphs if p.text.strip()]
            left = _match_paragraph(str(a_blk.get("block_content", "")), paragraphs, used)
            right = _match_paragraph(str(b_blk.get("block_content", "")), paragraphs, used)
            if left is not None and right is not None and left is not right:
                tab_x = b[0] / parsed_w * section.page_width.inches - section.left_margin.inches
                right_edge = b[2] / parsed_w * section.page_width.inches - section.left_margin.inches
                if 0.2 < tab_x < content_w_in - 0.1:
                    if content_w_in - right_edge <= 0.35:
                        left.paragraph_format.tab_stops.add_tab_stop(Inches(content_w_in), WD_TAB_ALIGNMENT.RIGHT)
                    else:
                        left.paragraph_format.tab_stops.add_tab_stop(Inches(tab_x), WD_TAB_ALIGNMENT.LEFT)
                    r = left.add_run("\t" + right.text.strip())
                    _set_run_font(r, DEFAULT_FONT)
                    parent = right._element.getparent()
                    if parent is not None:
                        parent.remove(right._element)
                    used.add(id(left._element))
                    i += 2
                    continue
        i += 1


def _style_paragraphs_from_geometry(doc: Document, parsed: dict, pixels: np.ndarray,
                                    ocr_items: list[tuple[str, list[float]]],
                                    parsed_w: float, parsed_h: float, page_h_pt: float) -> None:
    if parsed_w <= 0 or parsed_h <= 0:
        return
    section = doc.sections[0]
    page_w_in = section.page_width.inches
    left_m = section.left_margin.inches
    right_m = section.right_margin.inches
    content_w_in = max(1.0, page_w_in - left_m - right_m)
    content_left_px = left_m / page_w_in * parsed_w
    content_right_px = (page_w_in - right_m) / page_w_in * parsed_w
    content_w_px = max(1.0, content_right_px - content_left_px)
    content_mid_px = (content_left_px + content_right_px) / 2
    img_h, img_w = pixels.shape[:2]

    paragraphs = [p for p in doc.paragraphs if p.text.strip()]
    used: set[int] = set()
    blocks = [
        b for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") not in {"table", "image", "chart", "figure", "seal"}
        and isinstance(b.get("block_bbox"), list) and len(b["block_bbox"]) == 4
    ]

    for block in blocks:
        para = _match_paragraph(str(block.get("block_content", "")), paragraphs, used)
        if para is None:
            continue
        used.add(id(para._element))
        label = str(block.get("block_label", "text"))
        bbox = [float(v) for v in block["block_bbox"]]
        blk_ocr = _ocr_boxes_in_rect(ocr_items, bbox, pad=5.0)
        is_heading = label in {"doc_title", "paragraph_title", "header", "title"}

        font_pt = _estimate_font_pt(
            blk_ocr, parsed_h, page_h_pt,
            default_pt=14.0 if is_heading else 10.5,
            min_pt=8.0, max_pt=26.0,
        )

        # Horizontal alignment & indents.
        bx0, by0, bx1, by1 = bbox
        blk_w = bx1 - bx0
        blk_mid = (bx0 + bx1) / 2
        has_tabs = "\t" in para.text

        if not has_tabs:
            if blk_w < content_w_px * 0.82 and abs(blk_mid - content_mid_px) <= content_w_px * 0.06:
                para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif blk_w < content_w_px * 0.55 and (content_right_px - bx1) <= content_w_px * 0.07 and (bx0 - content_left_px) >= content_w_px * 0.25:
                para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            else:
                para.alignment = WD_ALIGN_PARAGRAPH.LEFT
                left_shift_in = (bx0 - content_left_px) / parsed_w * page_w_in
                if 0.15 <= left_shift_in <= content_w_in * 0.45:
                    para.paragraph_format.left_indent = Inches(left_shift_in)
                # Detect Chinese first-line indent (首行缩进) in multi-line blocks.
                if len(blk_ocr) >= 2:
                    sorted_lines = sorted(blk_ocr, key=lambda item: item[1][1])
                    first_x0 = sorted_lines[0][1][0]
                    other_x0 = float(np.median([item[1][0] for item in sorted_lines[1:]]))
                    line_h = float(np.median([item[1][3] - item[1][1] for item in sorted_lines]))
                    if line_h > 4 and 1.1 * line_h <= (first_x0 - other_x0) <= 3.5 * line_h:
                        indent_in = (first_x0 - other_x0) / parsed_w * page_w_in
                        para.paragraph_format.first_line_indent = Inches(min(0.65, indent_in))

        # Tighter spacing prevents 1-page documents from overflowing onto page 2.
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(2)
        if len(blk_ocr) >= 2:
            sorted_lines = sorted(blk_ocr, key=lambda item: (item[1][1] + item[1][3]) / 2)
            dy = [
                (sorted_lines[k + 1][1][1] + sorted_lines[k + 1][1][3]) / 2
                - (sorted_lines[k][1][1] + sorted_lines[k][1][3]) / 2
                for k in range(len(sorted_lines) - 1)
            ]
            pos_dy = [d for d in dy if d > 4]
            if pos_dy:
                line_pt = (float(np.median(pos_dy)) / parsed_h) * page_h_pt
                ratio = max(1.02, min(1.6, line_pt / max(8.0, font_pt * 1.15)))
                para.paragraph_format.line_spacing = round(ratio, 2)
        else:
            para.paragraph_format.line_spacing = 1.12

        px0, py0, px1, py1 = _scale_box_to_pixels(bbox, parsed_w, parsed_h, img_w, img_h)
        bg_rgb = _sample_ring_bg(pixels, px0, py0, px1, py1, inset=False)
        ink_rgb = _sample_ink_color(pixels, px0, py0, px1, py1, bg_rgb)
        for run in para.runs:
            _set_run_font(run, DEFAULT_FONT, size_pt=font_pt, bold=True if is_heading else None, color=ink_rgb)

    # Normalize any remaining unmatched runs so typography stays consistent.
    for para in doc.paragraphs:
        if id(para._element) in used:
            continue
        for run in para.runs:
            _set_run_font(run, DEFAULT_FONT)


def _clamp_inline_images(doc: Document) -> None:
    section = doc.sections[0]
    max_w = Inches(max(1.0, section.page_width.inches - section.left_margin.inches - section.right_margin.inches))
    max_h = Inches(max(1.0, section.page_height.inches - section.top_margin.inches - section.bottom_margin.inches - 0.2))
    for shape in doc.inline_shapes:
        if shape.width > max_w and shape.width > 0:
            scale = max_w / shape.width
            shape.width = int(shape.width * scale)
            shape.height = int(shape.height * scale)
        if shape.height > max_h and shape.height > 0:
            scale = max_h / shape.height
            shape.width = int(shape.width * scale)
            shape.height = int(shape.height * scale)


def _apply_vertical_gaps(doc, parsed: dict, banner_fraction: float | None) -> None:
    source_height = parsed.get("height") or 0
    if source_height <= 0:
        return
    blocks = [
        b for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") in {"text", "paragraph_title", "doc_title", "table"}
        and isinstance(b.get("block_bbox"), list) and len(b["block_bbox"]) == 4
    ]
    if not blocks:
        return
    paragraphs = [p for p in doc.paragraphs if p.text.strip()]
    if not paragraphs:
        return
    page_height = doc.sections[0].page_height.inches
    prev = None
    if banner_fraction is not None:
        prev = {"block_label": "header", "block_bbox": [0, 0, 0, banner_fraction * source_height]}

    def find_paragraph(block):
        target = "".join(str(block.get("block_content", "")).split())
        if not target or not paragraphs:
            return None
        matches = [(SequenceMatcher(None, target, "".join(p.text.split())).ratio(), p) for p in paragraphs]
        score, paragraph = max(matches, key=lambda item: item[0])
        return paragraph if score >= 0.68 else None

    for block in blocks:
        if prev is not None:
            gap = (block["block_bbox"][1] - prev["block_bbox"][3]) / source_height * page_height
            if gap >= 0.22:
                desired = Inches(max(0.0, min(0.55, gap - 0.12)))
                if block["block_label"] == "table":
                    before = find_paragraph(prev) if prev["block_label"] in {"text", "paragraph_title", "doc_title"} else None
                    if before is not None:
                        before.paragraph_format.space_after = desired
                elif block["block_label"] in {"text", "paragraph_title", "doc_title"}:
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
        _set_run_font(run, DEFAULT_FONT, size_pt=24.0, bold=True, color=(255, 255, 255))
    _set_table_indent(banner, -int(section.left_margin.inches * 1440))
    doc.element.body.remove(banner._element)
    doc.element.body.insert(0, banner._element)
    parent = title_para._element.getparent()
    if parent is not None:
        parent.remove(title_para._element)


def improve_scan_docx(docx_path: Path, json_path: Path, source: Path, page_index: int,
                      page_size_pt: tuple[float, float] | None = None) -> None:
    """Flowing-mode high-fidelity repair: real merged tables, exact widths, fonts, alignments, colors."""
    if not json_path.is_file():
        return
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    image = _source_image(source, page_index)
    if image.width < 1 or image.height < 1:
        return
    doc = Document(docx_path)
    _configure_default_styles(doc)
    section = doc.sections[0]
    page_w_pt, page_h_pt = _fit_page_pt(source, page_index, image, page_size_pt=page_size_pt)
    section.orientation = WD_ORIENT.LANDSCAPE if page_w_pt > page_h_pt else WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_w_pt)
    section.page_height = Pt(page_h_pt)

    parsed_w = float(parsed.get("width") or 0)
    parsed_h = float(parsed.get("height") or 0)
    blocks = [
        b for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") not in {"header", "footer", "number"}
        and isinstance(b.get("block_bbox"), list) and len(b["block_bbox"]) == 4
    ]
    if blocks and parsed_w > 0 and parsed_h > 0:
        left = min(b["block_bbox"][0] for b in blocks) / parsed_w * section.page_width.inches
        right = (parsed_w - max(b["block_bbox"][2] for b in blocks)) / parsed_w * section.page_width.inches
        top = min(b["block_bbox"][1] for b in blocks) / parsed_h * section.page_height.inches
        bottom = (parsed_h - max(b["block_bbox"][3] for b in blocks)) / parsed_h * section.page_height.inches
        section.left_margin = Inches(max(0.22, min(1.4, left)))
        section.right_margin = Inches(max(0.22, min(1.4, right)))
        section.top_margin = Inches(max(0.18, min(1.4, top)))
        section.bottom_margin = Inches(max(0.18, min(1.4, bottom)))

    pixels = np.asarray(image)
    ocr_items = _ocr_items(parsed)

    _align_all_same_line_pairs(doc, parsed, parsed_w)
    _replace_tables_with_merged(doc, parsed, pixels, ocr_items, parsed_w, parsed_h, page_h_pt)
    _style_paragraphs_from_geometry(doc, parsed, pixels, ocr_items, parsed_w, parsed_h, page_h_pt)
    _clamp_inline_images(doc)

    header = next((b for b in parsed.get("parsing_res_list", []) if b.get("block_label") == "header"), None)
    band = _banner(image)
    _apply_vertical_gaps(doc, parsed, band[1] if band else None)
    if band and header and header.get("block_content"):
        section.top_margin = Inches(0)
        section.header_distance = Inches(0)
        for reference in list(section._sectPr.findall(qn("w:headerReference"))):
            section._sectPr.remove(reference)
        _insert_banner(doc, str(header["block_content"]), band[0], band[1])
    doc.save(docx_path)


# ---------------------------------------------------------------------------
# Mode 2: Exact-Layout Editable Word Builder (build_exact_scan_docx)
# ---------------------------------------------------------------------------

def _anchor_background_image(paragraph, content: bytes, width_pt: float, height_pt: float, doc_pr_id: int) -> None:
    shape = paragraph.add_run().add_picture(io.BytesIO(content), width=Pt(width_pt), height=Pt(height_pt))
    inline = shape._inline
    anchor = OxmlElement("wp:anchor")
    for name, value in {
        "distT": "0", "distB": "0", "distL": "0", "distR": "0",
        "simplePos": "0", "relativeHeight": "1", "behindDoc": "1",
        "locked": "0", "layoutInCell": "1", "allowOverlap": "1",
    }.items():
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
    effect = OxmlElement("wp:effectExtent")
    for attr in ("l", "t", "r", "b"):
        effect.set(attr, "0")
    anchor.append(effect)
    anchor.append(OxmlElement("wp:wrapNone"))
    doc_pr = deepcopy(inline.docPr)
    doc_pr.set("id", str(doc_pr_id))
    doc_pr.set("name", f"PageBackground_{doc_pr_id}")
    anchor.append(doc_pr)
    frame_properties = inline.find(qn("wp:cNvGraphicFramePr"))
    if frame_properties is not None:
        anchor.append(deepcopy(frame_properties))
    anchor.append(deepcopy(inline.graphic))
    inline.getparent().replace(inline, anchor)


def _create_anchored_box(x_pt: float, y_pt: float, w_pt: float, h_pt: float,
                         doc_pr_id: int, z_index: int, name: str):
    """Create a standards-compliant DrawingML wps:wsp anchored container and return (drawing, txbxContent)."""
    x_emu = max(0, int(round(x_pt * EMU_PER_PT)))
    y_emu = max(0, int(round(y_pt * EMU_PER_PT)))
    cx = max(EMU_PER_PT * 6, int(round(w_pt * EMU_PER_PT)))
    cy = max(EMU_PER_PT * 6, int(round(h_pt * EMU_PER_PT)))

    xml = (
        '<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        f'<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
        f'relativeHeight="{z_index}" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        '<wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{x_emu}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{y_emu}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
        '<wp:wrapNone/>'
        f'<wp:docPr id="{doc_pr_id}" name="{name}"/>'
        '<wp:cNvGraphicFramePr/>'
        '<a:graphic>'
        '<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:wsp>'
        '<wps:cNvSpPr txBox="1"/>'
        '<wps:spPr>'
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '<a:noFill/>'
        '<a:ln><a:noFill/></a:ln>'
        '</wps:spPr>'
        '<wps:txbx><w:txbxContent/></wps:txbx>'
        '<wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t" anchorCtr="0">'
        '<a:noAutofit/>'
        '</wps:bodyPr>'
        '</wps:wsp>'
        '</a:graphicData>'
        '</a:graphic>'
        '</wp:anchor>'
        '</w:drawing>'
    )
    drawing = parse_xml(xml)
    txbx_content = drawing.find(".//" + qn("w:txbxContent"))
    return drawing, txbx_content


def _build_text_paragraph_xml(text: str, size_pt: float, bold: bool,
                              color: tuple[int, int, int], align: str = "left") -> OxmlElement:
    p = OxmlElement("w:p")
    p_pr = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "240")
    spacing.set(qn("w:lineRule"), "auto")
    p_pr.append(spacing)
    if align in ("center", "right"):
        jc = OxmlElement("w:jc")
        jc.set(qn("w:val"), align)
        p_pr.append(jc)
    p.append(p_pr)

    r = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    r_fonts = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        r_fonts.set(qn(attr), DEFAULT_FONT)
    r_pr.append(r_fonts)
    if bold:
        r_pr.append(OxmlElement("w:b"))
        r_pr.append(OxmlElement("w:bCs"))
    col = OxmlElement("w:color")
    col.set(qn("w:val"), f"{color[0]:02X}{color[1]:02X}{color[2]:02X}")
    r_pr.append(col)
    half_pts = str(max(13, min(72, int(round(size_pt * 2)))))
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), half_pts)
    sz_cs = OxmlElement("w:szCs")
    sz_cs.set(qn("w:val"), half_pts)
    r_pr.append(sz)
    r_pr.append(sz_cs)
    r.append(r_pr)

    t = OxmlElement("w:t")
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = text
    r.append(t)
    p.append(r)
    return p


def _tiny_trailing_paragraph() -> OxmlElement:
    """OOXML requires a trailing <w:p> after <w:tbl> inside <w:txbxContent>."""
    p = OxmlElement("w:p")
    p_pr = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "20")
    spacing.set(qn("w:lineRule"), "exact")
    p_pr.append(spacing)
    p.append(p_pr)
    return p


def _rect_inside_any(box: list[float], rects: list[list[float]], margin: float = 4.0) -> bool:
    cx = (box[0] + box[2]) / 2
    cy = (box[1] + box[3]) / 2
    for r in rects:
        if (r[0] - margin) <= cx <= (r[2] + margin) and (r[1] - margin) <= cy <= (r[3] + margin):
            return True
    return False


def build_exact_scan_docx(docx_path: Path, json_path: Path, source: Path, page_index: int,
                          page_size_pt: tuple[float, float] | None = None) -> None:
    """Build a visually faithful, editable 1-page Word document at exact original coordinates."""
    if not json_path.is_file():
        return
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    image = _source_image(source, page_index)
    if image.width < 1 or image.height < 1:
        return
    parsed_w = float(parsed.get("width") or image.width)
    parsed_h = float(parsed.get("height") or image.height)
    if parsed_w <= 0 or parsed_h <= 0:
        return

    page_w_pt, page_h_pt = _fit_page_pt(source, page_index, image, page_size_pt=page_size_pt)
    pixels = np.asarray(image, dtype=np.uint8)
    cleaned = pixels.copy()
    img_h, img_w = pixels.shape[:2]
    ocr_items = _ocr_items(parsed)

    # Collect structured tables from parsing_res_list + table_res_list.
    table_blocks = [b for b in parsed.get("parsing_res_list", []) if b.get("block_label") == "table"]
    table_infos = parsed.get("table_res_list", [])
    table_entries: list[tuple[list[float], str, list[list[float]]]] = []
    table_rects: list[list[float]] = []

    for idx in range(max(len(table_blocks), len(table_infos))):
        blk = table_blocks[idx] if idx < len(table_blocks) else None
        info = table_infos[idx] if idx < len(table_infos) else {}
        html = (info.get("pred_html") if isinstance(info, dict) else None) or (blk.get("block_content") if blk else "")
        cell_boxes = info.get("cell_box_list", []) if isinstance(info, dict) else []
        bbox = blk.get("block_bbox") if blk and isinstance(blk.get("block_bbox"), list) and len(blk["block_bbox"]) == 4 else None
        if bbox is None and cell_boxes:
            valid = [b for b in cell_boxes if isinstance(b, list) and len(b) == 4]
            if valid:
                bbox = [min(b[0] for b in valid), min(b[1] for b in valid), max(b[2] for b in valid), max(b[3] for b in valid)]
        if html and "<tr" in html.lower() and bbox is not None:
            table_entries.append(([float(v) for v in bbox], html, cell_boxes))
            table_rects.append([float(v) for v in bbox])

    # Identify heading blocks so we bold them accurately.
    heading_rects = [
        [float(v) for v in b["block_bbox"]]
        for b in parsed.get("parsing_res_list", [])
        if b.get("block_label") in {"doc_title", "paragraph_title", "header", "title"}
        and isinstance(b.get("block_bbox"), list) and len(b["block_bbox"]) == 4
    ]

    # Collect non-table OCR text lines to place as exact-positioned editable textboxes.
    free_lines: list[tuple[str, list[float], tuple[int, int, int], bool]] = []
    for text, box in ocr_items:
        if _rect_inside_any(box, table_rects, margin=3.0):
            continue
        px0, py0, px1, py1 = _scale_box_to_pixels(box, parsed_w, parsed_h, img_w, img_h)
        bg_rgb = _sample_ring_bg(pixels, px0, py0, px1, py1, inset=False)
        ink_rgb = _sample_ink_color(pixels, px0, py0, px1, py1, bg_rgb)
        is_bold = _rect_inside_any(box, heading_rects, margin=4.0)
        free_lines.append((text, box, ink_rgb, is_bold))
        # Clean bitmap text from background using local background RGB (keep graphics/logos intact).
        ex0, ey0 = max(0, px0 - 2), max(0, py0 - 2)
        ex1, ey1 = min(img_w, px1 + 2), min(img_h, py1 + 2)
        cleaned[ey0:ey1, ex0:ex1] = bg_rgb

    # Clean table regions on background so scanned table lines don't ghost behind real editable Word tables.
    for bbox, _html, _cell_boxes in table_entries:
        px0, py0, px1, py1 = _scale_box_to_pixels(bbox, parsed_w, parsed_h, img_w, img_h)
        bg_rgb = _sample_ring_bg(pixels, px0, py0, px1, py1, inset=False)
        ex0, ey0 = max(0, px0 - 3), max(0, py0 - 3)
        ex1, ey1 = min(img_w, px1 + 3), min(img_h, py1 + 3)
        cleaned[ey0:ey1, ex0:ex1] = bg_rgb

    bg_buf = io.BytesIO()
    Image.fromarray(cleaned).save(bg_buf, format="PNG")
    bg_bytes = bg_buf.getvalue()

    doc = Document()
    _configure_default_styles(doc)
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if page_w_pt > page_h_pt else WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_w_pt)
    section.page_height = Pt(page_h_pt)
    section.left_margin = section.right_margin = Pt(0)
    section.top_margin = section.bottom_margin = Pt(0)
    section.header_distance = section.footer_distance = Pt(0)

    anchor_para = doc.add_paragraph()
    anchor_para.paragraph_format.space_before = Pt(0)
    anchor_para.paragraph_format.space_after = Pt(0)
    anchor_para.paragraph_format.line_spacing = Pt(1)

    next_id = 100
    _anchor_background_image(anchor_para, bg_bytes, page_w_pt, page_h_pt, next_id)
    next_id += 1

    # Overlay exact-positioned editable Word tables (with real colspan/rowspan, borders & fills).
    z_index = 251659264
    for t_idx, (bbox, html, cell_boxes) in enumerate(table_entries):
        tx_pt = bbox[0] / parsed_w * page_w_pt
        ty_pt = bbox[1] / parsed_h * page_h_pt
        tw_pt = max(36.0, (bbox[2] - bbox[0]) / parsed_w * page_w_pt)
        th_pt = max(24.0, (bbox[3] - bbox[1]) / parsed_h * page_h_pt)
        tbl = _populate_merged_table(
            doc, html, cell_boxes, bbox, tw_pt / 72.0, page_h_pt,
            parsed_w, parsed_h, pixels, ocr_items, center_table=False, exact_row_height=True,
        )
        if tbl is None:
            continue
        tbl_el = tbl._element
        doc.element.body.remove(tbl_el)
        drawing, txbx = _create_anchored_box(
            tx_pt, ty_pt, min(page_w_pt - tx_pt, tw_pt + 4.0), min(page_h_pt - ty_pt, th_pt + 10.0),
            next_id, z_index, f"TableBox_{t_idx + 1}",
        )
        txbx.append(tbl_el)
        txbx.append(_tiny_trailing_paragraph())
        anchor_para.add_run()._r.append(drawing)
        next_id += 1
        z_index += 10

    # Overlay exact-positioned editable textboxes for every non-table text line.
    for l_idx, (text, box, ink_rgb, is_bold) in enumerate(free_lines):
        bx_pt = box[0] / parsed_w * page_w_pt
        by_pt = box[1] / parsed_h * page_h_pt
        bw_pt = (box[2] - box[0]) / parsed_w * page_w_pt
        bh_pt = (box[3] - box[1]) / parsed_h * page_h_pt
        font_pt = max(6.5, min(32.0, round(bh_pt * 0.72 * 2) / 2))
        # Give slight extra horizontal/vertical room so font metric variance never causes unwanted wrapping.
        box_w_pt = min(page_w_pt - bx_pt, max(bw_pt + 6.0, bw_pt * 1.08))
        box_h_pt = min(page_h_pt - by_pt, max(bh_pt + 3.0, font_pt * 1.35))
        drawing, txbx = _create_anchored_box(
            bx_pt, max(0.0, by_pt - 1.0), box_w_pt, box_h_pt,
            next_id, z_index, f"TextBox_{l_idx + 1}",
        )
        txbx.append(_build_text_paragraph_xml(text, font_pt, is_bold, ink_rgb, align="left"))
        anchor_para.add_run()._r.append(drawing)
        next_id += 1
        z_index += 10

    doc.save(docx_path)
