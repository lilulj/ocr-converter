"""Small, reviewable PDF/image to editable Word or Excel prototype.

Native PDF pages use pdf2docx. Raster pages use PaddleOCR PP-StructureV3 with
either exact-layout (default for Word) or flowing-layout reconstruction.
Supports GPU auto-detection, optimized CPU threading, lightweight PaddleOCR for
text/PPT tasks, and multi-process parallel page OCR for multi-page scans.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Callable

import fitz
from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.oxml.ns import qn
from docx.table import Table
from docxcompose.composer import Composer
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pdf2docx import Converter
from PIL import Image, ImageOps

from layout_rebuild import build_exact_scan_docx, improve_scan_docx

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
LAYOUT_MODES = {"exact", "flow"}
MAX_OCR_IMAGE_EDGE = 2200
Progress = Callable[[int | None, str], None]


def bundled_models() -> Path | None:
    """Use models installed next to the worker, without a network fallback."""
    root = (Path(os.environ["OCR_DEV_MODELS"]) if os.environ.get("OCR_DEV_MODELS")
            else Path(__file__).resolve().parent / "models" / "official_models")
    return root if root.is_dir() else None


def preferred_device() -> str:
    """Use GPU automatically if a CUDA-enabled Paddle build and GPU are present; otherwise CPU."""
    try:
        import paddle
        if paddle.is_compiled_with_cuda() and paddle.device.cuda.device_count() > 0:
            return "gpu:0"
    except Exception:
        pass
    return "cpu"


def optimal_cpu_threads(workers: int = 1) -> int:
    cores = os.cpu_count() or 1
    if workers <= 1:
        return max(1, min(12, cores))
    return max(1, min(6, cores // max(1, workers)))


def _available_memory_bytes() -> int:
    """Use OS memory information without introducing another runtime dependency."""
    try:
        if os.name == "nt":
            import ctypes
            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in
                    ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return status.available
        else:
            return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        pass
    return 0


def parallel_worker_count(page_count: int, heavy_structure: bool = True) -> int:
    """Pick safe worker parallelism for multi-page CPU OCR (1 worker on GPU or single page)."""
    if page_count <= 1 or preferred_device() != "cpu":
        return 1
    cores = os.cpu_count() or 4
    available = _available_memory_bytes()
    reserve = 1536 * 1024**2
    per_worker = (3584 if heavy_structure else 1280) * 1024**2
    memory_limit = max(1, (available - reserve) // per_worker)
    if heavy_structure:
        if cores >= 12:
            return min(page_count, 3, memory_limit)
        if cores >= 8:
            return min(page_count, 2, memory_limit)
        return 1
    if cores >= 12:
        return min(page_count, 4, memory_limit)
    if cores >= 6:
        return min(page_count, 2, memory_limit)
    return 1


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


def lightweight_ocr_options() -> dict[str, str]:
    root = bundled_models()
    if root is None:
        if os.environ.get("OCR_OFFLINE_BUNDLE") == "1":
            raise FileNotFoundError("安装目录缺少 OCR 模型，请重新安装")
        return {}
    det_dir = root / "PP-OCRv5_server_det"
    rec_dir = root / "PP-OCRv5_server_rec"
    missing = [d.name for d in (det_dir, rec_dir) if not (d / "inference.json").is_file()]
    if missing:
        raise FileNotFoundError("安装目录中的 OCR 模型不完整：" + "、".join(missing))
    return {
        "text_detection_model_name": "PP-OCRv5_server_det",
        "text_detection_model_dir": str(det_dir),
        "text_recognition_model_name": "PP-OCRv5_server_rec",
        "text_recognition_model_dir": str(rec_dir),
    }


class NoTablesFoundError(ValueError):
    pass


def classify_pdf_pages(path: Path) -> list[str]:
    """Route native PDF pages (including cover pages & chart pages) to pdf2docx; full-page scans to OCR."""
    labels = []
    with fitz.open(path) as pdf:
        if pdf.needs_pass:
            raise ValueError(f"{path.name} 已加密，请先解除密码保护。")
        if pdf.page_count == 0:
            raise ValueError(f"{path.name} 没有可处理的页面。")
        for page in pdf:
            page_area = page.rect.get_area()
            if page_area > 0:
                largest_image = max(
                    (fitz.Rect(item["bbox"]).get_area() / page_area for item in page.get_image_info()),
                    default=0.0,
                )
            else:
                largest_image = 0.0
            readable_chars = len(page.get_text("text").strip())
            if largest_image >= 0.85:
                labels.append("scan")
            elif readable_chars >= 15 or (readable_chars > 0 and largest_image < 0.35):
                labels.append("native")
            else:
                labels.append("scan")
    return labels


def _prepare_image_frames(source: Path, workdir: Path) -> list[tuple[Path, tuple[float, float]]]:
    """Normalize EXIF orientation, flatten alpha/CMYK, cap excessive resolution, and split multi-frame images."""
    frames_dir = workdir / "normalized_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[tuple[Path, tuple[float, float]]] = []
    with Image.open(source) as image:
        total = max(1, int(getattr(image, "n_frames", 1)))
        for index in range(total):
            image.seek(index)
            frame = ImageOps.exif_transpose(image)
            if frame.mode == "RGBA" or "transparency" in frame.info:
                rgba = frame.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = frame.convert("RGB")
            if rgb.width < 1 or rgb.height < 1:
                continue
            page_pt = (595.0, 595.0 * rgb.height / rgb.width)
            longest = max(rgb.width, rgb.height)
            if longest > MAX_OCR_IMAGE_EDGE:
                scale = MAX_OCR_IMAGE_EDGE / longest
                rgb = rgb.resize(
                    (max(1, int(round(rgb.width * scale))), max(1, int(round(rgb.height * scale)))),
                    Image.Resampling.LANCZOS,
                )
            target = frames_dir / f"frame_{index + 1:04d}.png"
            rgb.save(target, format="PNG")
            outputs.append((target, page_pt))
    if not outputs:
        raise ValueError("图片内容无效，无法解析。")
    return outputs


def _render_pdf_scan_pages(source: Path, page_indices: list[int], workdir: Path) -> list[tuple[Path, tuple[float, float]]]:
    """Render selected PDF pages to crisp 150-DPI PNGs (capped at MAX_OCR_IMAGE_EDGE) for fast OCR."""
    frames_dir = workdir / "pdf_scan_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[tuple[Path, tuple[float, float]]] = []
    with fitz.open(source) as pdf:
        for idx in page_indices:
            page = pdf[idx]
            page_pt = (float(page.rect.width), float(page.rect.height))
            longest = max(1.0, page.rect.width, page.rect.height)
            scale = min(150.0 / 72.0, MAX_OCR_IMAGE_EDGE / longest)
            target = frames_dir / f"pdf_page_{idx + 1:04d}.png"
            page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(target)
            outputs.append((target, page_pt))
    return outputs


def number(value: str) -> Decimal | None:
    cleaned = value.strip().replace(",", "").replace("，", "").replace(" ", "")
    cleaned = re.sub(r"^[¥￥$€£]+", "", cleaned)
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _extract_table_rows(table) -> list[list[str]]:
    """Extract cell text while blanking duplicate horizontally merged cells (shared _tc)."""
    rows: list[list[str]] = []
    for row in table.rows:
        seen_tc: set[int] = set()
        values: list[str] = []
        for cell in row.cells:
            tc_id = id(cell._tc)
            if tc_id in seen_tc:
                values.append("")
            else:
                seen_tc.add(tc_id)
                values.append(cell.text.strip())
        rows.append(values)
    return rows


def _iter_all_tables(doc: Document) -> list:
    """Include both body tables and tables placed inside exact-layout DrawingML textboxes."""
    tables = list(doc.tables)
    seen = {id(t._tbl) for t in tables}
    for tbl_el in doc.element.body.iter(qn("w:tbl")):
        if id(tbl_el) not in seen:
            seen.add(id(tbl_el))
            tables.append(Table(tbl_el, doc))
    return tables


def _iter_all_paragraph_texts(doc: Document) -> list[str]:
    """Include both body paragraphs and standalone paragraphs inside exact-layout textboxes."""
    texts = [p.text for p in doc.paragraphs if p.text.strip()]
    for txbx in doc.element.body.iter(qn("w:txbxContent")):
        for child in txbx:
            if child.tag == qn("w:p"):
                text = "".join(t.text or "" for t in child.iter(qn("w:t"))).strip()
                if text:
                    texts.append(text)
    return texts


def table_warnings(docx_path: Path) -> list[dict]:
    warnings = []
    doc = Document(docx_path)
    for table_index, table in enumerate(_iter_all_tables(doc), start=1):
        rows = _extract_table_rows(table)
        for head_index, row in enumerate(rows):
            header = [re.sub(r"\s+", "", cell) for cell in row]
            qty = next((i for i, cell in enumerate(header) if "数量" in cell), None)
            price = next((i for i, cell in enumerate(header) if "单价" in cell), None)
            amount = next((i for i, cell in enumerate(header) if "金额" in cell), None)
            if None in (qty, price, amount):
                continue
            for row_index in range(head_index + 1, len(rows)):
                cells = rows[row_index]
                joined = "".join(cells)
                if not joined or any(word in joined for word in ("合计", "总计", "小计")):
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
    for paragraph_index, text in enumerate(_iter_all_paragraph_texts(doc), start=1):
        for match in pattern.finditer(text):
            warnings.append({
                "location": "paragraph", "paragraph": paragraph_index,
                "value": match.group(), "reason": "编号中的字母 O 与数字 0 可能混淆",
            })
    for table_index, table in enumerate(_iter_all_tables(doc), start=1):
        for row_index, row in enumerate(table.rows, start=1):
            seen_tc: set[int] = set()
            for col_index, cell in enumerate(row.cells, start=1):
                if id(cell._tc) in seen_tc:
                    continue
                seen_tc.add(id(cell._tc))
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
    heading_style = "Heading 1" if "Heading 1" in doc.styles else None
    for title in reversed(titles):
        if title not in existing:
            first = doc.paragraphs[0] if doc.paragraphs else doc.add_paragraph()
            first.insert_paragraph_before(title, style=heading_style)
    for p in header.paragraphs:
        p.clear()
    doc.save(docx_path)


@lru_cache(maxsize=4)
def paddle_pipeline(preprocess: bool, cpu_threads: int = 0):
    from paddleocr import PPStructureV3

    threads = cpu_threads if cpu_threads > 0 else optimal_cpu_threads(1)
    device = preferred_device()
    return PPStructureV3(
        use_doc_orientation_classify=preprocess,
        use_doc_unwarping=preprocess,
        use_textline_orientation=preprocess,
        use_region_detection=preprocess,
        use_formula_recognition=False,
        use_chart_recognition=False,
        use_seal_recognition=False,
        text_det_limit_side_len=1280,
        text_det_limit_type="max",
        text_recognition_batch_size=16,
        cpu_threads=threads,
        enable_mkldnn=(device == "cpu"),
        mkldnn_cache_capacity=20,
        device=device,
        **model_options(),
    )


@lru_cache(maxsize=2)
def lightweight_ocr_pipeline(cpu_threads: int = 0):
    """Fast 2-model OCR pipeline (det + rec only) for TXT, searchable PDF, and PPT."""
    from paddleocr import PaddleOCR

    threads = cpu_threads if cpu_threads > 0 else optimal_cpu_threads(1)
    device = preferred_device()
    return PaddleOCR(
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_det_limit_side_len=1280,
        text_det_limit_type="max",
        text_recognition_batch_size=16,
        cpu_threads=threads,
        enable_mkldnn=(device == "cpu"),
        mkldnn_cache_capacity=20,
        device=device,
        **lightweight_ocr_options(),
    )


def _process_single_scan_image(image_path: Path, target_dir: Path, preprocess: bool,
                               layout_mode: str, page_size_pt: tuple[float, float] | None,
                               cpu_threads: int) -> Path:
    """Process one rendered page image into a single-page DOCX (top-level for multiprocessing)."""
    target_dir.mkdir(parents=True, exist_ok=True)
    pipeline = paddle_pipeline(preprocess, cpu_threads)
    result = next(iter(pipeline.predict(input=str(image_path))), None)
    if result is None:
        raise RuntimeError(f"Page OCR produced no result: {image_path.name}")
    json_path = target_dir / "parse.json"
    result.save_to_json(save_path=str(json_path))

    if layout_mode == "exact":
        out_docx = target_dir / "page.docx"
        try:
            build_exact_scan_docx(out_docx, json_path, image_path, 0, page_size_pt=page_size_pt)
            if out_docx.is_file():
                return out_docx
            raise RuntimeError("原版精排没有生成文档")
        except Exception as exc:
            out_docx.unlink(missing_ok=True)
            (target_dir / "layout-warning.json").write_text(
                json.dumps({"reason": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), encoding="utf-8")

    # Flow mode (or exact fallback): export PaddleOCR DOCX and apply full layout repair.
    result.save_to_word(save_path=str(target_dir))
    files = [path for path in target_dir.rglob("*.docx") if path.is_file()]
    if len(files) != 1:
        raise RuntimeError(f"Expected one DOCX for {image_path.name}, found {len(files)}")
    normalize_header(files[0])
    try:
        improve_scan_docx(files[0], json_path, image_path, 0, page_size_pt=page_size_pt)
    except Exception:
        pass
    return files[0]


def _worker_init(app_dir: str, threads: int) -> None:
    """Configure thread limits inside spawned worker processes so workers do not oversubscribe CPU."""
    import sys
    if app_dir and app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    os.environ["OMP_NUM_THREADS"] = str(threads)
    os.environ["MKL_NUM_THREADS"] = str(threads)


def _run_scan_frames(frames: list[tuple[Path, tuple[float, float]]], workdir: Path, preprocess: bool,
                     layout_mode: str, progress: Progress | None, start: int, span: int) -> list[Path]:
    total = len(frames)
    if total == 0:
        raise RuntimeError("No pages were parsed")

    workers = parallel_worker_count(total, heavy_structure=True)
    if workers <= 1:
        if progress:
            progress(None, "正在加载 OCR 模型…" if total == 1 else f"正在识别（共 {total} 页）…")
        threads = optimal_cpu_threads(1)
        pages: list[Path] = []
        for idx, (img_path, page_pt) in enumerate(frames, start=1):
            out = _process_single_scan_image(
                img_path, workdir / f"page_{idx:04d}", preprocess, layout_mode, page_pt, threads,
            )
            pages.append(out)
            if progress:
                progress(start + round(span * idx / total), f"已识别 {idx}/{total} 页")
        return pages

    threads = optimal_cpu_threads(workers)
    if progress:
        progress(start, f"正在并行识别（{workers} 路并行，共 {total} 页）…")
    app_dir = str(Path(__file__).resolve().parent)
    results: dict[int, Path] = {}
    done = 0
    with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(app_dir, threads)) as pool:
        future_map = {
            pool.submit(
                _process_single_scan_image,
                img_path, workdir / f"page_{idx + 1:04d}", preprocess, layout_mode, page_pt, threads,
            ): idx
            for idx, (img_path, page_pt) in enumerate(frames)
        }
        for future in as_completed(future_map):
            idx = future_map[future]
            results[idx] = future.result()
            done += 1
            if progress:
                progress(start + round(span * done / total), f"已识别 {done}/{total} 页")
    return [results[i] for i in range(total)]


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


def _copy_section_geometry(src_section, dst_section) -> None:
    dst_section.orientation = src_section.orientation
    dst_section.page_width = src_section.page_width
    dst_section.page_height = src_section.page_height
    dst_section.left_margin = src_section.left_margin
    dst_section.right_margin = src_section.right_margin
    dst_section.top_margin = src_section.top_margin
    dst_section.bottom_margin = src_section.bottom_margin
    dst_section.header_distance = src_section.header_distance
    dst_section.footer_distance = src_section.footer_distance


def _dedupe_doc_pr_ids(doc: Document) -> None:
    """Guarantee globally unique wp:docPr/@id values across merged multi-page documents."""
    next_id = 1
    for doc_pr in doc.element.body.iter(qn("wp:docPr")):
        doc_pr.set("id", str(next_id))
        next_id += 1


def compose(pages: list[Path], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-docx-out-", dir=output.parent) as temp:
        pending = Path(temp) / output.name
        if len(pages) == 1:
            shutil.copyfile(pages[0], pending)
        else:
            master = Document(pages[0])
            composer = Composer(master)
            for page in pages[1:]:
                sub = Document(page)
                new_section = composer.doc.add_section(WD_SECTION_START.NEW_PAGE)
                if sub.sections:
                    _copy_section_geometry(sub.sections[0], new_section)
                composer.append(sub, remove_property_fields=False)
            _dedupe_doc_pr_ids(composer.doc)
            composer.save(pending)
        os.replace(pending, output)


def spreadsheet_value(text: str, heading: str) -> tuple[str | float, str | None]:
    """Keep identifiers as text; type actual quantities and amounts as numbers."""
    value = text.strip()
    numeric = number(value)
    if numeric is None:
        return value, None
    if any(word in heading for word in ("编号", "编码", "账号", "电话", "条码", "手机", "身份证", "邮编")):
        return value, None
    if re.search(r"\b(id|code|account|phone|telephone|barcode|postcode|zip)\b", heading, re.I):
        return value, None
    if len(numeric.as_tuple().digits) > 15:
        # Excel numeric cells cannot represent more than 15 significant decimal digits.
        return value, None
    cleaned = re.sub(r"^[¥￥$€£]+", "", value.replace(" ", ""))
    integer_part = cleaned.lstrip("+-").split(".", 1)[0].replace(",", "").replace("，", "")
    if len(integer_part) > 1 and integer_part.startswith("0"):
        return value, None
    format_code = "0.00" if "." in cleaned and len(cleaned.rsplit(".", 1)[-1]) == 2 else None
    return float(numeric), format_code


def _visual_line_width(text: str) -> int:
    lines = text.splitlines() or [""]
    return max(sum(2 if ord(ch) > 127 else 1 for ch in line) for line in lines)


def _append_comment(cell, reason: str) -> None:
    if cell.comment and cell.comment.text:
        if reason not in cell.comment.text:
            cell.comment = Comment(cell.comment.text + "\n" + reason, "核对提示")
    else:
        cell.comment = Comment(reason, "核对提示")


def export_tables_to_excel(docx_path: Path, output: Path, warnings: list[dict], text_warnings: list[dict]) -> int:
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output.name}")
    doc = Document(docx_path)
    all_tables = []
    for table_index, table in enumerate(_iter_all_tables(doc), start=1):
        cells = _extract_table_rows(table)
        if not cells:
            continue
        max_cols = max((len(row) for row in cells), default=0)
        non_empty = sum(bool(c) for row in cells for c in row)
        all_tables.append((table_index, cells, max_cols, non_empty))

    selected = [(idx, cells) for idx, cells, cols, filled in all_tables if len(cells) >= 3 and cols >= 2 and filled >= 4]
    if not selected:
        selected = [(idx, cells) for idx, cells, cols, filled in all_tables if len(cells) >= 2 and cols >= 2 and filled >= 3]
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
        title_row = len(rows) >= 2 and len(rows[0]) > 1 and bool(rows[0][0]) and all(not item for item in rows[0][1:])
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
                if isinstance(value, str):
                    cell.data_type = "s"  # OCR content is data, including text beginning with '='.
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
                    _append_comment(cell, id_issues[(row_num, col_num)]["reason"])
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
            texts = [row[col_num - 1] for idx, row in enumerate(rows, start=1)
                     if col_num <= len(row) and not (title_row and idx == 1)]
            visual_width = max((_visual_line_width(text) for text in texts), default=8)
            ws.column_dimensions[get_column_letter(col_num)].width = min(38, max(12, visual_width + 4))
        for row_num, issue in issues.items():
            _append_comment(ws.cell(row_num, 1), issue["reason"])
        ws.freeze_panes = f"A{header_row + 1}"
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(max_cols)}{len(rows)}"
        ws.sheet_view.showGridLines = False
        ws.print_options.horizontalCentered = True
        ws.page_setup.fitToWidth = 1

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-xlsx-out-", dir=output.parent) as temp:
        pending = Path(temp) / output.name
        wb.save(pending)
        os.replace(pending, output)
    return len(selected)


def convert(source: Path, output: Path, progress: Progress | None = None,
            layout_mode: str = "exact") -> dict:
    if output.exists():
        raise FileExistsError(f"输出位置已存在：{output.name}")
    started = time.perf_counter()
    if layout_mode not in LAYOUT_MODES:
        layout_mode = "exact"
    if progress:
        progress(None, "正在检查文件…")
    suffix = source.suffix.lower()
    is_pdf = suffix == ".pdf"
    if not is_pdf and suffix not in IMAGE_EXTENSIONS:
        raise ValueError("Supported files: PDF, PNG, JPG, TIFF, BMP, WEBP")

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-rebuild-") as tmp:
        workdir = Path(tmp)
        scan_frames: list[tuple[Path, tuple[float, float]]] = []
        if is_pdf:
            labels = classify_pdf_pages(source)
        else:
            scan_frames = _prepare_image_frames(source, workdir)
            labels = ["scan"] * len(scan_frames)

        attempts = []
        if all(label == "native" for label in labels):
            if progress:
                progress(None, "正在还原原生 PDF 排版…")
            pages = pdf2docx_pages(source, workdir)
            engine = "pdf2docx"
        elif all(label == "scan" for label in labels):
            if is_pdf:
                if progress:
                    progress(3, f"正在渲染 {len(labels)} 页扫描件…")
                scan_frames = _render_pdf_scan_pages(source, list(range(len(labels))), workdir)
            pages = _run_scan_frames(
                scan_frames, workdir / "paddle_default", preprocess=False,
                layout_mode=layout_mode, progress=progress, start=5, span=65,
            )
            # Only retry the specific pages that had arithmetic warnings instead of re-running the whole PDF!
            warn_indices = [i for i, page in enumerate(pages) if table_warnings(page)]
            total_warns = sum(len(table_warnings(pages[i])) for i in warn_indices)
            attempts.append({"preprocess": False, "table_warnings": total_warns})
            if warn_indices:
                if progress:
                    progress(70, f"发现 {len(warn_indices)} 页可能存在数字异常，正在纠偏复核…")
                retry_frames = [scan_frames[i] for i in warn_indices]
                retry_pages = _run_scan_frames(
                    retry_frames, workdir / "paddle_preprocessed", preprocess=True,
                    layout_mode=layout_mode, progress=progress, start=70, span=15,
                )
                improved_warns = 0
                for idx, retry_page in zip(warn_indices, retry_pages):
                    rw = len(table_warnings(retry_page))
                    ow = len(table_warnings(pages[idx]))
                    if rw < ow:
                        pages[idx] = retry_page
                        improved_warns += rw
                    else:
                        improved_warns += ow
                attempts.append({"preprocess": True, "table_warnings": improved_warns})
            engine = f"PaddleOCR PP-StructureV3 ({layout_mode})"
        else:
            # Mixed PDF: process native pages with pdf2docx, batch all scan pages in parallel!
            page_map: dict[int, Path] = {}
            native_indices = [i for i, lbl in enumerate(labels) if lbl == "native"]
            scan_indices = [i for i, lbl in enumerate(labels) if lbl == "scan"]

            with fitz.open(source) as pdf:
                for pos, idx in enumerate(native_indices, start=1):
                    page_dir = workdir / f"native_{idx + 1:04d}"
                    page_dir.mkdir()
                    one_pdf = page_dir / "source.pdf"
                    with fitz.open() as subset:
                        subset.insert_pdf(pdf, from_page=idx, to_page=idx)
                        subset.save(one_pdf)
                    page_map[idx] = pdf2docx_pages(one_pdf, page_dir)[0]
                    if progress:
                        progress(5 + round(20 * pos / max(1, len(native_indices))),
                                 f"已还原原生页 {pos}/{len(native_indices)}")

            if scan_indices:
                scan_frames = _render_pdf_scan_pages(source, scan_indices, workdir)
                scan_pages = _run_scan_frames(
                    scan_frames, workdir / "mixed_scan", preprocess=False,
                    layout_mode=layout_mode, progress=progress, start=25, span=60,
                )
                for idx, page_path in zip(scan_indices, scan_pages):
                    page_map[idx] = page_path

            pages = [page_map[i] for i in range(len(labels))]
            engine = f"mixed: pdf2docx + PaddleOCR ({layout_mode})"

        layout_warnings = []
        for index, page_path in enumerate(pages, 1):
            warning = page_path.parent / "layout-warning.json"
            if warning.is_file():
                layout_warnings.append({"page": index, **json.loads(warning.read_text(encoding="utf-8"))})
        if progress:
            progress(90, "正在生成可编辑的 Word…")
        compose(pages, output)

    if progress:
        progress(95, "正在核对数字与编号…")
    warnings = table_warnings(output)
    text_warnings = identifier_warnings(output) if "scan" in labels else []
    elapsed = round(time.perf_counter() - started, 2)
    summary = {
        "source": str(source.resolve()),
        "word": str(output.resolve()),
        "page_routes": labels,
        "layout_mode": layout_mode,
        "engine": engine,
        "elapsed_seconds": elapsed,
        "editable": True,
        "needs_review": bool(warnings or text_warnings or layout_warnings),
        "layout_fallback": bool(layout_warnings),
        "layout_warnings": layout_warnings,
        "table_warnings": warnings,
        "text_warnings": text_warnings,
        "attempts": attempts,
        "note": "Arithmetic checks cover recognizable quantity/unit-price/amount tables only; text and visual fidelity still need review.",
    }
    if progress:
        progress(100, "转换完成")
    return summary


def convert_to_excel(source: Path, output: Path, progress: Progress | None = None) -> dict:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ocr-excel-") as tmp:
        word_path = Path(tmp) / "intermediate.docx"

        def word_progress(value: int | None, label: str) -> None:
            if progress:
                progress(None if value is None else round(value * 0.85), label)

        word_summary = convert(source, word_path, word_progress, layout_mode="flow")
        warnings = word_summary["table_warnings"]
        text_warnings = word_summary["text_warnings"]
        if progress:
            progress(90, "正在生成可编辑的 Excel…")
        table_count = export_tables_to_excel(word_path, output, warnings, text_warnings)
    elapsed = round(time.perf_counter() - started, 2)
    summary = {
        "source": str(source.resolve()),
        "excel": str(output.resolve()),
        "page_routes": word_summary["page_routes"],
        "engine": word_summary["engine"],
        "elapsed_seconds": elapsed,
        "table_count": table_count,
        "needs_review": bool(warnings or text_warnings),
        "table_warnings": warnings,
        "text_warnings": text_warnings,
        "note": "Only recognizable arithmetic tables are checked; ambiguous text and identifiers need manual review.",
    }
    if progress:
        progress(100, "转换完成")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert PDF or image to editable Word or Excel")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--layout", choices=["exact", "flow"], default="exact")
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error("Input file does not exist")
    extension = args.output.suffix.lower()
    if extension == ".docx":
        result = convert(args.input, args.output, layout_mode=args.layout)
    elif extension == ".xlsx":
        result = convert_to_excel(args.input, args.output)
    else:
        parser.error("Output must be a .docx or .xlsx file")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
