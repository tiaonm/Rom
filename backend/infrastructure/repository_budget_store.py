"""Root-ledger budget transactions; never a substitute for a ScopeGrant/permit."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json

from sqlalchemy import insert, select, update

from domain.repository_budget import BudgetError, MAX_INTEGER, balances, vector
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskEventStore
from infrastructure.repository_action_store import find_action, finish_action
from infrastructure.task_kernel_schema import (
    repository_budget_accounts as accounts, repository_budget_operations as operations,
    repository_control_commands as commands, repository_task_links as links,
    repository_task_projections as profiles, repository_scope_grants as grants, task_payloads, tasks,
)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def identifier(value, maximum=128):
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise BudgetError("invalid identifier")
    return value


def clock_value(value):
    if type(value) is not int or not 0 <= value <= MAX_INTEGER:
        raise BudgetError("trusted UTC milliseconds required")
    return value


class RepositoryBudgetStore:
    def __init__(self, event_store: TaskEventStore, *, clock=None):
        if event_store.engine.dialect.name != "sqlite":
            raise BudgetError("repository budget supports SQLite only")
        self.store = event_store
        if clock is not None and not callable(clock):
            raise BudgetError('host clock must be callable')
        self.clock = clock

    @staticmethod
    def transaction_now(connection, fallback):
        """The host observation made under this transaction's SQLite writer lock."""
        return connection.info.get('repository_transaction_now_ms', fallback)

    def _record(self, connection, root, event_type, details, binding=None):
        projection = self.store._projection_row(connection, root)
        binding = binding or {}
        if binding.get('task_id'):
            details = {**details, 'task_id': binding['task_id']}
        action = find_action(connection, root, details['request_id']) if details.get('request_id') else None
        payload = {"root_task_id": root, "operation_id": details.get("request_id"),
                   "step_id": action['step_id'] if action else None,
                   "tool_call_id": action['tool_call_id'] if action else None,
                   "round_id": binding.get("round_id"), "grant_id": binding.get("grant_id"),
                   "grant_version": binding.get("grant_version"),
                   "resource_manifest_sha256": binding.get("resource_manifest_sha256"),
                   "checkpoint_id": binding.get("checkpoint_id"),
                   "request_id": details.get("request_id"), "parameter_hash": binding.get("parameter_hash"),
                   "reservation_id": details.get("request_id"), "evidence_refs": details.get("evidence_refs", []),
                   "policy_version": "repository-agent-v1", "reason_code": details.get("reason_code"),
                   "source_kind": "host", "details": details}
        if binding.get('context_pack_sha256'):
            payload['context_pack_sha256'] = binding['context_pack_sha256']
        content = canonical(payload).encode("utf-8")
        payload_ref, payload_hash = new_uuid7(), hashlib.sha256(content).hexdigest()
        connection.execute(insert(task_payloads).values(
            payload_ref=payload_ref, task_id=root, content=content, payload_hash=payload_hash,
            status="available", sensitivity="private", created_at=utc_now()))
        event = self.store._append_event(
            connection, task_id=root, sequence=projection["last_event_sequence"] + 1,
            event_type=event_type, actor_type="system", actor_id="repository-budget",
            correlation_id=root, previous_hash=projection["last_event_hash"],
            causation_id=(action['tool_call_id'] or action['step_id']) if action else None,
            payload_ref=payload_ref, payload_hash=payload_hash, schema_version=2)
        result = connection.execute(update(tasks).where(
            tasks.c.task_id == root, tasks.c.version == projection["version"]).values(
                version=projection["version"] + 1, updated_at=utc_now(),
                last_event_sequence=event.event.sequence, last_event_hash=event.envelope_hash))
        if result.rowcount != 1:
            raise ProjectionVersionConflict("root task changed")
        connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(version=accounts.c.version + 1))
        return {'payload_ref': payload_ref, 'payload_sha256': payload_hash}

    @staticmethod
    def replay_command(connection, root, action, kind, body):
        identifier(action)
        previous = connection.execute(select(commands).where(
            commands.c.root_task_id == root, commands.c.user_action_id == action)).mappings().one_or_none()
        if previous:
            if previous['kind'] != kind or previous['request_hash'] != digest(body):
                raise IdempotencyConflict('user action reused for a different control command')
            return json.loads(previous['result_json'])
        return None

    def record_command(self, connection, root, action, kind, body, result, now_ms):
        ref = self._record(connection, root, 'agent.control.' + kind,
            {'user_action_id': action, 'command': body, 'result': result, 'observed_at': now_ms})
        connection.execute(insert(commands).values(root_task_id=root, user_action_id=action,
            kind=kind, request_hash=digest(body), payload_ref=ref['payload_ref'],
            result_json=canonical(result), observed_at_ms=now_ms))

    @contextmanager
    def _transaction(self, root, now):
        identifier(root, 64)
        clock_value(now)
        rollback = False
        with self.store.engine.begin() as connection:
            # Acquire the writer lock before reading balances. Also protects against
            # different processes; the partial unique index is an additional guard.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            # A timestamp sampled before BEGIN IMMEDIATE can arrive after a
            # newer transaction. Live services resample under the writer lock;
            # actual UTC rollback still freezes the account, without clamping.
            if self.clock is not None:
                now = clock_value(self.clock())
            row = connection.execute(select(accounts).where(accounts.c.root_task_id == root)).mappings().one_or_none()
            if row and now < row["last_observed_ms"]:
                connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(
                    blocked_reason="clock_rollback", epoch=accounts.c.epoch + 1))
                self._record(connection, root, "agent.budget.frozen", {"reason_code": "clock_rollback"})
                rollback = True
            else:
                connection.info['repository_transaction_now_ms'] = now
                try:
                    yield connection
                finally:
                    connection.info.pop('repository_transaction_now_ms', None)
                if row:
                    connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(last_observed_ms=now))
                    current = self._account(connection, root)
                    quota = json.loads(current['limits_json'])['evidence_bytes']
                    if quota and self.evidence_size(connection, root) > quota:
                        raise BudgetError('EVIDENCE_STORAGE_QUOTA_EXCEEDED')
        if rollback:
            raise BudgetError("clock rollback; account frozen")

    @staticmethod
    def _account(connection, root):
        row = connection.execute(select(accounts).where(accounts.c.root_task_id == root)).mappings().one_or_none()
        if row is None:
            raise BudgetError("budget account missing")
        return row

    @staticmethod
    def evidence_size(connection, root):
        """Exact logical stored bytes: raw payload + canonical row metadata.

        SQLite pages, indexes/free space and filesystem allocation are not this
        quota. Tombstoned metadata remains charged; no byte estimate is used.
        """
        from infrastructure.task_kernel_schema import metadata
        task_ids = [root, *connection.execute(select(links.c.task_id).where(links.c.root_task_id == root)).scalars().all()]
        total = 0
        for table in metadata.sorted_tables:
            key = next((k for k in ('root_task_id', 'root_account_id', 'task_id') if k in table.c), None)
            if key is None:
                continue
            targets = task_ids if key == 'task_id' or table.name == 'repository_intakes' else [root]
            for row in connection.execute(select(table).where(table.c[key].in_(targets))).mappings():
                value = {}
                for k, v in row.items():
                    if isinstance(v, bytes):
                        total += len(v)
                        value[k] = {'raw_byte_count': len(v)}
                    else:
                        value[k] = v.isoformat() if isinstance(v, datetime) else v
                total += len(canonical({'table': table.name, 'row': value}).encode('utf-8'))
        return total

    @staticmethod
    def _operation(connection, root, request):
        row = connection.execute(select(operations).where(
            operations.c.root_task_id == root, operations.c.request_id == request)).mappings().one_or_none()
        if row is None:
            raise BudgetError("reservation missing")
        return row

    @staticmethod
    def _balances(connection, account, now):
        rows = connection.execute(select(operations).where(operations.c.root_task_id == account["root_task_id"])).mappings()
        return balances(json.loads(account["limits_json"]), [
            {"state": r["state"], "reserved": json.loads(r["reserved_json"]),
             "actual": json.loads(r["actual_json"]) if r["actual_json"] else None} for r in rows
        ], now - account["started_at_ms"])

    def open_account(self, root, limits, *, currency, now_ms):
        limits = vector(limits, complete=True)
        identifier(currency, 16)
        clock_value(now_ms)
        if limits["elapsed_ms"] <= 0 or now_ms + limits["elapsed_ms"] > MAX_INTEGER:
            raise BudgetError("invalid deadline")
        started_at_ms = now_ms
        deadline_ms = started_at_ms + limits['elapsed_ms']
        request_hash = digest({"limits": limits, "currency": currency, "started_at_ms": started_at_ms})
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            linked = connection.execute(select(links.c.root_task_id).where(links.c.task_id == root)).scalar_one_or_none()
            if linked is not None:
                raise BudgetError('linked tasks must reuse their existing root account')
            existing = connection.execute(select(accounts).where(accounts.c.root_task_id == root)).mappings().one_or_none()
            if existing:
                if existing["created_request_hash"] != request_hash:
                    raise IdempotencyConflict("root account cannot be reset")
                return
            if now_ms >= deadline_ms:
                raise BudgetError('invalid deadline')
            self.store._projection_row(connection, root)
            connection.execute(insert(accounts).values(
                root_task_id=root, limits_json=canonical(limits), currency=currency,
                created_request_hash=request_hash, started_at_ms=started_at_ms,
                deadline_ms=deadline_ms, last_observed_ms=now_ms, epoch=1, version=1))
            self._record(connection, root, "agent.budget.opened", {"limits": limits, "currency": currency, "observed_at": now_ms})

    def reserve(self, root, request_id, amounts, *, binding, timeout_ms, epoch, now_ms):
        identifier(request_id)
        amounts = vector(amounts)
        if amounts["elapsed_ms"] or type(timeout_ms) is not int or not 0 < timeout_ms <= MAX_INTEGER:
            raise BudgetError("elapsed is a deadline; positive timeout required")
        required = {"grant_id", "grant_version", "resource_manifest_sha256", "checkpoint_id", "round_id", "parameter_hash"}
        allowed = (required, required | {'task_id'}, required | {'context_pack_sha256'},
                   required | {'task_id', 'context_pack_sha256'})
        if not isinstance(binding, dict) or set(binding) not in allowed:
            raise BudgetError("exact host binding required")
        if 'task_id' in binding:
            identifier(binding['task_id'], 64)
            if self.account_for_task(binding['task_id']) != root:
                raise BudgetError('action task must belong to this root account')
        identifier(binding["grant_id"], 64)
        identifier(binding["checkpoint_id"], 64)
        if binding["round_id"] is not None:
            identifier(binding["round_id"], 64)
        if type(binding["grant_version"]) is not int or binding["grant_version"] < 1:
            raise BudgetError("invalid grant version")
        for field in ("parameter_hash", "resource_manifest_sha256", *(['context_pack_sha256'] if 'context_pack_sha256' in binding else [])):
            value = binding[field]
            if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise BudgetError("SHA-256 host binding required")
        if amounts["model_requests"] != amounts["rounds"] or amounts["model_requests"] > 1 or amounts["tool_calls"] > 1:
            raise BudgetError("invalid per-action counters")
        if amounts["model_requests"] and (binding["round_id"] is None or amounts["tool_calls"]):
            raise BudgetError("a model request requires its own round and cannot also be a tool action")
        request_hash = digest({"amounts": amounts, "binding": binding, "timeout_ms": timeout_ms, "epoch": epoch})
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            account = self._account(connection, root)
            existing = connection.execute(select(operations).where(
                operations.c.root_task_id == root, operations.c.request_id == request_id)).mappings().one_or_none()
            if existing:
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict("request id reused with different input")
                return {"state": existing["state"], "replayed": True}
            self._can_start(account, epoch, timeout_ms, now_ms)
            active = connection.execute(select(operations.c.request_id).where(
                operations.c.root_task_id == root, operations.c.state.in_(("reserved", "dispatched", "unknown")))).first()
            if active:
                raise BudgetError("root already has an in-flight or unknown operation")
            available = self._balances(connection, account, now_ms)
            for dimension, amount in amounts.items():
                if amount > available[dimension]["available"]:
                    raise BudgetError("budget exhausted: " + dimension)
            quota = json.loads(account['limits_json'])['evidence_bytes']
            if quota and self.evidence_size(connection, root) + amounts['evidence_bytes'] + 16384 > quota:
                raise BudgetError('budget exhausted: evidence_storage_bytes')
            connection.execute(insert(operations).values(
                root_task_id=root, request_id=request_id, request_hash=request_hash,
                binding_json=canonical(binding), reserved_json=canonical(amounts), state="reserved",
                timeout_ms=timeout_ms, epoch=epoch, actual_unknown=0))
            self._record(connection, root, "agent.operation.reserved", {
                "request_id": request_id, "request_hash": request_hash, "reserved": amounts,
                "timeout_ms": timeout_ms, "observed_at": now_ms}, binding)
            return {"state": "reserved", "replayed": False}

    @staticmethod
    def _can_start(account, epoch, timeout, now):
        if type(epoch) is not int or account["epoch"] != epoch or account["blocked_reason"]:
            raise BudgetError("account fenced or blocked")
        if now + timeout > account["deadline_ms"]:
            raise BudgetError("budget exhausted: elapsed_ms")

    def mark_dispatched(self, root, request_id, *, epoch, now_ms):
        """Accounting primitive only; caller still needs a transactional permit gate.

        Replay returns dispatch_recorded=False, including after a response/commit crash.
        A caller must NEVER execute merely because the stored state is dispatched.
        """
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            return self._mark_dispatched(connection, root, request_id, epoch=epoch, now_ms=now_ms)

    def _mark_dispatched(self, connection, root, request_id, *, epoch, now_ms, permit_hash=None):
        """Share the caller's transaction with authorization/nonce consumption."""
        account, operation = self._account(connection, root), self._operation(connection, root, request_id)
        if operation["state"] != "reserved":
            return {"state": operation["state"], "dispatch_recorded": False}
        self._can_start(account, epoch, operation["timeout_ms"], now_ms)
        if operation["epoch"] != epoch:
            raise BudgetError("stale reservation epoch")
        connection.execute(update(operations).where(operations.c.root_task_id == root, operations.c.request_id == request_id).values(state="dispatched"))
        self._record(connection, root, "agent.operation.dispatched", {
            "request_id": request_id, "observed_at": now_ms, "permit_sha256": permit_hash}, json.loads(operation["binding_json"]))
        return {"state": "dispatched", "dispatch_recorded": True}

    def resolve(self, root, request_id, *, state, actual=None, evidence_refs=(), now_ms):
        """Accept only host-verified meter evidence; no model result is a receipt."""
        if state not in ("released", "unknown", "settled", "abandoned"):
            raise BudgetError("invalid resolution")
        refs = list(evidence_refs)
        for ref in refs:
            identifier(ref, 256)
        if state in ("settled", "abandoned") and not refs:
            raise BudgetError("host verification or explicit abandonment evidence required")
        actual = vector(actual, complete=True) if actual is not None else None
        if (state == "settled") != (actual is not None):
            raise BudgetError("only settled accepts an explicit complete actual vector")
        if actual and actual["elapsed_ms"]:
            raise BudgetError("elapsed is derived from the persistent deadline")
        resolution_hash = digest({"state": state, "actual": actual, "evidence_refs": refs})
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            return self._resolve(connection, root, request_id, state=state, actual=actual, refs=refs, resolution_hash=resolution_hash, now_ms=now_ms)

    def _resolve(self, connection, root, request_id, *, state, actual, refs, resolution_hash, now_ms, result=None, result_ref=None):
        operation = self._operation(connection, root, request_id)
        if operation["resolution_hash"] == resolution_hash:
            return {"state": operation["state"], "replayed": True}
        allowed = {"released": ("reserved",), "unknown": ("dispatched",),
                   "settled": ("dispatched", "unknown"), "abandoned": ("unknown",)}
        if operation["state"] not in allowed[state]:
            raise BudgetError("illegal or conflicting operation resolution")
        reserved = json.loads(operation["reserved_json"])
        if state == "settled":
            for counter in ("model_requests", "rounds", "tool_calls"):
                if actual[counter] < reserved[counter]:
                    raise BudgetError("possibly dispatched attempts cannot be refunded")
        if state == "abandoned":
            actual = reserved
        overrun = actual is not None and any(actual[d] > reserved[d] for d in actual)
        connection.execute(update(operations).where(operations.c.root_task_id == root, operations.c.request_id == request_id).values(
            state=state, actual_json=canonical(actual) if actual is not None else None,
            resolution_hash=resolution_hash, actual_unknown=int(state == "abandoned")))
        if overrun:
            connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(blocked_reason="actual_overrun", epoch=accounts.c.epoch + 1))
        finish_action(self, connection, root, request_id, state, result=result, result_ref=result_ref)
        self._record(connection, root, "agent.operation." + state, {
            "request_id": request_id, "actual": actual, "actual_unknown": state == "abandoned",
            "overrun": overrun, "evidence_refs": refs, "observed_at": now_ms}, json.loads(operation["binding_json"]))
        return {"state": state, "replayed": False}

    def complete_operation(self, root, request_id, *, result, actual, now_ms):
        """Persist the actual private result and settle in one root transaction.

        The caller must verify meters independently of untrusted tool text. A
        candidate checkpoint becomes current only AFTER this method commits.
        """
        actual = vector(actual, complete=True)
        result_ref = 'result:' + digest({'root': root, 'request': request_id})[:56]
        refs = [result_ref]
        resolution_hash = digest({'state': 'settled', 'actual': actual, 'evidence_refs': refs})
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            operation = self._operation(connection, root, request_id)
            existing = connection.execute(select(task_payloads).where(task_payloads.c.payload_ref == result_ref)).mappings().one_or_none()
            account = self._account(connection, root)
            if existing and existing['content']:
                # The durable gate, not a caller's thread flag, decides whether
                # this response was late. Preserve that decision on replay.
                stored = json.loads(existing['content'])
                if stored.get('late_discarded'):
                    result = {**result, 'late_discarded': True}
                    if stored.get('late_reason'):
                        result['late_reason'] = stored['late_reason']
            elif not existing and (account['epoch'] != operation['epoch'] or account['blocked_reason']):
                result = {**result, 'late_discarded': True}
            elif not existing:
                binding = json.loads(operation['binding_json'])
                grant = connection.execute(select(grants).where(grants.c.root_task_id == root,
                    grants.c.grant_id == binding['grant_id'])).mappings().one_or_none()
                if grant and now_ms >= grant['expires_at_ms']:
                    result = {**result, 'late_discarded': True, 'late_reason': 'GRANT_EXPIRED'}
            content = canonical(result).encode('utf-8')
            if actual['elapsed_ms'] or actual['evidence_bytes'] < len(content):
                raise BudgetError('complete result must be included in evidence metering')
            result_hash = hashlib.sha256(content).hexdigest()
            if existing:
                if existing['payload_hash'] != result_hash or operation['resolution_hash'] != resolution_hash:
                    raise IdempotencyConflict('operation result or meter changed')
                return {'payload_ref': result_ref, 'payload_sha256': result_hash, 'replayed': True,
                        'late_discarded': bool(result.get('late_discarded')), 'late_reason': result.get('late_reason')}
            if operation['state'] != 'dispatched':
                raise BudgetError('only a dispatched operation may complete')
            reserved = json.loads(operation['reserved_json'])
            if len(content) > reserved['evidence_bytes']:
                raise BudgetError('result exceeds reserved evidence storage')
            connection.execute(insert(task_payloads).values(payload_ref=result_ref, task_id=root,
                content=content, payload_hash=result_hash, status='available', sensitivity='private', created_at=utc_now()))
            self._record(connection, root, 'agent.operation.result', {
                'request_id': request_id, 'result_sha256': result_hash, 'evidence_refs': refs,
                'observed_at': now_ms}, json.loads(operation['binding_json']))
            self._resolve(connection, root, request_id, state='settled', actual=actual, refs=refs,
                          resolution_hash=resolution_hash, now_ms=now_ms, result=result, result_ref=result_ref)
            if result.get('kind') == 'context.index':
                self._record(connection, root, 'agent.context.indexed', {'request_id':request_id,
                    'index_result_ref':result_ref,'index_result_sha256':result_hash,
                    'status':result['output']['status'],'input_bytes':actual['source_read_bytes'],
                    'index_sha256':digest(result['output'].get('index',{}))}, json.loads(operation['binding_json']))
            if (result.get('kind') == 'repo.patch' and result.get('output', {}).get('status') == 'succeeded'
                    and not result.get('late_discarded') and not self._account(connection, root)['blocked_reason']):
                task_id = json.loads(operation['binding_json']).get('task_id', root)
                profile = connection.execute(select(profiles).where(profiles.c.task_id == task_id)).mappings().one_or_none()
                if profile:
                    binding = json.loads(operation['binding_json'])
                    if profile['checkpoint_id'] != binding['checkpoint_id'] or profile['state'] != 'running':
                        raise BudgetError('checkpoint projection changed before result commit')
                    checkpoint = identifier(result['output']['checkpoint_id'], 64)
                    connection.execute(update(profiles).where(profiles.c.task_id == task_id).values(
                        checkpoint_id=checkpoint, version=profiles.c.version + 1, updated_at_ms=now_ms))
            return {'payload_ref': result_ref, 'payload_sha256': result_hash, 'replayed': False,
                    'late_discarded': bool(result.get('late_discarded')), 'late_reason': result.get('late_reason')}

    def freeze_for_recovery(self, root, *, now_ms):
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            account = self._account(connection, root)
            # A restart must not turn an integrity/overrun fence into an ordinary
            # renewable grant. Recovery may only preserve or strengthen a fence.
            reason = account['blocked_reason'] or 'recovery_requires_authorization'
            connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(
                blocked_reason=reason, epoch=accounts.c.epoch + 1))
            rows = connection.execute(select(operations).where(operations.c.root_task_id == root,
                operations.c.state.in_(("reserved", "dispatched")))).mappings().all()
            for row in rows:
                state = "released" if row["state"] == "reserved" else "unknown"
                connection.execute(update(operations).where(operations.c.root_task_id == root,
                    operations.c.request_id == row["request_id"]).values(state=state))
                finish_action(self, connection, root, row['request_id'], state)
                self._record(connection, root, "agent.operation." + state, {
                    "request_id": row["request_id"], "reason_code": "process_recovery", "observed_at": now_ms}, json.loads(row["binding_json"]))
            self._record(connection, root, "agent.budget.frozen", {"reason_code": "process_recovery", "observed_at": now_ms})

    def snapshot(self, root, *, now_ms):
        clock_value(now_ms)
        with self.store.engine.connect() as connection:
            connection.exec_driver_sql("BEGIN")
            account = self._account(connection, root)
            return {"epoch": account["epoch"], "blocked_reason": account["blocked_reason"],
                    "deadline_ms": account["deadline_ms"], "currency": account["currency"],
                    "balances": self._balances(connection, account, max(now_ms, account["last_observed_ms"])),
                    'evidence_storage': {'used_bytes': self.evidence_size(connection, root),
                        'limit_bytes': json.loads(account['limits_json'])['evidence_bytes'],
                        'unit': 'raw_payload_and_canonical_row_metadata', 'sqlite_disk_allocation_included': False}}

    def link_task(self, root, task_id, *, user_action_id, issuer, now_ms):
        """Trusted control plane only. A linked task has no independent allowance."""
        identifier(task_id, 64)
        identifier(issuer)
        body = {'task_id': task_id, 'issuer': issuer}
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            replay = self.replay_command(connection, root, user_action_id, 'link', body)
            if replay is not None:
                return replay
            self._account(connection, root)
            source = self.store._projection_row(connection, root)
            target = self.store._projection_row(connection, task_id)
            if source['status'] not in ('paused', 'cancelled', 'awaiting_approval') or target['status'] != 'created' or root == task_id:
                raise BudgetError('only a new task may link to a stopped root')
            from infrastructure.task_kernel_schema import repository_task_projections as profiles
            if connection.execute(select(profiles.c.task_id).where(profiles.c.root_account_id == root,
                    profiles.c.state.in_(('running', 'cancelling', 'publishing', 'preparing')))).first():
                raise BudgetError('linked intake requires all prior executions to be stopped')
            if connection.execute(select(accounts.c.root_task_id).where(accounts.c.root_task_id == task_id)).first():
                raise BudgetError('existing account cannot be rebased')
            if connection.execute(select(links.c.task_id).where(links.c.task_id == task_id)).first():
                raise BudgetError('linked task cannot change its root account')
            connection.execute(insert(links).values(task_id=task_id, root_task_id=root,
                user_action_id=user_action_id, created_at_ms=now_ms))
            result = {'task_id': task_id, 'root_account_id': root}
            self.record_command(connection, root, user_action_id, 'link', body, result, now_ms)
            return result

    def account_for_task(self, task_id):
        with self.store.engine.connect() as connection:
            root = connection.execute(select(links.c.root_task_id).where(links.c.task_id == task_id)).scalar_one_or_none()
            return root or self._account(connection, task_id)['root_task_id']

    def for_task(self, task_id):
        return RepositoryTaskBudget(self, task_id)

    def abandon_unknown(self, root, request_id, *, user_action_id, issuer, now_ms):
        """Explicit conservative accounting, NOT proof of cleanup or actual usage.

        This never clears a fence, issues a grant, resumes a task or adopts a
        checkpoint. The recovery coordinator must separately verify execution
        cleanup before any subsequent authorization.
        """
        identifier(issuer)
        body = {'request_id': request_id, 'issuer': issuer, 'mode': 'charge_full_reservation'}
        with self._transaction(root, now_ms) as connection:
            now_ms = self.transaction_now(connection, now_ms)
            replay = self.replay_command(connection, root, user_action_id, 'abandon', body)
            if replay is not None:
                return replay
            operation = self._operation(connection, root, request_id)
            if operation['state'] != 'unknown':
                raise BudgetError('only unknown operations can be conservatively settled')
            proof = self._record(connection, root, 'agent.recovery.accounting_confirmed',
                {**body, 'user_action_id': user_action_id, 'observed_at': now_ms}, json.loads(operation['binding_json']))
            refs = [proof['payload_ref']]
            self._resolve(connection, root, request_id, state='abandoned', actual=None, refs=refs,
                resolution_hash=digest({'state': 'abandoned', 'actual': None, 'evidence_refs': refs}), now_ms=now_ms)
            result = {'request_id': request_id, 'state': 'abandoned', 'actual_unknown': True,
                      'cleanup_verified': False, 'resume_authorized': False}
            self.record_command(connection, root, user_action_id, 'abandon', body, result, now_ms)
            return result

    def recovery_view(self, root, *, now_ms):
        """One consistent read, retaining all crash facts without side effects."""
        with self.store.engine.connect() as connection:
            connection.exec_driver_sql('BEGIN')
            account = self._account(connection, root)
            rows = connection.execute(select(operations).where(operations.c.root_task_id == root)).mappings().all()
            return {'root_account_id': root, 'epoch': account['epoch'],
                'blocked_reason': account['blocked_reason'], 'deadline_ms': account['deadline_ms'],
                'currency': account['currency'],
                'balances': self._balances(connection, account, max(now_ms, account['last_observed_ms'])),
                'operations': [{'request_id': r['request_id'], 'state': r['state'],
                    'reserved': json.loads(r['reserved_json']),
                    'actual': json.loads(r['actual_json']) if r['actual_json'] else None,
                    'actual_unknown': bool(r['actual_unknown'])} for r in rows],
                'automatic_replay': False}


