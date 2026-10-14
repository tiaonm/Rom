"""Single-operation host bridge: reserve -> permit -> call -> durable result.

Not a public endpoint. The caller supplies independently computed current facts,
trusted meters and an already confirmed grant; tool/model data cannot supply them.
"""
import json
from contextlib import nullcontext
import threading
import time

from domain.repository_budget import BudgetError, vector
from domain.task_kernel import new_uuid7
from infrastructure.repository_budget_store import canonical, digest
from infrastructure.repository_action_store import prepare_action


class InvocationStopped(RuntimeError):
    pass


class SourceConflict(ValueError):
    """Host-observed source changes; never produced by model or tool text."""


class RepositoryInvocations:
    def __init__(self, *, root, budget, authorization, grant, facts_provider, cancel=None,
                 source_guard=None, source_read_bound=0):
        self.root, self.budget, self.authorization = root, budget, authorization
        self.grant, self.facts_provider = dict(grant), facts_provider
        self.cancel = cancel if cancel is not None else threading.Event()
        self._gate = threading.Lock()
        self._round_id = None
        self.source_guard, self.source_read_bound = source_guard, source_read_bound

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def validate_context(self, snapshot):
        """Current host authority, checked again before the separate dispatch gate."""
        from infrastructure.repository_authorization_store import AuthorizationError
        if self.cancel.is_set(): raise AuthorizationError('CONTEXT_AUTHORIZATION_REVOKED')
        now=self.now()
        with self.budget._transaction(self.root,now) as connection:
            now = self.budget.transaction_now(connection, now)
            row,body=self.authorization._valid_grant(connection,self.root,self.grant['grant_id'],now)
            if (row['version']!=self.grant['version'] or row['epoch']!=self.grant['epoch'] or
                body['resource_manifest_sha256']!=snapshot.manifest_sha256 or
                sorted(body['disclosure_policy']['file_ids'])!=sorted(f.file_id for f in snapshot.files)):
                raise AuthorizationError('CONTEXT_SCOPE_CHANGED')

    def invoke(self, kind, parameters, *, amounts, timeout_ms, execute, context_pack=None):
        if not self._gate.acquire(blocking=False):
            raise InvocationStopped('OPERATION_ALREADY_ACTIVE')
        request_id = new_uuid7()
        dispatched = False
        try:
            amounts = vector(amounts)
            if self.source_guard is not None:
                amounts['source_read_bytes'] += self.source_read_bound
                amounts['tool_time_ms'] += 30000
                timeout_ms += 30000
            if self.cancel.is_set():
                raise InvocationStopped('CANCELLED')
            def current_facts():
                value = self.facts_provider()
                if 'capability_backend' in value:
                    from domain.repository_tools import runtime_facts
                    backend=value.pop('capability_backend')
                    value['capability_facts']=runtime_facts(kind,backend)
                return value
            facts = current_facts()
            binding = {'grant_id': self.grant['grant_id'], 'grant_version': self.grant['version'],
                       'resource_manifest_sha256': facts['resource_manifest_sha256'],
                       'checkpoint_id': facts['checkpoint_id'], 'round_id': request_id if kind == 'model.request' else self._round_id,
                       'parameter_hash': digest(parameters)}
            if context_pack is not None:
                from domain.repository_snapshot import digest as byte_digest, encoded
                manifest = context_pack['manifest']
                if (kind != 'model.request' or byte_digest(parameters['payload'].encode()) != manifest['payload_sha256']
                    or manifest['context_bytes'] != len(parameters['payload'].encode())
                    or byte_digest(encoded(manifest)) != context_pack['pack_sha256']
                    or manifest['checkpoint_id'] != facts['checkpoint_id']
                    or manifest['resource_manifest_sha256'] != facts['resource_manifest_sha256']
                    or manifest['grant_id'] != self.grant['grant_id'] or manifest['grant_version'] != self.grant['version']):
                    raise InvocationStopped('STALE_OR_INVALID_CONTEXT_PACK')
                binding['context_pack_sha256'] = context_pack['pack_sha256']
            self.budget.reserve(self.root, request_id, amounts, binding=binding,
                timeout_ms=timeout_ms, epoch=self.grant['epoch'], now_ms=self.now())
            # Store exact proposed input before I/O. No model/runner key is included.
            if 2 * len(canonical(parameters).encode()) + 16384 > amounts.get('evidence_bytes', 0):
                raise BudgetError('REQUEST_EVIDENCE_LIMIT')
            with self.budget._transaction(self.root, self.now()) as connection:
                prepare_action(self.budget, connection, self.root, request_id, kind, parameters)
                if context_pack is not None:
                    private_pack = {k:v for k,v in context_pack.items() if not k.startswith('_')}
                    if 2 * len(canonical(private_pack).encode()) + 2 * len(canonical(parameters).encode()) + 16384 > amounts['evidence_bytes']:
                        raise BudgetError('CONTEXT_EVIDENCE_LIMIT')
                    if private_pack['manifest'].get('invalidated'):
                        self.budget._record(connection, self.root, 'agent.context.invalidated',
                            {'request_id':request_id, **private_pack['manifest']['invalidated']}, binding)
                    pack_ref = self.budget._record(connection, self.root, 'agent.context.packed',
                        {'request_id':request_id, 'pack':private_pack}, binding)
                    context_pack['_event_ref'] = pack_ref['payload_ref']
                self.budget._record(connection, self.root, 'agent.operation.input',
                    {'request_id': request_id, 'parameters': parameters}, binding)
            token = self.authorization.issue_permit(self.root, request_id, kind=kind,
                host_facts=facts, now_ms=self.now())
            if self.cancel.is_set():
                raise InvocationStopped('CANCELLED')
            dispatch = self.authorization.dispatch(token, host_facts=current_facts(), now_ms=self.now())
            if not dispatch['dispatch_recorded']:
                raise InvocationStopped('NONCE_ALREADY_CONSUMED')
            dispatched = True
            self.authorization.claim_execution(token, host_facts=current_facts(),
                parameter_hash=digest(parameters), now_ms=self.now())
            start = time.monotonic()
            # The original project stays locked while this operation executes.
            # Monitoring is reserved above and claimed before any file body read.
            with self.source_guard() if self.source_guard else nullcontext(None) as monitor:
                if self.cancel.is_set():
                    raise InvocationStopped('CANCELLED')
                output, private_evidence, actual = execute(request_id)
            elapsed = max(1, int((time.monotonic() - start) * 1000))
            if elapsed > timeout_ms:
                raise InvocationStopped('OPERATION_DEADLINE_EXCEEDED')
            actual = vector(actual)
            if monitor is not None:
                actual['source_read_bytes'] += monitor['source_read_bytes']
                private_evidence = {**private_evidence, 'source_monitor': monitor}
                if kind == 'model.request':
                    actual['tool_time_ms'] = monitor['tool_time_ms']
            # Attempt counters come from host operation identity, never output text.
            actual['model_requests'] = actual['rounds'] = int(kind == 'model.request')
            actual['tool_calls'] = int(kind in {'repo.search', 'repo.read', 'repo.patch', 'tests.run'})
            if kind != 'model.request':
                actual['tool_time_ms'] = elapsed
            is_tool = kind in {'repo.search', 'repo.read', 'repo.patch', 'tests.run'}
            if is_tool:
                output = {**output, 'schema_version': 1, 'call_id': request_id,
                    'status': output.get('status', 'succeeded'), 'origin': 'tool', 'trust': 'untrusted_data',
                    'checkpoint_id': output.get('checkpoint_id', binding['checkpoint_id']),
                    'truncated': output.get('truncated', False), 'error_code': output.get('error_code')}
            result = {'request_id': request_id, 'kind': kind, 'output': output,
                      'private_evidence': private_evidence, 'late_discarded': self.cancel.is_set()}
            actual['evidence_bytes'] = 2 * len(canonical(result).encode()) + 2 * len(canonical(parameters).encode()) + 16384
            if context_pack is not None:
                actual['evidence_bytes'] += 2 * len(canonical({k:v for k,v in context_pack.items() if not k.startswith('_')}).encode())
            if actual['evidence_bytes'] > amounts.get('evidence_bytes', 0):
                raise BudgetError('RECOVERY_RECEIPT_EVIDENCE_LIMIT')
            if is_tool:
                result_ref = 'result:' + digest({'root': self.root, 'request': request_id})[:56]
                for _ in range(4):
                    actual['tool_output_bytes'] = len(canonical({**output, 'payload_ref': result_ref,
                        'payload_sha256': '0'*64, 'observed_usage': actual}).encode())
                if actual['tool_output_bytes'] > amounts['tool_output_bytes']:
                    raise BudgetError('TOOL_OUTPUT_ENVELOPE_LIMIT')
            # A durable host receipt can survive a crash before final settlement.
            # It is never consumed automatically, and stores no credential/token.
            with self.budget._transaction(self.root, self.now()) as connection:
                self.budget._record(connection, self.root, 'agent.operation.receipt_prepared',
                    {'request_id': request_id, 'result': result, 'actual': actual,
                     'result_sha256': digest(result)}, binding)
            receipt = self.budget.complete_operation(self.root, request_id, result=result, actual=actual, now_ms=self.now())
            dispatched = False
            if self.cancel.is_set() or receipt.get('late_discarded'):
                if receipt.get('late_reason') == 'GRANT_EXPIRED':
                    from infrastructure.repository_authorization_store import AuthorizationError
                    raise AuthorizationError('GRANT_EXPIRED_RESULT_ARCHIVED')
                raise InvocationStopped('LATE_RESULT_ARCHIVED')
            if self.budget.snapshot(self.root, now_ms=self.now())['blocked_reason']:
                raise InvocationStopped('METER_OVERRUN_OR_ACCOUNT_BLOCKED')
            if kind == 'model.request':
                self._round_id = request_id
            if is_tool:
                output = {**output, 'payload_ref': receipt['payload_ref'], 'payload_sha256': receipt['payload_sha256'],
                    'observed_usage': actual}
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
