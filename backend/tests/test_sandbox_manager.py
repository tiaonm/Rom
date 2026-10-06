"""统一沙箱的合成项目测试；测试不会执行生成代码，也不访问用户项目。"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain.sandbox import SandboxAuthority, SandboxDenied, SandboxPolicy, relative_file
from runtime.sandbox_backend import WindowsSandboxBackend
from services.sandbox_manager import SandboxManager


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'
        self.jobs = Path(self.temp.name) / 'jobs'
        self.root.mkdir()
        self.jobs.mkdir()
        self.original = b'def add(a, b):\n    return a - b\n'
        (self.root / 'main.py').write_bytes(self.original)
        self.digest = hashlib.sha256(self.original).hexdigest()
        self.authority = SandboxAuthority(b'x' * 32)
        self.events = []
        self.manager = SandboxManager(self.jobs, self.authority, lambda *args: self.events.append(args))
        self.ticket = self.authority.issue('task-test', self.root, {'main.py': self.digest}, ['main.py'])

    def edit(self):
        return {'path': 'main.py', 'source_sha256': self.digest,
                'old_text': 'return a - b', 'new_text': 'return a + b'}

    def test_snapshot_patch_preserves_original_and_input(self):
        result = self.manager.prepare(self.ticket)
        run = result['run_id']
        updated = self.manager.apply_draft(run, [self.edit()])
        self.assertEqual('draft_ready', updated['phase'])
        self.assertEqual(self.original, (self.root / 'main.py').read_bytes())
        self.assertEqual(self.original, (self.jobs / run / 'input/main.py').read_bytes())
        self.assertIn(b'return a + b', (self.jobs / run / 'work/main.py').read_bytes())
        self.assertEqual(['prepare_requested', 'prepared', 'patch_requested', 'draft_applied'], [e[2] for e in self.events])

    def test_tampered_grant_has_no_side_effects(self):
        self.ticket['grant']['writable'].append('other.py')
        with self.assertRaises(SandboxDenied): self.manager.prepare(self.ticket)
        self.assertEqual([], list(self.jobs.iterdir()))

    def test_expired_grant(self):
        with patch('domain.sandbox.time.time', return_value=self.ticket['grant']['expires_at'] + 1):
            with self.assertRaises(SandboxDenied): self.manager.prepare(self.ticket)

    def test_changed_source_rejected(self):
        (self.root / 'main.py').write_bytes(b'changed')
        with self.assertRaises(SandboxDenied): self.manager.prepare(self.ticket)

    def test_read_only_scope_rejects_patch(self):
        ticket = self.authority.issue('task-test', self.root, {'main.py': self.digest}, [])
        run = self.manager.prepare(ticket)['run_id']
        with self.assertRaises(SandboxDenied): self.manager.apply_draft(run, [self.edit()])

    def test_changed_copy_not_overwritten(self):
        run = self.manager.prepare(self.ticket)['run_id']
        (self.jobs / run / 'work/main.py').write_bytes(b'user edit')
        with self.assertRaises(SandboxDenied): self.manager.apply_draft(run, [self.edit()])
        self.assertEqual(b'user edit', (self.jobs / run / 'work/main.py').read_bytes())

    def test_no_host_execution_fallback(self):
        run = self.manager.prepare(self.ticket)['run_id']
        with patch('subprocess.Popen', side_effect=AssertionError('host code execution')):
            result = self.manager.execute(run)
        self.assertFalse(result['executed'])
        self.assertEqual('execution_blocked', result['phase'])

    def test_cancel_prevents_patch_and_retains_evidence(self):
        run = self.manager.prepare(self.ticket)['run_id']
        self.manager.cancel(run)
        with self.assertRaises(SandboxDenied): self.manager.apply_draft(run, [self.edit()])
        self.assertTrue((self.jobs / run / 'input/main.py').exists())

    def test_audit_failure_prevents_prepare(self):
        def failed(*args): raise RuntimeError('database unavailable')
        manager = SandboxManager(self.jobs, self.authority, failed)
        with self.assertRaises(RuntimeError): manager.prepare(self.ticket)
        self.assertEqual([], list(self.jobs.iterdir()))

    def test_tampered_state_rejected(self):
        run = self.manager.prepare(self.ticket)['run_id']
        file = self.jobs / run / 'state.json'
        state = json.loads(file.read_text())
        state['state']['phase'] = 'other'
        file.write_text(json.dumps(state))
        with self.assertRaises(SandboxDenied): self.manager.cancel(run)

    def test_paths_and_network_fail_closed(self):
        for name in ('../x.py', 'C:/x.py', 'foo:stream', '.env', 'secrets.py', 'CON.py', 'dir\\x.py', 'a/./b.py'):
            with self.subTest(name=name), self.assertRaises(SandboxDenied): relative_file(name)
        with self.assertRaises(SandboxDenied): SandboxPolicy(allow_network=True).validate()

    def test_smoke_configuration_exposes_no_host_resources(self):
        root = ET.fromstring(WindowsSandboxBackend.smoke_configuration())
        self.assertEqual('Disable', root.findtext('Networking'))
        self.assertEqual('Disable', root.findtext('ClipboardRedirection'))
        self.assertIsNone(root.find('MappedFolders'))
        self.assertIsNone(root.find('LogonCommand'))

    def test_existing_lock_is_not_removed_or_bypassed(self):
        run = self.manager.prepare(self.ticket)['run_id']
        lock = self.jobs / run / '.operation.lock'
        lock.touch()
        with self.assertRaises(SandboxDenied): self.manager.apply_draft(run, [self.edit()])
        self.assertTrue(lock.exists())

    def test_interrupted_patch_cannot_be_automatically_replayed(self):
        run = self.manager.prepare(self.ticket)['run_id']
        original_replace = os.replace
        def interrupted(source, target):
            if Path(source).name.startswith('.patch-'):
                raise OSError('simulated interrupted write')
            return original_replace(source, target)
        with patch('services.sandbox_manager.os.replace', side_effect=interrupted):
            with self.assertRaises(OSError): self.manager.apply_draft(run, [self.edit()])
        with self.assertRaises(SandboxDenied): self.manager.apply_draft(run, [self.edit()])
        self.assertEqual(self.original, (self.root / 'main.py').read_bytes())

    def test_workspace_must_not_overlap_project(self):
        nested = self.root / 'sandbox'
        nested.mkdir()
        manager = SandboxManager(nested, self.authority, lambda *args: None)
        with self.assertRaises(SandboxDenied): manager.prepare(self.ticket)

    def test_policy_rejects_non_integer_and_unbounded_budgets(self):
        for policy in (SandboxPolicy(timeout_seconds=True), SandboxPolicy(memory_mb=999999),
                       SandboxPolicy(max_files=1000)):
            with self.assertRaises(SandboxDenied): policy.validate()

    @unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'runtime dependencies required')
    def test_real_task_audit_is_persisted_and_idempotent(self):
        from infrastructure.migrations import upgrade_database
        from infrastructure.task_event_store import TaskEventStore
        from infrastructure.sandbox_audit_store import SandboxAuditStore
        from services.task_application_service import TaskApplicationService
        url = 'sqlite:///' + (Path(self.temp.name) / 'audit.db').as_posix()
        upgrade_database(url)
        store = TaskEventStore(url)
        self.addCleanup(store.close)
        task = TaskApplicationService(store).create_task(goal='修复合成项目', idempotency_key='sandbox-test',
                correlation_id='sandbox-test', actor_id='test-user').task
        audit = SandboxAuditStore(store)
        first = audit.record(task.task_id, 'a' * 32, 'prepared', {'files': {}})
        second = audit.record(task.task_id, 'a' * 32, 'prepared', {'files': {}})
        self.assertEqual(first, second)
        self.assertEqual(1, len([e for e in store.list_events(task.task_id) if e.event.event_type == 'sandbox.prepared']))
        self.assertEqual('available', store.read_payload(first).status)


if __name__ == '__main__': unittest.main()
