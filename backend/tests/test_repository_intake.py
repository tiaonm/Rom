"""Real local files + migrated ledger; no Git, model, cloud or source writes."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ENABLED = os.name == 'nt' and os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1'
if ENABLED:
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_event_store import TaskEventStore, IdempotencyConflict
    from runtime.repository_windows_files import LockedRepositoryFile
    from services.repository_intake_service import RepositoryIntakeService


@unittest.skipUnless(ENABLED, 'Windows local project runtime acceptance')
class RepositoryIntakeTests(unittest.TestCase):
    def setUp(self):
        validation = Path(__file__).resolve().parents[2] / 'validation'
        validation.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='project-intake-', dir=validation)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.project, self.internal = self.base / 'project', self.base / 'host'
        self.project.mkdir()
        self.internal.mkdir()
        (self.project / 'module.py').write_bytes(b'value = 1\n')
        (self.project / 'test_module.py').write_bytes(b'import unittest\n')
        (self.project / '.env').write_text('private fixture; must never read', encoding='utf-8')
        url = 'sqlite:///' + (self.internal / 'test.db').as_posix()
        upgrade_database(url)
        self.store = TaskEventStore(url)
        self.addCleanup(self.store.close)
        self.service = RepositoryIntakeService(self.store, internal_roots=[str(self.internal)])
        self.selection = dict(root_path=str(self.project), readable=['module.py', 'test_module.py'],
            writable=['module.py'], protected=['test_module.py'],
            executable=['module.py', 'test_module.py'], monitored=['module.py', 'test_module.py'])

    def intake(self, **changes):
        body = dict(preview_sha256=self.service.preview(**self.selection)['preview_sha256'],
            confirmed=True, tests_confirmed=True, user_action_id='local-project-click',
            issuer='test:local-user', goal='repair existing defect', **self.selection)
        body.update(changes)
        return self.service.intake(**body)

    def test_metadata_preview_has_zero_body_reads_and_does_not_require_git(self):
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('body read')):
            preview = self.service.preview(**self.selection)
        self.assertEqual(0, preview['source_bytes_read'])
        excluded = next(row for row in preview['inventory'] if row['name'] == '.env')
        self.assertTrue(excluded['excluded'])
        self.assertFalse(preview['execution_enabled'])

    def test_missing_consent_reads_nothing_and_creates_no_task(self):
        for key in ('confirmed', 'tests_confirmed'):
            with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('body read')):
                with self.assertRaisesRegex(ValueError, 'CONFIRMATION_REQUIRED'):
                    self.intake(**{key: False})
        self.assertEqual([], self.store.list_tasks())

    def test_intake_is_local_durable_metered_and_retry_does_not_scan_again(self):
        result = self.intake()
        root = result['task_id']
        self.assertEqual('awaiting_scope', result['status'])
        self.assertFalse(result['cloud_disclosure'])
        self.assertFalse(result['original_write_back'])
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('retry body read')):
            self.assertEqual(result, self.intake())
        snapshot, source, binding = self.service.load(root)
        self.assertEqual(b'value = 1\n', next(f.raw for f in snapshot.files if f.name == 'module.py'))
        self.assertNotIn('.env', source['original'])
        view = self.service.budget.recovery_view(root, now_ms=self.service.now())
        self.assertEqual(['settled'], [op['state'] for op in view['operations']])
        meter = self.service.budget.snapshot(root, now_ms=self.service.now())['balances']
        self.assertEqual(2 * sum(len(x.encode()) for x in source['original'].values()), meter['source_read_bytes']['settled'])
        self.assertEqual(0, meter['model_requests']['settled'])
        self.assertTrue(self.store.verify_chain(root).valid)

    def test_source_content_identity_and_directory_changes_are_conflicts(self):
        result = self.intake()
        _, source, _ = self.service.load(result['task_id'])
        self.service.verify_source(source)
        (self.project / 'module.py').write_text('value = 2\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'SOURCE_CONFLICT'):
            self.service.verify_source(source)
        (self.project / 'module.py').write_text('value = 1\n', encoding='utf-8')
        (self.project / 'new.txt').write_text('new entry', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'SOURCE_CONFLICT'):
            self.service.verify_source(source)

    def test_preserved_metadata_does_not_hide_content_changes(self):
        result = self.intake()
        _, source, _ = self.service.load(result['task_id'])
        path = self.project / 'module.py'
        before = path.stat()
        path.write_bytes(b'value = 2\n')
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, 'SOURCE_CONFLICT'):
            self.service.verify_source(source)

    def test_all_selected_files_are_locked_before_first_body_read(self):
        original = LockedRepositoryFile.read
        attempts = []
        def read(handle, *args, **kwargs):
            if not attempts:
                attempts.append(True)
                with self.assertRaises(PermissionError):
                    (self.project / 'test_module.py').write_bytes(b'changed')
            return original(handle, *args, **kwargs)
        with patch.object(LockedRepositoryFile, 'read', read):
            self.assertEqual('awaiting_scope', self.intake()['status'])
        self.assertEqual(b'import unittest\n', (self.project / 'test_module.py').read_bytes())

    def test_stale_preview_and_incomplete_python_closure_read_nothing(self):
        preview = self.service.preview(**self.selection)
        (self.project / 'new.py').write_text('raise AssertionError()', encoding='utf-8')
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('body read')):
            with self.assertRaisesRegex(ValueError, 'EXECUTION_CLOSURE'):
                self.intake(preview_sha256=preview['preview_sha256'])
        (self.project / 'new.py').unlink()
        (self.project / 'new.txt').write_text('new', encoding='utf-8')
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('body read')):
            with self.assertRaisesRegex(ValueError, 'PREVIEW_CHANGED'):
                self.service.intake(**self.selection, preview_sha256=preview['preview_sha256'],
                    confirmed=True, tests_confirmed=True, user_action_id='stale-click', issuer='test', goal='fix')

    def test_sensitive_source_rejected_and_unknown_intake_not_repeated(self):
        (self.project / 'module.py').write_text("api_key = 'sk-abcdefghijklmnopqrstuv123456'\n", encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'SENSITIVE'):
            self.intake()
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('retry body read')):
            result = self.intake()
        self.assertEqual('needs_verification', result['status'])
        view = self.service.budget.recovery_view(result['task_id'], now_ms=self.service.now())
        self.assertEqual('unknown', view['operations'][0]['state'])

    def test_result_transaction_failure_preserves_unknown_and_input(self):
        with patch.object(self.service.budget, 'complete_operation', side_effect=OSError('ledger failure')):
            with self.assertRaises(OSError):
                self.intake()
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('retry body read')):
            result = self.intake()
        self.assertEqual('needs_verification', result['status'])
        view = self.service.budget.recovery_view(result['task_id'], now_ms=self.service.now())
        self.assertEqual('unknown', view['operations'][0]['state'])
        self.assertEqual('value = 1\n', (self.project / 'module.py').read_text())

    def test_test_file_cannot_be_writable_and_control_action_is_bound_to_goal(self):
        with self.assertRaisesRegex(ValueError, 'INVALID_PROJECT_SCOPE'):
            self.service.preview(**{**self.selection, 'writable': ['test_module.py']})
        self.intake()
        with self.assertRaises(IdempotencyConflict):
            self.intake(goal='different goal')
