"""B delivery acceptance: real ledger/NTFS/LPAC, explicitly scripted model."""
import copy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_repository_budget as budget_fixture, test_repository_intake as intake_fixture
from services.repository_evidence_service import export_bundle, verify_bundle
from services.repository_approval_metrics import RepositoryApprovalMetrics

ENABLED = os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1'


@unittest.skipUnless(ENABLED, 'real ledger delivery integration')
class RepositoryEvidenceDeliveryTests(unittest.TestCase):
    setUp = budget_fixture.RepositoryBudgetTests.setUp
    tearDown = budget_fixture.RepositoryBudgetTests.tearDown
    reserve = budget_fixture.RepositoryBudgetTests.reserve
    dispatch = budget_fixture.RepositoryBudgetTests.dispatch

    def test_offline_full_withheld_missing_tampered_head_and_unknown_schema(self):
        full = export_bundle(self.store, 'root', include_private=True)
        self.assertEqual('valid', verify_bundle(full)['status'], verify_bundle(full))
        self.assertEqual('unavailable', verify_bundle(export_bundle(self.store, 'root'))['status'])
        for mutate in (lambda b: b['events'].pop(), lambda b: b['events'].clear(),
                       lambda b: b['events'][0]['event'].update(schema_version=999),
                       lambda b: b['events'].append(b['events'][0]), lambda b: b['payloads'].pop(),
                       lambda b: b['payloads'][0].update(content_base64='AA==')):
            changed = copy.deepcopy(full); mutate(changed)
            self.assertEqual('invalid', verify_bundle(changed)['status'])
        head = {k: full['manifest'][k] for k in ('task_id', 'event_count', 'head_sha256')}
        self.assertEqual('valid', verify_bundle(full, trusted_head=head)['status'])
        self.assertEqual('invalid', verify_bundle(full, trusted_head={**head, 'event_count': 0})['status'])

    def test_unknown_abandoned_accounting_is_recomputed_offline(self):
        self.reserve(); self.dispatch()
        self.ledger.freeze_for_recovery('root', now_ms=1200)
        self.ledger.abandon_unknown('root', 'request-1', issuer='test-owner', user_action_id='full-charge', now_ms=1300)
        bundle = export_bundle(self.store, 'root', include_private=True)
        self.assertEqual('valid', verify_bundle(bundle)['status'], verify_bundle(bundle))
        self.assertTrue(bundle['projections']['repository_budget_operations'][0]['actual_unknown'])

    def test_approval_empty_replay_expiry_denial_and_origins(self):
        metrics = RepositoryApprovalMetrics(self.ledger)
        self.assertIsNone(metrics.report('root', now_ms=1100)['groups']['real']['approval_rate'])
        card = metrics.present('root', kind='scope', summary_sha256='a'*64, issuer='owner', origin='synthetic',
            expires_at_ms=1800, now_ms=1100)
        self.assertEqual(card, metrics.present('root', kind='scope', summary_sha256='a'*64, issuer='owner', origin='synthetic',
            expires_at_ms=1800, now_ms=1200))
        denied = metrics.decide('root', card, decision='denied', issuer='owner', user_action_id='deny-card', now_ms=1300)
        self.assertEqual(denied, metrics.decide('root', card, decision='denied', issuer='owner', user_action_id='deny-card', now_ms=1400))
        expired = metrics.present('root', kind='publish', summary_sha256='b'*64, issuer='owner', origin='real',
            expires_at_ms=1500, now_ms=1400)
        self.assertEqual('approval.expired', metrics.decide('root', expired, decision='approved', issuer='owner',
            user_action_id='expired-card', now_ms=1600)['event'])
        groups = metrics.report('root', now_ms=1700)['groups']
        self.assertEqual(1, groups['synthetic']['presented']); self.assertEqual(1, groups['synthetic']['denied'])
        self.assertEqual(200, groups['synthetic']['p50_ms']); self.assertEqual(1, groups['real']['expired'])
        self.assertIsNone(groups['real']['approval_rate'])
        self.assertEqual('valid', verify_bundle(export_bundle(self.store, 'root', include_private=True))['status'])

    def test_incident_and_revocation_keep_decision_denominator_and_require_review(self):
        metrics=RepositoryApprovalMetrics(self.ledger)
        card=metrics.present('root',kind='scope',summary_sha256='c'*64,issuer='owner',origin='synthetic',expires_at_ms=1900,now_ms=1100)
        metrics.decide('root',card,decision='approved',issuer='owner',user_action_id='approve-once',now_ms=1200)
        metrics.incident('root',approval_id=card['approval_id'],incident_id='incident-test',reason='source_conflict',now_ms=1300)
        metrics.incident('root',approval_id=card['approval_id'],incident_id='incident-test',reason='source_conflict',now_ms=1301)
        metrics.revoke('root',approval_id=card['approval_id'],user_action_id='revoke-test',now_ms=1400)
        metrics.revoke('root',approval_id=card['approval_id'],user_action_id='revoke-test',now_ms=1401)
        group=metrics.report('root',now_ms=1500)['groups']['synthetic']
        self.assertEqual(1,group['decision_count']); self.assertEqual(1,group['revoked']); self.assertEqual(1,group['incident_count'])
        self.assertTrue(group['review_required']); self.assertFalse(group['trend_interpretable'])

    def test_deleted_payload_needs_actual_tombstone_and_metadata_stays_charged(self):
        from sqlalchemy import select
        from infrastructure.task_kernel_schema import task_payloads
        with self.store.engine.connect() as connection:
            ref=connection.execute(select(task_payloads.c.payload_ref).where(task_payloads.c.task_id=='root')).scalar()
        self.store.delete_payload('root',ref,expected_version=self.store.get_task('root').version,
            actor_type='user',actor_id='owner',correlation_id='delete',idempotency_key='delete-payload',request_hash='delete')
        bundle=export_bundle(self.store,'root',include_private=True)
        self.assertEqual('unavailable',verify_bundle(bundle)['status'])
        tombstone=next(e for e in bundle['events'] if e['event']['event_type']=='task.payload_deleted')
        tombstone['event']['event_type']='made_up'
        self.assertEqual('invalid',verify_bundle(bundle)['status'])

    def test_exact_logical_storage_quota_blocks_metadata_growth_atomically(self):
        from sqlalchemy import update
        from infrastructure.task_kernel_schema import repository_budget_accounts as accounts
        from infrastructure.repository_budget_store import canonical
        with self.store.engine.begin() as connection:
            account=dict(self.ledger._account(connection,'root')); limits=json.loads(account['limits_json'])
            used=self.ledger.evidence_size(connection,'root'); limits['evidence_bytes']=used+10000
            connection.execute(update(accounts).where(accounts.c.root_task_id=='root').values(limits_json=canonical(limits)))
        before=len(self.store.list_events('root'))
        with self.assertRaisesRegex(ValueError,'EVIDENCE_STORAGE_QUOTA'):
            with self.ledger._transaction('root',1100) as connection:
                self.ledger._record(connection,'root','agent.fixture.large_metadata',{'metadata':'x'*20000})
        self.assertEqual(before,len(self.store.list_events('root')))
        storage=self.ledger.snapshot('root',now_ms=1100)['evidence_storage']
        with self.store.engine.connect() as connection:
            self.assertEqual(self.ledger.evidence_size(connection,'root'),storage['used_bytes'])


