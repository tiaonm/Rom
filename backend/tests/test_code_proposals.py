"""代码草案边界测试使用合成代码和模型桩，不上传用户项目或执行生成代码。"""
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
import tempfile
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.code_proposal_service import CodeProposalService
from services.report_understanding_service import ReportUnderstandingService


class CodeProposalTests(unittest.TestCase):
    def setUp(self):
        self.source = {'path': 'main.py', 'sha256': 'a' * 64, 'excerpt': '# entry',
                       'code_context': 'def add(a, b):\n    return a - b\n',
                       'context_start_line': 1, 'context_end_line': 2, 'context_truncated': False}
        self.report = {'sources': [self.source]}
        self.value = {'summary': '修复加法', 'edits': [{'source_id': 'S1',
                      'old_text': 'return a - b', 'new_text': 'return a + b'}],
                      'limitations': ['尚未执行测试']}

    def generate(self):
        return CodeProposalService(SimpleNamespace(chat=lambda _: json.dumps(self.value))).generate('修复', self.report)

    def test_draft_is_not_execution_or_permission(self):
        result = self.generate()
        self.assertEqual('proposal_ready', result['status'])
        self.assertEqual(0, result['files_written'])
        self.assertFalse(result['execution_authorized'])
        self.assertFalse(result['tests_executed'])
        self.assertIn('+    return a + b', result['edits'][0]['diff'])

    def test_fabricated_reference_rejected(self):
        self.value['edits'][0]['source_id'] = '../../outside.py'
        self.assertEqual('rejected', self.generate()['status'])

    def test_unseen_original_rejected(self):
        self.value['edits'][0]['old_text'] = 'not supplied'
        self.assertEqual('rejected', self.generate()['status'])

    def test_redacted_source_cannot_be_rewritten(self):
        self.source['code_context'] += 'password=private-value\n'
        self.assertEqual('rejected', self.generate()['status'])

    def test_commands_and_authorization_fields_rejected(self):
        self.value['command'] = 'anything'
        self.assertEqual('rejected', self.generate()['status'])

    def test_old_excerpt_requires_new_report(self):
        del self.source['code_context']
        self.assertEqual('PROJECT_CONTEXT_REQUIRED', self.generate()['reason'])

    def test_analysis_receives_real_code_not_only_preview(self):
        def chat(messages):
            self.assertIn('return a - b', messages[1]['content'])
            self.assertIn('main.py', messages[1]['content'])
            return json.dumps({'claims': [{'text': '实际执行减法', 'source_ids': ['S1']}], 'limitations': ['未运行']})
        result = ReportUnderstandingService(SimpleNamespace(chat=chat)).generate('分析', self.report)
        self.assertEqual('ready', result['status'])

    def test_project_report_has_bounded_code_context(self):
        from services.read_report_service import read_sources
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'main.py').write_text('print(1)\n' * 800, encoding='utf-8')
            report = read_sources('project.inspect', {'root_path': str(root), 'allow_read': True},
                                  (f'directory:{root}',))
            source = report['sources'][0]
            self.assertGreater(len(source['code_context']), 400)
            self.assertLessEqual(len(source['code_context']), 4000)
            self.assertTrue(source['context_truncated'])
            self.assertEqual(len(source['code_context'].splitlines()), source['context_end_line'])

    def test_report_kind_can_be_corrected_before_reading(self):
        from services.action_dialogue_service import ActionDialogueService
        service = ActionDialogueService(Mock(), Mock(), 'test-report-selection')
        first = service.turn('帮我分析桌面的文件')
        self.assertEqual('materials.digest', first['template_id'])
        corrected = service.turn('', first['token'], {'template_id': 'project.inspect'})
        self.assertEqual('project.inspect', corrected['template_id'])
        self.assertEqual('root_path', corrected['field'])
        with self.assertRaises(ValueError):
            service.turn('', first['token'], {'template_id': 'application.launch'})


if __name__ == '__main__':
    unittest.main()
