"""有限规划安全边界与真实 HTTP/Worker 验收；模型仅用测试进程内桩。"""
import json
import os
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.capability_candidate_service import parse_candidate
from services.capability_candidate_service import CapabilityCandidateService
from types import SimpleNamespace


class CandidateSchemaTests(unittest.TestCase):
    def test_leased_workers_and_cancelled_side_effect_jobs_block_replan(self):
        task = SimpleNamespace(status=SimpleNamespace(value='cancelled'), goal_payload_ref='goal')
        store = SimpleNamespace(read_payload=lambda ref: SimpleNamespace(status='available', content=b'goal'))
        snapshot = {'template_id': 'capability.sequence', 'intent': {'actions': [{'tool_id': 'file.organize', 'intent': {}}]},
                    'steps': [{'step_id': 'preview', 'status': 'succeeded'}, {'step_id': 'execute', 'status': 'cancelled'}],
                    'tool_calls': [{'tool_call_id': 'real', 'step_id': 'execute', 'status': 'cancelled'}],
                    'jobs': [{'tool_call_id': 'real', 'status': 'leased'}]}
        orch = SimpleNamespace(tasks=SimpleNamespace(store=store, get_task=lambda task_id: task),
                               anchors=None, snapshot=lambda task_id: snapshot)
        service = CapabilityCandidateService(orch)
        with self.assertRaisesRegex(ValueError, 'Worker'):
            service.inputs('task', None)
        snapshot['jobs'][0]['status'] = 'completed'
        with self.assertRaisesRegex(ValueError, '副作用'):
            service.inputs('task', None)

    def test_anchor_is_not_silently_dropped(self):
        task = SimpleNamespace(goal_payload_ref='goal')
        store = SimpleNamespace(read_payload=lambda ref: SimpleNamespace(status='available', content=b'goal'))
        orch = SimpleNamespace(tasks=SimpleNamespace(store=store, get_task=lambda task_id: task),
                               anchors=SimpleNamespace(current=lambda task_id: object()))
        with self.assertRaisesRegex(ValueError, '锚点'):
            CapabilityCandidateService(orch).inputs('task', [])

    def test_model_can_only_select_confirmed_ids(self):
        pool = [{'tool_id': 'materials.digest', 'intent': {'root_path': 'private', 'allow_read': True}}]
        value = parse_candidate('{"action_ids":["A1"],"explanation":"汇总"}', pool)
        self.assertEqual(pool, value['actions'])
        self.assertFalse(value['execution_authorized'])

    def test_unknown_fields_duplicates_and_unknown_tools_fail_closed(self):
        for raw in ('{"action_ids":["A1"],"explanation":"x","authorized":true}',
                    '{"action_ids":["A9"],"explanation":"x"}',
                    '{"action_ids":["A1","A1"],"explanation":"x"}',
                    '{"action_ids":[],"explanation":"x"}',
                    '{"action_ids":["A1"],"explanation":"x","explanation":"y"}',
                    '[]', 'not json'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_candidate(raw, [{'tool_id': 'materials.digest', 'intent': {}}])


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class CandidateRuntimeTests(unittest.TestCase):
    from tests import test_automatic_runtime as harness
    setUp = harness.AutomaticRuntimeTests.setUp
    request = harness.AutomaticRuntimeTests.request
    stop_backend = harness.AutomaticRuntimeTests.stop_backend
    wait_phase = harness.AutomaticRuntimeTests.wait_phase

    def start_backend(self):
        import subprocess
        from unittest.mock import patch
        original = subprocess.Popen
        # 桩只回传模型可见能力 ID，并检测精确路径或文件正文是否意外被发送。
        script = '''
import json
from types import SimpleNamespace
import api.v2.capability_candidates as r
def fake(*args, **kwargs):
    def chat(messages):
        print('CANDIDATE_MODEL_ONCE', flush=True)
        value = json.loads(messages[-1]['content'])
        assert 'PRIVATE_FILE_BODY' not in messages[-1]['content']
        assert 'root_path' not in messages[-1]['content']
        return json.dumps({'action_ids':[a['action_id'] for a in value['available_actions']], 'explanation':'按确认的能力生成候选'})
    return SimpleNamespace(chat=chat)
r.cloud_client = fake
r.OllamaClient = fake
import uvicorn
uvicorn.run('main:app', host='127.0.0.1', port=PORT)
'''.replace('PORT', str(self.port))
        def launch(args, **kwargs):
            return original([sys.executable, '-c', script], **kwargs)
        with patch('subprocess.Popen', side_effect=launch):
            self.harness.AutomaticRuntimeTests.start_backend(self)

    def denied(self, path, payload, key, code=400):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=json.dumps(payload).encode(),
            headers={**self.headers, 'Content-Type': 'application/json', 'Idempotency-Key': key}, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as result:
            urllib.request.urlopen(req)
        self.assertEqual(code, result.exception.code)
        result.exception.close()

    def make_source(self):
        root = self.root / 'source'
        root.mkdir()
        (root / 'note.txt').write_text('PRIVATE_FILE_BODY', encoding='utf-8')
        task = self.request('POST', '/api/v2/tasks', {'goal': '先汇总再分析'}, 'candidate-source-create')['task']
        actions = [{'tool_id': name, 'intent': {'root_path': str(root), 'allow_read': True}}
                   for name in ['materials.digest', 'project.inspect']]
        return task['task_id'], actions

    def propose(self, task, key, actions=None):
        return self.request('POST', f'/api/v2/tasks/{task}/capability-candidates',
            {'actions': actions, 'allow_model': True, 'allow_cloud': True}, key)

    def confirm(self, task, key):
        return self.request('POST', f'/api/v2/tasks/{task}/capability-candidates/{key}/confirm', {})

    def cancel_at_approval(self, task):
        pending = self.wait_phase(task, 'awaiting_approval')['pending_approval']['approval_id']
        self.request('POST', f'/api/v2/tasks/{task}/orchestration/deny',
                     {'expected_approval_id': pending}, 'deny-' + pending)

    def test_candidate_replay_restart_and_confirmation_require_new_approval(self):
        source, actions = self.make_source()
        path = f'/api/v2/tasks/{source}/capability-candidates'
        self.denied(path, {'actions': actions}, 'no-model-permission')
        candidate = self.propose(source, 'initial-candidate-key', actions)
        self.assertEqual('candidate', candidate['status'])
        replay = self.propose(source, 'initial-candidate-key', actions)
        self.assertEqual(candidate['actions'], replay['actions'])
        self.stop_backend()
        self.log.seek(0)
        self.assertEqual(1, self.log.read().count(b'CANDIDATE_MODEL_ONCE'))
        self.start_backend()
        self.assertEqual('candidate', self.request('GET', path + '/latest')['status'])
        child = self.confirm(source, 'initial-candidate-key')['task_id']
        self.assertNotEqual(source, child)
        state = self.wait_phase(child, 'awaiting_approval')
        self.assertEqual(child, self.confirm(source, 'initial-candidate-key')['task_id'])
        self.assertEqual(2, len(state['tool_calls']))
        self.assertTrue(all(c['status'] != 'succeeded' for c in state['tool_calls'] if not c['dry_run']))
        self.assertEqual('created', self.request('GET', f'/api/v2/tasks/{source}')['status'])

    def test_continuation_skips_completed_and_shares_three_attempt_budget(self):
        source, actions = self.make_source()
        self.propose(source, 'chain-candidate-1', actions)
        child = self.confirm(source, 'chain-candidate-1')['task_id']
        approval = self.wait_phase(child, 'awaiting_approval')['pending_approval']['approval_id']
        self.request('POST', f'/api/v2/tasks/{child}/orchestration/approve',
            {'expected_approval_id': approval}, 'approve-chain-first')
        self.cancel_at_approval(child)
        second = self.propose(child, 'chain-candidate-2')
        self.assertEqual(['project.inspect'], [a['tool_id'] for a in second['actions']])
        next_child = self.confirm(child, 'chain-candidate-2')['task_id']
        self.cancel_at_approval(next_child)
        self.assertEqual(3, self.propose(next_child, 'chain-candidate-3')['attempts_used'])
        final_child = self.confirm(next_child, 'chain-candidate-3')['task_id']
        self.cancel_at_approval(final_child)
        self.denied(f'/api/v2/tasks/{final_child}/capability-candidates',
            {'allow_model': True, 'allow_cloud': True}, 'chain-candidate-4')

    def test_stale_candidate_and_changed_idempotency_rejected(self):
        source, actions = self.make_source()
        self.propose(source, 'stale-candidate-1', actions)
        self.denied(f'/api/v2/tasks/{source}/capability-candidates',
            {'actions': actions, 'feedback': 'changed', 'allow_model': True, 'allow_cloud': True}, 'stale-candidate-1')
        self.propose(source, 'stale-candidate-2', actions)
        self.denied(f'/api/v2/tasks/{source}/capability-candidates/stale-candidate-1/confirm', {}, 'unused-confirm-key')

    def test_deleted_request_does_not_reset_budget_or_restore_candidate(self):
        source, actions = self.make_source()
        self.propose(source, 'deleted-candidate-1', actions)
        self.stop_backend()
        from infrastructure.task_event_store import TaskEventStore
        from infrastructure.capability_candidate_store import CapabilityCandidateStore
        store = TaskEventStore(f"sqlite:///{(self.root / 'tasks.db').as_posix()}")
        try:
            entry = next(e for e in store.list_events(source) if e.event.event_type == 'capability.planner.requested')
            store.delete_payload(source, entry.event.payload_ref, expected_version=store.get_task(source).version,
                actor_type='user', actor_id='test', correlation_id='delete-planner-source',
                idempotency_key='delete-planner-source', request_hash='delete-planner-source')
            self.assertEqual(1, sum(e.event.event_type == 'capability.planner.requested' for e in store.list_events(source)))
            with self.assertRaisesRegex(ValueError, '删除'):
                CapabilityCandidateStore(store).records(source, 'requested')
        finally:
            store.close()
        self.start_backend()
        self.denied(f'/api/v2/tasks/{source}/capability-candidates',
            {'actions': actions, 'allow_model': True, 'allow_cloud': True}, 'deleted-candidate-2')
