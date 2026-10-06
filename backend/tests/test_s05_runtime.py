"""真实后端验收，独立端口和临时数据库，不调用付费模型。"""
import os
import unittest
from tests import test_runtime_api_smoke as runtime_smoke


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class GovernanceRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime_smoke.RuntimeApiSmokeTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        try:
            runtime_smoke.RuntimeApiSmokeTests.tearDownClass()
        finally:
            runtime_smoke.RuntimeApiSmokeTests.doClassCleanups()

    def setUp(self):
        status, body, _ = runtime_smoke.RuntimeApiSmokeTests.request('GET', '/api/v2/auth/bootstrap',
            headers={'Origin': 'http://127.0.0.1:3000'})
        self.assertEqual(200, status)
        self.headers = {'X-Local-Control-Token': body['data']['token'],
                        'X-Local-Control-Session': body['data']['session_id']}

    def test_legacy_urls_have_no_side_effects(self):
        for path in ('/api/v2/commands/execute', '/api/v2/automation/runner',
                     '/api/v2/automation/retry/1', '/api/v2/file_operations/delete',
                     '/api/v2/file_operations/create_directory', '/api/v2/permissions/gui/allow_once',
                     '/api/v2/chat/ocr', '/api/v2/software_downloads/confirm'):
            status, body, _ = runtime_smoke.RuntimeApiSmokeTests.request('POST', path, {'command': 'echo denied'}, self.headers)
            self.assertEqual(403, status, (path, body))
            self.assertEqual('POLICY_DENIED', body['error_code'])
        status, _, _ = runtime_smoke.RuntimeApiSmokeTests.request('GET', '/api/v2/security/packet_capture/interfaces', headers=self.headers)
        self.assertEqual(403, status)

    def test_read_requires_local_session(self):
        status, _, _ = runtime_smoke.RuntimeApiSmokeTests.request('GET', '/api/v2/system/applications')
        self.assertEqual(401, status)
        status, _, _ = runtime_smoke.RuntimeApiSmokeTests.request('GET', '/api/v2/system/applications', headers=self.headers)
        self.assertEqual(200, status)

    def test_static_project_inspection_through_real_api(self):
        root = runtime_smoke.RuntimeApiSmokeTests.authorized_root
        (root / 'main.py').write_text("raise RuntimeError('must never execute')", encoding='utf-8')
        (root / 'package.json').write_text('{"scripts":{"postinstall":"exit 1"}}', encoding='utf-8')
        payload = {'root_path': str(root)}
        status, _, _ = runtime_smoke.RuntimeApiSmokeTests.request('POST', '/api/v2/project-inspections', payload, self.headers)
        self.assertEqual(403, status)
        payload['allow_read'] = True
        status, body, _ = runtime_smoke.RuntimeApiSmokeTests.request('POST', '/api/v2/project-inspections', payload, self.headers)
        self.assertEqual(200, status, body)
        self.assertIn('main.py', body['data']['entry_candidates'])
        self.assertFalse(body['data']['executed_repository_code'])
        self.assertIn('SHA256', body['data']['report_markdown'])

    def test_chat_cannot_fall_back_to_old_file_commands(self):
        status, body, _ = runtime_smoke.RuntimeApiSmokeTests.request('POST', '/api/v2/chat/completions', {
            'messages': [{'role': 'user', 'content': '创建一个目录'}], 'session_id': 's05-test'}, self.headers)
        self.assertEqual(200, status, body)
        self.assertIn('没有执行', str(body))
        self.assertEqual('not_executed', body['data']['execution']['state'])
        self.assertFalse(body['data']['execution']['verified'])

    def test_existing_application_preflight_is_preserved(self):
        # 复用原有断言，不把扫描记录当成新授信，也不启动真实应用。
        runtime_smoke.RuntimeApiSmokeTests('test_index_identity_enters_preflight_without_new_trust').test_index_identity_enters_preflight_without_new_trust()


if __name__ == '__main__':
    unittest.main(defaultTest='GovernanceRuntimeTests')
