import unittest
from tests import test_coding_agent as fixtures
from services.activity_service import ActivityService, safe_details


class CodingTraceTests(unittest.TestCase):
    setUp = fixtures.CodingTests.setUp
    create = fixtures.CodingTests.create
    start = fixtures.CodingTests.start
    wait = fixtures.CodingTests.wait
    def test_event_snapshot_preserves_original_destination_and_file_actions(self):
        s = self.start(self.create())
        raw = self.service.store.load(s['task_id'])
        recorded = raw['events'][-1]
        self.assertEqual([{'path': 'index.html', 'action': 'create'}], recorded['details']['file_operations'])
        self.assertEqual([], recorded['details']['saved_files'])
        self.assertNotIn(fixtures.PAGE, str(recorded['details']))
        s = self.service.destination(s['task_id'], str(self.root / 'elsewhere'), s['review_sha256'], True)
        activity = ActivityService(lambda: None, lambda: self.root / 'tasks', lambda: None).snapshot(200)
        event = next(x for x in activity['items'] if x['id'] == f'coding:{s["task_id"]}:{recorded["sequence"]}')
        self.assertEqual(str(self.root / 'published'), event['details']['target_path'])
        s = self.service.accept_preview(s['task_id'], s['review_sha256'], True)
        self.service.publish(s['task_id'], s['review_sha256'], True)
        raw = self.service.store.load(s['task_id'])
        self.assertEqual(['index.html'], raw['events'][-1]['details']['saved_files'])

    def test_trace_redacts_credentials(self):
        details = safe_details({'target_path': 'token=sk-abcdefghijklmnopqrstuvwxyz123456'})
        self.assertNotIn('sk-abcdefghijklmnopqrstuvwxyz123456', str(details))


if __name__ == '__main__':
    unittest.main()
