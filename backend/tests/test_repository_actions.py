"""B dynamic action identities and executor-side permit recheck/CAS."""
import copy
import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from sqlalchemy import select
from tests import test_repository_loop as fixture
from domain.repository_budget import BudgetError
from domain.task_kernel import StepStatus, ToolCallStatus
from infrastructure.repository_action_store import prepare_action
from infrastructure.repository_authorization_store import AuthorizationError
from infrastructure.repository_budget_store import digest
from infrastructure.task_kernel_schema import repository_actions as actions, repository_budget_operations as operations, execution_jobs


@unittest.skipUnless(os.environ.get('ASTRACORE_RUNTIME_SMOKE') == '1', 'repository executor persistence tests')
class RepositoryActionTests(unittest.TestCase):
    setUp = fixture.RepositoryLoopTests.setUp
    make_snapshot = staticmethod(fixture.RepositoryLoopTests.make_snapshot)
    _execute_fixture_tests = fixture.RepositoryLoopTests._execute_fixture_tests
    repair_script = fixture.RepositoryLoopTests.repair_script
    tool = staticmethod(fixture.RepositoryLoopTests.tool)

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def prepare(self):
        facts = self.invocations.facts_provider()
        self.parameters = {'checkpoint_id': facts['checkpoint_id'], 'file_id': 'f001', 'start_line': 1, 'line_count': 5}
        grant = self.invocations.grant
        binding = {'grant_id': grant['grant_id'], 'grant_version': grant['version'],
            'checkpoint_id': facts['checkpoint_id'], 'resource_manifest_sha256': facts['resource_manifest_sha256'],
            'parameter_hash': digest(self.parameters), 'round_id': None}
        self.budget.reserve('root', 'req', {'tool_calls': 1, 'tool_time_ms': 1000, 'evidence_bytes': 10000},
            binding=binding, timeout_ms=1000, epoch=grant['epoch'], now_ms=self.now())
        with self.budget._transaction('root', self.now()) as connection:
            action = prepare_action(self.budget, connection, 'root', 'req', 'repo.read', self.parameters)
        token = self.auth.issue_permit('root', 'req', kind='repo.read', host_facts=facts, now_ms=self.now())
        self.assertEqual(action['step_id'], token['body']['step_id'])
        self.assertEqual(action['tool_call_id'], token['body']['tool_call_id'])
        return token, facts

    def dispatch(self):
        token, facts = self.prepare()
        self.assertTrue(self.auth.dispatch(token, host_facts=facts, now_ms=self.now())['dispatch_recorded'])
        return token, facts

    def test_executor_requires_dispatch_and_rechecks_current_facts(self):
        token, facts = self.prepare()
        with self.assertRaises(AuthorizationError):
            self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=self.now())
        self.auth.dispatch(token, host_facts=facts, now_ms=self.now())
        for key in facts:
            changed = {**facts, key: 'e'*64 if key.endswith('sha256') or key == 'endpoint_config_digest' else 'changed'}
            with self.subTest(key=key), self.assertRaises(AuthorizationError):
                self.auth.claim_execution(token, host_facts=changed, parameter_hash=digest(self.parameters), now_ms=self.now())
        with self.assertRaises(AuthorizationError):
            self.auth.claim_execution(token, host_facts=facts, parameter_hash='0'*64, now_ms=self.now())
        self.assertTrue(self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=self.now())['execute'])

    def test_double_executor_claim_can_run_only_once(self):
        token, facts = self.dispatch()
        now = self.now()
        def claim(_):
            try:
                return self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=now)['execute']
            except AuthorizationError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(1, sum(pool.map(claim, range(2))))
        self.assertFalse(self.auth.dispatch(token, host_facts=facts, now_ms=self.now())['dispatch_recorded'])

    def test_cancel_between_dispatch_and_executor_claim_has_no_execution(self):
        token, facts = self.dispatch()
        self.invocations.revoke(user_action_id='cancel-between-gates')
        with self.assertRaises(AuthorizationError):
            self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=self.now())
        self.budget.resolve('root', 'req', state='unknown', now_ms=self.now())
        self.assertEqual(1, self.budget.snapshot('root', now_ms=self.now())['balances']['tool_calls']['held'])
        self.assertEqual('OUTCOME_UNKNOWN', self.store.list_tool_calls('root')[0].error_code)

    def test_executor_claim_event_failure_rolls_back_claim(self):
        token, facts = self.dispatch()
        original = self.store._append_event
        def fail(connection, **kwargs):
            if kwargs['event_type'] == 'agent.execution.claimed':
                raise OSError('disk full')
            return original(connection, **kwargs)
        with patch.object(self.store, '_append_event', side_effect=fail), self.assertRaises(OSError):
            self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=self.now())
        with self.store.engine.connect() as connection:
            self.assertIsNone(connection.execute(select(actions.c.executor_claimed_at_ms)).scalar_one())
        self.assertTrue(self.auth.claim_execution(token, host_facts=facts, parameter_hash=digest(self.parameters), now_ms=self.now())['execute'])

    def test_tampered_action_ids_and_parameters_cannot_replace_original_step(self):
        token, facts = self.prepare()
        with self.budget._transaction('root', self.now()) as connection:
            with self.assertRaises(BudgetError):
                prepare_action(self.budget, connection, 'root', 'req', 'repo.read', {**self.parameters, 'file_id': 'outside'})
        for key in ('step_id', 'tool_call_id'):
            altered = copy.deepcopy(token)
            altered['body'][key] = 'changed'
            with self.assertRaises(AuthorizationError):
                self.auth.dispatch(altered, host_facts=facts, now_ms=self.now())
        self.assertEqual(1, len(self.store.list_steps('root')))
        self.assertEqual(1, len(self.store.list_tool_calls('root')))

    def test_scripted_loop_appends_unique_steps_and_links_tools_to_model_round(self):
        self.script = self.repair_script()
        result = self.loop.run()
        self.assertEqual('awaiting_review', result['status'], result)
        steps = self.store.list_steps('root')
        calls = self.store.list_tool_calls('root')
        self.assertEqual(10, len(steps))
        self.assertEqual(5, len(calls))
        self.assertTrue(all(s.max_attempts == s.attempt == 1 and s.status == StepStatus.SUCCEEDED for s in steps))
        self.assertTrue(all(c.worker_profile == 'repository-agent-v1' and c.status == ToolCallStatus.SUCCEEDED for c in calls))
        with self.store.engine.connect() as connection:
            self.assertEqual([], connection.execute(select(execution_jobs)).all())
            rows = connection.execute(select(operations)).mappings().all()
        model_ids = {r['request_id'] for r in rows if json.loads(r['reserved_json'])['model_requests']}
        baseline = [r for r in rows if json.loads(r['binding_json'])['round_id'] is None]
        self.assertEqual(1, len(baseline))
        self.assertTrue(all(json.loads(r['binding_json'])['round_id'] in model_ids for r in rows if r not in baseline))
        self.assertTrue(self.store.verify_chain('root').valid)

    def test_rejected_tool_has_failed_call_and_still_consumes_attempt_budget(self):
        output, _ = self.invocations.invoke('repo.read', {'file_id': 'outside'},
            amounts={'tool_calls': 1, 'tool_time_ms': 1000, 'tool_output_bytes': 1000, 'evidence_bytes': 10000},
            timeout_ms=1000, execute=lambda _: ({'status': 'rejected', 'error_code': 'SCOPE_DENIED'}, {}, {}))
        self.assertEqual('rejected', output['status'])
        self.assertEqual(ToolCallStatus.FAILED, self.store.list_tool_calls('root')[0].status)
        self.assertEqual(1, self.budget.snapshot('root', now_ms=self.now())['balances']['tool_calls']['settled'])
