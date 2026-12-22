"""Real offline conversions against synthetic documents; outputs live only in a temporary directory.

Run with the project's dependency-equipped Python. --only accepts comma-separated test names.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile

import pymupdf
from PIL import Image, ImageDraw
from openpyxl import load_workbook
from pptx import Presentation
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]


class Worker:
    def __init__(self, folder):
        env = dict(os.environ, OCR_DEV_DATA=str(folder / "runtime"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                   HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="")
        config = ROOT / "dev.local.json"
        if config.exists():
            env["OCR_DEV_MODELS"] = json.loads(config.read_text(encoding="utf-8-sig"))["models"]
        self.process = subprocess.Popen([sys.executable, "-u", str(ROOT / "tests/offline_worker.py"), "--serve"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", cwd=ROOT, env=env)
        self.lines = queue.Queue()
        self.errors = []
        self.index = 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()
        assert self.lines.get(timeout=30).strip() == "@@OCR_READY@@"

    def _read(self):
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _stderr(self):
        for line in self.process.stderr:
            self.errors.append(line)
            self.errors = self.errors[-100:]

    def job(self, kind, sources, output, options=None, expected=0):
        self.index += 1
        request = dict(id=self.index, kind=kind, sources=[str(p) for p in sources], output=str(output), options=options or {})
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        events = []
        while True:
            line = self.lines.get(timeout=900)
            if line is None:
                raise AssertionError("worker exited: " + "".join(self.errors)[-3000:])
            if line.startswith("@@OCR_PROGRESS@@"):
                events.append(json.loads(line[len("@@OCR_PROGRESS@@"):]))
            if line.startswith("@@OCR_JOB_DONE@@"):
                done = json.loads(line[len("@@OCR_JOB_DONE@@"):])
                assert done["id"] == self.index, done
                failures = [e.get("error") for e in events if e.get("error")]
                assert (done["code"] == 0) == (expected == 0), (done, failures, "".join(self.errors)[-1200:])
                if expected == 0:
                    assert any(e.get("percent") == 100 for e in events), events
                    assert Path(output).exists(), output
                self.last_events = events
                return next((e["result"] for e in reversed(events) if e.get("result")), {})

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.write('{"command":"quit"}\n')
            self.process.stdin.flush()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"], capture_output=True)
                self.process.wait(timeout=15)


def fixtures(d):
    source = d / "native.pdf"
    with pymupdf.open() as doc:
        for index, (width, height) in enumerate([(595, 842), (842, 595)], 1):
            p = doc.new_page(width=width, height=height)
            p.insert_text((45, 50), f"OCR REGRESSION PAGE {index}", fontsize=20)
            p.insert_text((45, 85), "Known source text for offline conversion, editable content and exact numeric checks.", fontsize=11)
            xs, ys = [45, 190, 285, 390, 550], [145, 190, 235, 280]
            for x in xs: p.draw_line((x, ys[0]), (x, ys[-1]))
            for y in ys: p.draw_line((xs[0], y), (xs[-1], y))
            rows = [["Code", "Qty", "Price", "Amount"], ["00123", "2", "125.50", "251.00"], ["A002", "3", "189.00", "567.00"]]
            for r, row in enumerate(rows):
                for c, text in enumerate(row): p.insert_text((xs[c] + 8, ys[r] + 29), text, fontsize=15)
            p.insert_text((45, 350), "Chinese content: ", fontsize=13)
            p.insert_text((180, 350), "测试文档 数量 金额", fontname="china-s", fontsize=15)
        doc.save(source)
        png = d / "scan.png"
        doc[0].get_pixmap(matrix=pymupdf.Matrix(1.7, 1.7), alpha=False).save(png)
        with pymupdf.open() as scan:
            p = scan.new_page(width=595, height=842)
            p.insert_image(p.rect, filename=str(png))
            scan.save(d / "scan.pdf")
        with pymupdf.open() as mixed:
            mixed.insert_pdf(doc, from_page=1, to_page=1)
            with pymupdf.open(d / "scan.pdf") as scan: mixed.insert_pdf(scan)
            mixed.save(d / "mixed.pdf")
        doc.save(d / "locked.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="test")
    (d / "broken.pdf").write_bytes(b"not a pdf")
    (d / "broken.png").write_bytes(b"not an image")
    Image.new("RGB", (80, 120), "white").save(d / "blank.png")
    Image.new("RGB", (180, 80), "blue").save(d / "wide.png")
    image = Image.open(png)
    image.save(d / "pages.tiff", save_all=True, append_images=[image.resize((image.width//2, image.height//2))])
    image.close()
    chinese = d / "中文路径"
    chinese.mkdir()
    (chinese / "表格.png").write_bytes(png.read_bytes())


def word_check(path, expected_sections=None):
    with zipfile.ZipFile(path) as doc:
        tree = etree.fromstring(doc.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        text = " ".join(tree.xpath("//w:t/text()", namespaces=ns))
        assert "125.50" in text and "251.00" in text, text[:1200]
        assert tree.xpath("//w:tbl", namespaces=ns), "No editable table"
        if expected_sections: assert len(tree.xpath("//w:sectPr", namespaces=ns)) >= expected_sections


def excel_check(path):
    wb = load_workbook(path, data_only=False)
    values = [c.value for ws in wb for row in ws for c in row]
    assert "00123" in values and 125.5 in values and 251 in values, values
    wb.close()


def run_all(d, worker, only):
    records = []
    def case(name, action):
        if only and name not in only: return
        started = time.perf_counter()
        try:
            action()
            record = dict(name=name, status="passed")
        except Exception:
            record = dict(name=name, status="failed", error=traceback.format_exc()[-5000:])
        record["seconds"] = round(time.perf_counter() - started, 2)
        records.append(record)
        print(json.dumps(record, ensure_ascii=False), flush=True)
    def job(kind, source, name, options=None, expected=0):
        return worker.job(kind, [d / source] if isinstance(source, str) else source, d / name, options, expected)
    def word(source, out, mode="exact", sections=None):
        result=job("word", source, out, {"layout_mode": mode}); word_check(d/out, sections)
        assert isinstance(result.get('layout_fallback'),bool),result
    def excel(source, out):
        job("excel", source, out); excel_check(d/out)
    def text(source, out):
        job("text", source, out); assert "125.50" in (d/out).read_text(encoding="utf-8")
    def ppt(source, out):
        job("ppt", source, out)
        deck = Presentation(d/out)
        text = " ".join(s.text for slide in deck.slides for s in slide.shapes if s.has_text_frame)
        assert "125.50" in text, text
    def searchable(source, out):
        job("searchable_pdf", source, out)
        with pymupdf.open(d/out) as doc:
            assert "125.50" in " ".join(p.get_text() for p in doc)
            if not source.endswith('.pdf'):
                page=doc[0]
                assert abs(page.rect.width-210*72/25.4)<.02 and abs(page.rect.height-297*72/25.4)<.02
                area=page.get_image_rects(page.get_images()[0][0])[0]
                assert all(area.intersects(rect) for rect in page.search_for('125.50'))
        if source.endswith('.pdf'):
            with pymupdf.open(d/source) as a, pymupdf.open(d/out) as b:
                assert len(a)==len(b)
                for x,y in zip(a,b): assert x.get_pixmap().samples == y.get_pixmap().samples, 'Visible PDF changed'
    def images_pdf(paper):
        out = f"{paper}.pdf";job("images_pdf",[d/'scan.png',d/'wide.png',d/'pages.tiff'],out,{"paper":paper})
        with pymupdf.open(d/out) as doc:
            assert len(doc)==4
            sizes={(round(p.rect.width),round(p.rect.height)) for p in doc}
            assert sizes == ({(595,842)} if paper=='a4_portrait' else {(842,595)}),sizes
    def export(dpi):
        out=f"images{dpi}";job('pdf_images','native.pdf',out,{'dpi':dpi})
        files=sorted((d/out).glob('*.png'));assert len(files)==2
        with Image.open(files[0]) as image: assert abs(image.width-595*dpi/72)<=2
    def extract(split):
        out='split' if split else 'subset.pdf';job('extract_pdf','native.pdf',out,{'pages':'2，1','split_each':split})
        assert len(list((d/out).glob('*.pdf')))==2 if split else pymupdf.open(d/out).page_count==2
    def insert():
        job('insert_images',[d/'native.pdf',d/'wide.png',d/'scan.png'],'insert.pdf',{'insertions':[{'position':'after','page':1},{'position':'end'}]})
        with pymupdf.open(d/'insert.pdf') as doc: assert len(doc)==4 and 'PAGE 2' in doc[2].get_text()
    def enhance(style):
        out=f'enhance-{style}.png';job('document_enhance','scan.png',out,{'enhance_style':style})
        with Image.open(d/out) as image: assert image.mode == ('L' if style=='bw' else 'RGB')
    def batch_partial():
        result=worker.job('text',[d/'broken.png',d/'native.pdf'],d,{'outputs':[str(d/'failed.txt'),str(d/'batch.txt')]})
        assert result['success']==1 and result['failed']==1,result
        assert not (d/'failed.txt').exists()
    def no_overwrite():
        out=d/'protected.docx';out.write_bytes(b'important existing content')
        job('word','native.pdf','protected.docx',expected=1)
        assert out.read_bytes()==b'important existing content'
    def batch_mode(kind):
        ext={'word':'.docx','excel':'.xlsx','ppt':'.pptx','text':'.txt','searchable_pdf':'.pdf','pdf_images':'','document_enhance':'.png'}[kind]
        source=d/('scan.png' if kind=='document_enhance' else 'native.pdf')
        targets=[d/f'batch-{kind}-{i}{ext}' for i in [1,2]]
        result=worker.job(kind,[source,source],d,{'outputs':[str(p) for p in targets],'layout_mode':'exact','paper':'a4_portrait','enhance_style':'color'})
        assert result['success']==2 and all(p.exists() for p in targets),result
    def batch_missing():
        targets=[d/'missing.txt',d/'present.txt']
        result=worker.job('text',[d/'deleted.pdf',d/'native.pdf'],d,{'outputs':[str(p) for p in targets]})
        assert result['success']==1 and result['failed']==1,result
    def cross_drive():
        with tempfile.TemporaryDirectory(prefix='.ocr-regression-output-',dir=ROOT) as tmp:
            target=Path(tmp)/'cross.pptx';worker.job('ppt',[d/'native.pdf'],target)
            assert len(Presentation(target).slides)==2
    case('word_native',lambda:word('native.pdf','native.docx',sections=2))
    case('word_scan_exact',lambda:word('scan.pdf','scan.docx'))
    case('word_image_flow_chinese_path',lambda:word('中文路径/表格.png','flow.docx','flow'))
    case('word_mixed',lambda:word('mixed.pdf','mixed.docx',sections=2))
    case('word_multiframe',lambda:word('pages.tiff','multi.docx',sections=2))
    case('excel_native',lambda:excel('native.pdf','native.xlsx'))
    case('excel_image',lambda:excel('scan.png','scan.xlsx'))
    case('text_native',lambda:text('native.pdf','native.txt'))
    case('text_image',lambda:text('scan.png','scan.txt'))
    case('text_multiframe',lambda:text('pages.tiff','multi.txt'))
    case('ppt_native',lambda:ppt('native.pdf','native.pptx'))
    case('ppt_scan',lambda:ppt('scan.png','scan.pptx'))
    case('ppt_mixed',lambda:ppt('mixed.pdf','mixed.pptx'))
    case('searchable_native',lambda:searchable('native.pdf','native-search.pdf'))
    case('searchable_scan',lambda:searchable('scan.pdf','scan-search.pdf'))
    case('searchable_image',lambda:searchable('scan.png','image-search.pdf'))
    for paper in ['a4_portrait','a4_landscape']:case('images_pdf_'+paper,lambda paper=paper:images_pdf(paper))
    for dpi in [150,200,300]:case('pdf_images_'+str(dpi),lambda dpi=dpi:export(dpi))
    case('extract_pdf',lambda:extract(False))
    case('split_pdf',lambda:extract(True))
    case('insert_images',insert)
    for style in ['color','bw']:case('document_enhance_'+style,lambda style=style:enhance(style))
    case('batch_partial_failure',batch_partial)
    for mode in ['word','excel','ppt','text','searchable_pdf','pdf_images','document_enhance']:
        case('batch_'+mode,lambda mode=mode:batch_mode(mode))
    case('batch_missing_file_continues',batch_missing)
    case('cross_drive_output',cross_drive)
    case('blank_text_error',lambda:job('text','blank.png','blank.txt',expected=1))
    case('corrupt_pdf_error',lambda:job('word','broken.pdf','broken.docx',expected=1))
    case('locked_pdf_error',lambda:job('word','locked.pdf','locked.docx',expected=1))
    case('no_table_error',lambda:job('excel','blank.png','no-table.xlsx',expected=1))
    case('existing_word_output_rejected',no_overwrite)
    case('invalid_page_error',lambda:job('extract_pdf','native.pdf','bad-range.pdf',{'pages':'99','split_each':False},expected=1))
    case('recovery_after_errors',lambda:text('native.pdf','recovered.txt'))
    return records


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--only',default='');parser.add_argument('--report',default='docs/regression-results.json')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='ocr-full-regression-') as tmp:
        d=Path(tmp);fixtures(d)
        originals={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in d.rglob('*') if p.is_file()}
        worker=Worker(d)
        try: records=run_all(d,worker,set(filter(None,args.only.split(','))))
        finally:worker.close()
        assert all(hashlib.sha256(p.read_bytes()).hexdigest()==digest for p,digest in originals.items()),'Original input changed'
    report=dict(offline_socket_blocked=True,passed=sum(r['status']=='passed' for r in records),failed=sum(r['status']=='failed' for r in records),tests=records)
    (ROOT/args.report).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='tests'}),flush=True)
    return bool(report['failed'])


if __name__=='__main__':sys.exit(main())
