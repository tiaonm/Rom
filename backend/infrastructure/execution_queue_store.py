"""持久化 Worker 队列与租约事务。

队列只调度已授权 ToolCall。领取、心跳、完成、失败和过期恢复都会推进
任务事件哈希链；本模块本身不执行任何文件、进程或网络副作用。
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, insert, select, update, exists
from sqlalchemy.engine import Connection, RowMapping

from domain.execution_queue import ExecutionJob, ExecutionJobStatus
from domain.task_kernel import (
    StepStatus,
    Task,
    TaskStatus,
    ToolCallStatus,
    new_uuid7,
    transition_step,
    transition_task,
    transition_tool_call,
    utc_now,
)
from infrastructure.task_event_store import (
    ProjectionVersionConflict,
    StoredTaskEvent,
    TaskEventStore,
    TaskStoreError,
    _step_from_row,
    _task_from_row,
    _tool_call_from_row,
)
from infrastructure.task_kernel_schema import execution_jobs, steps, task_payloads, tasks, tool_calls, orchestration_specs


@dataclass(frozen=True, slots=True)
class ExecutionQueueCommit:
    """一次队列事务完成后的全部当前投影。"""

    job: ExecutionJob
    task: Task
    step: object
    tool_call: object
    event: StoredTaskEvent
    replayed: bool = False
    lease_token: Optional[str] = None


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite 可能移除时区对象，恢复时统一补成 UTC。"""

    if value is None:
        return None
    if value.tzinfo is None:
        from datetime import timezone

        return value.replace(tzinfo=timezone.utc)
    return value


def _job_from_row(row: RowMapping) -> ExecutionJob:
    return ExecutionJob(
        job_id=row["job_id"],
        task_id=row["task_id"],
        step_id=row["step_id"],
        tool_call_id=row["tool_call_id"],
        worker_profile=row["worker_profile"],
        status=ExecutionJobStatus(row["status"]),
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        available_at=_utc(row["available_at"]),
        version=row["version"],
        created_at=_utc(row["created_at"]),
        updated_at=_utc(row["updated_at"]),
        leased_at=_utc(row["leased_at"]),
        lease_expires_at=_utc(row["lease_expires_at"]),
        lease_token_hash=row["lease_token_hash"],
        worker_id=row["worker_id"],
        last_error_code=row["last_error_code"],
    )


