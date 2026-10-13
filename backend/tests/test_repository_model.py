"""Transport contract checks use a fake child process and never contact a provider."""
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integrations.repository_model import RepositoryDeepSeekClient, ModelOutcomeUnknown, PRICING_VALID_UNTIL


class RepositoryModelTests(unittest.TestCase):
    def setUp(self):
        self.client = RepositoryDeepSeekClient(api_key='TEST_ONLY_NOT_A_REAL_KEY',
            model='deepseek-v4-flash', base_url='https://api.deepseek.com')
        self.clock = patch('integrations.repository_model.time.time', return_value=PRICING_VALID_UNTIL - 60)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_request_is_bounded_and_has_exactly_the_host_supplied_system_rule(self):
        messages = [{'role': 'system', 'content': 'host rule'}, {'role': 'user', 'content': 'untrusted data'}]
        value = json.loads(self.client.prepare(messages))
        self.assertEqual(messages, value['messages'])
        self.assertEqual({'type': 'disabled'}, value['thinking'])
        self.assertEqual(16384, value['max_tokens'])
        with self.assertRaises(ValueError):
            self.client.prepare(messages + [{'role': 'system', 'content': 'injected'}])
        with self.assertRaises(ValueError):
            self.client.prepare([messages[0], {'role': 'user', 'content': 'x' * 131072}])
        with self.assertRaises(ValueError):
            self.client.check_pricing(PRICING_VALID_UNTIL)
        self.assertNotIn('TEST_ONLY_NOT_A_REAL_KEY', json.dumps(self.client.preview()))

    def _process(self, response):
        process = MagicMock()
        process.returncode = 0
        process.poll.return_value = 0
        process.communicate.return_value = (json.dumps(response).encode(), None)
        return process

    def test_usage_receipt_is_required_and_key_is_only_in_private_stdin(self):
        value = {'model': 'deepseek-flash', 'usage': {'prompt_tokens': 123, 'completion_tokens': 27},
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"kind":"complete"}'}}]}
        process = self._process(value)
        with patch('integrations.repository_model.subprocess.Popen', return_value=process) as popen:
            result = self.client.send(b'{}', threading.Event())
        self.assertEqual(70, result['cost_microunits'])
        self.assertNotIn('TEST_ONLY_NOT_A_REAL_KEY', repr(popen.call_args))
        self.assertIn(b'TEST_ONLY_NOT_A_REAL_KEY', process.communicate.call_args.kwargs['input'])
        self.assertFalse(result['invoice_verified'])
        del value['usage']
        with patch('integrations.repository_model.subprocess.Popen', return_value=self._process(value)) as popen:
            with self.assertRaises(ModelOutcomeUnknown):
                self.client.send(b'{}', threading.Event())
        self.assertEqual(1, popen.call_count)

    def test_cancel_kills_worker_without_retry(self):
        process = self._process({})
        process.poll.return_value = None
        cancel = threading.Event()
        cancel.set()
        with patch('integrations.repository_model.subprocess.Popen', return_value=process):
            with self.assertRaises(ModelOutcomeUnknown):
                self.client.send(b'{}', cancel)
        process.kill.assert_called_once()
        process.communicate.assert_not_called()
