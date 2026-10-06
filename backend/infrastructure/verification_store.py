"""验证结果、Evidence Package 与任务状态的原子持久化。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timezone

from sqlalchemy import and_, insert, select, update
from sqlalchemy.engine import RowMapping

from domain.task_kernel import (
    StepStatus,
    Task,
    TaskStatus,
    VerificationResult,
    VerificationVerdict,
    new_uuid7,
    transition_step,
    transition_task,
    utc_now,
)
from infrastructure.task_event_store import (
    StoredTaskEvent,
    TaskEventStore,
    TaskStoreError,
    _step_from_row,
    _stored_event_from_row,
    _task_from_row,
    _tool_call_from_row,
)
from infrastructure.task_kernel_schema import (
    orchestration_specs,
    steps,
    task_events,
    task_payloads,
    tasks,
    verification_results,
)


@dataclass(frozen=True, slots=True)
class VerificationCommit:
    verification: VerificationResult
    task: Task
    step: object
    event: StoredTaskEvent
    replayed: bool = False


def _utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _verification_from_row(row: RowMapping) -> VerificationResult:
    return VerificationResult(
        verification_id=row["verification_id"],
        task_id=row["task_id"],
        step_id=row["step_id"],
        tool_call_id=row["tool_call_id"],
        verifier_id=row["verifier_id"],
        verifier_version=row["verifier_version"],
        criteria_version=row["criteria_version"],
        verdict=VerificationVerdict(row["verdict"]),
        checked_at=_utc(row["checked_at"]),
        observations=tuple(json.loads(row["observations_json"])),
        evidence_refs=tuple(json.loads(row["evidence_refs_json"])),
        failure_codes=tuple(json.loads(row["failure_codes_json"])),
        payload_hash=row["payload_hash"],
    )


class VerificationStore:
    """只允许每个 ToolCall 形成一个不可变验证事实。"""

    def __init__(self, task_store: TaskEventStore) -> None:
        self.task_store = task_store
        self.engine = task_store.engine

    def get_for_tool_call(self, tool_call_id: str) -> VerificationResult | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(verification_results).where(
                    verification_results.c.tool_call_id == tool_call_id
                )
            ).mappings().one_or_none()
            return _verification_from_row(row) if row else None

    def persist(
        self,
        verification: VerificationResult,
        evidence_payload: bytes,
        *,
        correlation_id: str,
        finalize_task: bool = True,
    ) -> VerificationCommit:
        """原子写入证据、验证事实、Step/Task 投影及事件哈希链。"""

        if len(evidence_payload) > 256 * 1024:
            raise TaskStoreError("evidence package exceeds 256 KiB")
        with self.engine.begin() as connection:
            existing = connection.execute(
                select(verification_results).where(
                    verification_results.c.tool_call_id == verification.tool_call_id
                )
            ).mappings().one_or_none()
            if existing is not None:
                stored = _verification_from_row(existing)
                task_row = self.task_store._projection_row(connection, stored.task_id)
                step_row = self.task_store._step_row(connection, stored.step_id)
                # 复用当前事务连接，避免 SQLite 写事务期间再打开第二条连接。
                event_row = connection.execute(
                    select(task_events)
                    .where(task_events.c.task_id == stored.task_id)
                    .order_by(task_events.c.sequence.desc())
                    .limit(1)
                ).mappings().one()
                return VerificationCommit(
                    stored,
                    _task_from_row(task_row),
                    _step_from_row(step_row),
                    _stored_event_from_row(event_row),
                    True,
                )

            task_row = self.task_store._projection_row(connection, verification.task_id)
            step_row = self.task_store._step_row(connection, verification.step_id)
            tool_row = self.task_store._tool_call_row(connection, verification.tool_call_id)
            task = _task_from_row(task_row)
            step = _step_from_row(step_row)
            tool = _tool_call_from_row(tool_row)
            if tool.task_id != task.task_id or tool.step_id != step.step_id:
                raise TaskStoreError("verification target binding mismatch")
            if task.status is not TaskStatus.VERIFYING or step.status is not StepStatus.VERIFYING:
                raise TaskStoreError("verification target is not awaiting verification")
            if not tool.output_payload_ref:
                raise TaskStoreError("tool output is unavailable for verification")

            evidence_ref = verification.evidence_refs[0]
            connection.execute(
                insert(task_payloads).values(
                    payload_ref=evidence_ref,
                    task_id=task.task_id,
                    content=evidence_payload,
                    payload_hash=verification.payload_hash,
                    status="available",
                    sensitivity="private",
                    created_at=verification.checked_at,
                )
            )
            connection.execute(
                insert(verification_results).values(
                    verification_id=verification.verification_id,
                    task_id=verification.task_id,
                    step_id=verification.step_id,
                    tool_call_id=verification.tool_call_id,
                    verifier_id=verification.verifier_id,
                    verifier_version=verification.verifier_version,
                    criteria_version=verification.criteria_version,
                    verdict=verification.verdict.value,
                    checked_at=verification.checked_at,
                    observations_json=json.dumps(verification.observations, ensure_ascii=False),
                    evidence_refs_json=json.dumps(verification.evidence_refs, ensure_ascii=False),
                    failure_codes_json=json.dumps(verification.failure_codes, ensure_ascii=False),
                    payload_hash=verification.payload_hash,
                )
            )

            passed = verification.verdict is VerificationVerdict.PASSED
            next_step = transition_step(
                step,
                StepStatus.SUCCEEDED if passed else StepStatus.FAILED,
                expected_version=step.version,
            )
            if passed:
                other_unfinished = connection.execute(
                    select(steps.c.step_id).where(
                        and_(
                            steps.c.task_id == task.task_id,
                            steps.c.step_id != step.step_id,
                            steps.c.status.notin_([StepStatus.SUCCEEDED.value, StepStatus.SKIPPED.value]),
                        )
                    )
                ).first()
                # 在存储事务内识别编排任务，防止直接 verify API 的默认参数绕过验收门。
                orchestrated = connection.execute(select(orchestration_specs.c.task_id).where(
                    orchestration_specs.c.task_id == task.task_id
                )).first() is not None
                finalize_task = finalize_task and not orchestrated
                next_status = (
                    TaskStatus.RUNNING
                    if other_unfinished
                    else (TaskStatus.SUCCEEDED if finalize_task else TaskStatus.VERIFYING)
                )
            else:
                next_status = TaskStatus.FAILED
            next_task = (
                task
                if next_status is task.status
                else transition_task(
                    task,
                    next_status,
                    expected_version=task.version,
                    verification=verification if next_status is TaskStatus.SUCCEEDED else None,
                )
            )

            connection.execute(
                update(steps).where(
                    and_(steps.c.step_id == step.step_id, steps.c.version == step.version)
                ).values(status=next_step.status.value, version=next_step.version)
            )
            sequence = task_row["last_event_sequence"] + 1
            event = self.task_store._append_event(
                connection,
                task_id=task.task_id,
                sequence=sequence,
                event_type="verification.completed",
                actor_type="verifier",
                actor_id=verification.verifier_id,
                correlation_id=correlation_id,
                causation_id=verification.verification_id,
                previous_hash=task_row["last_event_hash"],
                payload_hash=verification.payload_hash,
                payload_ref=evidence_ref,
            )
            connection.execute(
                update(tasks).where(
                    and_(tasks.c.task_id == task.task_id, tasks.c.version == task.version)
                ).values(
                    status=next_task.status.value,
                    version=next_task.version,
                    updated_at=next_task.updated_at,
                    failure_reason=next_task.failure_reason,
                    last_event_sequence=sequence,
                    last_event_hash=event.envelope_hash,
                )
            )
            return VerificationCommit(verification, next_task, next_step, event)
