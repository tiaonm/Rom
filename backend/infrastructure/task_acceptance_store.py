"""任务级验收摘要与 Task 成功投影的原子持久化。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timezone

from sqlalchemy import and_, insert, select, update

from domain.task_kernel import TaskStatus, VerificationResult, new_uuid7, transition_task, utc_now
from infrastructure.task_event_store import (
    IdempotencyConflict,
    ProjectionVersionConflict,
    StoredTaskEvent,
    TaskEventStore,
    TaskStoreError,
    _stored_event_from_row,
    _task_from_row,
)
from infrastructure.task_kernel_schema import (
    task_anchors, orchestration_specs, steps, tool_calls, verification_results,
    task_acceptance_results,
    task_events,
    task_payloads,
    tasks,
)


@dataclass(frozen=True, slots=True)
class TaskAcceptanceCommit:
    result: dict
    task: object
    event: StoredTaskEvent
    replayed: bool = False


def _iso(value) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


class TaskAcceptanceStore:
    """每个任务只允许形成一个最终验收事实。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def get(self, task_id: str) -> dict | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(task_acceptance_results).where(
                    task_acceptance_results.c.task_id == task_id
                )
            ).mappings().one_or_none()
            if row is None:
                return None
            return self._hydrate(connection, row)

    def replay(self, task_id: str, *, idempotency_key: str,
               request_hash: str, actor_id: str) -> dict | None:
        """只重放原确认请求；读取历史结果不会重新授予权限或恢复已删除证据。"""
        with self.engine.connect() as connection:
            row = connection.execute(select(task_acceptance_results).where(
                task_acceptance_results.c.task_id == task_id
            )).mappings().one_or_none()
            if row is None:
                return None
            if (row["idempotency_key"] != idempotency_key
                    or row["request_hash"] != request_hash
                    or row["confirmed_by"] != actor_id):
                raise IdempotencyConflict("验收重试必须使用原请求和原确认身份")
            return self._hydrate(connection, row)

    def complete(
        self,
        task_id: str,
        *,
        expected_task_version: int,
        summary: dict,
        final_verification: VerificationResult,
        anchor_version: int | None,
        anchor_hash: str | None,
        policy_version: str,
        confirmation_source: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> TaskAcceptanceCommit:
        """在一个事务中保存验收包、事件并把 Task 推进到成功。"""

        payload = json.dumps(
            summary, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if len(payload) > 128 * 1024:
            raise TaskStoreError("task acceptance package exceeds 128 KiB")
        result_hash = hashlib.sha256(payload).hexdigest()
        now = utc_now()
        with self.engine.begin() as connection:
            # SQLite 的延迟事务必须先取得写锁，再读取契约与证据；否则读与提交之间
            # 可以插入锚点修订或隐私删除。无值变更的 UPDATE 不增加投影版本。
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(version=tasks.c.version))
            existing = connection.execute(
                select(task_acceptance_results).where(
                    task_acceptance_results.c.task_id == task_id
                )
            ).mappings().one_or_none()
            if existing is not None:
                if (
                    existing["idempotency_key"] != idempotency_key
                    or existing["request_hash"] != request_hash
                    or existing["confirmed_by"] != actor_id
                    or existing["policy_version"] != policy_version
                ):
                    raise IdempotencyConflict("任务已经形成不同的最终验收结果")
                event_row = connection.execute(
                    select(task_events).where(
                        task_events.c.causation_id == existing["acceptance_id"]
                    )
                ).mappings().one()
                task = _task_from_row(self.task_store._projection_row(connection, task_id))
                return TaskAcceptanceCommit(
                    self._hydrate(connection, existing), task,
                    _stored_event_from_row(event_row), True,
                )

            projection = self.task_store._projection_row(connection, task_id)
            task = _task_from_row(projection)
            if task.version != expected_task_version:
                raise ProjectionVersionConflict("task version conflict during acceptance")
            if task.status is not TaskStatus.VERIFYING:
                raise TaskStoreError("task is not awaiting task-level acceptance")
            spec = connection.execute(select(orchestration_specs).where(
                orchestration_specs.c.task_id == task_id
            )).mappings().one()
            if (spec["anchor_version"] != anchor_version or spec["anchor_hash"] != anchor_hash
                    or spec["policy_version"] != policy_version):
                raise TaskStoreError("acceptance binding mismatch")
            current_anchor = connection.execute(select(task_anchors).where(
                task_anchors.c.task_id == task_id
            ).order_by(task_anchors.c.version.desc()).limit(1)).mappings().one_or_none()
            if anchor_version is not None:
                if (current_anchor is None or current_anchor["version"] != anchor_version
                        or current_anchor["payload_hash"] != anchor_hash):
                    raise TaskStoreError("task contract changed during acceptance")
                if confirmation_source != "human":
                    raise TaskStoreError("bound contract requires human acceptance")
                for ref in (current_anchor["frame_payload_ref"], current_anchor["contract_payload_ref"]):
                    self._require_payload(connection, task_id, ref)
            elif current_anchor is not None:
                raise TaskStoreError("task acquired an anchor after planning")
            # 每个必需步骤必须对应通过验证的工具，所有证据仍可读取且哈希一致。
            planned = connection.execute(select(steps).where(steps.c.task_id == task_id)).mappings().all()
            verified_ids = set()
            if not planned:
                raise TaskStoreError("acceptance requires a plan")
            for step in planned:
                rows = connection.execute(select(verification_results).join(
                    tool_calls, tool_calls.c.tool_call_id == verification_results.c.tool_call_id
                ).where(and_(verification_results.c.step_id == step["step_id"],
                             verification_results.c.task_id == task_id,
                             tool_calls.c.status == "succeeded"))).mappings().all()
                if step["status"] != "succeeded" or len(rows) != 1 or rows[0]["verdict"] != "passed":
                    raise TaskStoreError("acceptance requires verified successful steps")
                verification_row = rows[0]
                verified_ids.add(verification_row["verification_id"])
                refs = json.loads(verification_row["evidence_refs_json"])
                if not refs:
                    raise TaskStoreError("verification evidence is missing")
                for ref in refs:
                    record = self._require_payload(connection, task_id, ref)
                    if record["payload_hash"] != verification_row["payload_hash"]:
                        raise TaskStoreError("verification evidence hash mismatch")
            if final_verification.verification_id not in verified_ids:
                raise TaskStoreError("final verification is not persisted for this task")
            completed = transition_task(
                task, TaskStatus.SUCCEEDED, expected_version=task.version,
                verification=final_verification, now=now,
            )
            acceptance_id = new_uuid7()
            payload_ref = f"payload:{new_uuid7()}"
            connection.execute(insert(task_payloads).values(
                payload_ref=payload_ref, task_id=task_id, content=payload,
                payload_hash=result_hash, status="available", sensitivity="private",
                created_at=now,
            ))
            connection.execute(insert(task_acceptance_results).values(
                acceptance_id=acceptance_id, task_id=task_id,
                anchor_version=anchor_version, anchor_hash=anchor_hash,
                policy_version=policy_version, status="passed",
                result_payload_ref=payload_ref, result_hash=result_hash,
                confirmed_by=actor_id, confirmation_source=confirmation_source,
                created_at=now, idempotency_key=idempotency_key,
                request_hash=request_hash,
            ))
            sequence = projection["last_event_sequence"] + 1
            event = self.task_store._append_event(
                connection, task_id=task_id, sequence=sequence,
                event_type="task.acceptance.completed",
                actor_type="user" if confirmation_source == "human" else "system",
                actor_id=actor_id, correlation_id=correlation_id,
                causation_id=acceptance_id, previous_hash=projection["last_event_hash"],
                payload_hash=result_hash, payload_ref=payload_ref,
            )
            changed = connection.execute(
                update(tasks).where(and_(
                    tasks.c.task_id == task_id,
                    tasks.c.version == expected_task_version,
                )).values(
                    status=completed.status.value, version=completed.version,
                    updated_at=completed.updated_at,
                    last_event_sequence=sequence, last_event_hash=event.envelope_hash,
                )
            )
            if changed.rowcount != 1:
                raise ProjectionVersionConflict("task changed during acceptance")
            stored = {
                **summary, "acceptance_id": acceptance_id, "status": "passed",
                "result_hash": result_hash, "confirmation_source": confirmation_source,
                "confirmed_by": actor_id, "created_at": _iso(now),
            }
            return TaskAcceptanceCommit(stored, completed, event)

    @staticmethod
    def _require_payload(connection, task_id, ref):
        record = connection.execute(select(task_payloads).where(and_(
            task_payloads.c.task_id == task_id, task_payloads.c.payload_ref == ref
        ))).mappings().one_or_none()
        if record is None or record["status"] != "available" or record["content"] is None:
            raise TaskStoreError("acceptance evidence is unavailable")
        if hashlib.sha256(record["content"]).hexdigest() != record["payload_hash"]:
            raise TaskStoreError("acceptance evidence is corrupt")
        return record

    @staticmethod
    def _hydrate(connection, row) -> dict:
        payload = connection.execute(
            select(task_payloads).where(
                task_payloads.c.payload_ref == row["result_payload_ref"]
            )
        ).mappings().one()
        if payload["status"] != "available" or payload["content"] is None:
            summary = {"checks": [], "evidence_available": False}
        else:
            if hashlib.sha256(payload["content"]).hexdigest() != row["result_hash"]:
                raise TaskStoreError("task acceptance payload hash mismatch")
            summary = json.loads(payload["content"].decode("utf-8"))
            summary["evidence_available"] = True
        return {
            **summary, "acceptance_id": row["acceptance_id"],
            "task_id": row["task_id"], "status": row["status"],
            "anchor_version": row["anchor_version"],
            "anchor_hash": row["anchor_hash"],
            "policy_version": row["policy_version"],
            "result_hash": row["result_hash"],
            "confirmation_source": row["confirmation_source"],
            "confirmed_by": row["confirmed_by"], "created_at": _iso(row["created_at"]),
        }
