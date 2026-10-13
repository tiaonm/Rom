"""B2/B6/N6: renewal/recovery against migrated SQLite and the real grant gate."""
import copy
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tests import test_repository_authorization as authorization_fixture

ENABLED = os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1'
if ENABLED:
    from sqlalchemy import select
    from domain.repository_budget import BudgetError, DIMENSIONS, vector, increased_limits
    from domain.task_kernel import Task, TaskStatus, transition_task
    from infrastructure.migrations import upgrade_database
    from infrastructure.repository_budget_store import RepositoryBudgetStore, digest
    from infrastructure.repository_authorization_store import RepositoryAuthorizationStore, AuthorizationError
    from infrastructure.task_event_store import TaskEventStore, IdempotencyConflict
    from infrastructure.task_kernel_schema import repository_budget_accounts as accounts, repository_budget_operations as operations


@unittest.skipUnless(ENABLED, 'set ASTRACORE_RUNTIME_SMOKE=1 for durable recovery')
class RepositoryRecoveryTests(unittest.TestCase):
    setUp = authorization_fixture.RepositoryAuthorizationTests.setUp
    tearDown = authorization_fixture.RepositoryAuthorizationTests.tearDown
    reserve = authorization_fixture.RepositoryAuthorizationTests.reserve
    permit = authorization_fixture.RepositoryAuthorizationTests.permit

    def renewal(self, **overrides):
        increment = vector({'model_requests': 2, 'rounds': 2, 'cost_microunits': 100, 'elapsed_ms': 1000})
        increment.update(overrides)
        limits = increased_limits(self.limits, increment)
        body = {**self.grant_body, 'user_action_id': 'renewal-click', 'expires_at': 2900,
                'budget_policy_sha256': digest({'limits': limits, 'currency': 'USD', 'deadline_ms': 3000})}
        return body, increment

    def dispatch_unknown(self):
        self.reserve()
        token = self.permit()
        self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        self.ledger.freeze_for_recovery('root', now_ms=1200)
        return token

    def test_renewal_is_atomic_versioned_and_does_not_refund_settled_usage(self):
        self.dispatch_unknown()
        result = self.ledger.abandon_unknown('root', 'request-1', user_action_id='abandon-click', issuer='test', now_ms=1250)
        self.assertTrue(result['actual_unknown'])
        self.assertFalse(result['cleanup_verified'])
        body, increment = self.renewal()
        new_grant = self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1300)
        self.assertEqual(2, new_grant['version'])
        budget = self.ledger.snapshot('root', now_ms=1400)
        self.assertEqual(3000, budget['deadline_ms'])
        self.assertEqual(400, budget['balances']['elapsed_ms']['settled'])
        self.assertEqual(60, budget['balances']['cost_microunits']['settled'])
        self.assertEqual(140, budget['balances']['cost_microunits']['available'])
        self.assertEqual(1, budget['balances']['model_requests']['settled'])
        self.assertTrue(self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1400)['replayed'])
        self.assertEqual(200, self.ledger.snapshot('root', now_ms=1400)['balances']['cost_microunits']['limit'])
        with self.assertRaises(IdempotencyConflict):
            self.auth.issue_grant('root', body, budget_increment={**increment, 'cost_microunits': 101}, now_ms=1400)

    def test_unknown_blocks_renewal_and_rolls_back_increment(self):
        self.dispatch_unknown()
        body, increment = self.renewal()
        before = len(self.store.list_events('root'))
        with self.assertRaises(AuthorizationError):
            self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1250)
        budget = self.ledger.snapshot('root', now_ms=1250)
        self.assertEqual(100, budget['balances']['cost_microunits']['limit'])
        self.assertEqual(60, budget['balances']['cost_microunits']['held'])
        self.assertEqual(before, len(self.store.list_events('root')))

    def test_failed_grant_event_rolls_back_renewal_and_old_authority(self):
        body, increment = self.renewal()
        original = self.store._append_event
        def fail(connection, **kwargs):
            if kwargs['event_type'] == 'agent.grant.issued':
                raise OSError('disk failure')
            return original(connection, **kwargs)
        with patch.object(self.store, '_append_event', side_effect=fail), self.assertRaises(OSError):
            self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1200)
        self.assertEqual(2000, self.ledger.snapshot('root', now_ms=1200)['deadline_ms'])
        self.reserve(now_ms=1200)
        token = self.auth.issue_permit('root', 'request-1', kind='model.request', host_facts=self.facts, now_ms=1210)
        self.assertTrue(self.auth.dispatch(token, host_facts=self.facts, now_ms=1220)['dispatch_recorded'])

    def test_concurrent_duplicate_renewals_increment_once(self):
        body, increment = self.renewal()
        def renew(_):
            return self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1200)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(renew, range(2)))
        self.assertEqual(1, sum(not r['replayed'] for r in results))
        self.assertEqual(3000, self.ledger.snapshot('root', now_ms=1300)['deadline_ms'])

    def test_increment_ceiling_and_stale_policy_are_rejected(self):
        body, increment = self.renewal()
        for changed in ({**increment, 'rounds': 21}, {**increment, 'elapsed_ms': 1800001}, {**increment, 'cost_microunits': True}):
            with self.assertRaises(BudgetError):
                self.auth.issue_grant('root', body, budget_increment=changed, now_ms=1200)
        with self.assertRaises(AuthorizationError):
            self.auth.issue_grant('root', {**body, 'budget_policy_sha256': '0'*64}, budget_increment=increment, now_ms=1200)
        self.assertEqual(2000, self.ledger.snapshot('root', now_ms=1200)['deadline_ms'])

    def test_abandonment_keeps_unknown_actual_and_survives_restart_without_double_charge(self):
        old_token = self.dispatch_unknown()
        args = dict(user_action_id='accounting-choice', issuer='trusted-user', now_ms=1250)
        result = self.ledger.abandon_unknown('root', 'request-1', **args)
        self.store.close()
        upgrade_database(self.url)  # Migration replay does not touch accounting.
        self.store = TaskEventStore(self.url)
        self.ledger = RepositoryBudgetStore(self.store)
        self.auth = RepositoryAuthorizationStore(self.ledger, b'new-process-key-does-not-revive-old-nonce')
        self.assertEqual(result, self.ledger.abandon_unknown('root', 'request-1', **args))
        view = self.ledger.recovery_view('root', now_ms=1300)
        self.assertEqual(60, view['balances']['cost_microunits']['settled'])
        self.assertTrue(view['operations'][0]['actual_unknown'])
        self.assertFalse(view['automatic_replay'])
        with self.assertRaises(AuthorizationError):
            self.auth.dispatch(old_token, host_facts=self.facts, now_ms=1300)
        with self.assertRaises(IdempotencyConflict):
            self.ledger.abandon_unknown('root', 'request-2', **args)

    def test_recovery_does_not_clear_overrun_or_clock_fences(self):
        self.reserve()
        token = self.permit()
        self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        self.ledger.resolve('root', 'request-1', state='settled', actual=vector({'model_requests': 1,
            'rounds': 1, 'cost_microunits': 120}), evidence_refs=['independent-receipt'], now_ms=1200)
        self.ledger.freeze_for_recovery('root', now_ms=1300)
        self.assertEqual('actual_overrun', self.ledger.snapshot('root', now_ms=1300)['blocked_reason'])
        body, increment = self.renewal()
        with self.assertRaises(AuthorizationError):
            self.auth.issue_grant('root', body, budget_increment=increment, now_ms=1300)
        with self.assertRaises(BudgetError):
            self.ledger.freeze_for_recovery('root', now_ms=1299)
        self.ledger.freeze_for_recovery('root', now_ms=1400)
        self.assertEqual('clock_rollback', self.ledger.snapshot('root', now_ms=1400)['blocked_reason'])

    def test_linked_task_inherits_account_and_cannot_open_new_allowance(self):
        self.dispatch_unknown()
        task = self.store.get_task('root')
        cancelled = transition_task(task, TaskStatus.CANCELLED, expected_version=task.version)
        self.store.commit_task(cancelled, expected_version=task.version, event_type='task.cancelled',
            actor_type='user', actor_id='test', correlation_id='root', idempotency_key='cancel', request_hash='cancel')
        self.store.create_task(Task(task_id='child', goal_payload_ref='child-goal'), b'repair', actor_type='user',
            actor_id='test', correlation_id='child', idempotency_key='child', request_hash='child')
        args = dict(user_action_id='link-click', issuer='test', now_ms=1300)
        first = self.ledger.link_task('root', 'child', **args)
        self.assertEqual(first, self.ledger.link_task('root', 'child', **args))
        self.assertEqual('root', self.ledger.account_for_task('child'))
        with self.assertRaises(BudgetError):
            self.ledger.open_account('child', self.limits, currency='USD', now_ms=1300)
        self.assertEqual(60, self.ledger.snapshot(self.ledger.account_for_task('child'), now_ms=1300)['balances']['cost_microunits']['held'])

    def test_each_budget_dimension_exhausted_means_zero_dispatch(self):
        for dimension in DIMENSIONS:
            with self.subTest(dimension=dimension):
                root = 'dim-' + dimension
                self.store.create_task(Task(task_id=root, goal_payload_ref='goal-' + dimension), b'repair', actor_type='user',
                    actor_id='test', correlation_id=root, idempotency_key=root, request_hash=root)
                limits = vector({d: 10 for d in DIMENSIONS})
                limits['elapsed_ms'] = 1000
                if dimension != 'elapsed_ms':
                    limits[dimension] = 0
                self.ledger.open_account(root, limits, currency='USD', now_ms=1000)
                amounts = vector({dimension: 1}) if dimension != 'elapsed_ms' else vector({})
                if dimension in ('rounds', 'model_requests'):
                    amounts.update(model_requests=1, rounds=1)
                with self.assertRaisesRegex(BudgetError, 'budget exhausted'):
                    self.ledger.reserve(root, 'attempt', amounts, binding=self.binding,
                        timeout_ms=1001 if dimension == 'elapsed_ms' else 100, epoch=1, now_ms=1000)
                with self.store.engine.connect() as connection:
                    self.assertIsNone(connection.execute(select(operations.c.request_id).where(operations.c.root_task_id == root)).first())
