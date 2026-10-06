"""Synthetic lifecycle and activity regression tests. No user files or models."""
import json
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database.data_access import Base, DataAccess, Interaction, TrainingData
from domain.execution_manifest import ExecutionManifest
from domain.sandbox import SandboxDenied
from infrastructure.task_kernel_schema import metadata
from infrastructure.task_event_store import TaskEventStore
from services.task_application_service import TaskApplicationService, PlanStepInput, ToolCallProposalInput
from domain.task_kernel import RiskLevel
from services.coding_agent_service import CodingAgentService
from services.coding_workspace import MAX_FILES, MAX_BYTES, validate_files, hashes
from services.activity_service import ActivityService
from api.v2.coding_tasks import create_coding_task_router
from api.v2.activity import create_activity_router


class TestClient:
    """Minimal in-process ASGI client; no network/httpx dependency."""
    def __init__(self, app):
        self.app = app

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def request(self, method, path, json=None):
        import json as codec
        from types import SimpleNamespace
        async def invoke():
            messages = []
            async def receive():
                return {'type': 'http.request', 'body': codec.dumps(json).encode() if json is not None else b'', 'more_body': False}
            async def send(message):
                messages.append(message)
            await self.app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
                'method': method, 'scheme': 'http', 'path': path, 'raw_path': path.encode(),
                'query_string': b'', 'headers': [(b'content-type', b'application/json')],
                'server': ('test', 80), 'client': ('127.0.0.1', 1234), 'root_path': ''}, receive, send)
            body = b''.join(m.get('body', b'') for m in messages).decode()
            return SimpleNamespace(status_code=messages[0]['status'], text=body, json=lambda: codec.loads(body))
        return asyncio.run(invoke())

    def post(self, path, json=None):
        return self.request('POST', path, json)

    def get(self, path):
        return self.request('GET', path)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = lambda: {'provider': 'ollama', 'model': 'test'}
        self.agent = CodingAgentService(lambda: self.root / 'coding', self.config)

    def create(self):
        return self.agent.create({'goal': '新项目测试', 'profile': 'web', 'mode': 'new',
                                 'target_path': str(self.root / 'output'), 'files': ['index.html']})

    def review(self):
        state = self.create()
        raw = self.agent.store.load(state['task_id'])
        raw.update(files={'index.html': '<h1>New</h1>'}, revision=1, phase='review',
                   evidence={'manual_accepted': True})
        self.agent.store.save(raw, 'synthetic review')
        return self.agent.get(state['task_id'])

    def test_capacity_and_manifest_agree_above_32(self):
        files = {f'module{i}.py': '# module\n' for i in range(127)}
        files['test_main.py'] = 'import unittest\n'
        validate_files(files, 'python')
        ExecutionManifest(task_id='test', run_id='a'*32, input_hashes=hashes(files),
                          work_hashes=hashes(files), writable_files=(), runtime_sha256='b'*64,
                          helper_sha256='c'*64).validate()
        validate_files({'index.html': 'x' * (120000 + 1)}, 'web')
        with self.assertRaises(SandboxDenied):
            validate_files({'index.html': 'x' * (MAX_BYTES + 1)}, 'web')
        files['extra.py'] = ''
        with self.assertRaises(SandboxDenied):
            validate_files(files, 'python')

    def test_archive_retains_files_and_evidence_but_blocks_replay(self):
        state = self.review()
        saved = self.agent.publish(state['task_id'], state['review_sha256'], True)
        before = (self.root / 'output/index.html').read_bytes()
        self.agent.archive(saved['task_id'], saved['review_sha256'], True)
        self.assertEqual([], self.agent.store.list_tasks())
        self.assertEqual(before, (self.root / 'output/index.html').read_bytes())
        self.assertTrue(self.agent.store.load(saved['task_id'], include_archived=True)['evidence'])
        with self.assertRaises(SandboxDenied):
            self.agent.get(saved['task_id'])
        with self.assertRaises(SandboxDenied):
            self.agent.publish(saved['task_id'], saved['review_sha256'], True)

    def test_archive_requires_confirmation_and_rejects_active(self):
        state = self.create()
        with self.assertRaises(SandboxDenied):
            self.agent.archive(state['task_id'], state['review_sha256'], False)
        self.agent.active[state['task_id']] = object()
        with self.assertRaises(SandboxDenied):
            self.agent.archive(state['task_id'], state['review_sha256'], True)

    def test_destination_existing_folder_and_stale_confirmation(self):
        state = self.review()
        folder = self.root / 'user-chosen'
        folder.mkdir()
        (folder / 'notes.txt').write_text('Keep')
        updated = self.agent.destination(state['task_id'], str(folder), state['review_sha256'], True)
        self.assertEqual('existing', updated['mode'])
        self.assertNotEqual(state['review_sha256'], updated['review_sha256'])
        with self.assertRaises(SandboxDenied):
            self.agent.publish(state['task_id'], state['review_sha256'], True)
        self.agent.publish(updated['task_id'], updated['review_sha256'], True)
        self.assertEqual('Keep', (folder / 'notes.txt').read_text())
        self.assertTrue((folder / 'index.html').is_file())
        self.assertFalse((self.root / 'output').exists())

    def test_destination_rejects_conflicts_and_internal_paths(self):
        state = self.review()
        folder = self.root / 'conflict'
        folder.mkdir()
        (folder / 'index.html').write_text('User file')
        for target in (folder, self.root / 'coding', Path('relative')):
            with self.assertRaises(SandboxDenied):
                self.agent.destination(state['task_id'], str(target), state['review_sha256'], True)
        self.assertEqual('User file', (folder / 'index.html').read_text())

    def test_api_capacity_delete_confirmation_and_destination(self):
        app = FastAPI()
        app.include_router(create_coding_task_router(lambda: self.root / 'coding', self.config, service=self.agent))
        with TestClient(app) as client:
            response = client.post('/api/v2/coding/tasks', json={'goal': '超过32文件的网页', 'profile': 'web',
                'mode': 'new', 'target_path': str(self.root / 'many'),
                'files': ['index.html'] + [f'part{i}.js' for i in range(40)]})
            self.assertEqual(200, response.status_code, response.text)
            state = response.json()['data']
            path = '/api/v2/coding/tasks/' + state['task_id']
            response = client.request('DELETE', path, json={'review_sha256': state['review_sha256'], 'confirmed': False})
            self.assertEqual(409, response.status_code)
            response = client.request('DELETE', path, json={'review_sha256': state['review_sha256'], 'confirmed': True})
            self.assertEqual(200, response.status_code)
            self.assertEqual([], client.get('/api/v2/coding/tasks').json()['data'])


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = create_engine('sqlite:///' + (self.root / 'history.db').as_posix())
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.data = DataAccess.__new__(DataAccess)
        self.data.engine = self.engine
        self.data.SessionLocal = sessionmaker(bind=self.engine)

    def test_chat_delete_exact_id_training_and_late_reply(self):
        first, second = 'chat-exact_123', 'chat-exact_123_extra'
        for id in (first, second):
            self.data.save_interaction({'session_id': id, 'user_input': 'hello', 'ai_response': 'reply',
                                        'quality_score': 0.9, 'entities': {}})
        result = self.data.delete_chat_conversation(first)
        self.assertEqual(1, result['deleted_interactions'])
        self.assertEqual(1, result['deleted_training_copies'])
        self.assertEqual(0, self.data.save_interaction({'session_id': first, 'user_input': 'late', 'ai_response': 'late'}))
        self.assertEqual([second], [r['conversation_id'] for r in self.data.list_chat_conversations()])
        self.assertEqual(0, self.data.delete_chat_conversation(first)['deleted_interactions'])
        with self.data.create_session() as session:
            self.assertEqual(1, session.query(TrainingData).count())

    def test_activity_sources_partial_failure_and_no_execution(self):
        store = TaskEventStore('sqlite:///' + (self.root / 'history.db').as_posix())
        self.addCleanup(store.close)
        service = ActivityService(lambda: store, lambda: self.root / 'coding', lambda: self.data)
        agent = CodingAgentService(lambda: self.root / 'coding', lambda: {'provider': 'ollama', 'model': 'test'})
        state = agent.create({'goal': '这是待确认方案', 'profile': 'web', 'mode': 'new',
                              'target_path': str(self.root / 'out'), 'files': ['index.html']})
        snapshot = service.snapshot()
        self.assertEqual([], snapshot['unavailable_sources'])
        self.assertEqual(0, snapshot['running_count'])
        self.assertEqual('planned', snapshot['items'][0]['status'])
        self.assertEqual('coding', snapshot['items'][0]['source'])
        self.assertFalse((self.root / 'out').exists())
        agent.archive(state['task_id'], state['review_sha256'], True)
        self.assertTrue(service.snapshot()['items'])  # audit retained
        failed = ActivityService(lambda: None, lambda: self.root / 'coding', lambda: None).snapshot()
        self.assertIsNone(failed['running_count'])
        self.assertEqual(2, len(failed['unavailable_sources']))
        self.assertEqual(len(snapshot['items']), len({item['id'] for item in snapshot['items']}))

    def test_activity_displays_actual_tool_and_pending_approval(self):
        store = TaskEventStore('sqlite:///' + (self.root / 'history.db').as_posix())
        self.addCleanup(store.close)
        service = TaskApplicationService(store)
        created = service.create_task(goal='Do not run', idempotency_key='create-one', correlation_id='test', actor_id='test')
        task_id = created.task.task_id
        plan = service.create_plan(task_id, (PlanStepInput(kind='application.launch', acceptance_criteria=('verify',)),),
            expected_version=1, idempotency_key='plan-one', correlation_id='test', actor_id='test')
        step_id = plan.steps[0].step_id
        service.transition_step(task_id, step_id, 'ready', expected_task_version=2, expected_step_version=1,
            idempotency_key='ready-one', correlation_id='test', actor_id='test')
        service.propose_tool_call(task_id, ToolCallProposalInput(step_id=step_id, tool_id='application.launch',
            tool_version='1', input_schema_version=1, input_payload={'application_id': 'example.app', 'arguments': []},
            resource_scope=('application:example.app',), risk_level=RiskLevel.HIGH, dry_run=True,
            timeout_seconds=60, worker_profile='process'), expected_task_version=2, expected_step_version=2,
            idempotency_key='propose-one', correlation_id='test', actor_id='test')
        snapshot = ActivityService(lambda: store, lambda: self.root / 'coding', lambda: self.data).snapshot()
        self.assertEqual([], snapshot['unavailable_sources'])
        tool = next(item for item in snapshot['items'] if item['source'] == 'tool')
        self.assertEqual('application.launch', tool['tool'])
        self.assertEqual('awaiting_approval', tool['status'])
        self.assertEqual('只读预演', tool['operation'])
        self.assertEqual('尚未执行', tool['message'])
        self.assertEqual(0, snapshot['running_count'])


if __name__ == '__main__':
    unittest.main()
