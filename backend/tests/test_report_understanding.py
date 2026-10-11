"""理解能力验收：合成资料和模型桩，不外发真实用户文件、不调用收费模型。"""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.report_understanding_service import interpret_request, ReportUnderstandingService
from services.document_text_service import extract_document


class UnderstandingBoundaryTests(unittest.TestCase):
    def test_natural_language_never_authorizes(self):
        self.assertEqual('materials.digest', interpret_request('帮我总结文档要求')['template_id'])
        self.assertEqual('project.inspect', interpret_request('分析代码项目为什么无法启动')['template_id'])
        self.assertFalse(interpret_request('总结资料')['execution_authorized'])
        self.assertEqual('needs_clarification', interpret_request('帮我做点事')['status'])

    def test_citations_and_no_authorization_fields(self):
        report = {'sources': [{'path': 'notes.md', 'sha256': 'a'*64, 'excerpt': '禁止自动删除文件'}]}
        valid = {'claims': [{'text': '禁止自动删除文件', 'source_ids': ['S1']}], 'limitations': ['仅有摘录']}
        def run(payload):
            return ReportUnderstandingService(SimpleNamespace(chat=lambda messages: json.dumps(payload))).generate('提炼约束', report)
        self.assertEqual('ready', run(valid)['status'])
        valid['claims'][0]['source_ids'] = ['S999']
        self.assertEqual('rejected', run(valid)['status'])
        self.assertEqual('rejected', run({'approved': True, 'command': 'delete'})['status'])

    def test_common_credentials_are_not_in_model_prompt(self):
        from services.report_understanding_service import redact_common_credentials
        self.assertNotIn('private-value', redact_common_credentials('api_key=private-value'))
        self.assertNotIn('secret-value', redact_common_credentials('Authorization: Bearer secret-value'))

    def test_docx_text_and_entity_denial(self):
        def document(xml):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w') as archive:
                archive.writestr('word/document.xml', xml)
            return stream.getvalue()
        xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>需要独立审批</w:t></w:r></w:p></w:body></w:document>'
        self.assertIn('需要独立审批', extract_document('.docx', document(xml)))
        with self.assertRaises(ValueError):
            extract_document('.docx', document('<!DOCTYPE x [<!ENTITY x "bad">]><x>&x;</x>'))

    @unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'PDF dependency runtime')
    def test_pdf_text_and_scanned_document(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        writer = PdfWriter()
        page = writer.add_blank_page(300, 300)
        buffer = io.BytesIO()
        writer.write(buffer)
        with self.assertRaisesRegex(ValueError, 'OCR'):
            extract_document('.pdf', buffer.getvalue())
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject()
        content.set_data(b'BT /F1 12 Tf 30 100 Td (Evidence required) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(content)
        buffer = io.BytesIO()
        writer.write(buffer)
        self.assertIn('Evidence required', extract_document('.pdf', buffer.getvalue()))


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class UnderstandingRuntimeTests(unittest.TestCase):
    from tests import test_automatic_runtime as harness
    setUp = harness.AutomaticRuntimeTests.setUp
    request = harness.AutomaticRuntimeTests.request
    stop_backend = harness.AutomaticRuntimeTests.stop_backend
    wait_phase = harness.AutomaticRuntimeTests.wait_phase

    def start_backend(self):
        import subprocess
        from unittest.mock import patch
        original = subprocess.Popen
        # 模型桩只存在测试子进程，生产代码没有测试白名单或绕过参数。
        script = """
import json
from types import SimpleNamespace
import api.v2.report_understanding as r
def fake(*args, **kwargs):
    def chat(messages):
        print('TEST_MODEL_INVOKED_ONCE_MARKER', flush=True)
        return json.dumps({'claims':[{'text':'资料要求保留证据','source_ids':['S1']}],'limitations':['只见摘录']})
    return SimpleNamespace(chat=chat)
r.cloud_client = fake
r.OllamaClient = fake
import uvicorn
uvicorn.run('tools.runtime_diagnostics_app:app',host='127.0.0.1',port=PORT)
""".replace('PORT', str(self.port))
        def launch(args, **kwargs):
            return original([sys.executable, '-c', script], **kwargs)
        with patch('subprocess.Popen', side_effect=launch):
            self.harness.AutomaticRuntimeTests.start_backend(self)

    def test_summary_persists_replays_and_does_not_change_verdict(self):
        sources = self.root / 'sources'
        sources.mkdir()
        (sources / 'notes.md').write_text('每次操作需要证据。', encoding='utf-8')
        document = io.BytesIO()
        with zipfile.ZipFile(document, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>操作必须保留证据</w:t></w:r></w:p></w:document>')
        (sources / 'contract.docx').write_bytes(document.getvalue())
        interpreted = self.request('POST', '/api/v2/report-requests/interpret', {'text': '总结资料的主要要求'})
        task = self.request('POST', '/api/v2/orchestrations', {'goal': interpreted['goal'],
            'template_id': interpreted['template_id'], 'intent': {'root_path': str(sources), 'allow_read': True}}, 'understanding-task')
        task_id = task['task_id']
        self.wait_phase(task_id, 'awaiting_approval')
        self.request('POST', f'/api/v2/tasks/{task_id}/orchestration/approve', {}, 'understanding-approve')
        before = self.wait_phase(task_id, 'completed')
        self.assertTrue(any(s['path'] == 'contract.docx' for s in before['report_result']['sources']))
        path = f'/api/v2/tasks/{task_id}/report-summary'
        # 真实 HTTP 验证没有许可时被拒绝，不通过 test helper 吞掉异常。
        import urllib.request
        import urllib.error
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=b'{}',
            headers={**self.headers, 'Content-Type': 'application/json', 'Idempotency-Key': 'denied-summary'}, method='POST')
        with self.assertRaises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(req)
        self.assertEqual(400, denied.exception.code)
        summary = self.request('POST', path, {'allow_model': True, 'allow_cloud': True}, 'summary-once-key')
        self.assertEqual('ready', summary['status'])
        self.assertEqual('S1', summary['claims'][0]['source_ids'][0])
        replay = self.request('POST', path, {'allow_model': True, 'allow_cloud': True}, 'summary-once-key')
        self.assertEqual(summary['payload_ref'], replay['payload_ref'])
        after = self.request('GET', f'/api/v2/tasks/{task_id}/orchestration')
        self.assertEqual(before['verifications'], after['verifications'])
        self.assertEqual(before['tool_calls'], after['tool_calls'])
        self.stop_backend()
        self.log.seek(0)
        self.assertEqual(1, self.log.read().count(b'TEST_MODEL_INVOKED_ONCE_MARKER'))
        self.start_backend()
        self.assertEqual(summary['claims'], self.request('GET', path)['claims'])
        self.assertEqual('deleted', self.request('POST', path + '/forget', {})['status'])
        self.assertEqual('deleted', self.request('GET', path)['status'])
        self.assertTrue(self.request('GET', f'/api/v2/tasks/{task_id}/orchestration')['report_result']['artifact'])
