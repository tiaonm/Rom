"""Memory Ledger 与 Context Package 的事务存储。

所有正文都放在 task_payloads；账本、上下文包和事件只保存引用与哈希。
删除记忆时会同步擦除引用它的派生上下文，避免“源已删除、缓存仍泄露”。
"""

from __future__ import annotations

from infrastructure.conversation_anchor_lifecycle import require_live_context

import json
from dataclasses import replace
from datetime import timezone

from sqlalchemy import and_, func, insert, select, update

from domain.memory_context import ContextPackage, MemoryEntry
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.task_event_store import (
    IdempotencyConflict,
    ProjectionVersionConflict,
    TaskEventStore,
    TaskStoreError,
)
from infrastructure.task_kernel_schema import (
    context_packages,
    memory_entries,
    memory_usage,
    task_payloads,
    tasks,
)


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class MemoryContextStore:
    """把记忆、使用记录和编译结果纳入同一条任务事件链。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def list_memories(self, task_id: str, *, include_inactive: bool = False, limit: int = 100) -> list[MemoryEntry]:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(
                select(memory_entries)
                .where(memory_entries.c.task_id == task_id)
                .order_by(memory_entries.c.created_at.desc())
                .limit(limit)
            ).mappings()
            hydrated = [self._memory(connection, row) for row in rows]
            return hydrated if include_inactive else [item for item in hydrated if item.available]

    def get_memory(self, task_id: str, memory_id: str) -> MemoryEntry:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(memory_entries).where(
                    and_(memory_entries.c.task_id == task_id, memory_entries.c.memory_id == memory_id)
                )
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("记忆不存在或不属于当前任务")
            return self._memory(connection, row)

    def get_context(self, task_id: str, context_id: str) -> ContextPackage:
        """读取编译包；被隐私删除级联擦除后只返回不可用墓碑。"""

        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(context_packages).where(
                    and_(context_packages.c.task_id == task_id, context_packages.c.context_id == context_id)
                )
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("上下文包不存在或不属于当前任务")
            return self._context(connection, row)

    def list_contexts(self, task_id: str, *, include_inactive: bool = False, limit: int = 50) -> list[ContextPackage]:
        """按时间倒序返回上下文包，过期或删除正文不会重新暴露。"""

        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(
                select(context_packages)
                .where(context_packages.c.task_id == task_id)
                .order_by(context_packages.c.created_at.desc())
                .limit(limit)
            ).mappings()
            hydrated = [self._context(connection, row) for row in rows]
            return hydrated if include_inactive else [item for item in hydrated if item.available]

    def expire_contexts(self, task_id: str | None = None) -> int:
        """物理擦除到期正文，并为每个任务追加不含正文的过期事件。"""

        now = utc_now()
        with self.engine.begin() as connection:
            condition = and_(context_packages.c.status == "available", context_packages.c.expires_at <= now)
            if task_id:
                condition = and_(condition, context_packages.c.task_id == task_id)
                self.task_store._projection_row(connection, task_id)
            rows = list(connection.execute(select(context_packages).where(condition)).mappings())
            grouped: dict[str, list] = {}
            for row in rows:
                grouped.setdefault(row["task_id"], []).append(row)
            for current_task_id, packages in grouped.items():
                projection = self.task_store._projection_row(connection, current_task_id)
                sequence = projection["last_event_sequence"]
                previous_hash = projection["last_event_hash"]
                for package in packages:
                    connection.execute(
                        update(task_payloads)
                        .where(task_payloads.c.payload_ref == package["content_payload_ref"])
                        .values(content=None, status="expired", deleted_at=now)
                    )
                    connection.execute(
                        update(context_packages)
                        .where(context_packages.c.context_id == package["context_id"])
                        .values(status="expired", deleted_at=now)
                    )
                    sequence += 1
                    event = self.task_store._append_event(
                        connection, task_id=current_task_id, sequence=sequence,
                        event_type="context.expired", actor_type="system",
                        actor_id="retention-policy", correlation_id=package["context_id"],
                        causation_id=package["context_id"], previous_hash=previous_hash,
                        payload_hash=package["content_hash"],
                    )
                    previous_hash = event.envelope_hash
                connection.execute(
                    update(tasks).where(tasks.c.task_id == current_task_id).values(
                        last_event_sequence=sequence, last_event_hash=previous_hash,
                    )
                )
            return len(rows)

    def expire_memories(self, task_id: str | None = None) -> int:
        """物理擦除到期记忆及引用它的派生上下文，只保留审计墓碑。"""

        now = utc_now()
        with self.engine.begin() as connection:
            condition = and_(
                memory_entries.c.status == "available",
                memory_entries.c.expires_at.is_not(None),
                memory_entries.c.expires_at <= now,
            )
            if task_id:
                condition = and_(condition, memory_entries.c.task_id == task_id)
                self.task_store._projection_row(connection, task_id)
            rows = list(connection.execute(select(memory_entries).where(condition)).mappings())
            grouped: dict[str, list] = {}
            for row in rows:
                grouped.setdefault(row["task_id"], []).append(row)
            for current_task_id, entries in grouped.items():
                projection = self.task_store._projection_row(connection, current_task_id)
                sequence = projection["last_event_sequence"]
                previous_hash = projection["last_event_hash"]
                packages = list(connection.execute(select(context_packages).where(
                    context_packages.c.task_id == current_task_id
                )).mappings())
                for entry in entries:
                    connection.execute(update(task_payloads).where(
                        task_payloads.c.payload_ref == entry["content_payload_ref"]
                    ).values(content=None, status="expired", deleted_at=now))
                    connection.execute(update(memory_entries).where(
                        memory_entries.c.memory_id == entry["memory_id"]
                    ).values(status="deleted", deleted_at=now, version=entry["version"] + 1))
                    # Context 是记忆的派生缓存；源过期后必须同步擦除正文。
                    derived_refs = []
                    for package in packages:
                        try:
                            used_ids = json.loads(package["memory_ids_json"])
                        except json.JSONDecodeError:
                            used_ids = []
                        if entry["memory_id"] in used_ids and package["status"] == "available":
                            derived_refs.append(package["content_payload_ref"])
                    if derived_refs:
                        connection.execute(update(task_payloads).where(
                            task_payloads.c.payload_ref.in_(derived_refs)
                        ).values(content=None, status="expired", deleted_at=now))
                        connection.execute(update(context_packages).where(
                            context_packages.c.content_payload_ref.in_(derived_refs)
                        ).values(status="deleted", deleted_at=now))
                    sequence += 1
                    event = self.task_store._append_event(
                        connection, task_id=current_task_id, sequence=sequence,
                        event_type="memory.expired", actor_type="system",
                        actor_id="retention-policy", correlation_id=entry["memory_id"],
                        causation_id=entry["memory_id"], previous_hash=previous_hash,
                        payload_hash=entry["content_hash"],
                    )
                    previous_hash = event.envelope_hash
                connection.execute(update(tasks).where(tasks.c.task_id == current_task_id).values(
                    last_event_sequence=sequence, last_event_hash=previous_hash,
                ))
            return len(rows)

    def append_memory(
        self,
        task_id: str,
        *,
        content: bytes,
        content_hash: str,
        kind: str,
        subject_key: str | None,
        source_type: str,
        source_ref: str | None,
        confidence_millis: int,
        sensitivity: str,
        expires_at,
        supersedes_memory_id: str | None,
        idempotency_key: str,
        request_hash: str,
        actor_id: str,
        correlation_id: str,
    ) -> MemoryEntry:
        now = utc_now()
        with self.engine.begin() as connection:
            require_live_context(connection, task_id)
            projection = self.task_store._projection_row(connection, task_id)
            replay = connection.execute(
                select(memory_entries).where(
                    and_(memory_entries.c.task_id == task_id, memory_entries.c.idempotency_key == idempotency_key)
                )
            ).mappings().one_or_none()
            if replay is not None:
                if replay["request_hash"] != request_hash:
                    raise IdempotencyConflict("记忆幂等键已绑定到不同请求")
                return replace(self._memory(connection, replay), replayed=True)

            if supersedes_memory_id:
                predecessor = connection.execute(
                    select(memory_entries).where(
                        and_(
                            memory_entries.c.task_id == task_id,
                            memory_entries.c.memory_id == supersedes_memory_id,
                        )
                    )
                ).mappings().one_or_none()
                if predecessor is None or predecessor["status"] != "available":
                    raise TaskStoreError("被纠正的记忆不存在或已失效")

            memory_id = new_uuid7()
            payload_ref = f"payload:{new_uuid7()}"
            connection.execute(
                insert(task_payloads).values(
                    payload_ref=payload_ref,
                    task_id=task_id,
                    content=content,
                    payload_hash=content_hash,
                    status="available",
                    sensitivity=sensitivity,
                    created_at=now,
                )
            )
            connection.execute(
                insert(memory_entries).values(
                    memory_id=memory_id,
                    task_id=task_id,
                    kind=kind,
                    subject_key=subject_key,
                    content_payload_ref=payload_ref,
                    content_hash=content_hash,
                    source_type=source_type,
                    source_ref=source_ref,
                    confidence_millis=confidence_millis,
                    sensitivity=sensitivity,
                    status="available",
                    supersedes_memory_id=supersedes_memory_id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    created_by=actor_id,
                    created_at=now,
                    expires_at=expires_at,
                    version=1,
                )
            )
            if supersedes_memory_id:
                # 纠正不删除旧正文，历史仍可审计；编译器只选择 available 版本。
                connection.execute(
                    update(memory_entries)
                    .where(memory_entries.c.memory_id == supersedes_memory_id)
                    .values(status="superseded", version=memory_entries.c.version + 1)
                )
            stored_event = self.task_store._append_event(
                connection,
                task_id=task_id,
                sequence=projection["last_event_sequence"] + 1,
                event_type="memory.recorded",
                actor_type="user",
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=memory_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=content_hash,
            )
            connection.execute(
                update(tasks).where(tasks.c.task_id == task_id).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=stored_event.envelope_hash,
                )
            )
            row = connection.execute(select(memory_entries).where(memory_entries.c.memory_id == memory_id)).mappings().one()
            return self._memory(connection, row)

    def delete_memory(
        self,
        task_id: str,
        memory_id: str,
        *,
        expected_version: int,
        idempotency_key: str,
        request_hash: str,
        actor_id: str,
        correlation_id: str,
    ) -> MemoryEntry:
        now = utc_now()
        with self.engine.begin() as connection:
            projection = self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(memory_entries).where(
                    and_(memory_entries.c.task_id == task_id, memory_entries.c.memory_id == memory_id)
                )
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("记忆不存在或不属于当前任务")
            if row["deletion_idempotency_key"] == idempotency_key:
                if row["deletion_request_hash"] != request_hash:
                    raise IdempotencyConflict("删除幂等键已绑定到不同请求")
                return replace(self._memory(connection, row), replayed=True)
            if row["status"] == "deleted":
                raise TaskStoreError("记忆已经删除")
            if row["version"] != expected_version:
                raise ProjectionVersionConflict(
                    f"记忆版本冲突: expected={expected_version}, stored={row['version']}"
                )

            connection.execute(
                update(task_payloads)
                .where(task_payloads.c.payload_ref == row["content_payload_ref"])
                .values(content=None, status="deleted", deleted_at=now)
            )
            # 擦除所有引用该记忆的派生上下文正文；上下文元数据作为墓碑保留。
            packages = connection.execute(
                select(context_packages.c.content_payload_ref, context_packages.c.memory_ids_json)
                .where(context_packages.c.task_id == task_id)
            ).mappings()
            derived_refs = []
            for package in packages:
                try:
                    used_ids = json.loads(package["memory_ids_json"])
                except json.JSONDecodeError:
                    used_ids = []
                if memory_id in used_ids:
                    derived_refs.append(package["content_payload_ref"])
            if derived_refs:
                connection.execute(
                    update(task_payloads)
                    .where(task_payloads.c.payload_ref.in_(derived_refs))
                    .values(content=None, status="deleted", deleted_at=now)
                )
                connection.execute(
                    update(context_packages)
                    .where(context_packages.c.content_payload_ref.in_(derived_refs))
                    .values(status="deleted", deleted_at=now)
                )
            connection.execute(
                update(memory_entries)
                .where(memory_entries.c.memory_id == memory_id)
                .values(
                    status="deleted",
                    deleted_at=now,
                    version=row["version"] + 1,
                    deletion_idempotency_key=idempotency_key,
                    deletion_request_hash=request_hash,
                )
            )
            stored_event = self.task_store._append_event(
                connection,
                task_id=task_id,
                sequence=projection["last_event_sequence"] + 1,
                event_type="memory.deleted",
                actor_type="user",
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=memory_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=row["content_hash"],
            )
            connection.execute(
                update(tasks).where(tasks.c.task_id == task_id).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=stored_event.envelope_hash,
                )
            )
            deleted = connection.execute(select(memory_entries).where(memory_entries.c.memory_id == memory_id)).mappings().one()
            return self._memory(connection, deleted)

    def save_context(
        self,
        task_id: str,
        *,
        task_version: int,
        anchor_version: int | None,
        compiler_version: str,
        purpose: str,
        max_chars: int,
        content: bytes,
        content_hash: str,
        memory_ids: list[str],
        source_manifest: list[dict],
        expires_at,
        idempotency_key: str,
        request_hash: str,
        actor_id: str,
        correlation_id: str,
    ) -> ContextPackage:
        now = utc_now()
        with self.engine.begin() as connection:
            require_live_context(connection, task_id)
            projection = self.task_store._projection_row(connection, task_id)
            replay = connection.execute(
                select(context_packages).where(
                    and_(context_packages.c.task_id == task_id, context_packages.c.idempotency_key == idempotency_key)
                )
            ).mappings().one_or_none()
            if replay is not None:
                if replay["request_hash"] != request_hash:
                    raise IdempotencyConflict("上下文幂等键已绑定到不同请求")
                return replace(self._context(connection, replay), replayed=True)
            if projection["version"] != task_version:
                raise ProjectionVersionConflict("编译期间任务版本已变化，请重新编译")

            context_id = new_uuid7()
            payload_ref = f"payload:{new_uuid7()}"
            connection.execute(
                insert(task_payloads).values(
                    payload_ref=payload_ref,
                    task_id=task_id,
                    content=content,
                    payload_hash=content_hash,
                    status="available",
                    sensitivity="private",
                    created_at=now,
                )
            )
            connection.execute(
                insert(context_packages).values(
                    context_id=context_id,
                    task_id=task_id,
                    task_version=task_version,
                    anchor_version=anchor_version,
                    compiler_version=compiler_version,
                    purpose=purpose,
                    max_chars=max_chars,
                    actual_chars=len(content.decode("utf-8")),
                    memory_ids_json=json.dumps(memory_ids, separators=(",", ":")),
                    source_manifest_json=json.dumps(source_manifest, ensure_ascii=False, separators=(",", ":")),
                    content_payload_ref=payload_ref,
                    content_hash=content_hash,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    created_by=actor_id,
                    created_at=now,
                    expires_at=expires_at,
                    status="available",
                )
            )
            for memory_id in memory_ids:
                connection.execute(
                    insert(memory_usage).values(
                        usage_id=new_uuid7(),
                        memory_id=memory_id,
                        task_id=task_id,
                        context_id=context_id,
                        purpose=purpose,
                        used_at=now,
                    )
                )
            stored_event = self.task_store._append_event(
                connection,
                task_id=task_id,
                sequence=projection["last_event_sequence"] + 1,
                event_type="context.compiled",
                actor_type="system",
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=context_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=content_hash,
            )
            connection.execute(
                update(tasks).where(tasks.c.task_id == task_id).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=stored_event.envelope_hash,
                )
            )
            row = connection.execute(select(context_packages).where(context_packages.c.context_id == context_id)).mappings().one()
            return self._context(connection, row)

    def delete_context(
        self,
        task_id: str,
        context_id: str,
        *,
        idempotency_key: str,
        request_hash: str,
        actor_id: str,
        correlation_id: str,
    ) -> ContextPackage:
        """擦除一个编译上下文正文，保留不含内容的来源和哈希墓碑。"""

        now = utc_now()
        with self.engine.begin() as connection:
            projection = self.task_store._projection_row(connection, task_id)
            row = connection.execute(
                select(context_packages).where(
                    and_(context_packages.c.task_id == task_id, context_packages.c.context_id == context_id)
                )
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("上下文包不存在或不属于当前任务")
            if row["deletion_idempotency_key"] == idempotency_key:
                if row["deletion_request_hash"] != request_hash:
                    raise IdempotencyConflict("上下文删除幂等键已绑定到不同请求")
                return replace(self._context(connection, row), replayed=True)
            if row["status"] == "deleted":
                raise TaskStoreError("上下文包已经删除")
            connection.execute(
                update(task_payloads)
                .where(task_payloads.c.payload_ref == row["content_payload_ref"])
                .values(content=None, status="deleted", deleted_at=now)
            )
            connection.execute(
                update(context_packages)
                .where(context_packages.c.context_id == context_id)
                .values(
                    status="deleted", deleted_at=now,
                    deletion_idempotency_key=idempotency_key,
                    deletion_request_hash=request_hash,
                )
            )
            stored_event = self.task_store._append_event(
                connection, task_id=task_id,
                sequence=projection["last_event_sequence"] + 1,
                event_type="context.deleted", actor_type="user", actor_id=actor_id,
                correlation_id=correlation_id, causation_id=context_id,
                previous_hash=projection["last_event_hash"], payload_hash=row["content_hash"],
            )
            connection.execute(
                update(tasks).where(tasks.c.task_id == task_id).values(
                    last_event_sequence=projection["last_event_sequence"] + 1,
                    last_event_hash=stored_event.envelope_hash,
                )
            )
            deleted = connection.execute(
                select(context_packages).where(context_packages.c.context_id == context_id)
            ).mappings().one()
            return self._context(connection, deleted)

    @staticmethod
    def _memory(connection, row) -> MemoryEntry:
        payload = connection.execute(
            select(task_payloads.c.content, task_payloads.c.status).where(
                task_payloads.c.payload_ref == row["content_payload_ref"]
            )
        ).mappings().one_or_none()
        expires_at = _utc(row["expires_at"])
        expired = expires_at is not None and expires_at <= utc_now()
        available = bool(payload and payload["status"] == "available" and payload["content"] is not None)
        status = "expired" if row["status"] == "available" and expired else row["status"]
        content = payload["content"].decode("utf-8") if available and not expired else None
        usage = connection.execute(
            select(func.count(memory_usage.c.usage_id), func.max(memory_usage.c.used_at)).where(
                memory_usage.c.memory_id == row["memory_id"]
            )
        ).one()
        return MemoryEntry(
            memory_id=row["memory_id"], task_id=row["task_id"], kind=row["kind"],
            subject_key=row["subject_key"],
            content=content, content_hash=row["content_hash"], source_type=row["source_type"],
            source_ref=row["source_ref"], confidence=row["confidence_millis"] / 1000,
            sensitivity=row["sensitivity"], status=status,
            supersedes_memory_id=row["supersedes_memory_id"], created_by=row["created_by"],
            created_at=_utc(row["created_at"]), expires_at=expires_at,
            deleted_at=_utc(row["deleted_at"]), version=row["version"],
            usage_count=int(usage[0] or 0), last_used_at=_utc(usage[1]),
        )

    @staticmethod
    def _context(connection, row) -> ContextPackage:
        payload = connection.execute(
            select(task_payloads.c.content, task_payloads.c.status).where(
                task_payloads.c.payload_ref == row["content_payload_ref"]
            )
        ).mappings().one_or_none()
        expires_at = _utc(row["expires_at"])
        expired = expires_at <= utc_now()
        available = bool(
            row["status"] == "available" and not expired
            and payload and payload["status"] == "available" and payload["content"] is not None
        )
        status = "expired" if row["status"] == "available" and expired else row["status"]
        return ContextPackage(
            context_id=row["context_id"], task_id=row["task_id"], task_version=row["task_version"],
            anchor_version=row["anchor_version"], compiler_version=row["compiler_version"],
            purpose=row["purpose"], max_chars=row["max_chars"], actual_chars=row["actual_chars"],
            memory_ids=tuple(json.loads(row["memory_ids_json"])),
            source_manifest=tuple(json.loads(row["source_manifest_json"])),
            content=payload["content"].decode("utf-8") if available else None,
            content_hash=row["content_hash"], created_by=row["created_by"],
            created_at=_utc(row["created_at"]), expires_at=expires_at,
            deleted_at=_utc(row["deleted_at"]), status=status, available=available,
        )