class ExecutionQueueStore:
    """在 TaskEventStore 的同一数据库事务中维护 Worker 队列。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def enqueue(
        self,
        tool_call_id: str,
        *,
        expected_task_version: int,
        expected_step_version: int,
        expected_tool_call_version: int,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> ExecutionQueueCommit:
        """把已授权调用放入队列，但不提前标记 Step 为 RUNNING。"""

        scope = f"execution_job.enqueue:{tool_call_id}"
        now = utc_now()
        with self.engine.begin() as connection:
            replay = self.task_store._idempotent_replay(
                connection, scope, idempotency_key, request_hash
            )
            if replay is not None:
                job = _job_from_row(self._job_row(connection, replay.event.event.causation_id or ""))
                return self._commit_from_rows(connection, job, replay.event, replay.task, True)

            tool_row = self.task_store._tool_call_row(connection, tool_call_id)
            step_row = self.task_store._step_row(connection, tool_row["step_id"])
            task_row = self.task_store._projection_row(connection, tool_row["task_id"])
            tool = _tool_call_from_row(tool_row)
            step = _step_from_row(step_row)
            task = _task_from_row(task_row)
            if task.version != expected_task_version:
                raise ProjectionVersionConflict("task version conflict during enqueue")
            if step.version != expected_step_version or step.status is not StepStatus.READY:
                raise ProjectionVersionConflict("READY step version conflict during enqueue")
            if (
                tool.version != expected_tool_call_version
                or tool.status is not ToolCallStatus.AUTHORIZED
            ):
                raise ProjectionVersionConflict("AUTHORIZED tool call version conflict during enqueue")

            job = ExecutionJob(
                job_id=new_uuid7(),
                task_id=task.task_id,
                step_id=step.step_id,
                tool_call_id=tool.tool_call_id,
                worker_profile=tool.worker_profile,
                status=ExecutionJobStatus.QUEUED,
                attempt=0,
                max_attempts=step.max_attempts,
                available_at=now,
                version=1,
                created_at=now,
                updated_at=now,
            )
            connection.execute(insert(execution_jobs).values(**self._job_values(job)))
            stored = self._append_event(
                connection, task_row, "execution_job.queued", job.job_id, "user", actor_id, correlation_id
            )
            self.task_store._save_idempotency(
                connection, scope, idempotency_key, request_hash, task, stored
            )
            return ExecutionQueueCommit(job, task, step, tool, stored)

    def lease_next(
        self,
        worker_profile: str,
        worker_id: str,
        *,
        lease_seconds: int = 30,
        now: Optional[datetime] = None,
        orchestrated_only: bool = False,
    ) -> Optional[ExecutionQueueCommit]:
        """原子领取最早可用任务，并把 ToolCall/Step 推进到 RUNNING。"""

        timestamp = now or utc_now()
        with self.engine.begin() as connection:
            job_row = connection.execute(
                select(execution_jobs)
                .join(tasks, tasks.c.task_id == execution_jobs.c.task_id)
                .where(
                    and_(
                        execution_jobs.c.status == ExecutionJobStatus.QUEUED.value,
                        execution_jobs.c.worker_profile == worker_profile,
                        execution_jobs.c.available_at <= timestamp,
                        # 托管 Worker 只接管已确认的 V2 编排，旧版独立队列维持原流程。
                        (exists(select(orchestration_specs.c.task_id).where(
                            orchestration_specs.c.task_id == execution_jobs.c.task_id
                        )) if orchestrated_only else True),
                        # 即使下一轮后台扫描尚未开始，也不领取预算已到期的工作。
                        ~exists(select(orchestration_specs.c.task_id).where(
                            orchestration_specs.c.task_id == execution_jobs.c.task_id,
                            orchestration_specs.c.deadline_at <= timestamp,
                        )),
                        # 终态任务遗留的排队记录只保留审计，不得阻塞后续可运行任务。
                        tasks.c.status.in_([
                            TaskStatus.PLANNING.value,
                            TaskStatus.RUNNING.value,
                        ]),
                    )
                )
                .order_by(execution_jobs.c.available_at, execution_jobs.c.job_id)
                .limit(1)
            ).mappings().one_or_none()
            if job_row is None:
                return None
            job = _job_from_row(job_row)
            task_row = self.task_store._projection_row(connection, job.task_id)
            step_row = self.task_store._step_row(connection, job.step_id)
            tool_row = self.task_store._tool_call_row(connection, job.tool_call_id)
            task = _task_from_row(task_row)
            step = transition_step(
                _step_from_row(step_row), StepStatus.RUNNING, expected_version=step_row["version"]
            )
            tool = transition_tool_call(
                _tool_call_from_row(tool_row),
                ToolCallStatus.RUNNING,
                expected_version=tool_row["version"],
                now=timestamp,
            )
            next_task = task
            if task.status is TaskStatus.PLANNING:
                next_task = transition_task(
                    task, TaskStatus.RUNNING, expected_version=task.version, now=timestamp
                )
            elif task.status is not TaskStatus.RUNNING:
                raise TaskStoreError("task is not dispatchable")

            lease_token = secrets.token_urlsafe(32)
            leased = replace(
                job,
                status=ExecutionJobStatus.LEASED,
                attempt=job.attempt + 1,
                leased_at=timestamp,
                lease_expires_at=timestamp + timedelta(seconds=lease_seconds),
                lease_token_hash=hashlib.sha256(lease_token.encode("utf-8")).hexdigest(),
                worker_id=worker_id,
                version=job.version + 1,
                updated_at=timestamp,
            )
            result = connection.execute(
                update(execution_jobs)
                .where(
                    and_(
                        execution_jobs.c.job_id == job.job_id,
                        execution_jobs.c.status == ExecutionJobStatus.QUEUED.value,
                        execution_jobs.c.version == job.version,
                    )
                )
                .values(**self._job_values(leased, include_identity=False))
            )
            if result.rowcount != 1:
                raise ProjectionVersionConflict("job was leased concurrently")
            self._update_step_tool(connection, step, step_row["version"], tool, tool_row["version"])
            stored = self._append_event(
                connection,
                task_row,
                "execution_job.leased",
                job.job_id,
                "worker",
                worker_id,
                new_uuid7(),
                next_task=next_task,
            )
            return ExecutionQueueCommit(leased, next_task, step, tool, stored, lease_token=lease_token)

    def heartbeat(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        extend_seconds: int = 30,
        now: Optional[datetime] = None,
    ) -> ExecutionQueueCommit:
        """续租运行中的任务；过期租约不能靠迟到心跳复活。"""

        timestamp = now or utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self._job_row(connection, job_id))
            self._validate_lease(job, worker_id, lease_token, timestamp)
            updated = replace(
                job,
                lease_expires_at=timestamp + timedelta(seconds=extend_seconds),
                version=job.version + 1,
                updated_at=timestamp,
            )
            self._update_job(connection, updated, job.version)
            task_row = self.task_store._projection_row(connection, job.task_id)
            stored = self._append_event(
                connection, task_row, "execution_job.heartbeat", job_id, "worker", worker_id, new_uuid7()
            )
            return self._commit_from_rows(connection, updated, stored, _task_from_row(task_row))

    def settle(
        self,
        job_id: str,
        worker_id: str,
        lease_token: Optional[str],
        *,
        succeeded: bool,
        error_code: Optional[str] = None,
        output_payload: Optional[bytes] = None,
        now: Optional[datetime] = None,
        system_recovery: bool = False,
    ) -> ExecutionQueueCommit:
        """完成、失败或回收租约；成功只进入 VERIFYING，不直接宣告业务成功。"""

        timestamp = now or utc_now()
        with self.engine.begin() as connection:
            job = _job_from_row(self._job_row(connection, job_id))
            if job.status in {ExecutionJobStatus.COMPLETED, ExecutionJobStatus.FAILED}:
                task_row = self.task_store._projection_row(connection, job.task_id)
                # 重复完成调用直接返回终态，不追加第二条事件。
                dummy_events = self.task_store.list_events(job.task_id)
                return self._commit_from_rows(
                    connection, job, dummy_events[-1], _task_from_row(task_row), True
                )
            if system_recovery:
                if job.status is not ExecutionJobStatus.LEASED or job.lease_expires_at is None or timestamp < job.lease_expires_at:
                    raise TaskStoreError("job lease is not expired")
            else:
                self._validate_lease(job, worker_id, lease_token or "", timestamp)

            task_row = self.task_store._projection_row(connection, job.task_id)
            step_row = self.task_store._step_row(connection, job.step_id)
            tool_row = self.task_store._tool_call_row(connection, job.tool_call_id)
            task = _task_from_row(task_row)
            current_step = _step_from_row(step_row)
            current_tool = _tool_call_from_row(tool_row)
            terminal_task = task.status in {
                TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT,
            }
            # 已回滚或需要人工处理的副作用不能自动重试，避免重复执行。
            # 政策拒绝是确定性的边界，不应耗尽重试次数或换入口继续尝试。
            non_retryable = error_code == 'POLICY_DENIED' or (error_code or "").startswith(("NO_RETRY_", "NEEDS_ATTENTION_"))
            retry = not terminal_task and not succeeded and not non_retryable and job.attempt < job.max_attempts
            if succeeded:
                if output_payload is None or len(output_payload) > 256 * 1024:
                    raise TaskStoreError("successful execution needs a bounded output payload")
                output_ref = f"payload:{new_uuid7()}"
                output_hash = hashlib.sha256(output_payload).hexdigest()
                connection.execute(
                    insert(task_payloads).values(
                        payload_ref=output_ref,
                        task_id=job.task_id,
                        content=output_payload,
                        payload_hash=output_hash,
                        status="available",
                        sensitivity="private",
                        created_at=timestamp,
                    )
                )
                next_job = replace(
                    job,
                    status=ExecutionJobStatus.COMPLETED,
                    lease_expires_at=None,
                    version=job.version + 1,
                    updated_at=timestamp,
                )
                step = transition_step(
                    current_step, StepStatus.VERIFYING, expected_version=current_step.version
                )
                tool = transition_tool_call(
                    current_tool,
                    ToolCallStatus.SUCCEEDED,
                    expected_version=current_tool.version,
                    now=timestamp,
                )
                tool = replace(tool, output_payload_ref=output_ref)
                next_task = task if terminal_task else transition_task(
                    task, TaskStatus.VERIFYING, expected_version=task.version, now=timestamp
                )
                # 迟到的完成回报保留证据，但不能复活已经结束的任务。
                event_type = "execution_job.late_completed" if terminal_task else "execution_job.completed"
            elif retry:
                next_job = replace(
                    job,
                    status=ExecutionJobStatus.QUEUED,
                    available_at=timestamp + timedelta(seconds=min(30, 2 ** job.attempt)),
                    leased_at=None,
                    lease_expires_at=None,
                    lease_token_hash=None,
                    worker_id=None,
                    last_error_code=(error_code or "worker_failed")[:96],
                    version=job.version + 1,
                    updated_at=timestamp,
                )
                step = transition_step(
                    current_step, StepStatus.READY, expected_version=current_step.version
                )
                tool = transition_tool_call(
                    current_tool,
                    ToolCallStatus.AUTHORIZED,
                    expected_version=current_tool.version,
                    now=timestamp,
                )
                next_task = task
                event_type = "execution_job.requeued"
            else:
                next_job = replace(
                    job,
                    status=ExecutionJobStatus.FAILED,
                    lease_expires_at=None,
                    last_error_code=(error_code or "worker_failed")[:96],
                    version=job.version + 1,
                    updated_at=timestamp,
                )
                step = transition_step(
                    current_step, StepStatus.FAILED, expected_version=current_step.version
                )
                tool = transition_tool_call(
                    current_tool,
                    ToolCallStatus.FAILED,
                    expected_version=current_tool.version,
                    now=timestamp,
                )
                # 队列记录与用户查询的 ToolCall/Task 投影必须保留同一个失败原因。
                tool = replace(tool, error_code=next_job.last_error_code)
                next_task = task if terminal_task else transition_task(
                    task, TaskStatus.FAILED, expected_version=task.version, now=timestamp
                )
                if not terminal_task:
                    next_task = replace(next_task, failure_reason=next_job.last_error_code)
                event_type = "execution_job.failed"

            self._update_job(connection, next_job, job.version)
            self._update_step_tool(connection, step, step_row["version"], tool, tool_row["version"])
            stored = self._append_event(
                connection,
                task_row,
                event_type,
                job.job_id,
                "system" if system_recovery else "worker",
                "lease-recovery" if system_recovery else worker_id,
                new_uuid7(),
                next_task=next_task,
                payload_hash=output_hash if succeeded else None,
                payload_ref=output_ref if succeeded else None,
            )
            return ExecutionQueueCommit(next_job, next_task, step, tool, stored)

    def recover_expired(self, *, now: Optional[datetime] = None) -> list[ExecutionQueueCommit]:
        """扫描过期租约并按剩余尝试次数重排队或终止。"""

        timestamp = now or utc_now()
        with self.engine.connect() as connection:
            job_ids = list(
                connection.execute(
                    select(execution_jobs.c.job_id).where(
                        and_(
                            execution_jobs.c.status == ExecutionJobStatus.LEASED.value,
                            execution_jobs.c.lease_expires_at <= timestamp,
                        )
                    )
                ).scalars()
            )
        results = []
        for job_id in job_ids:
            results.append(
                self.settle(
                    job_id,
                    "lease-recovery",
                    None,
                    succeeded=False,
                    error_code="lease_expired",
                    now=timestamp,
                    system_recovery=True,
                )
            )
        return results

    def get_job(self, job_id: str) -> ExecutionJob:
        with self.engine.connect() as connection:
            return _job_from_row(self._job_row(connection, job_id))

    def list_jobs(self, task_id: str) -> list[ExecutionJob]:
        with self.engine.connect() as connection:
            self.task_store._projection_row(connection, task_id)
            rows = connection.execute(
                select(execution_jobs)
                .where(execution_jobs.c.task_id == task_id)
                .order_by(execution_jobs.c.created_at)
            ).mappings()
            return [_job_from_row(row) for row in rows]

    @staticmethod
    def _job_row(connection: Connection, job_id: str) -> RowMapping:
        row = connection.execute(
            select(execution_jobs).where(execution_jobs.c.job_id == job_id)
        ).mappings().one_or_none()
        if row is None:
            raise TaskStoreError("execution job not found")
        return row

    @staticmethod
    def _job_values(job: ExecutionJob, *, include_identity: bool = True) -> dict:
        values = {
            "task_id": job.task_id,
            "step_id": job.step_id,
            "tool_call_id": job.tool_call_id,
            "worker_profile": job.worker_profile,
            "status": job.status.value,
            "attempt": job.attempt,
            "max_attempts": job.max_attempts,
            "available_at": job.available_at,
            "leased_at": job.leased_at,
            "lease_expires_at": job.lease_expires_at,
            "lease_token_hash": job.lease_token_hash,
            "worker_id": job.worker_id,
            "last_error_code": job.last_error_code,
            "version": job.version,
            "created_at": job.created_at,
            "updated_at": job.updated_at,
        }
        if include_identity:
            values["job_id"] = job.job_id
        return values

    def _update_job(self, connection: Connection, job: ExecutionJob, expected_version: int) -> None:
        result = connection.execute(
            update(execution_jobs)
            .where(
                and_(
                    execution_jobs.c.job_id == job.job_id,
                    execution_jobs.c.version == expected_version,
                )
            )
            .values(**self._job_values(job, include_identity=False))
        )
        if result.rowcount != 1:
            raise ProjectionVersionConflict("execution job version conflict")

    def _update_step_tool(self, connection, step, expected_step_version, tool, expected_tool_version) -> None:
        step_result = connection.execute(
            update(steps)
            .where(and_(steps.c.step_id == step.step_id, steps.c.version == expected_step_version))
            .values(**self.task_store._step_values(step, include_identity=False))
        )
        tool_result = connection.execute(
            update(tool_calls)
            .where(
                and_(
                    tool_calls.c.tool_call_id == tool.tool_call_id,
                    tool_calls.c.version == expected_tool_version,
                )
            )
            .values(**self.task_store._tool_call_values(tool, include_identity=False))
        )
        if step_result.rowcount != 1 or tool_result.rowcount != 1:
            raise ProjectionVersionConflict("execution projections changed concurrently")

    @staticmethod
    def _validate_lease(job: ExecutionJob, worker_id: str, lease_token: str, now: datetime) -> None:
        token_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        if job.status is not ExecutionJobStatus.LEASED:
            raise TaskStoreError("execution job is not leased")
        if job.worker_id != worker_id or not job.lease_token_hash or not secrets.compare_digest(job.lease_token_hash, token_hash):
            raise TaskStoreError("worker lease token mismatch")
        if job.lease_expires_at is None or now >= job.lease_expires_at:
            raise TaskStoreError("worker lease has expired")

    def _append_event(
        self,
        connection: Connection,
        task_row: RowMapping,
        event_type: str,
        causation_id: str,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        *,
        next_task: Optional[Task] = None,
        payload_hash: Optional[str] = None,
        payload_ref: Optional[str] = None,
    ) -> StoredTaskEvent:
        sequence = task_row["last_event_sequence"] + 1
        stored = self.task_store._append_event(
            connection,
            task_id=task_row["task_id"],
            sequence=sequence,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            previous_hash=task_row["last_event_hash"],
            payload_hash=payload_hash,
            payload_ref=payload_ref,
        )
        values = {"last_event_sequence": sequence, "last_event_hash": stored.envelope_hash}
        expected_version = task_row["version"]
        if next_task is not None and next_task.version == expected_version + 1:
            values.update(
                status=next_task.status.value,
                version=next_task.version,
                updated_at=next_task.updated_at,
                failure_reason=next_task.failure_reason,
            )
        result = connection.execute(
            update(tasks)
            .where(and_(tasks.c.task_id == task_row["task_id"], tasks.c.version == expected_version))
            .values(**values)
        )
        if result.rowcount != 1:
            raise ProjectionVersionConflict("task changed during execution queue event")
        return stored

    def _commit_from_rows(
        self,
        connection: Connection,
        job: ExecutionJob,
        event: StoredTaskEvent,
        task: Task,
        replayed: bool = False,
    ) -> ExecutionQueueCommit:
        step = _step_from_row(self.task_store._step_row(connection, job.step_id))
        tool = _tool_call_from_row(self.task_store._tool_call_row(connection, job.tool_call_id))
        return ExecutionQueueCommit(job, task, step, tool, event, replayed)
