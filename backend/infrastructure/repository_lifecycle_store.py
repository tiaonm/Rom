"""Profile state + legal root transitions + event head, committed together."""
import hashlib
import json
from contextlib import nullcontext
from sqlalchemy import insert, select, update

from domain.repository_budget import BudgetError
from domain.repository_lifecycle import ROOT_STATUS, TRANSITIONS, root_route
from domain.task_kernel import transition_task
from infrastructure.repository_budget_store import identifier
from infrastructure.task_event_store import _task_from_row, ProjectionVersionConflict
from infrastructure.task_kernel_schema import (
    repository_task_projections as profiles, repository_budget_operations as operations,
    repository_scope_grants as grants, tasks, task_payloads,
)


class RepositoryLifecycleStore:
    def __init__(self, budget):
        self.budget = budget

    @staticmethod
    def _profile(connection, task_id):
        row = connection.execute(select(profiles).where(profiles.c.task_id == task_id)).mappings().one_or_none()
        if row is None:
            raise BudgetError('repository profile missing')
        if row['state'] not in ROOT_STATUS:
            raise BudgetError('unknown repository state in projection')
        return row

    def attach(self, task_id, checkpoint_id, *, now_ms):
        identifier(checkpoint_id, 64)
        root = self.budget.account_for_task(task_id)
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            existing = connection.execute(select(profiles).where(profiles.c.task_id == task_id)).mappings().one_or_none()
            if existing:
                if existing['checkpoint_id'] != checkpoint_id:
                    raise BudgetError('profile cannot be reset')
                return dict(existing)
            row = self.budget.store._projection_row(connection, task_id)
            if row['status'] not in ('created', 'planning'):
                raise BudgetError('only a new repository task can attach a profile')
            connection.execute(insert(profiles).values(task_id=task_id, root_account_id=root,
                state='preparing', version=1, checkpoint_id=checkpoint_id,
                cancel_requested=0, updated_at_ms=now_ms))
            self._root_transition(connection, root, task_id, 'preparing', now_ms)
            self.budget._record(connection, root, 'agent.state', {'task_id': task_id,
                'from': None, 'to': 'preparing', 'observed_at': now_ms})
            return dict(self._profile(connection, task_id))

    def _root_transition(self, connection, root, task_id, target, now_ms, verification=None):
        row = self.budget.store._projection_row(connection, task_id)
        task = _task_from_row(row)
        for status in root_route(task.status, ROOT_STATUS[target]):
            task = transition_task(task, status, expected_version=task.version, verification=verification)
            # Each domain transition is visible in the same transaction. For a
            # linked task its own projection changes, its root account stays put.
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(
                status=task.status.value, version=task.version, updated_at=task.updated_at,
                failure_reason=task.failure_reason))
            self.budget._record(connection, root, 'agent.state.root', {
                'task_id': task_id, 'status': status.value, 'observed_at': now_ms})
            task = _task_from_row(self.budget.store._projection_row(connection, task_id))

    def transition(self, task_id, target, *, expected_version, reason_code=None,
                   verification=None, evidence_ref=None, details=None, completion_event=None,
                   prefer_cancel=False, publication_ref=None, now_ms, _connection=None):
        if target not in ROOT_STATUS:
            raise BudgetError('unknown repository state')
        if reason_code is not None:
            identifier(reason_code, 96)
        root = self.budget.account_for_task(task_id)
        with (nullcontext(_connection) if _connection is not None else self.budget._transaction(root, now_ms)) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            row = self._profile(connection, task_id)
            if row['version'] != expected_version:
                raise ProjectionVersionConflict('repository profile changed')
            account = self.budget._account(connection, root)
            pending = connection.execute(select(operations.c.state).where(operations.c.root_task_id == root,
                operations.c.state.in_(('reserved', 'dispatched', 'unknown')))).scalars().all()
            if prefer_cancel and account['blocked_reason'] == 'grant_revoked' and row['state'] not in ('publishing', 'publish_interrupted'):
                target = 'needs_verification' if pending else 'cancelled'
                reason_code = 'AUTHORIZATION_REVOKED'
                if details is not None:
                    details = {**details, 'status': target, 'reason': reason_code}
            if target not in TRANSITIONS.get(row['state'], set()):
                raise BudgetError('illegal repository state transition')
            if row['state'] not in ('publishing', 'publish_interrupted'):
                if 'unknown' in pending and target not in ('needs_verification', 'cancelling'):
                    raise BudgetError('unknown side effects must be reconciled first')
                if target == 'cancelled' and pending:
                    raise BudgetError('cancellation requires settled execution facts')
            if target == 'running':
                if row['cancel_requested'] or account['blocked_reason'] or pending:
                    raise BudgetError('task is fenced or has pending execution')
                grant = connection.execute(select(grants).where(grants.c.root_task_id == root,
                    grants.c.revoked_at_ms.is_(None), grants.c.epoch == account['epoch'])).mappings().one_or_none()
                if grant is None or now_ms >= min(grant['expires_at_ms'], account['deadline_ms']):
                    raise BudgetError('a current grant is required to run')
            if target in ('awaiting_review', 'saved', 'publishing'):
                if account['blocked_reason'] or pending:
                    raise BudgetError('review/publication requires reconciled accounting')
                proof = self._require_evidence(connection, root, evidence_ref)
                if target == 'awaiting_review':
                    self._require_test_checkpoint(connection, root, row['checkpoint_id'], proof, task_id=task_id)
                if target in ('publishing', 'saved'):
                    if not publication_ref:
                        raise BudgetError('repository publication coordinator not installed')
                    publication = json.loads(self._require_evidence(connection, root, publication_ref)['content'])['details']
                    expected_kind = 'approval' if target == 'publishing' else 'receipt'
                    if (publication.get('kind') != expected_kind or publication.get('checkpoint_id') != row['checkpoint_id']
                            or not publication.get('user_action_id') or not publication.get('issuer')
                            or target == 'saved' and publication.get('all_files_verified') is not True):
                        raise BudgetError('independently approved publication facts required')
                    if target == 'saved' and (verification is None or verification.payload_hash !=
                            hashlib.sha256(self._require_evidence(connection, root, publication_ref)['content']).hexdigest()):
                        raise BudgetError('saved verification must bind the publication receipt')
            if completion_event is not None:
                if completion_event != 'agent.evaluation.finished' or not isinstance(details, dict):
                    raise BudgetError('unsupported completion event')
                self.budget._record(connection, root, completion_event, details)
            self._root_transition(connection, root, task_id, target, now_ms, verification)
            cancelled = bool(row['cancel_requested']) or target in ('cancelling', 'cancelled')
            result = connection.execute(update(profiles).where(profiles.c.task_id == task_id,
                profiles.c.version == expected_version).values(state=target, version=expected_version + 1,
                    cancel_requested=int(cancelled), reason_code=reason_code, updated_at_ms=now_ms))
            if result.rowcount != 1:
                raise ProjectionVersionConflict('repository profile changed')
            self.budget._record(connection, root, 'agent.state', {'task_id': task_id,
                'from': row['state'], 'to': target, 'cancel_requested': cancelled,
                'reason_code': reason_code, 'observed_at': now_ms,
                'summary': details,
                'evidence_refs': [evidence_ref] if evidence_ref else []})
            return dict(self._profile(connection, task_id))

    @staticmethod
    def _require_evidence(connection, root, evidence_ref):
        proof = connection.execute(select(task_payloads).where(task_payloads.c.task_id == root,
            task_payloads.c.payload_ref == evidence_ref, task_payloads.c.status == 'available')).mappings().one_or_none()
        if proof is None or proof['content'] is None:
            raise BudgetError('same-root available verification evidence required')
        if hashlib.sha256(proof['content']).hexdigest() != proof['payload_hash']:
            raise BudgetError('verification evidence hash mismatch')
        return proof

    @staticmethod
    def _require_test_checkpoint(connection, root, checkpoint_id, proof, *, task_id=None):
        try:
            result = json.loads(proof['content'])
        except (ValueError, UnicodeError) as exc:
            raise BudgetError('verification evidence is not a result') from exc
        if not isinstance(result, dict):
            raise BudgetError('verification evidence is not a result')
        output = result.get('output', {})
        cases = output.get('cases', [])
        if (result.get('kind') != 'tests.run' or result.get('late_discarded')
                or output.get('checkpoint_id') != checkpoint_id or output.get('verified') is not True
                or output.get('tests_passed') is not True or output.get('truncated') is not False
                or not cases or any(c.get('status') != 'passed' for c in cases)
                or len({c.get('name') for c in cases}) != len(cases)):
            raise BudgetError('matching independent test result required')
        operation = connection.execute(select(operations).where(operations.c.root_task_id == root,
            operations.c.request_id == result.get('request_id'))).mappings().one_or_none()
        if operation is None or operation['state'] != 'settled':
            raise BudgetError('test operation must be durably settled')
        binding = json.loads(operation['binding_json'])
        if binding['checkpoint_id'] != checkpoint_id or task_id is not None and binding.get('task_id', root) != task_id:
            raise BudgetError('test operation checkpoint differs')

    def get(self, task_id):
        with self.budget.store.engine.connect() as connection:
            return dict(self._profile(connection, task_id))
