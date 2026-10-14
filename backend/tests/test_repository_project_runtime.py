"""Local no-Git projects, real handles/ledger; SCRIPTED model, no provider requests."""
import json
import os
import sys
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_repository_intake as fixture

ENABLED = os.name == 'nt' and os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1'
if ENABLED:
    from sqlalchemy import select
    from domain.repository_budget import vector
    from domain.repository_snapshot import encoded
    from infrastructure.repository_authorization_store import RepositoryAuthorizationStore, TOOL_VERSIONS
    from infrastructure.repository_budget_store import canonical
    from infrastructure.task_kernel_schema import repository_budget_accounts as accounts
    from runtime.repository_windows_files import LockedRepositoryFile
    from services.repository_evaluation_service import RepositoryEvaluationService
    from services.repository_invocations import RepositoryInvocations, SourceConflict


@unittest.skipUnless(ENABLED, 'Windows project runtime acceptance')
class RepositoryProjectRuntimeTests(unittest.TestCase):
    setUp = fixture.RepositoryIntakeTests.setUp
    intake = fixture.RepositoryIntakeTests.intake

    def activate(self, *, root=None, now=None, **changes):
        if root is None:
            root = self.intake()['task_id']
        snapshot, source, row = self.service.load(root)
        auth = RepositoryAuthorizationStore(self.service.budget, b'project-fixture-signing-key-32-bytes')
        now = now or self.service.now()
        limits = vector({'model_requests': 20, 'rounds': 20, 'tool_calls': 40, 'source_read_bytes': 2097152,
            'context_bytes': 2097152, 'model_output_bytes': 1048576, 'tool_output_bytes': 1048576,
            'evidence_bytes': 16777216, 'tool_time_ms': 600000, 'test_time_ms': 180000,
            'elapsed_ms': 1800000, 'cost_microunits': 1000000})
        with self.store.engine.connect() as connection:
            account = dict(self.service.budget._account(connection, root))
        account.update(limits_json=canonical(limits), deadline_ms=now + limits['elapsed_ms'])
        body = {'profile': 'repository-agent-v1', 'resource_manifest_sha256': snapshot.manifest_sha256,
            'tool_versions': TOOL_VERSIONS, 'provider_id': 'SCRIPTED_TEST_ONLY', 'model_id': 'script',
            'endpoint_config_digest': 'a'*64, 'disclosure_policy': {'mode': 'local', 'allow_external': False,
            'file_ids': [f.file_id for f in snapshot.files]}, 'acceptance_manifest_sha256': row['acceptance_sha256'],
            'budget_policy_sha256': auth.budget_policy(account), 'expires_at': account['deadline_ms'],
            'issuer': 'fixture-local-owner', 'user_action_id': 'project-runtime-confirm'}
        body.update(changes)
        grant = auth.issue_grant(root, body, now_ms=now, initial_limits=limits, initial_preview_sha256='e'*64)
        return root, snapshot, source, auth, grant, body, limits

    def bridge(self):
        root, snapshot, source, auth, grant, _, _ = self.activate()
        facts = {'resource_manifest_sha256': snapshot.manifest_sha256, 'checkpoint_id': snapshot.checkpoint_id,
            'provider_id': 'SCRIPTED_TEST_ONLY', 'model_id': 'script', 'endpoint_config_digest': 'a'*64,
            'acceptance_manifest_sha256': self.service.load(root)[2]['acceptance_sha256'],
            'backend_identity': 'TEST_METADATA_ONLY', 'facts_sha256': 'b'*64}
        bridge = RepositoryInvocations(root=root, budget=self.service.budget, authorization=auth,
            grant=grant, facts_provider=lambda: facts, source_guard=lambda: self.service.guard_source(source),
            source_read_bound=sum(len(s.encode()) for s in source['original'].values()))
        return bridge, source

    def invoke(self, bridge, execute):
        return bridge.invoke('repo.read', {'fixture': True}, amounts={'tool_calls': 1,
            'source_read_bytes': 0, 'tool_time_ms': 2000, 'tool_output_bytes': 4096,
            'evidence_bytes': 32768}, timeout_ms=2000, execute=execute)

    def test_first_activation_starts_runtime_clock_once_without_refunding_intake(self):
        root = self.intake()['task_id']
        before = self.service.budget.snapshot(root, now_ms=self.service.now())
        now = self.service.now() + 2000000  # UI waited longer than preparation's old deadline.
        # The simulated UI wait also advances the host clock sampled under the
        # SQLite writer lock. Do not mix a future request with real earlier UTC.
        with patch.object(self.service,'now',return_value=now) as host_clock:
            root, _, _, auth, grant, body, limits = self.activate(root=root, now=now)
            after = self.service.budget.snapshot(root, now_ms=now)
            self.assertEqual(now + 1800000, after['deadline_ms'])
            self.assertEqual(0, after['balances']['elapsed_ms']['settled'])
            for d in ('source_read_bytes', 'evidence_bytes', 'tool_time_ms'):
                self.assertEqual(before['balances'][d]['settled'], after['balances'][d]['settled'])
            host_clock.return_value=now+10
            again = auth.issue_grant(root, body, now_ms=now+10, initial_limits=limits, initial_preview_sha256='e'*64)
            self.assertTrue(again['replayed'])
            self.assertEqual(grant['grant_id'], again['grant_id'])
            host_clock.return_value=now+20
            with self.assertRaises(ValueError):
                auth.issue_grant(root, {**body, 'user_action_id': 'different-confirm'}, now_ms=now+20,
                    initial_limits=limits, initial_preview_sha256='e'*64)
            self.assertEqual(now+1800000, self.service.budget.snapshot(root, now_ms=now+20)['deadline_ms'])
            self.assertTrue(self.store.verify_chain(root).valid)

    def test_invalid_scope_or_policy_rolls_back_activation_and_all_events(self):
        root = self.intake()['task_id']
        with self.store.engine.connect() as connection:
            before = dict(self.service.budget._account(connection, root))
        count = len(self.store.list_events(root))
        for changes in ({'resource_manifest_sha256': 'f'*64}, {'budget_policy_sha256': 'f'*64}):
            with self.assertRaises(ValueError):
                self.activate(root=root, **changes)
            with self.store.engine.connect() as connection:
                self.assertEqual(before, dict(self.service.budget._account(connection, root)))
            self.assertEqual(count, len(self.store.list_events(root)))

    def test_pending_intake_cannot_activate_and_event_failure_rolls_back_budget(self):
        root = self.intake()['task_id']
        with self.store.engine.connect() as connection:
            before = dict(self.service.budget._account(connection, root))
        record = self.service.budget._record
        def fail(connection, task, kind, *args, **kwargs):
            if kind == 'agent.budget.runtime_activated':
                raise RuntimeError('fixture activation event failure')
            return record(connection, task, kind, *args, **kwargs)
        with patch.object(self.service.budget, '_record', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'activation event failure'):
                self.activate(root=root)
        with self.store.engine.connect() as connection:
            self.assertEqual(before, dict(self.service.budget._account(connection, root)))
        snapshot, _, _ = self.service.load(root)
        self.service.budget.reserve(root, 'pending-source', {'source_read_bytes': 100},
            binding={'grant_id': 'intake:' + root, 'grant_version': 1,
                'resource_manifest_sha256': snapshot.manifest_sha256, 'checkpoint_id': snapshot.checkpoint_id,
                'round_id': None, 'parameter_hash': 'a'*64}, timeout_ms=1000, epoch=1, now_ms=self.service.now())
        self.service.budget.mark_dispatched(root, 'pending-source', epoch=1, now_ms=self.service.now())
        self.service.budget.resolve(root, 'pending-source', state='unknown', now_ms=self.service.now())
        with self.assertRaises(ValueError):
            self.activate(root=root)
        self.assertEqual(100, self.service.budget.snapshot(root, now_ms=self.service.now())['balances']['source_read_bytes']['held'])

    def test_source_monitor_is_reserved_metered_and_locks_files_during_executor(self):
        bridge, source = self.bridge()
        def execute(operation):
            with self.assertRaises(OSError):
                (self.project / 'module.py').write_bytes(b'changed')
            view = self.service.budget.recovery_view(bridge.root, now_ms=bridge.now())
            active = next(o for o in view['operations'] if o['request_id'] == operation)
            self.assertEqual('dispatched', active['state'])
            return {'status': 'succeeded'}, {}, {}
        output, receipt = self.invoke(bridge, execute)
        self.assertEqual('succeeded', output['status'])
        result = json.loads(self.store.read_payload(receipt['payload_ref']).content)
        monitor = result['private_evidence']['source_monitor']
        self.assertEqual(sum(len(s.encode()) for s in source['original'].values()), monitor['source_read_bytes'])
        self.assertTrue(monitor['verified'])
        self.assertNotIn(str(self.project), canonical(result))
        self.assertEqual(b'value = 1\n', (self.project / 'module.py').read_bytes())

    def test_changed_source_stops_before_executor_and_retains_unknown_reservation(self):
        bridge, _ = self.bridge()
        (self.project / 'module.py').write_bytes(b'value = 2\n')
        execute = Mock(side_effect=AssertionError('executor must not run'))
        with self.assertRaises(SourceConflict):
            self.invoke(bridge, execute)
        execute.assert_not_called()
        view = self.service.budget.recovery_view(bridge.root, now_ms=bridge.now())
        self.assertEqual(1, sum(o['state'] == 'unknown' for o in view['operations']))
        self.assertGreater(self.service.budget.snapshot(bridge.root, now_ms=bridge.now())['balances']['source_read_bytes']['held'], 0)

    def test_budget_denial_reads_no_source_and_model_errors_are_not_source_conflicts(self):
        bridge, _ = self.bridge()
        bridge.source_read_bound = 2097153
        with patch.object(LockedRepositoryFile, 'read', side_effect=AssertionError('unreserved read')):
            with self.assertRaisesRegex(ValueError, 'budget exhausted'):
                self.invoke(bridge, Mock())
        bridge.source_read_bound = 100
        def fail(operation):
            raise OSError('fixture provider transport failure')
        with self.assertRaisesRegex(OSError, 'transport failure'):
            self.invoke(bridge, fail)


