"""有限可信编排规格的持久化存储。

本表不是第二套任务状态机：Task/Step/ToolCall 仍是唯一运行状态来源。这里仅保存
经过服务端校验的意图、模板与预算，使后端重启后仍能确定性地继续同一个计划。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, insert, select

from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import IdempotencyConflict, TaskEventStore, TaskStoreError
from infrastructure.task_kernel_schema import orchestration_specs, task_payloads


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class OrchestrationSpec:
    orchestration_id: str
    task_id: str
    template_id: str
    intent: dict
    intent_payload_ref: str
    intent_hash: str
    anchor_version: int | None
    anchor_hash: str | None
    policy_version: str | None
    rules_hash: str | None
    max_steps: int
    max_replans: int
    max_runtime_seconds: int
    idempotency_key: str
    created_by: str
    created_at: datetime
    deadline_at: datetime
    replayed: bool = False


class OrchestrationNotFoundError(TaskStoreError):
    """任务存在，但没有配置有限可信编排。"""


class OrchestrationStore:
    """保存不可扩权的编排输入；正文大小与其他任务载荷保持同一上限。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def create(self, task_id: str, *, template_id: str, intent: dict, intent_bytes: bytes,
               intent_hash: str, anchor_version: int | None, anchor_hash: str | None,
               policy_version: str, rules_hash: str, max_steps: int, max_replans: int,
               max_runtime_seconds: int, deadline_at: datetime,
               idempotency_key: str, request_hash: str, actor_id: str) -> OrchestrationSpec:
        if len(intent_bytes) > 256 * 1024:
            raise ValueError("编排意图不能超过 256 KiB")
        now = utc_now()
        with self.engine.begin() as connection:
            self.task_store._projection_row(connection, task_id)
            replay = connection.execute(select(orchestration_specs).where(
                orchestration_specs.c.idempotency_key == idempotency_key
            )).mappings().one_or_none()
            if replay is not None:
                if replay["request_hash"] != request_hash:
                    raise IdempotencyConflict("编排幂等键已绑定到不同请求")
                return self._from_row(connection, replay, replayed=True)
            existing = connection.execute(select(orchestration_specs).where(
                orchestration_specs.c.task_id == task_id
            )).mappings().one_or_none()
            if existing is not None:
                raise TaskStoreError("任务已经配置可信编排")
            orchestration_id = new_uuid7()
            payload_ref = f"payload:{new_uuid7()}"
            connection.execute(insert(task_payloads).values(
                payload_ref=payload_ref, task_id=task_id, content=intent_bytes,
                payload_hash=intent_hash, status="available", sensitivity="private",
                created_at=now,
            ))
            connection.execute(insert(orchestration_specs).values(
                orchestration_id=orchestration_id, task_id=task_id,
                template_id=template_id, intent_payload_ref=payload_ref,
                intent_hash=intent_hash, anchor_version=anchor_version,
                anchor_hash=anchor_hash, policy_version=policy_version,
                rules_hash=rules_hash, max_steps=max_steps, max_replans=max_replans,
                max_runtime_seconds=max_runtime_seconds, idempotency_key=idempotency_key,
                request_hash=request_hash, created_by=actor_id, created_at=now,
                deadline_at=deadline_at,
            ))
            row = connection.execute(select(orchestration_specs).where(
                orchestration_specs.c.orchestration_id == orchestration_id
            )).mappings().one()
            return self._from_row(connection, row)

    def get_for_task(self, task_id: str) -> OrchestrationSpec:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(select(orchestration_specs).where(
                orchestration_specs.c.task_id == task_id
            )).mappings().one_or_none()
            if row is None:
                raise OrchestrationNotFoundError("任务尚未配置可信编排")
            return self._from_row(connection, row)

    def _from_row(self, connection, row, *, replayed: bool = False) -> OrchestrationSpec:
        payload = connection.execute(select(task_payloads).where(and_(
            task_payloads.c.payload_ref == row["intent_payload_ref"],
            task_payloads.c.status == "available",
        ))).mappings().one_or_none()
        if payload is None or payload["content"] is None:
            raise TaskStoreError("编排意图载荷不可用")
        intent = json.loads(payload["content"].decode("utf-8"))
        return OrchestrationSpec(
            orchestration_id=row["orchestration_id"], task_id=row["task_id"],
            template_id=row["template_id"], intent=intent,
            intent_payload_ref=row["intent_payload_ref"], intent_hash=row["intent_hash"],
            anchor_version=row["anchor_version"], anchor_hash=row["anchor_hash"],
            policy_version=row["policy_version"], rules_hash=row["rules_hash"],
            max_steps=row["max_steps"], max_replans=row["max_replans"],
            max_runtime_seconds=row["max_runtime_seconds"],
            idempotency_key=row["idempotency_key"], created_by=row["created_by"],
            created_at=_utc(row["created_at"]), deadline_at=_utc(row["deadline_at"]),
            replayed=replayed,
        )
