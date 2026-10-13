"""Authenticated local project consent and durable HTTP replay, no provider calls."""
import json
import os
from pathlib import Path
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from tests import test_automatic_runtime as harness


@unittest.skipUnless(os.name == 'nt' and os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'Windows project HTTP runtime')
class RepositoryProjectApiTests(unittest.TestCase):
    request = harness.AutomaticRuntimeTests.request
    start_backend = harness.AutomaticRuntimeTests.start_backend
    stop_backend = harness.AutomaticRuntimeTests.stop_backend

    def setUp(self):
        # AppData (including the OS temp folder) is intentionally forbidden.
        # Put this source fixture in the checkout's owned validation directory.
        validation = Path(__file__).resolve().parents[2] / 'validation'
        validation.mkdir(exist_ok=True)
        original = harness.tempfile.TemporaryDirectory
        def temporary(*args, **kwargs):
            kwargs.setdefault('dir', validation)
            return original(*args, **kwargs)
        with patch.dict(os.environ, {'ASTRACORE_REPOSITORY_PROJECTS': '1'}), \
                patch.object(harness.tempfile, 'TemporaryDirectory', side_effect=temporary):
            harness.AutomaticRuntimeTests.setUp(self)
        # Host database/workspace roots must never become project input.
        source_temp = original(prefix='api-source-', dir=validation)
        self.addCleanup(source_temp.cleanup)
        self.source = Path(source_temp.name).resolve()
        (self.source / 'module.py').write_bytes(b'value = 1\n')
        (self.source / 'test_module.py').write_bytes(b'import unittest\n')
        self.selection = dict(root_path=str(self.source.resolve()), readable=['module.py', 'test_module.py'],
            writable=['module.py'], protected=['test_module.py'], executable=['module.py', 'test_module.py'],
            monitored=['module.py', 'test_module.py'])

    def denied(self, path, body=None, *, authenticated=True):
        headers = dict(self.headers) if authenticated else {}
        headers.update({'Content-Type': 'application/json', 'Origin': 'http://127.0.0.1:3000'})
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}' + path,
            data=None if body is None else json.dumps(body).encode(), headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        return raised.exception.code

    def test_intake_requires_authentication_two_confirmations_and_survives_restart(self):
        base = '/api/v2/repository-projects'
        self.assertIn(self.denied(base + '/preview', self.selection, authenticated=False), (401, 403))
        preview = self.request('POST', base + '/preview', self.selection)
        self.assertEqual(0, preview['source_bytes_read'])
        body = dict(**self.selection, preview_sha256=preview['preview_sha256'], goal='fix existing defect',
            confirmed=False, tests_confirmed=False, user_action_id='api-project-intake')
        self.assertEqual(409, self.denied(base + '/intake', body))
        self.assertEqual(422, self.denied(base + '/intake', {**body, 'tool_versions': {'shell': '1'}}))
        body.update(confirmed=True, tests_confirmed=True)
        result = self.request('POST', base + '/intake', body)
        self.assertEqual('awaiting_scope', result['status'])
        self.assertFalse(result['execution_enabled'])
        path = base + '/' + result['task_id']
        self.assertIn(self.denied(path + '/run-preview', authenticated=False), (401, 403))
        run = {'preview_sha256': '0'*64, 'confirmed': False, 'allow_cloud': False, 'user_action_id': 'api-project-run'}
        self.assertIn(self.denied(path + '/run', run, authenticated=False), (401, 403))
        self.assertEqual(409, self.denied(path + '/run', run))
        self.assertEqual(422, self.denied(path + '/run', {**run, 'limits': {'model_requests': 10000}}))
        self.assertEqual(409, self.denied(path + '/cancel', {'user_action_id': 'no-active-project-run'}))
        self.assertEqual(409, self.denied(base + '/unrelated/cancel', {'user_action_id': 'no-active-project-run'}))
        self.assertEqual(409, self.denied(base + '/unrelated/evidence'))
        self.assertEqual(result['task_id'], self.request('POST', base + '/intake', body)['task_id'])
        self.stop_backend()
        with patch.dict(os.environ, {'ASTRACORE_REPOSITORY_PROJECTS': '1'}):
            self.start_backend()
        restored = self.request('GET', base + '/' + result['task_id'])
        self.assertEqual(result['catalog'], restored['catalog'])
        self.assertEqual(result['task_id'], self.request('POST', base + '/intake', body)['task_id'])
        self.assertEqual(b'value = 1\n', (self.source / 'module.py').read_bytes())

    def test_feature_off_does_not_enable_intake_and_unknown_paths_stay_denied(self):
        self.stop_backend()
        with patch.dict(os.environ, {'ASTRACORE_REPOSITORY_PROJECTS': '0'}):
            self.start_backend()
        capabilities = self.request('GET', '/api/v2/repository-projects/capabilities')
        self.assertFalse(capabilities['intake_enabled'])
        self.assertFalse(capabilities['git_required'])
        self.assertEqual(409, self.denied('/api/v2/repository-projects/preview', self.selection))
        self.assertEqual(409, self.denied('/api/v2/repository-projects/unrelated/run-preview'))
