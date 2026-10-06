import unittest
from unittest.mock import Mock, patch
from infrastructure.task_event_store import TaskEventStore
from services.task_application_service import TaskApplicationService, PlanStepInput, ToolCallProposalInput
from services.activity_service import ActivityService
from domain.task_kernel import RiskLevel
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from infrastructure.task_kernel_schema import metadata


class TaskHistoryTests(unittest.TestCase):
    def setUp(self):
        self.store = TaskEventStore('sqlite:///:memory:')
        self.store.engine.dispose()
        self.store.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        metadata.create_all(self.store.engine)
        self.addCleanup(self.store.close)
        self.tasks = TaskApplicationService(self.store)
        self.coding = Mock()
        self.coding.list_tasks.return_value = []
        self.patch = patch('services.task_history_service.CodingWorkspace', return_value=self.coding)
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.data = Mock()
        registry = Mock()
        registry.get_index.return_value = {'QQ': 'C:/Apps/QQ.exe'}
        registry.load_preferences.return_value = {'allowed_apps': {}}
        registry.application_id.return_value = 'app-' + 'a' * 64
        self.service = ActivityService(lambda: self.store, lambda: 'not-used', lambda: self.data,
                                       registry_provider=lambda: registry)

    def create(self, name, key):
        return self.tasks.create_task(goal=name, idempotency_key=key, correlation_id=key, actor_id='test').task

    def test_refresh_paging_and_background_requests_do_not_evict_tasks(self):
        ids = {self.create('任务' + str(i), str(i)).task_id for i in range(5)}
        first = self.service.task_history(2, 1)
        self.assertEqual([], first['unavailable_sources'])
        self.assertTrue(first['has_more'])
        self.assertEqual(first['items'], self.service.task_history(2, 1)['items'])
        loaded = {r['task_id'] for page in range(1, 4) for r in self.service.task_history(2, page)['items']}
        self.assertEqual(ids, loaded)
        self.assertFalse(self.service.task_history(2, 3)['has_more'])
        self.data.get_audit_logs.assert_not_called()

    def test_qq_name_steps_and_pending_state_are_grouped(self):
        task = self.create('打开QQ', 'qq')
        plan = self.tasks.create_plan(task.task_id, (PlanStepInput(kind='application.launch', acceptance_criteria=('verify',)),),
            expected_version=1, idempotency_key='plan', correlation_id='test', actor_id='test')
        step = plan.steps[0].step_id
        self.tasks.transition_step(task.task_id, step, 'ready', expected_task_version=2, expected_step_version=1,
            idempotency_key='ready', correlation_id='test', actor_id='test')
        self.tasks.propose_tool_call(task.task_id, ToolCallProposalInput(step_id=step, tool_id='application.launch',
            tool_version='1', input_schema_version=1, input_payload={'application_id': 'app-' + 'a' * 64, 'arguments': []},
            resource_scope=('application:' + 'app-' + 'a' * 64,), risk_level=RiskLevel.HIGH, dry_run=True,
            timeout_seconds=60, worker_profile='process'), expected_task_version=2, expected_step_version=2,
            idempotency_key='call', correlation_id='test', actor_id='test')
        group = self.service.task_history(20, 1)['items'][0]
        self.assertNotIn('detail_error', group, group)
        self.assertEqual('打开QQ', group['name'])
        self.assertEqual(['打开 QQ'], group['tools'])
        self.assertEqual(['C:/Apps/QQ.exe'], group['locations'])
        event = next(e for e in group['events'] if e['source'] == 'tool')
        self.assertEqual('awaiting_approval', event['status'])
        self.assertEqual('打开 QQ', event['name'])
        self.assertIn('仅预演', event['message'])
        self.assertGreater(len(group['events']), 1)

    def test_search_is_a_task_with_result_storage_and_no_fake_file_write(self):
        network = Mock()
        network.root_provider.return_value = 'C:/records/search'
        network.recent_records.return_value = [{'task_id': 'search1', 'provider': 'bing', 'status': 'completed',
            'started_at': 100, 'finished_at': 101, 'items': [{'title': '新闻结果'}], 'message': '找到1条'}]
        self.service.network_provider = lambda: network
        group = self.service.task_history(20, 1)['items'][0]
        self.assertEqual(['公开新闻搜索（bing）'], group['tools'])
        self.assertIn('search1.json', group['storage_note'])
        self.assertEqual([], group['saved_files'])
        self.assertEqual(2, len(group['events']))

    def test_coding_records_keep_steps_targets_and_only_confirmed_saved_files(self):
        self.coding.list_tasks.return_value = [{'task_id': 'code1', 'goal': '编写计算器',
            'phase': 'saved', 'updated_at': 102}]
        self.coding.directory.return_value = 'C:/work/code1'
        self.coding.load.return_value = {'target_path': 'C:/Projects/calculator',
            'publish_journal': {'completed': ['calculator.py']}, 'events': [
                {'sequence': 1, 'tool': 'python', 'operation': 'unittest.run', 'phase': 'running',
                 'message': '运行测试', 'time': 100, 'details': {}},
                {'sequence': 2, 'operation': 'saved', 'phase': 'saved',
                 'message': '确认后保存', 'time': 102, 'details': {'saved_files': ['calculator.py']}}]}
        group = self.service.task_history(20, 1)['items'][0]
        self.assertNotIn('detail_error', group)
        self.assertEqual(['calculator.py'], group['saved_files'])
        self.assertEqual(['C:/Projects/calculator'], group['locations'])
        self.assertEqual(['python'], group['tools'])
        self.assertEqual(2, len(group['events']))
        self.assertIn('C:/work/code1', group['storage_note'])


if __name__ == '__main__':
    unittest.main()
