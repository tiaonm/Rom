"""Serve the actual built UI on 32685 against an isolated backend. Enter quit to clean up.

The injected fetch adapter changes only the loopback port, leaving production auth,
route guards and approval checks intact. Never serves a fake completion response.
"""
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
from pathlib import Path
import sys
import threading
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['ASTRACORE_RUNTIME_SMOKE'] = '1'
os.environ['ASTRACORE_REPOSITORY_PROJECTS'] = '1'
from tests.test_p0_e2e import P0EndToEndTests

fixture = P0EndToEndTests()
server = None
project_fixture = None
capture_failure = False
try:
    fixture.setUp()
    validation = Path(__file__).resolve().parents[2] / 'validation'
    validation.mkdir(exist_ok=True)
    project_fixture = tempfile.TemporaryDirectory(prefix='ui-local-project-', dir=validation)
    local_project = Path(project_fixture.name).resolve()
    (local_project / 'module.py').write_bytes(b'value = 1\n')
    (local_project / 'test_module.py').write_bytes(b'import unittest\n')
    if os.environ.get('ROM_B_FIXTURE') == '1':
        (local_project/'other.py').write_bytes(b'value = 1\n')
        (local_project/'test_module.py').write_bytes(b'import unittest\nimport module,other\nclass Tests(unittest.TestCase):\n def test_values(self):\n  self.assertEqual((2,2),(module.value,other.value))\n')
    (local_project / '.env').write_bytes(b'private fixture must remain unread\n')
    (fixture.root / 'existing').mkdir()
    (fixture.root / 'existing' / 'keep.txt').write_text('P0 unrelated file', encoding='utf-8')
    (fixture.root / 'pdfs').mkdir()
    (fixture.root / 'pdfs' / 'report-2026-09.pdf').write_bytes(b'%PDF-1.4 P0 temporary evidence')
    build = Path(__file__).resolve().parents[2] / 'frontend' / 'build'
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path.split('?')[0] == '/':
                content = (build / 'index.html').read_text(encoding='utf-8')
                script = '''<script>const originalP0Fetch=window.fetch.bind(window);
window.fetch=(input,options)=>{let url=typeof input==='string'?input:input.url;
if(/^http:\\/\\/(localhost|127\\.0\\.0\\.1):32684\\//.test(url)) {
url=url.replace(/:32684\\//,':PORT/'); input=typeof input==='string'?url:new Request(url,input);}
return originalP0Fetch(input,options);};</script>'''.replace('PORT', str(fixture.port))
                content = content.replace('<head>', '<head>' + script)
                content = content.replace('<body>', '<body><div style="background:#fff3b0;color:#111;padding:4px;text-align:center">P0 隔离验收 · 固定测试模型 · 仅临时数据</div>')
                body = content.encode('utf-8')
                self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store'); self.end_headers(); self.wfile.write(body)
            else:
                super().do_GET()
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 32685), functools.partial(Handler, directory=str(build)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({'ui': 'http://127.0.0.1:32685/', 'backend_port': fixture.port, 'root': str(fixture.root),
        'local_project': str(local_project), 'pid': fixture.process.pid}), flush=True)
    for line in sys.stdin:
        if line.strip() == 'quit': break
        if line.strip() == 'diagnostics':
            capture_failure = True
            print('B_DIAGNOSTICS_REQUESTED', flush=True)
        if line.strip() == 'restart':
            fixture.stop_backend(); fixture.start_backend(); print('BACKEND_RESTARTED', flush=True)
        if line.strip() == 'reset-b':
            (local_project/'module.py').write_bytes(b'value = 1\n')
            (local_project/'other.py').write_bytes(b'value = 1\n')
            print('B_RESET',flush=True)
        if line.strip() == 'partial-b':
            (fixture.root/'partial-save').write_bytes(b'fixture only')
            print('B_PARTIAL_READY',flush=True)
        if line.strip() == 'range-b':
            (local_project/'note.txt').write_bytes(b'new confirmed context\n')
            print('B_RANGE_READY',flush=True)
        if line.strip() == 'check':
            print(json.dumps({'tasks': fixture.request('GET', '/api/v2/coding/tasks'),
                              'activity': fixture.request('GET', '/api/v2/activity?limit=30')}, ensure_ascii=False), flush=True)
finally:
    if server: server.shutdown(); server.server_close()
    if os.environ.get('ROM_B_FIXTURE') == '1':
        # Keep failure facts before temporary fixture cleanup; no production
        # key/config files. A crash DB copy is diagnostic, never acceptance proof.
        target = Path(__file__).resolve().parents[2] / 'validation/repository-b-ui'
        target.mkdir(parents=True, exist_ok=True)
        try:
            fixture.stop_backend()
        finally:
            if fixture.log_path.exists():
                shutil.copyfile(fixture.log_path, target / 'backend-diagnostics.log')
            if capture_failure:
                for name in ('fixture.db', 'fixture.db-journal'):
                    source = fixture.root / name
                    if source.exists(): shutil.copyfile(source, target / name)
    fixture.doCleanups()
    if project_fixture: project_fixture.cleanup()
