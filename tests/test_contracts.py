"""Fast cross-module checks for data safety, page geometry and resource limits."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pymupdf
from docx import Document
from openpyxl import load_workbook
from PIL import Image

from rebuild_mvp import export_tables_to_excel, spreadsheet_value, parallel_worker_count, optimal_cpu_threads
from text_tasks import _insert_layer
from pdf_tasks import run
from document_enhance import enhance


class Contracts(unittest.TestCase):
    def test_missing_models_fail_locally_instead_of_falling_back_to_download(self):
        from rebuild_mvp import model_options, lightweight_ocr_options
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'OCR_DEV_MODELS':str(Path(tmp)/'absent'),'OCR_OFFLINE_BUNDLE':'1'}):
            with self.assertRaises(FileNotFoundError):model_options()
            with self.assertRaises(FileNotFoundError):lightweight_ocr_options()

    def test_exact_layout_failure_is_reported_and_partial_file_removed(self):
        from rebuild_mvp import _process_single_scan_image, convert
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);image=d/'source.png';Image.new('RGB',(300,400),'white').save(image)
            class Result:
                def save_to_json(self,save_path):Path(save_path).write_text('{}')
                def save_to_word(self,save_path):
                    doc=Document();doc.add_paragraph('Fallback converted text');doc.save(Path(save_path)/'flow.docx')
            class Pipeline:
                def predict(self,**kwargs):return [Result()]
            def broken_builder(output,*args,**kwargs):
                output.write_bytes(b'partial');raise RuntimeError('simulated exact-layout failure')
            with patch('rebuild_mvp.paddle_pipeline',return_value=Pipeline()),patch('rebuild_mvp.build_exact_scan_docx',side_effect=broken_builder):
                page=_process_single_scan_image(image,d/'parse',False,'exact',(300,400),1)
            self.assertFalse((d/'parse/page.docx').exists());self.assertTrue((page.parent/'layout-warning.json').is_file())
            with patch('rebuild_mvp._run_scan_frames',return_value=[page]):summary=convert(image,d/'result.docx')
            self.assertTrue(summary['layout_fallback']);self.assertTrue(summary['needs_review'])

    def test_excel_identifiers_precision_and_formula_literals(self):
        self.assertEqual(spreadsheet_value('12345678901234567', 'Amount')[0], '12345678901234567')
        self.assertEqual(spreadsheet_value('12345', 'Account ID')[0], '12345')
        self.assertEqual(spreadsheet_value('00123', 'Code')[0], '00123')
        self.assertEqual(spreadsheet_value('125.50', 'Price'), (125.5, '0.00'))
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp)/'source.docx', Path(tmp)/'target.xlsx'
            doc=Document();table=doc.add_table(rows=3, cols=2)
            for row, values in zip(table.rows, [('Name','Value'),('=1+2','=SUM(A1:A2)'),('Text','12345678901234567')]):
                for cell,value in zip(row.cells,values):cell.text=value
            doc.save(source);export_tables_to_excel(source,target,[],[])
            wb=load_workbook(target);ws=wb.active
            self.assertEqual(ws['A2'].data_type,'s');self.assertEqual(ws['B2'].data_type,'s')
            self.assertEqual(ws['B2'].value,'=SUM(A1:A2)');self.assertEqual(ws['B3'].value,'12345678901234567')
            wb.close()

    def test_search_layer_matches_display_coordinates_for_all_rotations(self):
        for rotation in [0,90,180,270]:
            with self.subTest(rotation=rotation), pymupdf.open() as doc:
                page=doc.new_page(width=300,height=400);page.set_rotation(rotation)
                _insert_layer(page,[('TEST123',[40,60,180,90])],int(page.rect.width),int(page.rect.height))
                found=page.search_for('TEST123');self.assertEqual(len(found),1)
                rect=found[0]*page.rotation_matrix
                self.assertAlmostEqual(rect.x0,40,delta=1)
                self.assertLess(abs(rect.y0-60),15)

    def test_parallelism_uses_memory_not_only_cpu(self):
        with patch('rebuild_mvp.preferred_device',return_value='cpu'), patch('os.cpu_count',return_value=32):
            with patch('rebuild_mvp._available_memory_bytes',return_value=2*1024**3):
                self.assertEqual(parallel_worker_count(10),1)
                self.assertEqual(parallel_worker_count(10,False),1)
            with patch('rebuild_mvp._available_memory_bytes',return_value=32*1024**3):
                self.assertEqual(parallel_worker_count(10),3)
        with patch('os.cpu_count',return_value=2):
            self.assertEqual(optimal_cpu_threads(),2);self.assertEqual(optimal_cpu_threads(8),1)

    def test_mixed_images_shared_geometry_exif_and_transparency(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);files=[]
            for name,size in [('portrait',(300,600)),('landscape',(600,300)),('square',(300,300))]:
                p=d/f'{name}.png';Image.new('RGBA',size,(255,0,0,128)).save(p);files.append(p)
            p=d/'rotated.jpg';exif=Image.Exif();exif[274]=6;Image.new('RGB',(600,300),'green').save(p,exif=exif);files.append(p)
            for paper in ['a4_portrait','a4_landscape']:
                out=d/f'{paper}.pdf';run('images_pdf',files,out,lambda *a:None,{'paper':paper})
                with pymupdf.open(out) as doc:
                    self.assertEqual(len({tuple(p.rect) for p in doc}),1)
                    for page,ratio in zip(doc,[.5,2,1,.5]):
                        rect=page.get_image_rects(page.get_images()[0][0])[0]
                        self.assertAlmostEqual(rect.width/rect.height,ratio,places=3)
                        self.assertAlmostEqual(rect.x0+rect.x1,page.rect.width,places=2)
                        self.assertGreater(rect.x0,0)

    def test_enhancement_retains_content_and_rejects_unusable_input(self):
        import numpy as np
        pixels=np.full((200,240,3),110,dtype=np.uint8);pixels[80:85,30:200]=10;pixels[120:140,130:150]=[150,15,15]
        result=np.asarray(enhance(Image.fromarray(pixels),'color'))
        self.assertGreater(np.median(result[:40]),240)
        self.assertLess(np.median(result[80:85,30:200]),40)
        self.assertGreater(result[125,135,0],result[125,135,1]*3)
        with self.assertRaises(ValueError):enhance(Image.new('RGB',(100,100),'black'))


if __name__=='__main__':unittest.main(verbosity=2)
