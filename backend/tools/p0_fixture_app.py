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
