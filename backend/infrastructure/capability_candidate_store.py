"""候选计划账本：事件计数不可通过删除正文重置，载荷仍遵守任务删除策略。"""
import hashlib
import json
from domain.task_kernel import new_uuid7, utc_now


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class CapabilityCandidateStore:
    def __init__(self, store):
        self.store = store

    def append(self, task_id, kind, key, content, actor):
        """原子追加；附注不改变领域版本，但 CAS 同时保护事件链和任务投影。"""
        # 延迟运行时依赖，保持只安装轻量依赖的源码 CI 能发现 Schema 测试。
        from sqlalchemy import insert, update, select, func
        from infrastructure.task_event_store import _task_from_row, ProjectionVersionConflict
        from infrastructure.task_kernel_schema import task_payloads, tasks, task_events
        request_hash = digest(content)
        scope = f'capability.planner:{task_id}:{kind}'
        with self.store.engine.begin() as connection:
            replay = self.store._idempotent_replay(connection, scope, key, request_hash)
            if replay:
                return False
            row = self.store._projection_row(connection, task_id)
            if kind == 'requested':
                count = connection.scalar(select(func.count()).select_from(task_events).where(
                    task_events.c.task_id == task_id, task_events.c.event_type == 'capability.planner.requested'))
                if count >= 3:
                    raise ValueError('本任务链的 3 次模型规划预算已用完，请人工处理')
            encoded = json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
            if len(encoded) > 128 * 1024:
                raise ValueError('候选计划超出载荷预算')
            ref = f'payload:{new_uuid7()}'
            payload_hash = hashlib.sha256(encoded).hexdigest()
            connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=task_id,
                content=encoded, payload_hash=payload_hash, status='available',
                sensitivity='private', created_at=utc_now()))
            event = self.store._append_event(connection, task_id=task_id,
                sequence=row['last_event_sequence'] + 1, event_type=f'capability.planner.{kind}',
                actor_type='user' if kind in {'requested', 'accepted'} else 'system', actor_id=actor,
                correlation_id=key, previous_hash=row['last_event_hash'],
                payload_hash=payload_hash, payload_ref=ref)
            result = connection.execute(update(tasks).where(tasks.c.task_id == task_id,
                tasks.c.version == row['version'], tasks.c.last_event_sequence == row['last_event_sequence']).values(
                last_event_sequence=event.event.sequence, last_event_hash=event.envelope_hash))
            if result.rowcount != 1:
                raise ProjectionVersionConflict('候选计划事件写入冲突，请重试')
            self.store._save_idempotency(connection, scope, key, request_hash, _task_from_row(row), event)
            return True

    def records(self, task_id, kind):
        result = []
        for entry in self.store.list_events(task_id):
            if entry.event.event_type != f'capability.planner.{kind}':
                continue
            record = self.store.read_payload(entry.event.payload_ref)
            # 删除不能恢复调用预算、分支限制或来源关系；信息不足时关闭自动续作。
            if record.status != 'available' or record.content is None:
                raise ValueError('规划来源已删除，不能继续自动规划；请人工建立新任务')
            if hashlib.sha256(record.content).hexdigest() != record.payload_hash:
                raise ValueError('候选计划载荷校验失败')
            result.append(json.loads(record.content))
        return result
