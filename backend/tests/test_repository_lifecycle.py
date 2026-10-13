"""Persisted lifecycle transitions and crash boundaries; no paid model requests."""
import os
import time
import unittest
from unittest.mock import patch

from tests import test_repository_loop as fixture
from domain.repository_budget import BudgetError, vector
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_event_store import ProjectionVersionConflict
from services.repository_evaluation_service import RepositoryEvaluationService


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'real lifecycle SQLite integration')
class RepositoryLifecycleTests(unittest.TestCase):
    make_snapshot = staticmethod(fixture.RepositoryLoopTests.make_snapshot)
    _execute_fixture_tests = fixture.RepositoryLoopTests._execute_fixture_tests
    tool = staticmethod(fixture.RepositoryLoopTests.tool)
    repair_script = fixture.RepositoryLoopTests.repair_script

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def setUp(self):
        fixture.RepositoryLoopTests.setUp(self)
        self.lifecycle = RepositoryLifecycleStore(self.budget)
        self.lifecycle.attach('root', self.loop.snapshot.checkpoint_id, now_ms=self.now())
        self.move('awaiting_scope')
        self.move('running')

    def move(self, target, **kwargs):
        profile = self.lifecycle.get('root')
        return self.lifecycle.transition('root', target, expected_version=profile['version'], now_ms=self.now(), **kwargs)

    def test_paused_to_authorization_uses_legal_domain_path_and_atomic_head(self):
        self.move('needs_clarification')
        self.assertEqual('paused', self.store.get_task('root').status.value)
        self.move('needs_authorization')
        self.assertEqual('awaiting_approval', self.store.get_task('root').status.value)
        self.move('running')
        self.assertTrue(self.store.verify_chain('root').valid)

    def test_illegal_or_stale_transition_does_not_change_either_projection(self):
        before = self.lifecycle.get('root')
        head = self.store.list_events('root')[-1].envelope_hash
        with self.assertRaises(BudgetError):
            self.move('saved')
        with self.assertRaises(ProjectionVersionConflict):
            self.lifecycle.transition('root', 'needs_clarification', expected_version=before['version'] - 1, now_ms=self.now())
        self.assertEqual(before, self.lifecycle.get('root'))
        self.assertEqual(head, self.store.list_events('root')[-1].envelope_hash)

    def test_state_event_failure_rolls_back_root_and_profile(self):
        self.move('needs_clarification')
        profile, root = self.lifecycle.get('root'), self.store.get_task('root')
        original = self.store._append_event
        def fail(connection, **kwargs):
            if kwargs['event_type'] == 'agent.state':
                raise OSError('disk full')
            return original(connection, **kwargs)
        with patch.object(self.store, '_append_event', side_effect=fail), self.assertRaises(OSError):
            self.move('needs_authorization')
        self.assertEqual(profile, self.lifecycle.get('root'))
        self.assertEqual(root, self.store.get_task('root'))

    def test_cancellation_is_terminal_and_needs_a_new_linked_task(self):
        self.invocations.revoke(user_action_id='cancel-action')
        self.move('cancelling')
        self.move('cancelled')
        self.assertTrue(self.lifecycle.get('root')['cancel_requested'])
        self.assertEqual('cancelled', self.store.get_task('root').status.value)
        with self.assertRaises(BudgetError):
            self.move('running')

    def test_cancel_winning_finalization_race_is_cancelled_in_the_same_transaction(self):
        self.auth.revoke('root', grant_id=self.invocations.grant['grant_id'],
            user_action_id='cancel-before-finalize', now_ms=self.now())
        self.assertFalse(self.invocations.cancel.is_set())
        result = self.move('awaiting_review', prefer_cancel=True,
            completion_event='agent.evaluation.finished', details={'status': 'awaiting_review'})
        self.assertEqual('cancelled', result['state'])
        self.assertEqual('cancelled', self.store.get_task('root').status.value)
        import json
        event = next(e.event for e in self.store.list_events('root') if e.event.event_type == 'agent.evaluation.finished')
        self.assertEqual('cancelled', json.loads(self.store.read_payload(event.payload_ref).content)['details']['status'])

    def test_finalization_winning_cancel_race_does_not_restore_stale_in_memory_review(self):
        import threading
        tester = self.loop.tester
        def tagged(original, current, operation, cancel):
            output, proof, meter = tester(original, current, operation, cancel)
            return {**output, 'checkpoint_id': current.checkpoint_id}, proof, meter
        self.loop.tester = tagged
        self.script = self.repair_script()
        result = self.loop.run()
        receipt = next(t['receipt']['payload_ref'] for t in reversed(result['trace']) if t.get('tool') == 'tests.run')
        self.move('awaiting_review', evidence_ref=receipt)
        service = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.temp.name, settings_provider=lambda: {})
        service._budget, service._lifecycle, service._authorization = self.budget, self.lifecycle, self.auth
        finished = threading.Event()
        service._runs['root'] = {'loop': self.loop, 'invocations': self.invocations, 'finished': finished}
        service.cancel('root', user_action_id='cancel-after-review-commit')
        # Reproduce the runner returning a previously computed summary later.
        self.loop.status = 'awaiting_review'
        finished.set()
        self.assertEqual('cancelled', service.get('root')['status'])
        self.assertEqual('cancelled', self.store.get_task('root').status.value)

    def test_unknown_outcome_prevents_cancelled_and_no_restart_replay(self):
        def fail(_):
            raise OSError('lost response after dispatch')
        with self.assertRaises(OSError):
            self.invocations.invoke('repo.read', {'file_id': 'f001'}, amounts={
                'tool_calls': 1, 'tool_time_ms': 1000, 'tool_output_bytes': 4096, 'evidence_bytes': 32768}, timeout_ms=1000, execute=fail)
        with self.assertRaises(BudgetError):
            self.move('cancelled')
        self.move('needs_verification')
        service = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.temp.name, settings_provider=lambda: {})
        result = service.get('root')
        self.assertEqual('needs_verification', result['status'])
        self.assertEqual('unknown', result['recovery']['operations'][0]['state'])
        self.assertEqual(1, result['budget']['balances']['tool_calls']['held'])
        self.assertFalse(result['recovery']['automatic_replay'])

    def test_clean_restart_requires_new_authority_without_claiming_unknown(self):
        deadline = self.budget.snapshot('root', now_ms=self.now())['deadline_ms']
        service = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.temp.name, settings_provider=lambda: {})
        result = service.get('root')
        self.assertEqual('needs_authorization', result['status'])
        self.assertEqual(deadline, result['budget']['deadline_ms'])
        self.assertEqual([], result['recovery']['operations'])
        with self.assertRaises(BudgetError):
            self.move('running')

    def test_clock_rollback_on_startup_keeps_recovery_readable_and_dispatch_fenced(self):
        service = RepositoryEvaluationService(store_provider=lambda: self.store,
            workspace_provider=lambda: self.temp.name, settings_provider=lambda: {})
        with patch.object(service, 'now', return_value=self.now() - 10000):
            result = service.get('root')
        self.assertEqual('needs_verification', result['status'])
        self.assertEqual('CLOCK_ROLLBACK', result['reason'])
        self.assertEqual('clock_rollback', result['recovery']['blocked_reason'])
        with self.assertRaisesRegex(BudgetError, 'fenced'):
            self.invocations.invoke('repo.read', {'file_id': 'f001'},
                amounts={'tool_calls': 1, 'tool_time_ms': 1000, 'tool_output_bytes': 4096, 'evidence_bytes': 32768},
                timeout_ms=1000, execute=lambda _: self.fail('must not execute'))

    def test_candidate_checkpoint_is_committed_with_patch_and_review_requires_test_receipt(self):
        original_tester = self.loop.tester
        def tagged_tester(original, current, operation, cancel):
            output, evidence, meter = original_tester(original, current, operation, cancel)
            return {**output, 'checkpoint_id': current.checkpoint_id}, evidence, meter
        self.loop.tester = tagged_tester
        self.script = self.repair_script()
        result = self.loop.run()
        self.assertEqual('awaiting_review', result['status'], result)
        self.assertEqual(self.loop.snapshot.checkpoint_id, self.lifecycle.get('root')['checkpoint_id'])
        with self.assertRaises(BudgetError):
            self.move('awaiting_review', evidence_ref='goal')
        receipt = next(t['receipt']['payload_ref'] for t in reversed(result['trace']) if t.get('tool') == 'tests.run')
        self.move('awaiting_review', evidence_ref=receipt, details=result)
        self.assertEqual('verifying', self.store.get_task('root').status.value)
        self.assertTrue(self.store.verify_chain('root').valid)
        with self.assertRaisesRegex(BudgetError, 'publication coordinator not installed'):
            self.move('publishing', evidence_ref=receipt)

    def test_revocation_does_not_clear_existing_integrity_fence(self):
        from sqlalchemy import update
        from infrastructure.task_kernel_schema import repository_budget_accounts
        with self.store.engine.begin() as connection:
            connection.execute(update(repository_budget_accounts).values(blocked_reason='actual_overrun'))
        self.invocations.revoke(user_action_id='revoke-after-overrun')
        self.assertEqual('actual_overrun', self.budget.snapshot('root', now_ms=self.now())['blocked_reason'])

    def test_durable_revoke_before_response_commit_discards_patch_even_before_thread_flag(self):
        from services.repository_invocations import InvocationStopped
        old = self.lifecycle.get('root')['checkpoint_id']
        def response(_):
            # Reproduce the exact window after durable revoke and before the
            # coordinator's cancel Event/profile update reaches this thread.
            self.auth.revoke('root', grant_id=self.invocations.grant['grant_id'],
                user_action_id='revoke-before-response-commit', now_ms=self.now())
            self.assertFalse(self.invocations.cancel.is_set())
            return {'status': 'succeeded', 'checkpoint_id': 'f'*64}, {}, {}
        with self.assertRaisesRegex(InvocationStopped, 'LATE_RESULT_ARCHIVED'):
            self.invocations.invoke('repo.patch', {'candidate': 'synthetic'},
                amounts={'tool_calls': 1, 'tool_time_ms': 1000, 'tool_output_bytes': 4096, 'evidence_bytes': 32768},
                timeout_ms=1000, execute=response)
        self.assertEqual(old, self.lifecycle.get('root')['checkpoint_id'])
        view = self.budget.recovery_view('root', now_ms=self.now())
        self.assertEqual('settled', view['operations'][0]['state'])
        self.assertEqual(1, view['balances']['tool_calls']['settled'])
        call = self.store.list_tool_calls('root')[0]
        self.assertEqual('failed', call.status.value)
        import json
        self.assertTrue(json.loads(self.store.read_payload(call.output_payload_ref).content)['late_discarded'])

    def test_scope_expiry_archives_paid_result_without_adopting_candidate(self):
        import json
        from sqlalchemy import select
        from infrastructure.repository_authorization_store import AuthorizationError
        from infrastructure.task_kernel_schema import repository_scope_grants
        old = self.lifecycle.get('root')['checkpoint_id']
        with self.store.engine.connect() as connection:
            expires = connection.execute(select(repository_scope_grants.c.expires_at_ms)).scalar_one()
        now = [self.now()]
        def response(_):
            now[0] = expires + 1  # The response arrives after the confirmed scope expired.
            return {'status': 'succeeded', 'checkpoint_id': 'f'*64}, {}, {}
        with patch.object(self.invocations, 'now', side_effect=lambda: now[0]):
            with self.assertRaisesRegex(AuthorizationError, 'GRANT_EXPIRED_RESULT_ARCHIVED'):
                self.invocations.invoke('repo.patch', {'candidate': 'synthetic'},
                    amounts={'tool_calls': 1, 'tool_time_ms': 1000, 'tool_output_bytes': 4096, 'evidence_bytes': 32768},
                    timeout_ms=1000, execute=response)
        self.assertEqual(old, self.lifecycle.get('root')['checkpoint_id'])
        view = self.budget.recovery_view('root', now_ms=expires+1)
        self.assertEqual('settled', view['operations'][0]['state'])
        self.assertEqual(1, view['balances']['tool_calls']['settled'])
        call = self.store.list_tool_calls('root')[0]
        result = json.loads(self.store.read_payload(call.output_payload_ref).content)
        self.assertTrue(result['late_discarded'])
        self.assertEqual('GRANT_EXPIRED', result['late_reason'])
        self.assertTrue(self.store.verify_chain('root').valid)
