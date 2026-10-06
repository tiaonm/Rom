"""复用对话入口验收报告能力：读取许可、锚点、预演、审批和报告在同一 Task。"""
import os
import unittest
from tests import test_automatic_runtime as harness
from services.action_dialogue_service import ActionDialogueService


class DialogueClassificationTests(unittest.TestCase):
    def test_reports_and_general_questions(self):
        self.assertEqual('materials.digest', ActionDialogueService.classify('帮我汇总资料'))
        self.assertEqual('project.inspect', ActionDialogueService.classify('分析这个项目的代码'))
        for text in ['什么是任务状态机', '如何停止任务', '总结一下刚才的话', '解释代码分析是什么意思']:
            self.assertIsNone(ActionDialogueService.classify(text))


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class DialogueReportRuntimeTests(unittest.TestCase):
    setUp = harness.AutomaticRuntimeTests.setUp
    request = harness.AutomaticRuntimeTests.request
    start_backend = harness.AutomaticRuntimeTests.start_backend
    stop_backend = harness.AutomaticRuntimeTests.stop_backend
    wait_phase = harness.AutomaticRuntimeTests.wait_phase

    def test_same_report_can_be_requested_twice_without_global_key_collision(self):
        root = self.root / 'repeat-source'
        root.mkdir()
        (root / 'note.md').write_text('same source', encoding='utf-8')
        ids = []
        for _ in range(2):
            draft = self.request('POST', '/api/v2/action-dialogue/turn',
                {'text': '帮我汇总资料', 'selections': {'root_path': str(root), 'allow_read': True}})
            task = self.request('POST', '/api/v2/action-dialogue/confirm', {'token': draft['token']})['task_id']
            self.assertEqual(task, self.request('POST', '/api/v2/action-dialogue/confirm', {'token': draft['token']})['task_id'])
            self.wait_phase(task, 'awaiting_approval')
            ids.append(task)
        self.assertNotEqual(*ids)

    def test_read_permission_approval_report_and_restart(self):
        root = self.root / 'report-source'
        root.mkdir()
        (root / 'note.md').write_text('Dialogue evidence fixture', encoding='utf-8')
        turn = self.request('POST', '/api/v2/action-dialogue/turn', {'text': '帮我汇总资料'})
        self.assertEqual('root_path', turn['field'])
        turn = self.request('POST', '/api/v2/action-dialogue/turn', {'text': str(root), 'token': turn['token']})
        self.assertEqual('allow_read', turn['field'])
        self.assertNotIn('preview', turn)
        turn = self.request('POST', '/api/v2/action-dialogue/turn', {'token': turn['token'], 'selections': {'allow_read': True}})
        self.assertEqual('preview_ready', turn['status'])
        task = self.request('POST', '/api/v2/action-dialogue/confirm', {'token': turn['token']})['task_id']
        state = self.wait_phase(task, 'awaiting_approval')
        self.assertEqual('anchor', state['contract_binding']['mode'])
        self.assertTrue(state['report_result']['dry_run'])
        self.assertNotIn('artifact', state['report_result'])
        self.request('POST', f'/api/v2/tasks/{task}/orchestration/approve', {}, 'approve-dialogue-report')
        state = self.wait_phase(task, 'awaiting_acceptance')
        self.assertTrue(state['report_result']['available'])
        self.stop_backend()
        self.start_backend()
        state = self.request('GET', f'/api/v2/tasks/{task}/orchestration')
        self.assertTrue(state['report_result']['available'])
        self.request('POST', f'/api/v2/tasks/{task}/acceptance', {'expected_task_version': state['task_version']}, 'accept-dialogue-report')
        self.assertEqual('completed', self.wait_phase(task, 'completed')['phase'])
