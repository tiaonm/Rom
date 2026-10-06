"""记忆候选与人工审查的事务存储。

候选不会进入 Memory Ledger 或 Context Compiler。拒绝、接受或过期都会擦除
候选正文，只保留哈希、决策和冲突引用，避免形成第二份长期隐私副本。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timezone

from sqlalchemy import and_, insert, select, update

from domain.memory_context import MemoryCandidate
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskEventStore, TaskStoreError
from infrastructure.task_kernel_schema import memory_candidates, memory_entries, task_payloads, tasks
from infrastructure.conversation_anchor_lifecycle import require_live_context


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class MemoryCandidateStore:
    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def conflicts(self, task_id: str, *, subject_key: str, kind: str) -> list[str]:
        """只用显式主题键匹配冲突，不让模型自行推断两个主题是否相同。"""

        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(
                select(memory_entries.c.memory_id).where(and_(
                    memory_entries.c.task_id == task_id,
                    memory_entries.c.subject_key == subject_key,
                    memory_entries.c.kind == kind,
                    memory_entries.c.status == "available",
                )).order_by(memory_entries.c.created_at)
            )
            return [row[0] for row in rows]

    def propose(self, task_id: str, *, content: bytes, content_hash: str, subject_key: str,
                kind: str, source_type: str, source_ref: str | None, confidence_millis: int,
                sensitivity: str, conflict_memory_ids: list[str], expires_at,
                idempotency_key: str, request_hash: str, actor_id: str,
                correlation_id: str) -> MemoryCandidate:
        now = utc_now()
        with self.engine.begin() as connection:
            require_live_context(connection, task_id)
            projection = self.task_store._projection_row(connection, task_id)
            replay = connection.execute(select(memory_candidates).where(and_(
                memory_candidates.c.task_id == task_id,
                memory_candidates.c.idempotency_key == idempotency_key,
            ))).mappings().one_or_none()
            if replay is not None:
                if replay["request_hash"] != request_hash:
                    raise IdempotencyConflict("候选幂等键已绑定到不同请求")
                return replace(self._candidate(connection, replay), replayed=True)
            candidate_id = new_uuid7()
            payload_ref = f"payload:{new_uuid7()}"
            connection.execute(insert(task_payloads).values(
                payload_ref=payload_ref, task_id=task_id, content=content,
                payload_hash=content_hash, status="available", sensitivity=sensitivity,
                created_at=now,
            ))
            connection.execute(insert(memory_candidates).values(
                candidate_id=candidate_id, task_id=task_id, subject_key=subject_key,
                kind=kind, content_payload_ref=payload_ref, content_hash=content_hash,
                source_type=source_type, source_ref=source_ref,
                confidence_millis=confidence_millis, sensitivity=sensitivity,
                status="pending", conflict_memory_ids_json=json.dumps(conflict_memory_ids),
                idempotency_key=idempotency_key, request_hash=request_hash,
                proposed_by=actor_id, created_at=now, expires_at=expires_at, version=1,
            ))
            event = self.task_store._append_event(
                connection, task_id=task_id, sequence=projection["last_event_sequence"] + 1,
                event_type="memory.candidate_proposed", actor_type="user", actor_id=actor_id,
                correlation_id=correlation_id, causation_id=candidate_id,
                previous_hash=projection["last_event_hash"], payload_hash=content_hash,
            )
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(
                last_event_sequence=projection["last_event_sequence"] + 1,
                last_event_hash=event.envelope_hash,
            ))
            row = connection.execute(select(memory_candidates).where(
                memory_candidates.c.candidate_id == candidate_id
            )).mappings().one()
            return self._candidate(connection, row)

    def get(self, task_id: str, candidate_id: str) -> MemoryCandidate:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(select(memory_candidates).where(and_(
                memory_candidates.c.task_id == task_id,
                memory_candidates.c.candidate_id == candidate_id,
            ))).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("记忆候选不存在或不属于当前任务")
            return self._candidate(connection, row)

    def list(self, task_id: str, *, include_inactive: bool, limit: int) -> list[MemoryCandidate]:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(select(memory_candidates).where(
                memory_candidates.c.task_id == task_id
            ).order_by(memory_candidates.c.created_at.desc()).limit(limit)).mappings()
            items = [self._candidate(connection, row) for row in rows]
            return items if include_inactive else [item for item in items if item.pending]

    def review(self, task_id: str, candidate_id: str, *, expected_version: int,
               decision: str, decision_reason: str | None, accepted_memory_id: str | None,
               idempotency_key: str, request_hash: str, actor_id: str,
               correlation_id: str) -> MemoryCandidate:
        now = utc_now()
        with self.engine.begin() as connection:
            require_live_context(connection, task_id)
            projection = self.task_store._projection_row(connection, task_id)
            row = connection.execute(select(memory_candidates).where(and_(
                memory_candidates.c.task_id == task_id,
                memory_candidates.c.candidate_id == candidate_id,
            ))).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("记忆候选不存在或不属于当前任务")
            if row["review_idempotency_key"] == idempotency_key:
                if row["review_request_hash"] != request_hash:
                    raise IdempotencyConflict("候选审查幂等键已绑定到不同请求")
                return replace(self._candidate(connection, row), replayed=True)
            if row["status"] != "pending":
                raise TaskStoreError("记忆候选已完成审查或已经过期")
            if row["version"] != expected_version:
                raise ProjectionVersionConflict("记忆候选版本冲突")
            connection.execute(update(task_payloads).where(
                task_payloads.c.payload_ref == row["content_payload_ref"]
            ).values(content=None, status="deleted", deleted_at=now))
            status = "accepted" if accepted_memory_id else "rejected"
            connection.execute(update(memory_candidates).where(
                memory_candidates.c.candidate_id == candidate_id
            ).values(
                status=status, reviewed_by=actor_id, reviewed_at=now, decision=decision,
                decision_reason=decision_reason, accepted_memory_id=accepted_memory_id,
                version=row["version"] + 1, review_idempotency_key=idempotency_key,
                review_request_hash=request_hash,
            ))
            event = self.task_store._append_event(
                connection, task_id=task_id, sequence=projection["last_event_sequence"] + 1,
                event_type=f"memory.candidate_{status}", actor_type="user", actor_id=actor_id,
                correlation_id=correlation_id, causation_id=candidate_id,
                previous_hash=projection["last_event_hash"], payload_hash=row["content_hash"],
            )
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(
                last_event_sequence=projection["last_event_sequence"] + 1,
                last_event_hash=event.envelope_hash,
            ))
            reviewed = connection.execute(select(memory_candidates).where(
                memory_candidates.c.candidate_id == candidate_id
            )).mappings().one()
            return self._candidate(connection, reviewed)

    def expire(self, task_id: str | None = None) -> int:
        """擦除到期候选正文；到期墓碑不能再被接受。"""

        now = utc_now()
        with self.engine.begin() as connection:
            condition = and_(memory_candidates.c.status == "pending", memory_candidates.c.expires_at <= now)
            if task_id:
                condition = and_(condition, memory_candidates.c.task_id == task_id)
                self.task_store._projection_row(connection, task_id)
            rows = list(connection.execute(select(memory_candidates).where(condition)).mappings())
            for row in rows:
                projection = self.task_store._projection_row(connection, row["task_id"])
                connection.execute(update(task_payloads).where(
                    task_payloads.c.payload_ref == row["content_payload_ref"]
                ).values(content=None, status="expired", deleted_at=now))
                connection.execute(update(memory_candidates).where(
                    memory_candidates.c.candidate_id == row["candidate_id"]
                ).values(status="expired", reviewed_at=now, decision="expired", version=row["version"] + 1))
                event = self.task_store._append_event(
                    connection, task_id=row["task_id"], sequence=projection["last_event_sequence"] + 1,
                    event_type="memory.candidate_expired", actor_type="system", actor_id="retention-policy",
                    correlation_id=row["candidate_id"], causation_id=row["candidate_id"],
                    previous_hash=projection["last_event_hash"], payload_hash=row["content_hash"],
                )
                connection.execute(update(tasks).where(tasks.c.task_id == row["task_id"]).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=event.envelope_hash,
                ))
            return len(rows)

    def reconcile_acceptances(self) -> int:
        """修复“正式记忆已写入、候选墓碑尚未更新”的进程中断窗口。"""

        now = utc_now()
        with self.engine.begin() as connection:
            pending = list(connection.execute(select(memory_candidates).where(
                memory_candidates.c.status == "pending"
            )).mappings())
            repaired = 0
            for row in pending:
                accepted = connection.execute(select(memory_entries.c.memory_id).where(and_(
                    memory_entries.c.task_id == row["task_id"],
                    memory_entries.c.source_ref == f"candidate:{row['candidate_id']}",
                ))).scalar_one_or_none()
                if accepted is None:
                    continue
                projection = self.task_store._projection_row(connection, row["task_id"])
                connection.execute(update(task_payloads).where(
                    task_payloads.c.payload_ref == row["content_payload_ref"]
                ).values(content=None, status="deleted", deleted_at=now))
                connection.execute(update(memory_candidates).where(
                    memory_candidates.c.candidate_id == row["candidate_id"]
                ).values(
                    status="accepted", reviewed_by="system:reconciliation", reviewed_at=now,
                    decision="recovered_acceptance", accepted_memory_id=accepted,
                    version=row["version"] + 1,
                ))
                event = self.task_store._append_event(
                    connection, task_id=row["task_id"],
                    sequence=projection["last_event_sequence"] + 1,
                    event_type="memory.candidate_acceptance_recovered", actor_type="system",
                    actor_id="startup-reconciliation", correlation_id=row["candidate_id"],
                    causation_id=row["candidate_id"], previous_hash=projection["last_event_hash"],
                    payload_hash=row["content_hash"],
                )
                connection.execute(update(tasks).where(
                    tasks.c.task_id == row["task_id"]
                ).values(last_event_sequence=projection["last_event_sequence"] + 1,
                         last_event_hash=event.envelope_hash))
                repaired += 1
            return repaired

    @staticmethod
    def _candidate(connection, row) -> MemoryCandidate:
        payload = connection.execute(select(task_payloads.c.content, task_payloads.c.status).where(
            task_payloads.c.payload_ref == row["content_payload_ref"]
        )).mappings().one_or_none()
        pending = row["status"] == "pending" and _utc(row["expires_at"]) > utc_now()
        available = bool(pending and payload and payload["status"] == "available" and payload["content"] is not None)
        status = "expired" if row["status"] == "pending" and not pending else row["status"]
        return MemoryCandidate(
            candidate_id=row["candidate_id"], task_id=row["task_id"], subject_key=row["subject_key"],
            kind=row["kind"], content=payload["content"].decode("utf-8") if available else None,
            content_hash=row["content_hash"], source_type=row["source_type"], source_ref=row["source_ref"],
            confidence=row["confidence_millis"] / 1000, sensitivity=row["sensitivity"], status=status,
            conflict_memory_ids=tuple(json.loads(row["conflict_memory_ids_json"])),
            proposed_by=row["proposed_by"], created_at=_utc(row["created_at"]), expires_at=_utc(row["expires_at"]),
            reviewed_by=row["reviewed_by"], reviewed_at=_utc(row["reviewed_at"]), decision=row["decision"],
            decision_reason=row["decision_reason"], accepted_memory_id=row["accepted_memory_id"],
            version=row["version"],
        )
