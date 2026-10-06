"""逐文件操作日志和崩溃恢复投影。

表中不保存原始路径，只保存路径哈希与文件指纹。Worker 必须持有当前有效租约
才能写入；每次变化还会追加任务事件，避免当前投影覆盖历史事实。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, insert, select, update
from sqlalchemy.engine import RowMapping

from domain.execution_queue import ExecutionJobStatus
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.execution_queue_store import ExecutionQueueStore, _job_from_row
from infrastructure.task_event_store import TaskStoreError
from infrastructure.task_kernel_schema import file_operation_journal, tasks


@dataclass(frozen=True, slots=True)
class FileOperationRecord:
    operation_id: str
    job_id: str
    task_id: str
    tool_call_id: str
    ordinal: int
    source_path_hash: str
    destination_path_hash: str
    source_size: int
    source_mtime_ns: str
    created_parent_count: int
    status: str
    error_code: str | None
    prepared_at: datetime
    moved_at: datetime | None
    rolled_back_at: datetime | None
    version: int


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _record(row: RowMapping) -> FileOperationRecord:
    return FileOperationRecord(
        operation_id=row["operation_id"],
        job_id=row["job_id"],
        task_id=row["task_id"],
        tool_call_id=row["tool_call_id"],
        ordinal=row["ordinal"],
        source_path_hash=row["source_path_hash"],
        destination_path_hash=row["destination_path_hash"],
        source_size=row["source_size"],
        source_mtime_ns=row["source_mtime_ns"],
        created_parent_count=row["created_parent_count"],
        status=row["status"],
        error_code=row["error_code"],
        prepared_at=_utc(row["prepared_at"]),
        moved_at=_utc(row["moved_at"]),
        rolled_back_at=_utc(row["rolled_back_at"]),
        version=row["version"],
    )


class FileOperationJournalStore:
    """维护逐文件状态，并把每次状态变化连接到任务事件哈希链。"""

    _TRANSITIONS = {
        "prepared": {"moved", "rolled_back", "needs_attention"},
        "moved": {"rolled_back", "rollback_failed", "needs_attention"},
        "rollback_failed": {"rolled_back", "needs_attention"},
        "needs_attention": set(),
        "rolled_back": set(),
    }

    def __init__(self, queue_store: ExecutionQueueStore) -> None:
        self.queue_store = queue_store
        self.task_store = queue_store.task_store
        self.engine = queue_store.engine

    def list_for_tool_call(self, tool_call_id: str) -> list[FileOperationRecord]:
        """供独立 Verifier 读取非敏感操作投影。"""

        with self.engine.connect() as connection:
            rows = connection.execute(
                select(file_operation_journal)
                .where(file_operation_journal.c.tool_call_id == tool_call_id)
                .order_by(file_operation_journal.c.ordinal)
            ).mappings()
            return [_record(row) for row in rows]

    def list_with_lease(
        self, job_id: str, worker_id: str, lease_token: str
    ) -> list[FileOperationRecord]:
        with self.engine.connect() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, utc_now())
            rows = connection.execute(
                select(file_operation_journal)
                .where(file_operation_journal.c.job_id == job_id)
                .order_by(file_operation_journal.c.ordinal)
            ).mappings()
            return [_record(row) for row in rows]

    def prepare(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        ordinal: int,
        source_path_hash: str,
        destination_path_hash: str,
        source_size: int,
        source_mtime_ns: str,
        created_parent_count: int,
    ) -> FileOperationRecord:
        now = utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, now)
            if job.status is not ExecutionJobStatus.LEASED:
                raise TaskStoreError("job is not leased")
            existing = connection.execute(
                select(file_operation_journal).where(
                    and_(
                        file_operation_journal.c.job_id == job_id,
                        file_operation_journal.c.ordinal == ordinal,
                    )
                )
            ).mappings().one_or_none()
            if existing is not None:
                record = _record(existing)
                if (
                    record.source_path_hash != source_path_hash
                    or record.destination_path_hash != destination_path_hash
                    or record.source_size != source_size
                    or record.source_mtime_ns != source_mtime_ns
                ):
                    raise TaskStoreError("operation journal binding mismatch")
                return record
            values = {
                "operation_id": new_uuid7(),
                "job_id": job_id,
                "task_id": job.task_id,
                "tool_call_id": job.tool_call_id,
                "ordinal": ordinal,
                "source_path_hash": source_path_hash,
                "destination_path_hash": destination_path_hash,
                "source_size": source_size,
                "source_mtime_ns": source_mtime_ns,
                "created_parent_count": created_parent_count,
                "status": "prepared",
                "prepared_at": now,
                "version": 1,
            }
            connection.execute(insert(file_operation_journal).values(**values))
            self._append_event(
                connection,
                job.task_id,
                "file_operation.prepared",
                worker_id,
                {
                    "operation_id": values["operation_id"],
                    "ordinal": ordinal,
                    "source_path_hash": source_path_hash,
                    "destination_path_hash": destination_path_hash,
                    "source_size": source_size,
                    "source_mtime_ns": source_mtime_ns,
                    "created_parent_count": created_parent_count,
                    "status": "prepared",
                },
            )
            row = connection.execute(
                select(file_operation_journal).where(
                    file_operation_journal.c.operation_id == values["operation_id"]
                )
            ).mappings().one()
            return _record(row)

    def transition(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        ordinal: int,
        target: str,
        error_code: str | None = None,
    ) -> FileOperationRecord:
        now = utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, now)
            row = connection.execute(
                select(file_operation_journal).where(
                    and_(
                        file_operation_journal.c.job_id == job_id,
                        file_operation_journal.c.ordinal == ordinal,
                    )
                )
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("operation journal entry not found")
            current = _record(row)
            if current.status == target:
                return current
            if target not in self._TRANSITIONS.get(current.status, set()):
                raise TaskStoreError("invalid file operation transition")
            values = {
                "status": target,
                "error_code": error_code,
                "version": current.version + 1,
            }
            if target == "moved":
                values["moved_at"] = now
            if target in {"rolled_back", "rollback_failed"}:
                values["rolled_back_at"] = now
            connection.execute(
                update(file_operation_journal)
                .where(
                    and_(
                        file_operation_journal.c.operation_id == current.operation_id,
                        file_operation_journal.c.version == current.version,
                    )
                )
                .values(**values)
            )
            event_values = {
                "operation_id": current.operation_id,
                "ordinal": ordinal,
                "status": target,
                "error_code": error_code,
            }
            self._append_event(
                connection, job.task_id, f"file_operation.{target}", worker_id, event_values
            )
            updated = connection.execute(
                select(file_operation_journal).where(
                    file_operation_journal.c.operation_id == current.operation_id
                )
            ).mappings().one()
            return _record(updated)

    def _append_event(
        self, connection, task_id: str, event_type: str, worker_id: str, metadata: dict
    ) -> None:
        projection = self.task_store._projection_row(connection, task_id)
        payload = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        stored = self.task_store._append_event(
            connection,
            task_id=task_id,
            sequence=projection["last_event_sequence"] + 1,
            event_type=event_type,
            actor_type="worker",
            actor_id=worker_id,
            correlation_id=new_uuid7(),
            causation_id=metadata.get("operation_id"),
            previous_hash=projection["last_event_hash"],
            payload_hash=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        )
        connection.execute(
            update(tasks)
            .where(tasks.c.task_id == task_id)
            .values(
                last_event_sequence=projection["last_event_sequence"] + 1,
                last_event_hash=stored.envelope_hash,
            )
        )
