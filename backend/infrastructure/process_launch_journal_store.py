"""进程启动事实日志和崩溃恢复投影。

Worker 只有持有当前租约时才能写入。表内不保存完整可执行路径和参数，只保存
哈希、启动前 PID 快照以及操作系统返回的 PID/创建时间；状态变化同时进入任务
事件哈希链。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import insert, select, update
from sqlalchemy.engine import RowMapping

from domain.execution_queue import ExecutionJobStatus
from domain.task_kernel import new_uuid7, utc_now
from infrastructure.execution_queue_store import ExecutionQueueStore, _job_from_row
from infrastructure.task_event_store import TaskStoreError
from infrastructure.task_kernel_schema import process_launch_journal, tasks


@dataclass(frozen=True, slots=True)
class ProcessLaunchRecord:
    launch_id: str
    job_id: str
    task_id: str
    tool_call_id: str
    application_id: str
    executable_path_hash: str
    executable_sha256: str
    arguments_hash: str
    baseline_pids: tuple[int, ...]
    status: str
    pid: int | None
    process_create_time: str | None
    error_code: str | None
    prepared_at: datetime
    started_at: datetime | None
    version: int


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _record(row: RowMapping) -> ProcessLaunchRecord:
    return ProcessLaunchRecord(
        launch_id=row["launch_id"],
        job_id=row["job_id"],
        task_id=row["task_id"],
        tool_call_id=row["tool_call_id"],
        application_id=row["application_id"],
        executable_path_hash=row["executable_path_hash"],
        executable_sha256=row["executable_sha256"],
        arguments_hash=row["arguments_hash"],
        baseline_pids=tuple(json.loads(row["baseline_pids_json"])),
        status=row["status"],
        pid=row["pid"],
        process_create_time=row["process_create_time"],
        error_code=row["error_code"],
        prepared_at=_utc(row["prepared_at"]),
        started_at=_utc(row["started_at"]),
        version=row["version"],
    )


class ProcessLaunchJournalStore:
    """维护一次启动的精确状态，并阻止不同信封复用同一日志。"""

    _TRANSITIONS = {
        "prepared": {"started", "start_failed", "needs_attention"},
        "started": {"needs_attention"},
        "start_failed": set(),
        "needs_attention": set(),
    }

    def __init__(self, queue_store: ExecutionQueueStore) -> None:
        self.queue_store = queue_store
        self.task_store = queue_store.task_store
        self.engine = queue_store.engine

    def get_for_tool_call(self, tool_call_id: str) -> ProcessLaunchRecord | None:
        """供独立 Verifier 读取启动身份投影。"""

        with self.engine.connect() as connection:
            row = connection.execute(
                select(process_launch_journal).where(
                    process_launch_journal.c.tool_call_id == tool_call_id
                )
            ).mappings().one_or_none()
            return _record(row) if row is not None else None

    def get_with_lease(
        self, job_id: str, worker_id: str, lease_token: str
    ) -> ProcessLaunchRecord | None:
        with self.engine.connect() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, utc_now())
            row = connection.execute(
                select(process_launch_journal).where(process_launch_journal.c.job_id == job_id)
            ).mappings().one_or_none()
            return _record(row) if row is not None else None

    def prepare(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        application_id: str,
        executable_path_hash: str,
        executable_sha256: str,
        arguments_hash: str,
        baseline_pids: tuple[int, ...],
    ) -> ProcessLaunchRecord:
        now = utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, now)
            if job.status is not ExecutionJobStatus.LEASED:
                raise TaskStoreError("job is not leased")
            row = connection.execute(
                select(process_launch_journal).where(process_launch_journal.c.job_id == job_id)
            ).mappings().one_or_none()
            if row is not None:
                current = _record(row)
                if (
                    current.application_id != application_id
                    or current.executable_path_hash != executable_path_hash
                    or current.executable_sha256 != executable_sha256
                    or current.arguments_hash != arguments_hash
                    or current.baseline_pids != baseline_pids
                ):
                    raise TaskStoreError("process launch journal binding mismatch")
                return current
            values = {
                "launch_id": new_uuid7(),
                "job_id": job_id,
                "task_id": job.task_id,
                "tool_call_id": job.tool_call_id,
                "application_id": application_id,
                "executable_path_hash": executable_path_hash,
                "executable_sha256": executable_sha256,
                "arguments_hash": arguments_hash,
                "baseline_pids_json": json.dumps(list(baseline_pids), separators=(",", ":")),
                "status": "prepared",
                "prepared_at": now,
                "version": 1,
            }
            connection.execute(insert(process_launch_journal).values(**values))
            self._append_event(connection, job.task_id, "process_launch.prepared", worker_id, {
                "launch_id": values["launch_id"],
                "application_id": application_id,
                "executable_path_hash": executable_path_hash,
                "executable_sha256": executable_sha256,
                "arguments_hash": arguments_hash,
                "baseline_pids": list(baseline_pids),
                "status": "prepared",
            })
            created = connection.execute(
                select(process_launch_journal).where(
                    process_launch_journal.c.launch_id == values["launch_id"]
                )
            ).mappings().one()
            return _record(created)

    def transition(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        target: str,
        pid: int | None = None,
        process_create_time: str | None = None,
        error_code: str | None = None,
    ) -> ProcessLaunchRecord:
        now = utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self.queue_store._job_row(connection, job_id))
            self.queue_store._validate_lease(job, worker_id, lease_token, now)
            row = connection.execute(
                select(process_launch_journal).where(process_launch_journal.c.job_id == job_id)
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("process launch journal entry not found")
            current = _record(row)
            if current.status == target:
                if target == "started" and (
                    current.pid != pid or current.process_create_time != process_create_time
                ):
                    raise TaskStoreError("started process identity mismatch")
                return current
            if target not in self._TRANSITIONS.get(current.status, set()):
                raise TaskStoreError("invalid process launch transition")
            if target == "started" and (pid is None or process_create_time is None):
                raise TaskStoreError("started process identity is required")
            values = {
                "status": target,
                "error_code": error_code,
                "version": current.version + 1,
            }
            if target == "started":
                values.update(pid=pid, process_create_time=process_create_time, started_at=now)
            connection.execute(
                update(process_launch_journal)
                .where(
                    (process_launch_journal.c.launch_id == current.launch_id)
                    & (process_launch_journal.c.version == current.version)
                )
                .values(**values)
            )
            self._append_event(connection, job.task_id, f"process_launch.{target}", worker_id, {
                "launch_id": current.launch_id,
                "application_id": current.application_id,
                "status": target,
                "pid": pid,
                "process_create_time": process_create_time,
                "error_code": error_code,
            })
            updated = connection.execute(
                select(process_launch_journal).where(
                    process_launch_journal.c.launch_id == current.launch_id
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
            causation_id=metadata.get("launch_id"),
            previous_hash=projection["last_event_hash"],
            payload_hash=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        )
        connection.execute(
            update(tasks).where(tasks.c.task_id == task_id).values(
                last_event_sequence=projection["last_event_sequence"] + 1,
                last_event_hash=stored.envelope_hash,
            )
        )
