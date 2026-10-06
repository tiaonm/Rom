"""沙箱事件复用任务事件链、可删除载荷和乐观锁；不另建明文审计日志。"""
from dataclasses import replace
import hashlib
from sqlalchemy import insert, update

from domain.sandbox import canonical, SandboxDenied
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import _task_from_row, ProjectionVersionConflict
from infrastructure.task_kernel_schema import task_payloads, tasks


class SandboxAuditStore:
    KINDS = {'prepare_requested', 'prepared', 'patch_requested', 'draft_applied', 'execution_blocked', 'cancelled',
             'simulation_link', 'simulation_result', 'execution_link', 'execution_prepared',
             'execution_requested', 'execution_result'}

    def __init__(self, task_store):
        self.store = task_store

    def record(self, task_id, run_id, kind, details):
        if kind not in self.KINDS:
            raise SandboxDenied('UNKNOWN_AUDIT_EVENT')
        encoded = canonical({'run_id': run_id, 'details': details})
        if len(encoded) > 32768:
            raise SandboxDenied('AUDIT_BUDGET')
        digest = hashlib.sha256(encoded).hexdigest()
        key = run_id + ':' + kind
        scope = 'sandbox:' + task_id
        with self.store.engine.begin() as connection:
            replay = self.store._idempotent_replay(connection, scope, key, digest)
            if replay:
                return replay.event.event.payload_ref
            row = self.store._projection_row(connection, task_id)
            if kind not in {'cancelled', 'execution_blocked', 'simulation_link', 'simulation_result',
                            'execution_link', 'execution_prepared', 'execution_result'} and row['status'] in {'cancelled', 'timed_out', 'failed', 'succeeded'}:
                raise SandboxDenied('TASK_NOT_ACTIVE')
            now = utc_now()
            task = replace(_task_from_row(row), version=row['version'] + 1, updated_at=now)
            ref = f'payload:{new_uuid7()}'
            connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=task_id,
                content=encoded, payload_hash=digest, status='available', sensitivity='private', created_at=now))
            event = self.store._append_event(connection, task_id=task_id,
                sequence=row['last_event_sequence'] + 1, event_type='sandbox.' + kind,
                actor_type='system', actor_id='sandbox-manager', correlation_id=run_id,
                causation_id=None, previous_hash=row['last_event_hash'], payload_hash=digest, payload_ref=ref)
            result = connection.execute(update(tasks).where(tasks.c.task_id == task_id,
                tasks.c.version == row['version']).values(version=task.version, updated_at=now,
                last_event_sequence=event.event.sequence, last_event_hash=event.envelope_hash))
            if result.rowcount != 1:
                raise ProjectionVersionConflict('沙箱审计版本冲突')
            self.store._save_idempotency(connection, scope, key, digest, task, event)
            return ref