@unittest.skipUnless(ENABLED and os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1',
                    'real LPAC local project integration opt-in')
class RepositoryLocalProjectNativeTests(unittest.TestCase):
    setUp = fixture.RepositoryIntakeTests.setUp
    intake = fixture.RepositoryIntakeTests.intake

    def test_consented_project_scope_scripted_repair_real_lpac_and_restart_no_replay(self):
        (self.project / 'test_module.py').write_bytes(b'import unittest\nimport module\n'
            b'class OriginalTests(unittest.TestCase):\n def test_value(self):\n  self.assertEqual(2, module.value)\n')
        runtime = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.internal / 'runs', settings_provider=lambda: {})
        runtime._initialize()
        root = self.intake()['task_id']
        script = ['repo.read', 'repo.patch', 'tests.run', 'complete']
        outer = self
        class ScriptedModel:
            context_window_tokens = 1048576
            model = 'SCRIPTED_TEST_ONLY'
            endpoint_digest = 'b'*64
            cost_bound = staticmethod(lambda *args: 100)
            def preview(self):
                return {'credential_present': True, 'model_id': self.model, 'SCRIPTED_TEST_ONLY': True}
            def prepare(self, messages):
                text = encoded(messages)
                outer.assertNotIn(str(outer.project).encode(), text)
                return text
            def send(self, payload, cancel):
                s = runtime._runs[root]['loop'].snapshot
                f = next(f for f in s.files if f.name == 'module.py')
                kind = script.pop(0)
                action = {'schema_version': 1, 'request_id': kind.replace('.', '-'), 'kind': 'tool', 'tool': kind,
                    'input': {'checkpoint_id': s.checkpoint_id}}
                if kind == 'repo.read':
                    action['input'].update(file_id=f.file_id, start_line=1, line_count=5)
                elif kind == 'repo.patch':
                    action['input']['edits'] = [{'file_id': f.file_id, 'base_sha256': f.sha256, 'content': 'value = 2\n'}]
                elif kind == 'complete':
                    action = {'schema_version': 1, 'request_id': 'done', 'kind': 'complete',
                        'checkpoint_id': s.checkpoint_id, 'summary': 'SCRIPTED_TEST_ONLY'}
                content = encoded(action).decode()
                return {'content': content, 'raw_response_bytes': len(content.encode()), 'cost_microunits': 10,
                    'SCRIPTED_TEST_ONLY': True}
        model = ScriptedModel()
        with patch.object(runtime, '_model', return_value=model):
            preview = runtime.project_preview(root, self.service)
            with self.assertRaises(ValueError):
                runtime.start_project(root, self.service, preview_sha256=preview['preview_sha256'],
                    confirmed=False, allow_cloud=False, user_action_id='local-native-run', issuer='test-owner')
            runtime.start_project(root, self.service, preview_sha256=preview['preview_sha256'],
                confirmed=True, allow_cloud=True, user_action_id='local-native-run', issuer='test-owner')
            self.assertTrue(runtime._runs[root]['finished'].wait(60))
            result = runtime.get(root)
            self.assertEqual('awaiting_review', result['status'], result)
            self.assertEqual({'model': 4, 'search': 0, 'read': 1, 'patch': 1, 'tests': 2}, result['counts'])
            self.assertEqual(b'value = 1\n', (self.project / 'module.py').read_bytes())
            self.assertEqual(0, sum(o['state'] != 'settled' for o in result['recovery']['operations']))
            self.assertTrue(runtime.evidence(root)['chain_valid'])
            with patch.object(model, 'send', side_effect=AssertionError('replay model call')):
                self.assertEqual('awaiting_review', runtime.start_project(root, self.service,
                    preview_sha256=preview['preview_sha256'], confirmed=True, allow_cloud=True,
                    user_action_id='local-native-run', issuer='test-owner')['status'])
        restarted = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.internal / 'runs', settings_provider=lambda: {})
        with patch.object(restarted, '_model', side_effect=AssertionError('restart model call')):
            resumed = restarted.start_project(root, self.service, preview_sha256=preview['preview_sha256'],
                confirmed=True, allow_cloud=True, user_action_id='local-native-run', issuer='test-owner')
            self.assertEqual('needs_authorization', resumed['status'])
            self.assertEqual({}, restarted._runs)
