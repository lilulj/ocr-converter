"""Check the distribution layout using embedded Python, with no development paths/network."""
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading

from full_regression import ROOT, Worker, fixtures


class EmbeddedWorker(Worker):
    def __init__(self, root):
        env = {k: v for k, v in os.environ.items() if not k.startswith('OCR_DEV_') and k not in {'PYTHONPATH', 'PYTHONHOME'}}
        env.update(PROGRAMDATA=str(root / 'data'), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        wrapper = root / 'app' / '_offline_check.py'
        wrapper.write_text("import socket,runpy\ndef deny(*a,**kw): raise RuntimeError('Network blocked in package test')\nsocket.socket.connect=deny\nsocket.socket.connect_ex=deny\nrunpy.run_path(__file__.replace('_offline_check.py','worker_cli.py'),run_name='__main__')\n", encoding='utf-8')
        self.process = subprocess.Popen([str(root/'runtime/python.exe'), '-u', str(wrapper), '--serve'],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding='utf-8', cwd=root, env=env)
        self.lines, self.errors, self.index = queue.Queue(), [], 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._stderr, daemon=True).start()
        assert self.lines.get(timeout=30).strip() == '@@OCR_READY@@'


def main():
    config = json.loads((ROOT/'dev.local.json').read_text(encoding='utf-8-sig'))
    records = []
    with tempfile.TemporaryDirectory(prefix='ocr-package-check-') as tmp:
        root = Path(tmp)
        ignore = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo', 'tests')
        shutil.copytree(ROOT/'runtime_seed', root/'runtime', ignore=ignore)
        packages = Path(config['python']).parent.parent/'Lib/site-packages'
        shutil.copytree(packages, root/'runtime/Lib/site-packages', ignore=ignore)
        app = root/'app'; app.mkdir()
        for name in ['worker_cli.py','pdf_tasks.py','document_enhance.py','ppt_tasks.py','text_tasks.py','rebuild_mvp.py','layout_rebuild.py','appearance_word.py']:
            shutil.copy2(ROOT/name, app/name)
        shutil.copytree(config['models'], app/'models/official_models', ignore=shutil.ignore_patterns('.cache','.gitattributes'))
        data=root/'fixtures'; data.mkdir(); fixtures(data)
        worker=EmbeddedWorker(root)
        try:
            jobs=[('word','native.pdf','out.docx',{}),('excel','native.pdf','out.xlsx',{}),
                  ('ppt','native.pdf','out.pptx',{}),('text','native.pdf','out.txt',{}),
                  ('searchable_pdf','native.pdf','search.pdf',{}),('images_pdf','scan.png','images.pdf',{}),
                  ('pdf_images','native.pdf','pages',{}),('extract_pdf','native.pdf','extract.pdf',{'pages':'1','split_each':False}),
                  ('insert_images',None,'insert.pdf',{'insertions':[{'position':'end','page':1}]}),
                  ('document_enhance','scan.png','enhance.png',{}),('text','scan.png','scan.txt',{})]
            for kind, source, output, options in jobs:
                inputs=[data/source] if source else [data/'native.pdf',data/'wide.png']
                worker.job(kind, inputs, data/output, options)
                records.append({'name':kind+('_scan' if output=='scan.txt' else ''),'status':'passed'})
                print(json.dumps(records[-1]),flush=True)
        finally: worker.close()
    (ROOT/'docs/package-runtime-results.json').write_text(json.dumps({'embedded_python':True,'development_environment_removed':True,'socket_connections_blocked':True,'tests':records},indent=2)+'\n',encoding='utf-8')


if __name__=='__main__': main()
