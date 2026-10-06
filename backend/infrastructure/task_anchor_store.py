"""版本化 TaskFrame/TaskContract 存储。

锚点元数据不可变，用户内容写入 task_payloads，因此后续隐私删除可以擦除正文，
同时保留不含内容的版本墓碑和事件哈希链。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import timezone

from sqlalchemy import insert, select, update
from sqlalchemy.engine import RowMapping

from domain.task_anchor import TaskAnchor, TaskContract, TaskFrame, entity_from_dict
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskEventStore, TaskStoreError
from infrastructure.task_kernel_schema import task_anchors, task_payloads, tasks
from infrastructure.conversation_anchor_lifecycle import require_live_context


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class TaskAnchorStore:
    """以追加新版本的方式保存任务理解，不允许覆盖旧版本。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def current(self, task_id: str) -> TaskAnchor | None:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(task_anchors)
                .where(task_anchors.c.task_id == task_id)
                .order_by(task_anchors.c.version.desc())
                .limit(1)
            ).mappings().one_or_none()
            return self._hydrate(connection, row) if row is not None else None

    def get_version(self, task_id: str, version: int) -> TaskAnchor | None:
        """按版本读取锚点，供执行层复核计划当时绑定的契约。"""

        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(task_anchors).where(
                    (task_anchors.c.task_id == task_id)
                    & (task_anchors.c.version == version)
                )
            ).mappings().one_or_none()
            return self._hydrate(connection, row) if row is not None else None

    def history(self, task_id: str, limit: int = 50) -> list[TaskAnchor]:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(
                select(task_anchors)
                .where(task_anchors.c.task_id == task_id)
                .order_by(task_anchors.c.version.desc())
                .limit(limit)
            ).mappings()
            return [self._hydrate(connection, row) for row in rows]

    def append(
        self,
        task_id: str,
        *,
        expected_version: int,
        frame_payload: bytes,
        contract_payload: bytes,
        combined_hash: str,
        request_hash: str,
        idempotency_key: str,
        actor_id: str,
        correlation_id: str,
    ) -> TaskAnchor:
        now = utc_now()
        with self.engine.begin() as connection:
            require_live_context(connection, task_id)
            projection = self.task_store._projection_row(connection, task_id)
            replay = connection.execute(
                select(task_anchors).where(
                    (task_anchors.c.task_id == task_id)
                    & (task_anchors.c.idempotency_key == idempotency_key)
                )
            ).mappings().one_or_none()
            if replay is not None:
                if replay["request_hash"] != request_hash:
                    raise IdempotencyConflict("任务锚点幂等键已绑定到不同请求")
                return replace(self._hydrate(connection, replay), replayed=True)

            current = connection.execute(
                select(task_anchors.c.version)
                .where(task_anchors.c.task_id == task_id)
                .order_by(task_anchors.c.version.desc())
                .limit(1)
            ).scalar_one_or_none()
            stored_version = int(current or 0)
            if stored_version != expected_version:
                raise ProjectionVersionConflict(
                    f"任务锚点版本冲突: expected={expected_version}, stored={stored_version}"
                )
            version = stored_version + 1
            anchor_id = new_uuid7()
            frame_ref = f"payload:{new_uuid7()}"
            contract_ref = f"payload:{new_uuid7()}"
            for payload_ref, content in ((frame_ref, frame_payload), (contract_ref, contract_payload)):
                connection.execute(
                    insert(task_payloads).values(
                        payload_ref=payload_ref,
                        task_id=task_id,
                        content=content,
                        payload_hash=hashlib.sha256(content).hexdigest(),
                        status="available",
                        sensitivity="private",
                        created_at=now,
                    )
                )
            values = {
                "anchor_id": anchor_id,
                "task_id": task_id,
                "version": version,
                "frame_payload_ref": frame_ref,
                "contract_payload_ref": contract_ref,
                "payload_hash": combined_hash,
                "idempotency_key": idempotency_key,
                "request_hash": request_hash,
                "created_by": actor_id,
                "created_at": now,
            }
            connection.execute(insert(task_anchors).values(**values))
            stored_event = self.task_store._append_event(
                connection,
                task_id=task_id,
                sequence=projection["last_event_sequence"] + 1,
                event_type="task.anchor.revised",
                actor_type="user",
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=anchor_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=combined_hash,
            )
            connection.execute(
                update(tasks).where(tasks.c.task_id == task_id).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=stored_event.envelope_hash,
                )
            )
            row = connection.execute(
                select(task_anchors).where(task_anchors.c.anchor_id == anchor_id)
            ).mappings().one()
            return self._hydrate(connection, row)

    @staticmethod
    def _hydrate(connection, row: RowMapping) -> TaskAnchor:
        payload_rows = connection.execute(
            select(task_payloads).where(
                task_payloads.c.payload_ref.in_(
                    [row["frame_payload_ref"], row["contract_payload_ref"]]
                )
            )
        ).mappings()
        payloads = {item["payload_ref"]: item for item in payload_rows}
        frame_record = payloads.get(row["frame_payload_ref"])
        contract_record = payloads.get(row["contract_payload_ref"])
        available = bool(
            frame_record
            and contract_record
            and frame_record["status"] == "available"
            and contract_record["status"] == "available"
            and frame_record["content"] is not None
            and contract_record["content"] is not None
        )
        frame = None
        contract = None
        if available:
            try:
                frame_data = json.loads(frame_record["content"].decode("utf-8"))
                contract_data = json.loads(contract_record["content"].decode("utf-8"))
                frame = TaskFrame(
                    task_id=row["task_id"],
                    version=row["version"],
                    current_understanding=frame_data["current_understanding"],
                    entities=tuple(entity_from_dict(item) for item in frame_data["entities"]),
                    confirmed_decisions=tuple(frame_data["confirmed_decisions"]),
                    hard_constraints=tuple(frame_data["hard_constraints"]),
                    soft_preferences=tuple(frame_data["soft_preferences"]),
                    prohibitions=tuple(frame_data["prohibitions"]),
                    open_questions=tuple(frame_data["open_questions"]),
                    source_refs=tuple(frame_data["source_refs"]),
                )
                contract = TaskContract(
                    task_id=row["task_id"],
                    version=row["version"],
                    acceptance_conditions=tuple(contract_data["acceptance_conditions"]),
                    expected_outputs=tuple(contract_data["expected_outputs"]),
                    completion_definition=contract_data["completion_definition"],
                )
            except (KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise TaskStoreError("任务锚点载荷损坏") from exc
        return TaskAnchor(
            anchor_id=row["anchor_id"],
            task_id=row["task_id"],
            version=row["version"],
            frame=frame,
            contract=contract,
            payload_hash=row["payload_hash"],
            created_by=row["created_by"],
            created_at=_utc(row["created_at"]),
            available=available,
        )
