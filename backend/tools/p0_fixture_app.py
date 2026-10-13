"""Test-process entrypoint only: actual V2 app, temporary DB, deterministic model.

Never imported by main.py. No mock execution endpoints or authentication bypass.
"""
import json
import os
from pathlib import Path
import tempfile
import time

ROOT = Path(os.environ['P0_FIXTURE_ROOT']).resolve()
if not ROOT.name.startswith('p0-e2e-') or not ROOT.is_relative_to(Path(tempfile.gettempdir()).resolve()):
    raise RuntimeError('P0 fixture requires its own temporary directory')
os.environ['DATABASE__URL'] = 'sqlite:///' + (ROOT / 'fixture.db').as_posix()
os.environ['ASTRACORE_LOG_DIR'] = str(ROOT / 'logs')
os.environ['DEEPSEEK__API_KEY'] = ''

from services.coding_agent_service import CodingAgentService
from unittest.mock import patch

PAGE = '''<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>P0 fixture</title></head>
<body><h1>P0 counter</h1><button id="add">Add</button><output id="count">0</output>
<script>let n=0;document.getElementById('add').onclick=()=>{document.getElementById('count').textContent=++n;};</script></body></html>'''

class FixtureModel:
    def chat(self, messages):
        context = json.loads(messages[-1]['content'])
        if 'P0 slow' in context['goal']:
            time.sleep(8)
        if 'P0 invalid' in context['goal']:
            return 'not JSON: deliberately rejected test output'
        html = PAGE
        if 'P0 repair' in context['goal'] and not context['feedback'] and not context['files']:
            html = PAGE.replace('let n=0;', 'p0MissingFunction();let n=0;')
        return json.dumps({'summary': 'Synthetic fixture patch; execution is independently verified',
                           'edits': [{'path': 'index.html', 'content': html}]})

original_init = CodingAgentService.__init__
def fixture_init(self, workspace_provider, settings_provider, **kwargs):
    original_init(self, workspace_provider, lambda: {'provider': 'ollama', 'model': 'P0 synthetic fixture',
        'ollama_base_url': 'http://127.0.0.1:1', 'model_message': '隔离验收专用固定模型，不调用外部 API'},
        client_factory=lambda config: FixtureModel())

with patch.object(CodingAgentService, '__init__', fixture_init):
    import main
app = main.app

# Opt-in B browser acceptance. The production coordinator, ledger, file handles
# and LPAC backend stay real; only model responses are fixed and clearly named.
if os.environ.get('ROM_B_FIXTURE') == '1':
    from domain.repository_snapshot import encoded
    from runtime.repository_windows_files import LockedRepositoryFile
    class RepositoryFixtureModel:
        context_window_tokens=1048576
        model='SCRIPTED_TEST_ONLY'; endpoint_digest='b'*64
        def __init__(self): self.calls=0
        cost_bound=staticmethod(lambda *args:100)
        def preview(self): return {'credential_present':True,'model_id':self.model,'simulation':True}
        def prepare(self,messages): return encoded(messages)
        def send(self,payload,cancel):
            self.calls+=1
            entry=next(entry for entry in main.repository_runtime_service._runs.values() if entry['loop'].model is self)
            snapshot=entry['loop'].snapshot
            goal=json.loads(json.loads(payload)[1]['content'])['goal']
            if 'B clarify' in goal and 'User clarification' not in goal:
                value={'schema_version':1,'request_id':'ask','kind':'needs_clarification','question':'请确认原测试要求的值为 2'}
            elif self.calls==1:
                file=next(f for f in snapshot.files if f.name=='module.py')
                value={'schema_version':1,'request_id':'read','kind':'tool','tool':'repo.read',
                    'input':{'checkpoint_id':snapshot.checkpoint_id,'file_id':file.file_id,'start_line':1,'line_count':5}}
            elif self.calls==2:
                value={'schema_version':1,'request_id':'patch','kind':'tool','tool':'repo.patch','input':{
                    'checkpoint_id':snapshot.checkpoint_id,'edits':[{'file_id':f.file_id,'base_sha256':f.sha256,'content':'value = 2\n'}
                        for f in snapshot.files if f.file_id in snapshot.writable]}}
            elif self.calls==3:
                value={'schema_version':1,'request_id':'test','kind':'tool','tool':'tests.run','input':{'checkpoint_id':snapshot.checkpoint_id}}
            else:
                value={'schema_version':1,'request_id':'done','kind':'complete','checkpoint_id':snapshot.checkpoint_id,'summary':'SCRIPTED_TEST_ONLY'}
            text=encoded(value).decode(); return {'content':text,'raw_response_bytes':len(text.encode()),'cost_microunits':10}
    main.repository_runtime_service._model=lambda:RepositoryFixtureModel()
    fixture_replace=LockedRepositoryFile.replace
    partial_writes=set()
    def partial_failure(handle,before,raw):
        if (ROOT/'partial-save').exists() and raw==b'value = 2\n':
            partial_writes.add(handle._path)
            if len(partial_writes)==2:
                (ROOT/'partial-save').unlink()
                raise OSError('SCRIPTED_TEST_ONLY second file failure')
        return fixture_replace(handle,before,raw)
    LockedRepositoryFile.replace=partial_failure

# Search UI tests exercise authorization, parsing, persistence and the actual API,
# replacing only the external HTTP response. No Internet request occurs in fixtures.
main.network_search_service.transport = lambda url: (
    b'<rss><channel><item><title>P0 public source fixture</title>'
    b'<link>https://example.org/p0-evidence</link><source>P0 test feed</source></item></channel></rss>')

from contextlib import asynccontextmanager
production_lifespan = app.router.lifespan_context

@asynccontextmanager
async def fixture_lifespan(application):
    async with production_lifespan(application):
        marker = ROOT / 'seeded'
        if not marker.exists():
            main.data_access.save_interaction({'session_id': 'chat-p0_fixture_123',
                'user_input': 'P0 disposable conversation', 'ai_response': 'P0 synthetic reply', 'entities': {}})
            marker.write_text('seeded')
        yield

app.router.lifespan_context = fixture_lifespan