class RepositoryTaskBudget:
    """Host-only task view; all money/attempts stay in the original account."""
    ROOT_METHODS = {'_transaction', 'reserve', 'mark_dispatched',
        'resolve', 'complete_operation', 'snapshot', 'abandon_unknown', 'recovery_view', 'freeze_for_recovery'}
    SQL_ROOT_METHODS = {'_account', '_operation', '_resolve', '_mark_dispatched', 'evidence_size'}

    def __init__(self, budget, task_id):
        self.base = budget.base if isinstance(budget, RepositoryTaskBudget) else budget
        self.store, self.task_id = self.base.store, task_id
        self.root_id = self.base.account_for_task(task_id)

    def _root(self, value):
        if value not in (self.task_id, self.root_id):
            raise BudgetError('task budget view cannot address another account')
        return self.root_id

    def _record(self, connection, root, event_type, details, binding=None):
        return self.base._record(connection, self._root(root), event_type, details,
            {**(binding or {}), 'task_id': self.task_id})

    def replay_command(self, connection, root, action, kind, body):
        return self.base.replay_command(connection, self._root(root), action, kind, body)

    def record_command(self, connection, root, action, kind, body, result, now_ms):
        return self.base.record_command(connection, self._root(root), action, kind, body, result, now_ms)

    def __getattr__(self, name):
        target = getattr(self.base, name)
        if name in self.SQL_ROOT_METHODS:
            def call(connection, root, *args, **kwargs):
                return target(connection, self._root(root), *args, **kwargs)
            return call
        if name in self.ROOT_METHODS:
            def call(root, *args, **kwargs):
                if name == 'reserve':
                    kwargs['binding'] = {**kwargs['binding'], 'task_id': self.task_id}
                return target(self._root(root), *args, **kwargs)
            return call
        return target
