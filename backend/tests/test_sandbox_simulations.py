"""模拟后端及 HTTP 联通验收；合成项目、真实 SQLite，不调用模型/执行代码。"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import socket
import threading
import time
import urllib.request
import urllib.error
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.simulated_sandbox import SimulatedSandboxBackend


class SimulationBackendTests(unittest.TestCase):
    def test_all_scenarios_never_execute_code(self):
        for scenario in SimulatedSandboxBackend.SCENARIOS:
            with self.subTest(scenario=scenario), patch('subprocess.Popen', side_effect=AssertionError('must not execute')):
                result = SimulatedSandboxBackend().execute(scenario)
                self.assertTrue(result['simulation'])
                self.assertFalse(result['tests_executed'])
                self.assertFalse(result['code_verified'])
                self.assertLessEqual(len(result['attempts']), 2)
                self.assertTrue(result['status'].startswith('simulated_'))


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime dependencies required')
class SimulationHttpTests(unittest.TestCase):
    def setUp(self):
        from infrastructure.migrations import upgrade_database
        from infrastructure.task_event_store import TaskEventStore
        from infrastructure.report_annotation_store import ReportAnnotationStore
        from services.task_application_service import TaskApplicationService
        from api.v2.sandbox_simulations import create_sandbox_simulation_router
        from fastapi import FastAPI
        import uvicorn
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.source = base / 'source'
        self.source.mkdir()
        self.original = b'def add(a, b):\n    return a - b\n'
        (self.source / 'main.py').write_bytes(self.original)
        digest = hashlib.sha256(self.original).hexdigest()
        url = 'sqlite:///' + (base / 'test.db').as_posix()
        upgrade_database(url)
        self.store = TaskEventStore(url)
        self.addCleanup(self.store.close)
        tasks = TaskApplicationService(self.store)
        body = {'tool_id': 'project.inspect', 'root_path': str(self.source),
                'sources': [{'path': 'main.py', 'sha256': digest}]}
        task = tasks.create_task(goal=json.dumps(body), idempotency_key='source-report', correlation_id='test', actor_id='test').task
        self.task_id = task.task_id
        # 只为本接口测试提供已验证报告桩；不把桩当成 Verifier 的验收结果。
        report = {'verification': 'passed', 'dry_run': False, 'payload_ref': task.goal_payload_ref}
        annotations = ReportAnnotationStore(self.store)
        annotations.append(self.task_id, 'finished', 'proposal-test', 'a' * 64,
            {'source_payload_ref': task.goal_payload_ref, 'goal_payload_ref': task.goal_payload_ref,
             'request_key': 'proposal-test', 'status': 'proposal_ready',
             'edits': [{'path': 'main.py', 'source_sha256': digest,
                        'old_text': 'return a - b', 'new_text': 'return a + b'}]}, 'test')
        self.proposal = annotations.latest(self.task_id)['payload_ref']
        self.workspace = base / 'copies'
        app = FastAPI()
        service = SimpleNamespace(tasks=tasks, snapshot=lambda _: {'report_result': report})
        app.include_router(create_sandbox_simulation_router(lambda: service, self.workspace))
        # 使用实际回环 HTTP，不为测试临时增加 httpx 依赖。
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
        thread = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
        thread.start()
        def stop():
            server.should_exit = True
            thread.join(5)
            listener.close()
            if thread.is_alive(): raise AssertionError('test HTTP server failed to stop')
        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline: time.sleep(0.01)
        self.assertTrue(server.started)
        def request(method, path, headers=None, json=None):
            import json as codec
            data = codec.dumps(json).encode() if json is not None else None
            req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data,
                    headers={'Content-Type': 'application/json', **(headers or {})}, method=method)
            try: response = urllib.request.urlopen(req, timeout=10)
            except urllib.error.HTTPError as exc: response = exc
            with response:
                text = response.read().decode()
                return SimpleNamespace(status_code=response.status, text=text, json=lambda: codec.loads(text))
        self.client = SimpleNamespace(post=lambda path, **kw: request('POST', path, **kw), get=lambda path: request('GET', path))
        self.path = f'/api/v2/tasks/{self.task_id}/sandbox-simulation'

    def post(self, scenario='success', key='simulation-test', **extra):
        return self.client.post(self.path, headers={'Idempotency-Key': key}, json={
            'proposal_ref': self.proposal, 'scenario': scenario, 'allow_copy': True, **extra})

    def test_copy_patch_result_audit_and_replay(self):
        with patch('subprocess.Popen', side_effect=AssertionError('must not execute')):
            response = self.post()
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()['data']
        self.assertEqual('simulated_success', result['status'])
        self.assertFalse(result['code_verified'])
        self.assertFalse(result['tests_executed'])
        self.assertEqual(self.original, (self.source / 'main.py').read_bytes())
        self.assertIn(b'return a + b', (self.workspace / result['run_id'] / 'work/main.py').read_bytes())
        self.assertEqual(result, self.post().json()['data'])
        self.assertEqual(1, len(list(self.workspace.iterdir())))
        self.assertEqual(result, self.client.get(self.path).json()['data'])
        self.assertTrue(any(e.event.event_type == 'sandbox.simulation_result' for e in self.store.list_events(self.task_id)))

    def test_no_copy_permission_no_side_effects(self):
        self.assertEqual(403, self.post(allow_copy=False).status_code)
        self.assertFalse(self.workspace.exists())

    def test_stale_proposal_and_commands_rejected(self):
        self.assertEqual(403, self.post(proposal_ref='payload:stale').status_code)
        self.assertEqual(422, self.post(command='python main.py').status_code)

    def test_changed_source_is_not_patched(self):
        (self.source / 'main.py').write_bytes(b'changed by user')
        result = self.post().json()['data']
        self.assertEqual('preparation_failed', result['status'])
        self.assertEqual(b'changed by user', (self.source / 'main.py').read_bytes())

    def test_simulation_cancel_retains_unmodified_copy(self):
        result = self.post('cancelled').json()['data']
        self.assertEqual('simulated_cancelled', result['status'])
        self.assertFalse(result['copy_modified'])
        self.assertEqual(self.original, (self.workspace / result['run_id'] / 'work/main.py').read_bytes())

    def test_same_request_key_cannot_change_scenario(self):
        self.assertEqual(200, self.post().status_code)
        self.assertEqual(409, self.post('failure').status_code)


if __name__ == '__main__': unittest.main()