@unittest.skipUnless(ENABLED and os.name == 'nt' and os.environ.get('XINGSHU_CODING_LPAC_SMOKE') == '1',
                    'real NTFS/LPAC publication delivery opt-in')
class RepositoryPublicationDeliveryTests(unittest.TestCase):
    setUp = intake_fixture.RepositoryIntakeTests.setUp
    intake = intake_fixture.RepositoryIntakeTests.intake

    def candidate(self, two=False):
        from tests import test_repository_project_runtime as runtime_fixture
        from services.repository_agent_loop import RepositoryAgentLoop
        from services.repository_invocations import RepositoryInvocations
        from services.repository_evaluation_tester import RepositoryEvaluationTester
        from runtime.appcontainer_backend import AppContainerPythonBackend
        from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
        from domain.repository_snapshot import encoded
        if two:
            (self.project / 'other.py').write_bytes(b'value = 1\n')
            for key in ('readable', 'writable', 'executable', 'monitored'): self.selection[key].append('other.py')
        test = 'import unittest\nimport module\n' + ('import other\n' if two else '') + 'class OriginalTests(unittest.TestCase):\n def test_value(self):\n  '
        test += 'self.assertEqual((2,2), (module.value, other.value))\n' if two else 'self.assertEqual(2, module.value)\n'
        (self.project / 'test_module.py').write_bytes(test.encode())
        root, snapshot, source, auth, grant, _, _ = runtime_fixture.RepositoryProjectRuntimeTests.activate(self)
        tester = RepositoryEvaluationTester(AppContainerPythonBackend.from_environment(), self.internal / 'runs' / root,
            root, local_project=True, budget=self.service.budget)
        loop = None
        def facts():
            return {'resource_manifest_sha256': snapshot.manifest_sha256, 'checkpoint_id': loop.snapshot.checkpoint_id,
                'provider_id': 'SCRIPTED_TEST_ONLY', 'model_id': 'script', 'endpoint_config_digest': 'a'*64,
                'acceptance_manifest_sha256': self.service.load(root)[2]['acceptance_sha256'],
                'backend_identity': tester.backend.name, 'facts_sha256': 'b'*64}
        bridge = RepositoryInvocations(root=root, budget=self.service.budget, authorization=auth,
            grant=grant, facts_provider=facts, source_guard=lambda: self.service.guard_source(source),
            source_read_bound=sum(len(s.encode()) for s in source['original'].values()))
        proposals = ['repo.patch', 'tests.run', 'complete']
        class ScriptedModel:
            context_window_tokens = 1048576
            prepare = staticmethod(encoded)
            cost_bound = staticmethod(lambda *a: 100)
            def send(inner, payload, cancel):
                s = loop.snapshot; tool = proposals.pop(0)
                params = {'checkpoint_id': s.checkpoint_id}
                if tool == 'repo.patch': params['edits'] = [{'file_id': f.file_id, 'base_sha256': f.sha256,
                    'content': 'value = 2\n'} for f in s.files if f.file_id in s.writable]
                value = {'schema_version': 1, 'request_id': tool.replace('.', '-'), 'kind': 'tool', 'tool': tool, 'input': params}
                if tool == 'complete': value = {'schema_version': 1, 'request_id': 'done', 'kind': 'complete',
                    'checkpoint_id': s.checkpoint_id, 'summary': 'SCRIPTED_TEST_ONLY'}
                text = encoded(value).decode()
                return {'content': text, 'raw_response_bytes': len(text.encode()), 'cost_microunits': 10}
        loop = RepositoryAgentLoop(snapshot=snapshot, invocations=bridge, model=ScriptedModel(), tester=tester, goal='repair original defect')
        lifecycle = RepositoryLifecycleStore(self.service.budget)
        lifecycle.transition(root, 'running', expected_version=lifecycle.get(root)['version'], now_ms=self.service.now())
        result = loop.run()
        self.assertEqual('awaiting_review', result['status'], result)
        proof = next(item['receipt']['payload_ref'] for item in reversed(result['trace']) if item.get('tool') == 'tests.run')
        lifecycle.transition(root, 'awaiting_review', expected_version=lifecycle.get(root)['version'], evidence_ref=proof,
            now_ms=self.service.now())
        return root

    def test_native_candidate_independent_save_and_offline_verification(self):
        from services.repository_publication_service import RepositoryPublicationService
        root = self.candidate()
        publisher = RepositoryPublicationService(self.service.budget, self.service)
        review = publisher.preview(root)
        self.assertIn('-value = 1', review['changes'][0]['diff'])
        with self.assertRaises(ValueError):
            publisher.publish(root, review_sha256=review['review_sha256'], confirmed=False, user_action_id='save-test', issuer='owner')
        result = publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True, user_action_id='save-test', issuer='owner')
        self.assertTrue(result['published']); self.assertEqual('saved', result['status'])
        self.assertEqual(b'value = 2\n', (self.project / 'module.py').read_bytes())
        self.assertEqual('succeeded', self.store.get_task(root).status.value)
        self.assertEqual(result, publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True,
            user_action_id='save-test', issuer='owner'))
        bundle = export_bundle(self.store, root, include_private=True)
        self.assertEqual('valid', verify_bundle(bundle)['status'], verify_bundle(bundle))

    def test_partial_save_restore_never_overwrites_external_change(self):
        from services.repository_publication_service import RepositoryPublicationService
        from runtime.repository_windows_files import LockedRepositoryFile
        root = self.candidate(two=True); publisher = RepositoryPublicationService(self.service.budget, self.service)
        review = publisher.preview(root); replace = LockedRepositoryFile.replace; writes = []
        def fail_second(handle, before, raw):
            writes.append(handle._path)
            if len(writes) == 2: raise OSError('fixture disk failure')
            return replace(handle, before, raw)
        with patch.object(LockedRepositoryFile, 'replace', new=fail_second), self.assertRaises(OSError):
            publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True, user_action_id='partial-save', issuer='owner')
        publication = next(json.loads(self.store.read_payload(row.event.payload_ref).content)['details']['publication_id']
            for row in self.store.list_events(root) if row.event.event_type == 'agent.publication.authorized')
        status = publisher.status(root, publication)
        self.assertEqual(['written_verified', 'unknown'], [f['state'] for f in status['files']])
        with patch.object(LockedRepositoryFile, 'replace', side_effect=AssertionError('implicit retry')):
            self.assertEqual(status, publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True,
                user_action_id='partial-save', issuer='owner'))
        plan = publisher.restore_preview(root, publication)
        # Safe restoration is a distinct user action; it never reports saved.
        restored = publisher.restore(root, publication_id=publication, restore_sha256=plan['restore_sha256'],
            confirmed=True, user_action_id='restore-test', issuer='owner')
        self.assertTrue(restored['restored']); self.assertEqual('publish_interrupted', restored['status'])
        self.assertEqual(b'value = 1\n', (self.project / 'module.py').read_bytes())
        self.service.verify_source(self.service.load(root)[1])
        (self.project / 'module.py').write_bytes(b'user edit\n')
        plan = publisher.restore_preview(root, publication)
        with self.assertRaisesRegex(ValueError, 'EXTERNAL_CONTENT'):
            publisher.restore(root, publication_id=publication, restore_sha256=plan['restore_sha256'],
                confirmed=True, user_action_id='restore-again', issuer='owner')
        self.assertEqual(b'user edit\n', (self.project / 'module.py').read_bytes())

    def test_restart_review_adoption_does_not_replay_model_or_test(self):
        from services.repository_recovery_service import RepositoryRecoveryService
        from services.repository_evaluation_service import RepositoryEvaluationService
        root = self.candidate()
        runtime = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.internal / 'runs', settings_provider=lambda: {})
        runtime._initialize()
        recovery = RepositoryRecoveryService(self.service.budget, self.service, self.internal / 'runs')
        view = recovery.inspect(root)
        self.assertTrue(view['cleanup_verified'], view)
        self.assertFalse(view['resume_authorized'])
        with patch.object(runtime, '_model', side_effect=AssertionError('recovery model')):
            result = recovery.adopt_review(root, confirmed=True, user_action_id='adopt-review', issuer='owner')
        self.assertEqual('awaiting_review', result['status']); self.assertEqual({}, runtime._runs)
        self.assertEqual('valid', verify_bundle(export_bundle(self.store, root, include_private=True))['status'])

    def test_save_completion_event_failure_never_reports_saved_and_restores(self):
        from services.repository_publication_service import RepositoryPublicationService
        root = self.candidate(two=True)
        publisher = RepositoryPublicationService(self.service.budget, self.service)
        review = publisher.preview(root); record = self.service.budget._record
        def fail_saved(connection, task, kind, details, *args, **kwargs):
            if kind == 'agent.publication.saved': raise OSError('fixture final event failure')
            return record(connection, task, kind, details, *args, **kwargs)
        with patch.object(self.service.budget, '_record', new=fail_saved), self.assertRaises(OSError):
            publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True,
                user_action_id='saved-event-failure', issuer='owner')
        result = publisher.latest(root)
        self.assertFalse(result['published']); self.assertEqual('publish_interrupted', result['status'])
        self.assertEqual(['written_verified', 'written_verified'], [f['state'] for f in result['files']])
        self.assertNotEqual('succeeded', self.store.get_task(root).status.value)
        plan = publisher.restore_preview(root, result['publication_id'])
        restored = publisher.restore(root, publication_id=result['publication_id'], restore_sha256=plan['restore_sha256'],
            confirmed=True, user_action_id='restore-final-event', issuer='owner')
        self.assertTrue(restored['restored']); self.assertFalse(publisher.latest(root)['published'])
        self.service.verify_source(self.service.load(root)[1])

    def test_pre_dispatch_save_failure_releases_only_proven_undispatched_reservation(self):
        from services.repository_publication_service import RepositoryPublicationService
        root = self.candidate(); publisher = RepositoryPublicationService(self.service.budget, self.service)
        review = publisher.preview(root)
        with (patch.object(self.service.budget, 'mark_dispatched', side_effect=OSError('fixture before dispatch')),
                self.assertRaises(OSError)):
            publisher.publish(root, review_sha256=review['review_sha256'], confirmed=True,
                user_action_id='save-before-dispatch', issuer='owner')
        status = publisher.latest(root)
        operation = next(op for op in self.service.budget.recovery_view(root, now_ms=self.service.now())['operations']
            if op['request_id'] == status['publication_id'])
        self.assertEqual('released', operation['state'])
        self.assertEqual(['not_started'], [f['state'] for f in status['files']])
        self.service.verify_source(self.service.load(root)[1])

    def test_runner_prepared_before_directory_creation_proves_cleanup_only(self):
        from services.repository_recovery_service import RepositoryRecoveryService
        root = self.candidate(); run = 'a' * 32
        with self.service.budget._transaction(root, self.service.now()) as connection:
            self.service.budget._record(connection, root, 'agent.runner.prepared', {
                'directory': str(self.internal / 'runs' / root / run), 'run_id': run,
                'request_id': 'never-started-native', 'task_id': root})
        recovery = RepositoryRecoveryService(self.service.budget, self.service, self.internal / 'runs')
        facts = recovery._runner_facts(root)['never-started-native']
        self.assertTrue(facts['cleanup_verified']); self.assertFalse(facts['tests_accepted'])
        self.assertFalse(facts['automatic_replay'])

    def test_real_process_dies_after_first_file_flush_and_recovery_restores_only_task_bytes(self):
        import subprocess, sys, time
        from services.repository_evaluation_service import RepositoryEvaluationService
        from services.repository_publication_service import RepositoryPublicationService
        from services.repository_recovery_service import RepositoryRecoveryService
        root=self.candidate(two=True)
        worker=Path(__file__).parent/'fixtures/repository_b_crash_worker.py'
        child=subprocess.run([sys.executable,str(worker),str(self.base),root,'publish-cut'],stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(73,child.returncode)
        self.assertEqual(b'value = 2\n',(self.project/'module.py').read_bytes())
        self.assertEqual(b'value = 1\n',(self.project/'other.py').read_bytes())
        runtime=RepositoryEvaluationService(store_provider=lambda:self.store,workspace_provider=lambda:self.internal/'runs',settings_provider=lambda:{})
        runtime._initialize(); publisher=RepositoryPublicationService(runtime._budget,self.service,task_id=root)
        status=publisher.latest(root)
        self.assertEqual('publish_interrupted',status['status']); self.assertFalse(status['published'])
        self.assertEqual(['unknown','not_started'],[f['state'] for f in status['files']])
        plan=publisher.restore_preview(root,status['publication_id'])
        result=publisher.restore(root,publication_id=status['publication_id'],restore_sha256=plan['restore_sha256'],confirmed=True,
            user_action_id='restore-process-crash',issuer='fixture-owner')
        self.assertTrue(result['restored']); self.assertFalse(publisher.latest(root)['published'])
        recovery=RepositoryRecoveryService(runtime._budget,self.service,self.internal/'runs',task_id=root)
        adopted=recovery.adopt_review(root,confirmed=True,user_action_id='review-restored',issuer='fixture-owner')
        self.assertEqual('awaiting_review',adopted['status'])
        self.service.verify_source(self.service.load(root)[1])
