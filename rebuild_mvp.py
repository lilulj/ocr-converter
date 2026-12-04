"""Small, reviewable PDF/image to editable Word or Excel prototype.

Native PDF pages use pdf2docx. Raster pages use PaddleOCR PP-StructureV3.
The adjacent review JSON flags arithmetic problems instead of silently fixing data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Callable

import fitz
from docx import Document
from docxcompose.composer import Composer
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pdf2docx import Converter
from paddleocr import PPStructureV3

from layout_rebuild import improve_scan_docx

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
Progress = Callable[[int | None, str], None]


def bundled_models() -> Path | None:
    """Use models installed next to the worker, without a network fallback."""
    root = Path(__file__).resolve().parent / "models" / "official_models"
    return root if root.is_dir() else None


def model_options() -> dict[str, str]:
    root = bundled_models()
    if root is None:
        if os.environ.get("OCR_OFFLINE_BUNDLE") == "1":
            raise FileNotFoundError("安装目录缺少 OCR 模型，请重新安装")
        return {}
    names = {
        "layout_detection": "PP-DocLayout_plus-L",
        "region_detection": "PP-DocBlockLayout",
        "doc_orientation_classify": "PP-LCNet_x1_0_doc_ori",
        "doc_unwarping": "UVDoc",
        "text_detection": "PP-OCRv5_server_det",
        "textline_orientation": "PP-LCNet_x1_0_textline_ori",
        "text_recognition": "PP-OCRv5_server_rec",
        "table_classification": "PP-LCNet_x1_0_table_cls",
        "wired_table_structure_recognition": "SLANeXt_wired",
        "wireless_table_structure_recognition": "SLANet_plus",
        "wired_table_cells_detection": "RT-DETR-L_wired_table_cell_det",
        "wireless_table_cells_detection": "RT-DETR-L_wireless_table_cell_det",
        "table_orientation_classify": "PP-LCNet_x1_0_doc_ori",
    }
    missing = [name for name in set(names.values()) if not (root / name / "inference.json").is_file()]
    if missing:
        raise FileNotFoundError("安装目录中的 OCR 模型不完整：" + "、".join(sorted(missing)))
    return {f"{key}_model_dir": str(root / name) for key, name in names.items()}


class NoTablesFoundError(ValueError):
    pass


def classify_pdf_pages(path: Path) -> list[str]:
    """A full-page bitmap takes precedence over a searchable OCR text layer."""
    labels = []
    with fitz.open(path) as pdf:
        for page in pdf:
            page_area = page.rect.get_area()
            largest_image = max(
                (fitz.Rect(item["bbox"]).get_area() / page_area for item in page.get_image_info()),
                default=0,
            )
            readable_chars = len(page.get_text("text").strip())
            labels.append("native" if readable_chars >= 50 and largest_image < 0.6 else "scan")
    return labels


def number(value: str) -> Decimal | None:
    cleaned = value.strip().replace(",", "").replace(" ", "")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def table_warnings(docx_path: Path) -> list[dict]:
    warnings = []
    doc = Document(docx_path)
    for table_index, table in enumerate(doc.tables, start=1):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        for head_index, row in enumerate(rows):
            header = [re.sub(r"\s+", "", cell) for cell in row]
            qty = next((i for i, cell in enumerate(header) if "数量" in cell), None)
            price = next((i for i, cell in enumerate(header) if "单价" in cell), None)
            amount = next((i for i, cell in enumerate(header) if "金额" in cell), None)
            if None in (qty, price, amount):
                continue
            for row_index in range(head_index + 1, len(rows)):
                cells = rows[row_index]
                if "合计" in "".join(cells):
                    continue
                q, p, a = (number(cells[i]) if i < len(cells) else None for i in (qty, price, amount))
                if q is None or p is None or a is None:
                    warnings.append({
                        "table": table_index, "row": row_index + 1,
                        "reason": "数量、单价或金额不符合数字格式", "cells": cells,
                    })
                elif abs(q * p - a) > Decimal("0.01"):
                    warnings.append({
                        "table": table_index, "row": row_index + 1,
                        "reason": f"数量×单价={q * p}，与金额{a}不符", "cells": cells,
                    })
            break
    return warnings


def identifier_warnings(docx_path: Path) -> list[dict]:
    """Flag likely O/0 OCR ambiguity without guessing a replacement."""
    warnings = []
    doc = Document(docx_path)
    pattern = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]+0[A-Za-z0-9]*-\d{2,}")
    for paragraph_index, paragraph in enumerate(doc.paragraphs, start=1):
        for match in pattern.finditer(paragraph.text):
            warnings.append({
                "location": "paragraph", "paragraph": paragraph_index,
                "value": match.group(), "reason": "编号中的字母 O 与数字 0 可能混淆",
            })
    for table_index, table in enumerate(doc.tables, start=1):
        for row_index, row in enumerate(table.rows, start=1):
            for col_index, cell in enumerate(row.cells, start=1):
                for match in pattern.finditer(cell.text):
                    warnings.append({
                        "location": "table", "table": table_index, "row": row_index, "column": col_index,
                        "value": match.group(), "reason": "编号中的字母 O 与数字 0 可能混淆",
                    })
    return warnings


def normalize_header(docx_path: Path) -> None:
    """Put a page-specific OCR title in the body so merging pages does not repeat it."""
    doc = Document(docx_path)
    header = doc.sections[0].header
    titles = [p.text.strip() for p in header.paragraphs if p.text.strip()]
    if not titles:
        return
    existing = "\n".join(p.text for p in doc.paragraphs)
    for title in reversed(titles):
        if title not in existing:
            first = doc.paragraphs[0] if doc.paragraphs else doc.add_paragraph()
            first.insert_paragraph_before(title, style="Heading 1")
    for p in header.paragraphs:
        p.clear()
    doc.save(docx_path)


@lru_cache(maxsize=2)
def paddle_pipeline(preprocess: bool) -> PPStructureV3:
    return PPStructureV3(
        use_doc_orientation_classify=preprocess,
        use_doc_unwarping=preprocess,
        use_formula_recognition=False,
        use_chart_recognition=False,
        use_seal_recognition=False,
        device="cpu",
        **model_options(),
    )


def paddle_pages(source: Path, workdir: Path, preprocess: bool,
                 progress: Progress | None = None, start: int = 5, span: int = 80,
                 total_pages: int = 1) -> list[Path]:
    if progress:
        progress(None, "正在加载 OCR 模型…")
    pipeline = paddle_pipeline(preprocess)
    pages = []
    for index, result in enumerate(pipeline.predict(input=str(source)), start=1):
        target = workdir / f"page_{index:03d}"
        target.mkdir(parents=True)
        result.save_to_word(save_path=str(target))
        result.save_to_json(save_path=str(target / "parse.json"))
        files = [path for path in target.rglob("*.docx") if path.is_file()]
        if len(files) != 1:
            raise RuntimeError(f"Expected one DOCX for page {index}, found {len(files)}")
        normalize_header(files[0])
        improve_scan_docx(files[0], target / "parse.json", source, index - 1)
        pages.append(files[0])
        if progress:
            progress(start + round(span * index / total_pages), f"已识别 {index}/{total_pages} 页")
    if not pages:
        raise RuntimeError("No pages were parsed")
    return pages


def pdf2docx_pages(source: Path, workdir: Path, page_index: int | None = None) -> list[Path]:
    output = workdir / "native.docx"
    converter = Converter(str(source))
    try:
        if page_index is None:
            converter.convert(str(output))
        else:
            converter.convert(str(output), pages=[page_index])
    finally:
        converter.close()
    return [output]


def compose(pages: list[Path], output: Path) -> None:
    if len(pages) == 1:
        shutil.copyfile(pages[0], output)
        return
    master = Document(pages[0])
    composer = Composer(master)
    for page in pages[1:]:
        composer.doc.add_page_break()
        composer.append(Document(page), remove_property_fields=False)
    composer.save(output)


def spreadsheet_value(text: str, heading: str) -> tuple[str | float, str | None]:
    """Keep identifiers as text; type actual quantities and amounts as numbers."""
    value = text.strip()
    numeric = number(value)
    if numeric is None:
        return value, None
    if any(word in heading for word in ("编号", "编码", "账号", "电话", "条码")):
        return value, None
    integer_part = value.lstrip("+-").split(".", 1)[0].replace(",", "")
    if len(integer_part) > 1 and integer_part.startswith("0"):
        return value, None
    format_code = "0.00" if "." in value and len(value.rsplit(".", 1)[-1]) == 2 else None
    return float(numeric), format_code


def export_tables_to_excel(docx_path: Path, output: Path, warnings: list[dict], text_warnings: list[dict]) -> int:
    doc = Document(docx_path)
    selected = []
    for table_index, table in enumerate(doc.tables, start=1):
        cells = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        # One- and two-row layout tables in PDF conversions are rarely data grids.
        if len(cells) >= 3 and max(map(len, cells)) >= 2 and sum(bool(c) for row in cells for c in row) >= 4:
            selected.append((table_index, cells))
    if not selected:
        raise NoTablesFoundError("没有找到可提取的表格")

    wb = Workbook()
    wb.remove(wb.active)
    edge = Side(style="thin", color="A8B5C2")
    header_fill = PatternFill("solid", fgColor="E6EEF7")
    title_fill = PatternFill("solid", fgColor="1B395B")
    issue_fill = PatternFill("solid", fgColor="FFF0C2")

    for ordinal, (table_index, rows) in enumerate(selected, start=1):
        ws = wb.create_sheet(f"表格{ordinal}")
        title_row = len(rows[0]) > 1 and bool(rows[0][0]) and all(not item for item in rows[0][1:])
        header_row = 2 if title_row else 1
        headings = rows[header_row - 1] if len(rows) >= header_row else []
        issues = {item["row"]: item for item in warnings if item["table"] == table_index}
        id_issues = {(item["row"], item["column"]): item for item in text_warnings if item["location"] == "table" and item["table"] == table_index}
        max_cols = max(len(row) for row in rows)
        for row_num, row in enumerate(rows, start=1):
            for col_num in range(1, max_cols + 1):
                text = row[col_num - 1] if col_num <= len(row) else ""
                heading = headings[col_num - 1] if col_num <= len(headings) else ""
                if row_num <= header_row:
                    value, number_format = text, None
                else:
                    value, number_format = spreadsheet_value(text, heading)
                cell = ws.cell(row_num, col_num, value)
                if number_format:
                    cell.number_format = number_format
                cell.alignment = Alignment(vertical="center", horizontal="right" if isinstance(value, float) else "left", wrap_text=True)
                cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
                cell.font = Font(name="Microsoft YaHei", size=10, color="263443", bold=row_num <= header_row)
                if row_num == header_row:
                    cell.fill = header_fill
                if row_num in issues:
                    cell.fill = issue_fill
                if (row_num, col_num) in id_issues:
                    cell.fill = issue_fill
                    cell.comment = Comment(id_issues[(row_num, col_num)]["reason"], "核对提示")
            ws.row_dimensions[row_num].height = 25 if row_num <= header_row else 23

        if title_row:
            ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_cols)
            title_cell = ws.cell(1, 1)
            title_issue = (1, 1) in id_issues
            title_cell.fill = issue_fill if title_issue else title_fill
            title_cell.font = Font(name="Microsoft YaHei", size=13, bold=True, color="263443" if title_issue else "FFFFFF")
            title_cell.alignment = Alignment(vertical="center")
            ws.row_dimensions[1].height = 34

        for col_num in range(1, max_cols + 1):
            texts = [row[col_num - 1] for row in rows if col_num <= len(row)]
            visual_width = max((sum(2 if ord(char) > 127 else 1 for char in text) for text in texts), default=8)
            ws.column_dimensions[get_column_letter(col_num)].width = min(34, max(12, visual_width + 4))
        for row_num, issue in issues.items():
            ws.cell(row_num, 1).comment = Comment(issue["reason"], "核对提示")
        ws.freeze_panes = f"A{header_row + 1}"
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(max_cols)}{len(rows)}"
        ws.sheet_view.showGridLines = False
        ws.print_options.horizontalCentered = True
        ws.page_setup.fitToWidth = 1

    output.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)
    return len(selected)


def convert(source: Path, output: Path, progress: Progress | None = None) -> dict:
    if progress:
        progress(None, "正在检查文件…")
    if source.suffix.lower() == ".pdf":
        labels = classify_pdf_pages(source)
    elif source.suffix.lower() in IMAGE_EXTENSIONS:
        labels = ["scan"]
    else:
        raise ValueError("Supported files: PDF, PNG, JPG, TIFF, BMP, WEBP")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-rebuild-") as tmp:
        workdir = Path(tmp)
        attempts = []
        if all(label == "native" for label in labels):
            if progress:
                progress(None, "正在还原原生 PDF 排版…")
            pages = pdf2docx_pages(source, workdir)
            engine = "pdf2docx"
        elif all(label == "scan" for label in labels):
            pages = paddle_pages(source, workdir / "paddle_default", preprocess=False,
                                 progress=progress, start=5, span=65, total_pages=len(labels))
            warnings = [warning for page in pages for warning in table_warnings(page)]
            attempts.append({"preprocess": False, "table_warnings": len(warnings)})
            if warnings:
                if progress:
                    progress(70, "发现可能的数字错误，正在纠偏复核…")
                retry = paddle_pages(source, workdir / "paddle_preprocessed", preprocess=True,
                                     progress=progress, start=70, span=15, total_pages=len(labels))
                retry_warnings = [warning for page in retry for warning in table_warnings(page)]
                attempts.append({"preprocess": True, "table_warnings": len(retry_warnings)})
                if len(retry_warnings) < len(warnings):
                    pages = retry
            engine = "PaddleOCR PP-StructureV3"
        else:
            pages = []
            with fitz.open(source) as pdf:
                for index, label in enumerate(labels):
                    if progress:
                        progress(None, f"正在处理第 {index + 1}/{len(labels)} 页…")
                    page_dir = workdir / f"page_{index + 1:03d}"
                    page_dir.mkdir()
                    one_pdf = page_dir / "source.pdf"
                    subset = fitz.open()
                    subset.insert_pdf(pdf, from_page=index, to_page=index)
                    subset.save(one_pdf)
                    subset.close()
                    if label == "native":
                        pages += pdf2docx_pages(one_pdf, page_dir)
                    else:
                        pages += paddle_pages(one_pdf, page_dir / "paddle", preprocess=False)
                    if progress:
                        progress(5 + round(80 * (index + 1) / len(labels)),
                                 f"已处理 {index + 1}/{len(labels)} 页")
            engine = "mixed: pdf2docx + PaddleOCR"

        if progress:
            progress(90, "正在生成可编辑的 Word…")
        compose(pages, output)

    if progress:
        progress(95, "正在核对数字与编号…")
    warnings = table_warnings(output)
    text_warnings = identifier_warnings(output) if "scan" in labels else []
    summary = {
        "source": str(source.resolve()),
        "word": str(output.resolve()),
        "page_routes": labels,
        "engine": engine,
        "editable": True,
        "needs_review": bool(warnings or text_warnings),
        "table_warnings": warnings,
        "text_warnings": text_warnings,
        "attempts": attempts,
        "note": "Arithmetic checks cover recognizable quantity/unit-price/amount tables only; text and visual fidelity still need review.",
    }
    output.with_suffix(".review.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if progress:
        progress(100, "转换完成")
    return summary


def convert_to_excel(source: Path, output: Path, progress: Progress | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="ocr-excel-") as tmp:
        word_path = Path(tmp) / "intermediate.docx"
        def word_progress(value: int | None, label: str) -> None:
            if progress:
                progress(None if value is None else round(value * 0.85), label)
        word_summary = convert(source, word_path, word_progress)
        warnings = word_summary["table_warnings"]
        text_warnings = word_summary["text_warnings"]
        if progress:
            progress(90, "正在生成可编辑的 Excel…")
        table_count = export_tables_to_excel(word_path, output, warnings, text_warnings)
    summary = {
        "source": str(source.resolve()),
        "excel": str(output.resolve()),
        "page_routes": word_summary["page_routes"],
        "engine": word_summary["engine"],
        "table_count": table_count,
        "needs_review": bool(warnings or text_warnings),
        "table_warnings": warnings,
        "text_warnings": text_warnings,
        "note": "Only recognizable arithmetic tables are checked; ambiguous text and identifiers need manual review.",
    }
    output.with_suffix(".review.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if progress:
        progress(100, "转换完成")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert PDF or image to editable Word or Excel")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error("Input file does not exist")
    extension = args.output.suffix.lower()
    if extension == ".docx":
        result = convert(args.input, args.output)
    elif extension == ".xlsx":
        result = convert_to_excel(args.input, args.output)
    else:
        parser.error("Output must be a .docx or .xlsx file")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
