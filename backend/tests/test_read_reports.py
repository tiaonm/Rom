"""报告边界与真实进程验收；只读取测试临时目录，不调用模型。"""
import copy
import os
from pathlib import Path
import tempfile
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime.tool_adapters import ToolAdapterRegistry, ToolExecutionRequest
from runtime.verifiers import VerifierRegistry, VerificationRequest, canonical_payload, payload_hash


class ReadReportBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / 'notes.md').write_text('# 项目要求\n预算不得超过 100 元。', encoding='utf-8')

    def execute(self, *, dry_run=True, payload=None, scope=None, tool='materials.digest'):
        return ToolAdapterRegistry().execute(ToolExecutionRequest(
            job_id='test-job', tool_call_id='test-tool', tool_id=tool, tool_version='1',
            input_schema_version=1, input_payload=payload or {'root_path': str(self.root), 'allow_read': True},
            resource_scope=scope or (f'directory:{self.root}',), dry_run=dry_run, timeout_seconds=30))

    def test_requires_consent_and_exact_scope(self):
        for consent in (False, 'true', 1):
            result = self.execute(payload={'root_path': str(self.root), 'allow_read': consent})
            self.assertEqual('POLICY_DENIED', result.error_code)
        self.assertEqual('POLICY_DENIED', self.execute(scope=('directory:other',)).error_code)

    def test_source_change_is_terminal(self):
        preview = self.execute().output_payload
        (self.root / 'notes.md').write_text('changed', encoding='utf-8')
        result = self.execute(dry_run=False, payload={'root_path': str(self.root), 'allow_read': True,
                              'preflight_manifest_hash': preview['source_manifest_hash']})
        self.assertEqual('NO_RETRY_SOURCE_CHANGED', result.error_code)

    def test_raw_proposal_cannot_lower_approval_risk(self):
        from services.read_report_service import validate_proposal
        from domain.task_kernel import RiskLevel
        proposal = SimpleNamespace(input_payload={'root_path': str(self.root), 'allow_read': True},
                                   tool_version='1', input_schema_version=1, worker_profile='filesystem',
                                   dry_run=False, risk_level=RiskLevel.LOW)
        with self.assertRaisesRegex(ValueError, '精确审批'):
            validate_proposal(None, 'task', proposal, (f'directory:{self.root}',))

    def test_artifact_tampering_is_rejected(self):
        preview = self.execute().output_payload
        payload = {'root_path': str(self.root), 'allow_read': True,
                   'preflight_manifest_hash': preview['source_manifest_hash']}
        output = self.execute(dry_run=False, payload=payload).output_payload
        def verify(value):
            return VerifierRegistry().verify(VerificationRequest(
                task_id='task', step_id='step', tool_call_id='tool', tool_id='materials.digest', tool_version='1',
                dry_run=False, parameter_hash=payload_hash(canonical_payload(payload)), input_payload=payload,
                output_payload=value, output_payload_hash=payload_hash(canonical_payload(value)),
                resource_scope=(f'directory:{self.root}',)))
        self.assertEqual('passed', verify(output).verdict.value)
        forged = copy.deepcopy(output)
        forged['artifact']['content'] = '伪造结论'
        self.assertEqual('failed', verify(forged).verdict.value)

    def test_project_scripts_are_data_and_no_external_files_written(self):
        (self.root / 'main.py').write_text("raise RuntimeError('never execute')", encoding='utf-8')
        (self.root / 'package.json').write_text('{"scripts":{"start":"evil-command"}}', encoding='utf-8')
        before = sorted(p.name for p in self.root.iterdir())
        result = self.execute(tool='project.inspect')
        self.assertTrue(result.succeeded)
        self.assertFalse(result.output_payload['executed_repository_code'])
        self.assertEqual(before, sorted(p.name for p in self.root.iterdir()))

    def test_output_budget_and_unsupported_formats(self):
        for index in range(75):
            (self.root / f'{index}.md').write_text('中文' * 500, encoding='utf-8')
        result = self.execute()
        self.assertTrue(result.succeeded)
        self.assertEqual('partial', result.output_payload['status'])
        self.assertLess(len(canonical_payload(result.output_payload)), 256 * 1024)
        report = self.execute(dry_run=False, payload={'root_path': str(self.root), 'allow_read': True,
                              'preflight_manifest_hash': result.output_payload['source_manifest_hash']})
        self.assertTrue(report.succeeded)
        self.assertLess(len(canonical_payload(report.output_payload)), 256 * 1024)


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class ReadReportRuntimeTests(unittest.TestCase):
    # 复用真实后端生命周期，但不继承旧测试，避免重复发现和执行整套旧用例。
    from tests import test_automatic_runtime as harness
    setUp = harness.AutomaticRuntimeTests.setUp
    request = harness.AutomaticRuntimeTests.request
    start_backend = harness.AutomaticRuntimeTests.start_backend
    stop_backend = harness.AutomaticRuntimeTests.stop_backend
    wait_phase = harness.AutomaticRuntimeTests.wait_phase

    def start_report(self, tool, key):
        return self.request('POST', '/api/v2/orchestrations', {
            'goal': '生成来源报告', 'template_id': tool,
            'intent': {'root_path': str(self.root / 'sources'), 'allow_read': True}}, key)

    def test_two_persistent_pipelines_and_restart(self):
        sources = self.root / 'sources'
        sources.mkdir()
        (sources / 'notes.md').write_text('第一阶段：独立验证；第二阶段：人工验收。', encoding='utf-8')
        (sources / 'main.py').write_text('raise RuntimeError("must not execute")', encoding='utf-8')
        for index, tool in enumerate(('materials.digest', 'project.inspect')):
            key = f'report-runtime-start-{index}'
            initial = self.start_report(tool, key)
            task_id = initial['task_id']
            awaiting = self.wait_phase(task_id, 'awaiting_approval')
            self.assertTrue(awaiting['report_result']['sources'])
            self.assertNotIn('artifact', awaiting['report_result'])
            self.assertEqual(task_id, self.start_report(tool, key)['task_id'])
            if index == 0:
                self.stop_backend()
                self.start_backend()
                self.wait_phase(task_id, 'awaiting_approval')
            self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/approve', {}, f'report-approve-{index}')
            completed = self.wait_phase(task_id, 'completed')
            report = completed['report_result']
            self.assertEqual('passed', report['verification'])
            self.assertIn('SHA256', report['artifact']['content'])
            self.assertEqual(2, len(completed['tool_calls']))
            self.assertEqual(2, len(completed['verifications']))
            self.stop_backend()
            self.start_backend()
            restored = self.request('GET', f'/api/v2/tasks/{task_id}/orchestration')
            self.assertEqual(report['artifact'], restored['report_result']['artifact'])
            self.assertEqual(2, len(restored['jobs']))

    def test_refusal_and_source_change_stop(self):
        sources = self.root / 'sources'
        sources.mkdir()
        source = sources / 'notes.md'
        source.write_text('original', encoding='utf-8')
        denied = self.start_report('materials.digest', 'denied-report-start')['task_id']
        self.wait_phase(denied, 'awaiting_approval')
        self.request('POST', f'/api/v2/tasks/{denied}/orchestration/deny', {}, 'deny-report-once')
        stopped = self.wait_phase(denied, 'cancelled')
        self.assertNotIn('artifact', stopped['report_result'])
        task_id = self.start_report('materials.digest', 'changed-report-start')['task_id']
        self.wait_phase(task_id, 'awaiting_approval')
        source.write_text('changed after preview', encoding='utf-8')
        self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/approve', {}, 'changed-report-approve')
        failed = self.wait_phase(task_id, 'failed')
        self.assertEqual('NO_RETRY_SOURCE_CHANGED', failed['jobs'][-1]['last_error_code'])
        self.assertEqual(1, failed['jobs'][-1]['attempt'])
