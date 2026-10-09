"""Real authenticated HTTP controls: no key, no provider call, no bypass."""
import json
import os
import time
import unittest
import urllib.error
import urllib.request
from tests import test_automatic_runtime as runtime
from integrations.repository_model import PRICING_VALID_UNTIL


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class RepositoryEvaluationApiTests(unittest.TestCase):
    setUp = runtime.AutomaticRuntimeTests.setUp
    request = runtime.AutomaticRuntimeTests.request
    start_backend = runtime.AutomaticRuntimeTests.start_backend
    stop_backend = runtime.AutomaticRuntimeTests.stop_backend

    def denied(self, path, payload=None, *, authenticated=True):
        headers = dict(self.headers) if authenticated else {}
        headers.update({'Origin': 'http://127.0.0.1:3000', 'Content-Type': 'application/json'})
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}' + path,
            data=None if payload is None else json.dumps(payload).encode(), headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(req, timeout=5)
        return raised.exception.code

    def test_preview_and_start_are_authenticated_and_require_explicit_confirmation(self):
        base = '/api/v2/repository-evaluations'
        self.assertIn(self.denied(base + '/preview', authenticated=False), (401, 403))
        if time.time() >= PRICING_VALID_UNTIL:
            # Price expiry is an expected fail-closed production state, not a CI bypass.
            self.assertEqual(409, self.denied(base + '/preview'))
            preview_hash = '0'*64
        else:
            preview = self.request('GET', base + '/preview')
            self.assertFalse(preview['provider']['credential_present'])
            self.assertFalse(preview['original_write_back'])
            self.assertEqual(0, preview['catalog']['initial_source_bytes'])
            preview_hash = preview['preview_sha256']
        body = {'preview_sha256': preview_hash, 'confirmed': False,
                'allow_cloud': False, 'user_action_id': 'api-test-action'}
        self.assertIn(self.denied(base, body, authenticated=False), (401, 403))
        self.assertEqual(409, self.denied(base, body))
        body.update(confirmed=True, allow_cloud=True)
        self.assertEqual(409, self.denied(base, body))  # Missing credential: no execution.
        self.assertEqual(422, self.denied(base, {**body, 'resource_scope': 'C:/'}))
