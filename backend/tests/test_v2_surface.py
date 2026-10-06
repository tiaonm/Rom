"""V2 migration contract, plus opt-in real local HTTP checks."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.v2.route_policy import LOCAL_ROUTES, TRUSTED_ROUTES
from tools.generate_contract_baselines import build_api_snapshot


class V2SourceTests(unittest.TestCase):
    def test_every_api_route_is_reviewed_and_no_legacy_handlers_exist(self):
        identities = {(r['method'], r['path']) for r in build_api_snapshot()['routes'] if r['path'].startswith('/api/')}
        self.assertEqual(LOCAL_ROUTES | TRUSTED_ROUTES, identities)
        self.assertFalse(LOCAL_ROUTES & TRUSTED_ROUTES)
        self.assertTrue(all(path.startswith('/api/v2/') for method, path in identities))
        self.assertNotIn(('POST', '/api/v2/commands/execute'), identities)
        self.assertNotIn(('POST', '/api/v2/automation/runner'), identities)
        self.assertFalse(list((Path(__file__).resolve().parents[1] / 'api/v1').glob('*.py')))

    def test_frontend_does_not_call_retired_api(self):
        root = Path(__file__).resolve().parents[2] / 'frontend/src'
        for path in root.rglob('*'):
            if path.suffix in {'.js', '.jsx', '.mjs', '.ts', '.tsx'}:
                self.assertNotIn('/api/v1', path.read_text(encoding='utf-8'), str(path))


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'real HTTP opt-in')
class V2RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.test_runtime_api_smoke import RuntimeApiSmokeTests
        cls.server = RuntimeApiSmokeTests
        cls.server.setUpClass()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.tearDownClass()
        finally:
            cls.server.doClassCleanups()

    def setUp(self):
        status, body, _ = self.server.request('GET', '/api/v2/auth/bootstrap',
            headers={'Origin': 'http://127.0.0.1:3000'})
        self.assertEqual(200, status)
        self.headers = {'X-Local-Control-Token': body['data']['token'],
                        'X-Local-Control-Session': body['data']['session_id']}

    def test_retired_urls_cannot_execute_or_bootstrap(self):
        for method, path in [('GET', '/api/v1/auth/bootstrap'), ('GET', '/api/v1/system/status'),
                             ('POST', '/api/v1/commands/execute'), ('POST', '/api/v1/automation/runner/'),
                             ('DELETE', '/api/v1/knowledge/documents/1')]:
            status, body, _ = self.server.request(method, path, headers=self.headers)
            self.assertEqual(410, status, body)
            self.assertFalse(body['data']['executed'])

    def test_independent_network_routes_keep_local_auth_and_explicit_consent(self):
        for method, path, payload in [
            ('GET', '/api/v2/permissions/network_search', None),
            ('POST', '/api/v2/permissions/network_search/grant', {'provider': 'bing', 'confirmed': True}),
            ('POST', '/api/v2/network/search', {'query': 'test', 'provider': 'bing', 'confirmed': True, 'request_id': 'c'*32}),
        ]:
            status, body, _ = self.server.request(method, path, payload)
            self.assertEqual(401, status, body)
        status, body, _ = self.server.request('POST', '/api/v2/permissions/network_search/grant',
            {'provider': 'bing', 'confirmed': False}, headers=self.headers)
        self.assertEqual(409, status, body)
        status, body, _ = self.server.request('POST', '/api/v2/permissions/network_search/grant',
            {'provider': 'bing', 'confirmed': True, 'url': 'http://127.0.0.1'}, headers=self.headers)
        self.assertEqual(422, status, body)

    def test_resource_security_chat_and_settings_reads_are_migrated(self):
        for path in ['/api/v2/system/status', '/api/v2/storage/summary', '/api/v2/file_operations/drives',
                     '/api/v2/system/applications', '/api/v2/security/status_snapshot', '/api/v2/security/events',
                     '/api/v2/security/alert_policy', '/api/v2/chat/conversations', '/api/v2/settings',
                     '/api/v2/coding/capabilities', '/api/v2/automation/history', '/api/v2/activity']:
            status, body, _ = self.server.request('GET', path, headers=self.headers)
            self.assertEqual(200, status, (path, body))
            if path.endswith('/security/status_snapshot'):
                self.assertFalse(body['data']['collection_available'])
                self.assertFalse(body['data']['network_collection_available'])
                self.assertIn('audit_events', body['data']['records'])
                self.assertIn('security_events', body['data']['records'])
            status, _, _ = self.server.request('GET', path)
            self.assertEqual(401, status, path)

    def test_openapi_contains_only_v2_apis(self):
        status, body, _ = self.server.request('GET', '/openapi.json')
        self.assertEqual(200, status)
        paths = body['paths']
        self.assertFalse(any(path.startswith('/api/v1') for path in paths))
        self.assertIn('/api/v2/coding/tasks/{task_id}/evidence', paths)
        self.assertNotIn('/api/v2/commands/execute', paths)

    def test_new_history_actions_require_auth_and_confirmation(self):
        path = '/api/v2/chat/conversations/chat-delete_test_123'
        status, _, _ = self.server.request('DELETE', path, payload={'confirmed': True})
        self.assertEqual(401, status)
        status, _, _ = self.server.request('DELETE', path, payload={'confirmed': False}, headers=self.headers)
        self.assertEqual(409, status)
        status, body, _ = self.server.request('DELETE', path, payload={'confirmed': True}, headers=self.headers)
        self.assertEqual(200, status, body)
        status, body, _ = self.server.request('DELETE', '/api/v2/coding/tasks/' + 'a' * 32,
            payload={'confirmed': True, 'review_sha256': 'b' * 64})
        self.assertEqual(401, status, body)


if __name__ == '__main__':
    unittest.main()
