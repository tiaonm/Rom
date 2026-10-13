"""Single-operation host bridge: reserve -> permit -> call -> durable result.

Not a public endpoint. The caller supplies independently computed current facts,
trusted meters and an already confirmed grant; tool/model data cannot supply them.
"""
import json
import threading
import time

from domain.repository_budget import BudgetError, vector
from domain.task_kernel import new_uuid7
from infrastructure.repository_budget_store import canonical, digest
from infrastructure.repository_action_store import prepare_action


class InvocationStopped(RuntimeError):
    pass


class RepositoryInvocations:
    def __init__(self, *, root, budget, authorization, grant, facts_provider, cancel=None):
        self.root, self.budget, self.authorization = root, budget, authorization
        self.grant, self.facts_provider = dict(grant), facts_provider
        self.cancel = cancel if cancel is not None else threading.Event()
        self._gate = threading.Lock()
        self._round_id = None

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def invoke(self, kind, parameters, *, amounts, timeout_ms, execute):
        if not self._gate.acquire(blocking=False):
            raise InvocationStopped('OPERATION_ALREADY_ACTIVE')
        request_id = new_uuid7()
        dispatched = False
        try:
            if self.cancel.is_set():
                raise InvocationStopped('CANCELLED')
            facts = self.facts_provider()
            binding = {'grant_id': self.grant['grant_id'], 'grant_version': self.grant['version'],
                       'resource_manifest_sha256': facts['resource_manifest_sha256'],
                       'checkpoint_id': facts['checkpoint_id'], 'round_id': request_id if kind == 'model.request' else self._round_id,
                       'parameter_hash': digest(parameters)}
            self.budget.reserve(self.root, request_id, amounts, binding=binding,
                timeout_ms=timeout_ms, epoch=self.grant['epoch'], now_ms=self.now())
            # Store exact proposed input before I/O. No model/runner key is included.
            if 2 * len(canonical(parameters).encode()) + 8192 > amounts.get('evidence_bytes', 0):
                raise BudgetError('REQUEST_EVIDENCE_LIMIT')
            with self.budget._transaction(self.root, self.now()) as connection:
                prepare_action(self.budget, connection, self.root, request_id, kind, parameters)
                self.budget._record(connection, self.root, 'agent.operation.input',
                    {'request_id': request_id, 'parameters': parameters}, binding)
            token = self.authorization.issue_permit(self.root, request_id, kind=kind,
                host_facts=facts, now_ms=self.now())
            if self.cancel.is_set():
                raise InvocationStopped('CANCELLED')
            dispatch = self.authorization.dispatch(token, host_facts=self.facts_provider(), now_ms=self.now())
            if not dispatch['dispatch_recorded']:
                raise InvocationStopped('NONCE_ALREADY_CONSUMED')
            dispatched = True
            self.authorization.claim_execution(token, host_facts=self.facts_provider(),
                parameter_hash=digest(parameters), now_ms=self.now())
            start = time.monotonic()
            output, private_evidence, actual = execute(request_id)
            elapsed = max(1, int((time.monotonic() - start) * 1000))
            if elapsed > timeout_ms:
                raise InvocationStopped('OPERATION_DEADLINE_EXCEEDED')
            actual = vector(actual)
            # Attempt counters come from host operation identity, never output text.
            actual['model_requests'] = actual['rounds'] = int(kind == 'model.request')
            actual['tool_calls'] = int(kind in {'repo.search', 'repo.read', 'repo.patch', 'tests.run'})
            if kind != 'model.request':
                actual['tool_time_ms'] = elapsed
            result = {'request_id': request_id, 'kind': kind, 'output': output,
                      'private_evidence': private_evidence, 'late_discarded': self.cancel.is_set()}
            actual['evidence_bytes'] = len(canonical(result).encode()) + 2 * len(canonical(parameters).encode()) + 8192
            receipt = self.budget.complete_operation(self.root, request_id, result=result, actual=actual, now_ms=self.now())
            dispatched = False
            if self.cancel.is_set() or receipt.get('late_discarded'):
                raise InvocationStopped('LATE_RESULT_ARCHIVED')
            if self.budget.snapshot(self.root, now_ms=self.now())['blocked_reason']:
                raise InvocationStopped('METER_OVERRUN_OR_ACCOUNT_BLOCKED')
            if kind == 'model.request':
                self._round_id = request_id
            return output, receipt
        except BaseException:
            if dispatched:
                # Failure after side effects or result-write failure: never refund/retry.
                self.budget.resolve(self.root, request_id, state='unknown', now_ms=self.now())
            else:
                with self.budget.store.engine.connect() as connection:
                    try:
                        operation = self.budget._operation(connection, self.root, request_id)
                    except BudgetError:
                        operation = None
                if operation and operation['state'] == 'reserved':
                    self.budget.resolve(self.root, request_id, state='released', now_ms=self.now())
            raise
        finally:
            self._gate.release()

    def revoke(self, *, user_action_id):
        self.authorization.revoke(self.root, grant_id=self.grant['grant_id'],
            user_action_id=user_action_id, now_ms=self.now())
        self.cancel.set()
