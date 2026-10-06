"""Real authenticated HTTP + workers + temporary filesystem; no paid model calls."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from tests.test_automatic_runtime import AutomaticRuntimeTests

@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime smoke opt-in')
class P0EndToEndTests(AutomaticRuntimeTests):
    app_module = 'tools.p0_fixture_app:app'

    def setUp(self):
        constructor = tempfile.TemporaryDirectory
        with patch('tempfile.TemporaryDirectory', lambda *args, **kwargs: constructor(prefix='p0-e2e-')):
            super().setUp()

    def coding(self, goal='P0 counter project', **overrides):
        body = dict(goal=goal, profile='web', mode='new', target_path=str(self.root / 'chosen'), files=['index.html'])
        body.update(overrides)
        return self.request('POST', '/api/v2/coding/tasks', body)

    def coding_wait(self, task_id, phases=('preview', 'failed', 'cancelled')):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            state = self.request('GET', '/api/v2/coding/tasks/' + task_id)
            if state['phase'] in phases:
                return state
            time.sleep(.1)
        self.fail(f'coding timeout: {state}')

    def begin(self, state, feedback=''):
        return self.request('POST', '/api/v2/coding/tasks/' + state['task_id'] + '/start',
                            dict(plan_sha256=state['plan_sha256'], confirmed=True, allow_cloud=False, feedback=feedback))

    def test_coding_create_directory_publish_archive_and_activity(self):
        existing = self.root / 'user-chosen'; existing.mkdir()
        (existing / 'keep.txt').write_text('unrelated')
        state = self.coding(mode='existing', target_path=str(existing), source_path=str(existing))
        self.assertFalse((existing / 'index.html').exists())
        self.begin(state)
        state = self.coding_wait(state['task_id'])
        self.assertEqual('preview', state['phase'])
        self.assertFalse((existing / 'index.html').exists())
        path = '/api/v2/coding/tasks/' + state['task_id']
        state = self.request('POST', path + '/accept-preview', dict(review_sha256=state['review_sha256'], confirmed=True))
        destination = self.root / 'other-chosen'; destination.mkdir()
        state = self.request('POST', path + '/destination', dict(target_path=str(destination), review_sha256=state['review_sha256'], confirmed=True))
        state = self.request('POST', path + '/publish', dict(review_sha256=state['review_sha256'], confirmed=True))
        self.assertEqual('saved', state['phase'])
        self.assertIn('P0 counter', (destination / 'index.html').read_text())
        self.assertEqual('unrelated', (existing / 'keep.txt').read_text())
        self.assertFalse((existing / 'index.html').exists())
        self.request('DELETE', path, dict(review_sha256=state['review_sha256'], confirmed=True))
        self.assertEqual([], self.request('GET', '/api/v2/coding/tasks'))
        self.assertTrue((destination / 'index.html').exists())
        activity = self.request('GET', '/api/v2/activity?limit=200')
        self.assertIn(state['task_id'], str(activity))
        self.stop_backend(); self.start_backend()
        self.assertEqual([], self.request('GET', '/api/v2/coding/tasks'))

    def test_coding_invalid_output_never_reuses_previous_project(self):
        previous = self.coding(); self.begin(previous)
        self.assertEqual('preview', self.coding_wait(previous['task_id'])['phase'])
        state = self.coding('P0 invalid project', target_path=str(self.root / 'invalid'))
        self.begin(state); state = self.coding_wait(state['task_id'])
        self.assertEqual('failed', state['phase'])
        self.assertEqual([], state['file_list'])
        self.assertFalse((self.root / 'invalid').exists())
        self.assertNotEqual(previous['task_id'], state['task_id'])

    def test_coding_continues_after_three_rounds_and_backend_restart(self):
        state = self.coding()
        for index in range(5):
            if index == 3:
                self.stop_backend(); self.start_backend()
                state = self.request('GET', '/api/v2/coding/tasks/' + state['task_id'])
            self.begin(state)
            state = self.coding_wait(state['task_id'])
            self.assertEqual('preview', state['phase'], state.get('error'))
            self.assertEqual(index + 1, len(state['rounds']))
        self.assertFalse((self.root / 'chosen').exists())

    def test_coding_cancel_and_restart_never_replay_model_write(self):
        state = self.coding('P0 slow project'); self.begin(state)
        self.request('POST', '/api/v2/coding/tasks/' + state['task_id'] + '/cancel', {})
        state = self.coding_wait(state['task_id'])
        self.assertEqual('cancelled', state['phase'])
        self.assertFalse((self.root / 'chosen').exists())
        slow = self.coding('P0 slow restart', target_path=str(self.root / 'restart'))
        self.begin(slow)
        self.stop_backend(); self.start_backend()
        restored = self.request('GET', '/api/v2/coding/tasks/' + slow['task_id'])
        self.assertEqual('interrupted', restored['phase'])
        self.assertFalse((self.root / 'restart').exists())

    def test_coding_edit_repair_preserves_original_until_publish(self):
        folder = self.root / 'existing'; folder.mkdir()
        original = '<html><body>Broken counter</body></html>'
        (folder / 'index.html').write_text(original)
        state = self.coding('P0 repair existing counter', mode='edit', target_path=str(folder), source_path=str(folder), allow_read=True)
        self.begin(state); state = self.coding_wait(state['task_id'])
        self.assertEqual('preview', state['phase'])
        self.assertEqual(original, (folder / 'index.html').read_text())
        path = '/api/v2/coding/tasks/' + state['task_id']
        state = self.request('POST', path + '/accept-preview', dict(review_sha256=state['review_sha256'], confirmed=True))
        self.request('POST', path + '/publish', dict(review_sha256=state['review_sha256'], confirmed=True))
        self.assertIn('P0 counter', (folder / 'index.html').read_text())

    def test_network_permission_search_activity_revocation_and_restart(self):
        request = dict(query='P0 public topic', provider='bing', confirmed=True, request_id='b'*32)
        draft = self.request('POST', '/api/v2/chat/completions', {
            'messages': [{'role': 'user', 'content': '联网搜索 P0 public topic'}],
            'conversation_id': 'chat-p0_network_123'})
        self.assertEqual('P0 public topic', draft['network_request']['query'])
        self.assertEqual('not_executed', draft['execution']['state'])
        self.assertFalse(self.request('GET', '/api/v2/permissions/network_search')['granted'])
        with self.assertRaisesRegex(AssertionError, 'HTTP 409'):
            self.request('POST', '/api/v2/network/search', request)
        with self.assertRaisesRegex(AssertionError, 'HTTP 409'):
            self.request('POST', '/api/v2/permissions/network_search/grant', {'provider': 'bing', 'confirmed': False})
        self.request('POST', '/api/v2/permissions/network_search/grant', {'provider': 'bing', 'confirmed': True})
        result = self.request('POST', '/api/v2/network/search', request)
        self.assertEqual('completed', result['status'])
        self.assertEqual('P0 public source fixture', result['items'][0]['title'])
        rows = self.request('GET', '/api/v2/activity?limit=200')['items']
        self.assertTrue(any(row['tool'] == 'network.public_search' and row['status'] == 'completed' for row in rows))
        self.request('POST', '/api/v2/permissions/network_search/revoke', {})
        with self.assertRaisesRegex(AssertionError, 'HTTP 409'):
            self.request('POST', '/api/v2/network/search', request)
        self.request('POST', '/api/v2/permissions/network_search/grant', {'provider': 'bing', 'confirmed': True})
        self.stop_backend(); self.start_backend()
        self.assertFalse(self.request('GET', '/api/v2/permissions/network_search')['granted'])

    def test_conversation_delete_and_restart_preserves_other_data(self):
        conversations = self.request('GET', '/api/v2/chat/conversations')
        self.assertTrue(any(row['conversation_id'] == 'chat-p0_fixture_123' for row in conversations))
        with self.assertRaisesRegex(AssertionError, 'HTTP 409'):
            self.request('DELETE', '/api/v2/chat/conversations/chat-p0_fixture_123', {'confirmed': False})
        self.request('DELETE', '/api/v2/chat/conversations/chat-p0_fixture_123', {'confirmed': True})
        self.assertEqual([], self.request('GET', '/api/v2/chat/conversations'))
        self.stop_backend(); self.start_backend()
        self.assertEqual([], self.request('GET', '/api/v2/chat/conversations'))
