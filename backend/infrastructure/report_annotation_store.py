"""模型解读作为可删除任务附注保存，不改写 ToolCall/Verifier 的历史事实。"""
from dataclasses import replace
import hashlib
import json
from sqlalchemy import insert, update
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import _task_from_row, ProjectionVersionConflict
from infrastructure.task_kernel_schema import task_payloads, tasks


class ReportAnnotationStore:
    def __init__(self, task_store):
        self.store = task_store

    def append(self, task_id, kind, key, request_hash, content, actor):
        scope = f'report.annotation:{task_id}:{kind}'
        with self.store.engine.begin() as connection:
            replay = self.store._idempotent_replay(connection, scope, key, request_hash)
            if replay:
                return replay.event.event.payload_ref, False
            row = self.store._projection_row(connection, task_id)
            now = utc_now()
            task = replace(_task_from_row(row), version=row['version'] + 1, updated_at=now)
            encoded = json.dumps(content, ensure_ascii=False, sort_keys=True).encode('utf-8')
            if len(encoded) > 128 * 1024:
                raise ValueError('附注超出预算')
            ref, digest = f'payload:{new_uuid7()}', hashlib.sha256(encoded).hexdigest()
            connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=task_id,
                content=encoded, payload_hash=digest, status='available', sensitivity='private', created_at=now))
            event = self.store._append_event(connection, task_id=task_id,
                sequence=row['last_event_sequence'] + 1, event_type=f'report.summary.{kind}',
                actor_type='user' if kind == 'requested' else 'system', actor_id=actor,
                correlation_id=key, causation_id=None, previous_hash=row['last_event_hash'],
                payload_hash=digest, payload_ref=ref)
            result = connection.execute(update(tasks).where(tasks.c.task_id == task_id,
                tasks.c.version == row['version']).values(version=task.version, updated_at=now,
                last_event_sequence=event.event.sequence, last_event_hash=event.envelope_hash))
            if result.rowcount != 1:
                raise ProjectionVersionConflict('任务附注写入冲突')
            self.store._save_idempotency(connection, scope, key, request_hash, task, event)
            return ref, True

    def latest(self, task_id, key=None):
        for entry in reversed(self.store.list_events(task_id)):
            if entry.event.event_type.startswith('report.summary.'):
                record = self.store.read_payload(entry.event.payload_ref)
                if record.status != 'available' or record.content is None:
                    return {'status': 'deleted'}
                if hashlib.sha256(record.content).hexdigest() != record.payload_hash:
                    return {'status': 'unavailable', 'reason': 'ANNOTATION_HASH_MISMATCH'}
                result = json.loads(record.content)
                if key is not None and result.get('request_key') != key:
                    continue
                # 来源删除后不继续显示由它派生的解读，防止恢复页面泄漏已删内容。
                source = self.store.read_payload(result['source_payload_ref'])
                goal = self.store.read_payload(result['goal_payload_ref'])
                if source.status != 'available' or goal.status != 'available':
                    return {'status': 'source_deleted'}
                return {**result, 'payload_ref': entry.event.payload_ref}
        return None
