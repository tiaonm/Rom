"""同一 Task 的多能力循环验收，只使用临时目录和已授信测试应用的预演。"""
import os
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.capability_plan import draft_sequence, validate_actions


class CapabilityPlanTests(unittest.TestCase):
    def test_draft_does_not_authorize(self):
        result = draft_sequence('先整理文件，然后汇总资料，再分析项目')
        self.assertEqual(['file.organize', 'materials.digest', 'project.inspect'], [a['tool_id'] for a in result['actions']])
        self.assertFalse(result['execution_authorized'])
        self.assertEqual('needs_clarification', draft_sequence('帮我安装软件')['status'])

    def test_nested_unknown_and_unbounded_plans_are_denied(self):
        for actions in ([], [{'tool_id': 'capability.sequence', 'intent': {}}],
                        [{'tool_id': 'shell.run', 'intent': {}}],
                        [{'tool_id': 'materials.digest', 'intent': {'root_path': 'x', 'allow_read': True}}] * 4):
            with self.assertRaises(ValueError):
                validate_actions({'actions': actions}, lambda tool, intent: intent)


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class CapabilitySequenceRuntimeTests(unittest.TestCase):
    from tests import test_automatic_runtime as harness
    setUp = harness.AutomaticRuntimeTests.setUp
    request = harness.AutomaticRuntimeTests.request
    start_backend = harness.AutomaticRuntimeTests.start_backend
    stop_backend = harness.AutomaticRuntimeTests.stop_backend
    wait_phase = harness.AutomaticRuntimeTests.wait_phase

    def start_sequence(self, actions):
        return self.request('POST', '/api/v2/orchestrations', {'goal': '验证组合任务',
            'template_id': 'capability.sequence', 'intent': {'actions': actions}}, 'sequence-start-key')

    def approve(self, task_id, approval, key):
        return self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/approve',
                            {'expected_approval_id': approval}, key)

    def test_three_capabilities_restart_and_old_approval_replay(self):
        root = self.root / 'source'
        root.mkdir()
        (root / 'note.txt').write_text('Evidence required', encoding='utf-8')
        actions = [
            {'tool_id': 'file.organize', 'intent': {'root_path': str(root), 'moves': [{'source': 'note.txt', 'destination': 'archive/note.txt'}]}},
            {'tool_id': 'materials.digest', 'intent': {'root_path': str(root), 'allow_read': True}},
            {'tool_id': 'project.inspect', 'intent': {'root_path': str(root), 'allow_read': True}},
        ]
        task_id = self.start_sequence(actions)['task_id']
        first = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        self.approve(task_id, first, 'sequence-approve-first')
        second = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        self.assertNotEqual(first, second)
        self.assertTrue((root / 'archive/note.txt').exists())
        self.stop_backend()
        self.start_backend()
        replay = self.approve(task_id, first, 'sequence-approve-first')
        self.assertEqual(second, replay['pending_approval']['approval_id'])
        self.assertEqual(4, len(replay['tool_calls']))
        self.approve(task_id, second, 'sequence-approve-second')
        third = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        self.approve(task_id, third, 'sequence-approve-third')
        final = self.wait_phase(task_id, 'completed')
        self.assertEqual(6, len(final['steps']))
        self.assertEqual(6, len(final['tool_calls']))
        self.assertEqual(6, len(final['verifications']))
        self.assertEqual(3, len(final['capability_results']))
        self.assertEqual('succeeded', final['task_status'])
        self.assertEqual(task_id, self.start_sequence(actions)['task_id'])

    def test_deny_application_preflight_stops_remaining_capabilities(self):
        root = self.root / 'source'
        root.mkdir()
        task_id = self.start_sequence([
            {'tool_id': 'application.launch', 'intent': {'application_id': 'test.python', 'arguments': []}},
            {'tool_id': 'materials.digest', 'intent': {'root_path': str(root), 'allow_read': True}},
        ])['task_id']
        approval = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        stopped = self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/deny',
                               {'expected_approval_id': approval}, 'deny-sequence-approval')
        self.assertEqual('cancelled', stopped['task_status'])
        self.assertEqual(2, len(stopped['tool_calls']))
        self.assertFalse(stopped['capability_results'])

    def test_failure_stops_before_third_capability(self):
        root = self.root / 'source'
        root.mkdir()
        source = root / 'note.txt'
        source.write_text('before', encoding='utf-8')
        task_id = self.start_sequence([{'tool_id': 'materials.digest',
            'intent': {'root_path': str(root), 'allow_read': True}} for _ in range(3)])['task_id']
        first = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        self.approve(task_id, first, 'failure-first-approve')
        second = self.wait_phase(task_id, 'awaiting_approval')['pending_approval']['approval_id']
        source.write_text('changed after second preview', encoding='utf-8')
        self.approve(task_id, second, 'failure-second-approve')
        failed = self.wait_phase(task_id, 'failed')
        self.assertEqual(4, len(failed['tool_calls']))
        self.assertEqual(4, len(failed['jobs']))
        self.assertEqual('NO_RETRY_SOURCE_CHANGED', failed['jobs'][-1]['last_error_code'])
        self.assertEqual('pending', failed['steps'][4]['status'])
