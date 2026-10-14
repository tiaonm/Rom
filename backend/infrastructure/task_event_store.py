"""最小任务内核的事务型事件存储。

维护约定：
1. ``task_events`` 只追加、不原地修改，是审计事实来源；
2. ``tasks`` 是便于查询的当前状态投影，可由事件历史校验；
3. 用户原文等敏感内容存放在 ``task_payloads``，删除内容时不改写事件；
4. 一个业务命令的事件、投影和幂等结果必须在同一数据库事务中提交。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import and_, create_engine, event as sqlalchemy_event, insert, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from domain.task_kernel import (
    Approval,
    ApprovalDecision,
    RiskLevel,
    Step,
    StepStatus,
    Task,
    TaskEvent,
    TaskStatus,
    ToolCall,
    ToolCallStatus,
    new_uuid7,
    utc_now,
)
from infrastructure.task_kernel_schema import (
    approvals,
    idempotency_records,
    steps,
    task_events,
    task_payloads,
    tasks,
    tool_calls,
)


class TaskStoreError(RuntimeError):
    """任务持久化契约异常的基类。"""


class TaskNotFoundError(TaskStoreError):
    """找不到指定的任务状态投影。"""


class ToolCallNotFoundError(TaskStoreError):
    """找不到指定的工具调用状态投影。"""


class ApprovalNotFoundError(TaskStoreError):
    """找不到指定的审批状态投影。"""


class ProjectionVersionConflict(TaskStoreError):
    """乐观锁拒绝了基于旧版本发起的写入。"""


class IdempotencyConflict(TaskStoreError):
    """同一个幂等键被用于参数不同的请求。"""


@dataclass(frozen=True, slots=True)
class StoredTaskEvent:
    """领域事件及其持久化后计算出的事件信封哈希。"""

    event: TaskEvent
    envelope_hash: str


@dataclass(frozen=True, slots=True)
class TaskCommit:
    """命令提交结果；``replayed`` 表示结果来自幂等回放。"""

    task: Task
    event: StoredTaskEvent
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class ToolCallCommit:
    """工具调用提议的原子提交结果；此时不会执行真实工具。"""

    task: Task
    event: StoredTaskEvent
    tool_call: ToolCall
    approval: Optional[Approval]
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class ApprovalCommit:
    """审批决定或消费的原子提交结果。"""

    task: Task
    event: StoredTaskEvent
    approval: Approval
    tool_call: ToolCall
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class StepCommit:
    """Step 状态投影与任务事件链的原子提交结果。"""

    task: Task
    event: StoredTaskEvent
    step: Step
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class PayloadRecord:
    """可独立删除的载荷记录；删除后 ``content`` 为 ``None``。"""

    payload_ref: str
    task_id: str
    content: Optional[bytes]
    payload_hash: str
    status: str
    sensitivity: str
    created_at: datetime
    deleted_at: Optional[datetime]


@dataclass(frozen=True, slots=True)
class ChainVerification:
    """事件哈希链验证结果以及首个失败位置。"""

    valid: bool
    event_count: int
    failure_sequence: Optional[int] = None
    reason: Optional[str] = None


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    """统一数据库时间为 UTC；SQLite 读取时可能丢失时区对象。"""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _task_to_json(task: Task) -> str:
    """生成确定性的任务快照，供幂等请求精确回放原始结果。"""

    data = asdict(task)
    data["status"] = task.status.value
    for key in ("created_at", "updated_at", "deadline_at"):
        value = data[key]
        data[key] = value.isoformat() if value is not None else None
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _task_from_json(value: str) -> Task:
    """从幂等记录恢复不可变的领域任务对象。"""

    data = json.loads(value)
    data["status"] = TaskStatus(data["status"])
    for key in ("created_at", "updated_at", "deadline_at"):
        if data[key] is not None:
            data[key] = datetime.fromisoformat(data[key]).astimezone(timezone.utc)
    return Task(**data)


def _task_from_row(row: RowMapping) -> Task:
    """把当前状态投影转换为领域任务对象。"""

    return Task(
        task_id=row["task_id"],
        goal_payload_ref=row["goal_payload_ref"],
        status=TaskStatus(row["status"]),
        contract_version=row["contract_version"],
        current_step_id=row["current_step_id"],
        version=row["version"],
        created_at=_utc(row["created_at"]),
        updated_at=_utc(row["updated_at"]),
        deadline_at=_utc(row["deadline_at"]),
        failure_reason=row["failure_reason"],
    )


def _stored_event_from_row(row: RowMapping) -> StoredTaskEvent:
    """把事件表记录还原为带哈希的领域事件。"""

    return StoredTaskEvent(
        event=TaskEvent(
            event_id=row["event_id"],
            task_id=row["task_id"],
            sequence=row["sequence"],
            event_type=row["event_type"],
            occurred_at=_utc(row["occurred_at"]),
            actor_type=row["actor_type"],
            actor_id=row["actor_id"],
            correlation_id=row["correlation_id"],
            causation_id=row["causation_id"],
            previous_hash=row["previous_hash"],
            payload_hash=row["payload_hash"],
            payload_ref=row["payload_ref"],
            schema_version=row["schema_version"],
        ),
        envelope_hash=row["envelope_hash"],
    )


def _step_from_row(row: RowMapping) -> Step:
    """把 Step 当前状态投影还原为不可变领域对象。"""

    return Step(
        step_id=row["step_id"],
        task_id=row["task_id"],
        ordinal=row["ordinal"],
        kind=row["kind"],
        acceptance_criteria=tuple(json.loads(row["acceptance_criteria_json"])),
        dependency_ids=tuple(json.loads(row["dependency_ids_json"])),
        input_refs=tuple(json.loads(row["input_refs_json"])),
        status=StepStatus(row["status"]),
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        timeout_seconds=row["timeout_seconds"],
        version=row["version"],
    )


def _tool_call_from_row(row: RowMapping) -> ToolCall:
    """把 ToolCall 投影还原为不可变领域对象。"""

    return ToolCall(
        tool_call_id=row["tool_call_id"],
        task_id=row["task_id"],
        step_id=row["step_id"],
        tool_id=row["tool_id"],
        tool_version=row["tool_version"],
        input_schema_version=row["input_schema_version"],
        input_payload_ref=row["input_payload_ref"],
        parameter_hash=row["parameter_hash"],
        resource_scope=tuple(json.loads(row["resource_scope_json"])),
        risk_level=RiskLevel(row["risk_level"]),
        dry_run=bool(row["dry_run"]),
        idempotency_key=row["idempotency_key"],
        timeout_seconds=row["timeout_seconds"],
        worker_profile=row["worker_profile"],
        status=ToolCallStatus(row["status"]),
        task_version=row["task_version"],
        version=row["version"],
        approval_id=row["approval_id"],
        started_at=_utc(row["started_at"]),
        finished_at=_utc(row["finished_at"]),
        output_payload_ref=row["output_payload_ref"],
        error_code=row["error_code"],
    )


def _approval_from_row(row: RowMapping) -> Approval:
    """把 Approval 投影还原为一次性授权领域对象。"""

    return Approval(
        approval_id=row["approval_id"],
        task_id=row["task_id"],
        step_id=row["step_id"],
        tool_call_id=row["tool_call_id"],
        tool_version=row["tool_version"],
        task_version=row["task_version"],
        parameter_hash=row["parameter_hash"],
        resource_scope_hash=row["resource_scope_hash"],
        risk_level=RiskLevel(row["risk_level"]),
        decision=ApprovalDecision(row["decision"]),
        issued_by=row["issued_by"],
        issued_at=_utc(row["issued_at"]),
        expires_at=_utc(row["expires_at"]),
        nonce=row["nonce"],
        version=row["version"],
        consumed_at=_utc(row["consumed_at"]),
        revoked_at=_utc(row["revoked_at"]),
        reason=row["reason"],
    )


def _event_hash(event: TaskEvent) -> str:
    """对规范化事件信封计算 SHA-256，字段顺序变化不会改变结果。"""

    envelope = {
        "actor_id": event.actor_id,
        "actor_type": event.actor_type,
        "causation_id": event.causation_id,
        "correlation_id": event.correlation_id,
        "event_id": event.event_id,
        "event_type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        "payload_hash": event.payload_hash,
        "payload_ref": event.payload_ref,
        "previous_hash": event.previous_hash,
        "schema_version": event.schema_version,
        "sequence": event.sequence,
        "task_id": event.task_id,
    }
    canonical = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class TaskEventStore:
    """同时维护任务状态投影与不可变因果历史。"""

    def __init__(self, database_url: str) -> None:
        """创建存储适配器；数据库结构应先由 Alembic 迁移建立。"""

        self.engine = create_engine(database_url, future=True)
        if self.engine.dialect.name == "sqlite":
            sqlalchemy_event.listen(self.engine, "connect", self._configure_sqlite)

    @staticmethod
    def _configure_sqlite(dbapi_connection, _connection_record) -> None:
        """每条 SQLite 连接都启用外键，并给并发写入短暂等待时间。"""

        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    def close(self) -> None:
        """释放连接池，Windows 测试中也可避免数据库文件句柄残留。"""

        self.engine.dispose()

    def create_task(
        self,
        task: Task,
        goal_payload: bytes,
        *,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
        sensitivity: str = "private",
    ) -> TaskCommit:
        """原子创建载荷、任务投影、首个事件和幂等结果。"""

        scope = "task.create"
        now = utc_now()
        payload_hash = hashlib.sha256(goal_payload).hexdigest()
        try:
            with self.engine.begin() as connection:
                # 幂等检查必须位于事务内，避免重试生成第二条 task.created。
                replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
                if replay is not None:
                    return replay
                connection.execute(
                    # 敏感目标内容与审计事件分表，后续可仅擦除 content。
                    insert(task_payloads).values(
                        payload_ref=task.goal_payload_ref,
                        task_id=task.task_id,
                        content=goal_payload,
                        payload_hash=payload_hash,
                        status="available",
                        sensitivity=sensitivity,
                        created_at=now,
                    )
                )
                connection.execute(
                    insert(tasks).values(
                        task_id=task.task_id,
                        goal_payload_ref=task.goal_payload_ref,
                        status=task.status.value,
                        contract_version=task.contract_version,
                        current_step_id=task.current_step_id,
                        version=task.version,
                        created_at=task.created_at,
                        updated_at=task.updated_at,
                        deadline_at=task.deadline_at,
                        failure_reason=task.failure_reason,
                        last_event_sequence=0,
                    )
                )
                stored = self._append_event(
                    connection,
                    task_id=task.task_id,
                    sequence=1,
                    event_type="task.created",
                    actor_type=actor_type,
                    actor_id=actor_id,
                    correlation_id=correlation_id,
                    previous_hash=None,
                    payload_hash=payload_hash,
                    payload_ref=task.goal_payload_ref,
                )
                connection.execute(
                    update(tasks)
                    .where(tasks.c.task_id == task.task_id)
                    .values(last_event_sequence=1, last_event_hash=stored.envelope_hash)
                )
                self._save_idempotency(connection, scope, idempotency_key, request_hash, task, stored)
                return TaskCommit(task=task, event=stored)
        except IntegrityError as exc:
            raise TaskStoreError(f"task creation could not be committed: {exc.orig}") from exc

    def commit_task(
        self,
        task: Task,
        *,
        expected_version: int,
        event_type: str,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
        causation_id: Optional[str] = None,
        payload_ref: Optional[str] = None,
        payload_hash: Optional[str] = None,
    ) -> TaskCommit:
        """原子追加状态事件并以乐观锁更新任务投影。

        调用方必须先通过领域状态机生成 ``task``；本层只负责持久化，
        不重新决定某个状态迁移是否合法。
        """

        scope = f"task.commit:{task.task_id}:{event_type}"
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                return replay
            projection = self._projection_row(connection, task.task_id)
            # 同时校验数据库旧版本和领域对象的新版本，防止跳版本写入。
            if projection["version"] != expected_version or task.version != expected_version + 1:
                raise ProjectionVersionConflict(
                    f"expected task version {expected_version}; stored={projection['version']}, next={task.version}"
                )
            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=task.task_id,
                sequence=sequence,
                event_type=event_type,
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=causation_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=payload_hash,
                payload_ref=payload_ref,
            )
            result = connection.execute(
                update(tasks)
                .where(and_(tasks.c.task_id == task.task_id, tasks.c.version == expected_version))
                .values(
                    status=task.status.value,
                    contract_version=task.contract_version,
                    current_step_id=task.current_step_id,
                    version=task.version,
                    updated_at=task.updated_at,
                    deadline_at=task.deadline_at,
                    failure_reason=task.failure_reason,
                    last_event_sequence=sequence,
                    last_event_hash=stored.envelope_hash,
                )
            )
            if result.rowcount != 1:
                # 事件仍处于同一事务，抛出异常会连同事件插入一起回滚。
                raise ProjectionVersionConflict("task projection changed during commit")
            self._save_idempotency(connection, scope, idempotency_key, request_hash, task, stored)
            return TaskCommit(task=task, event=stored)

    def create_plan(
        self,
        task: Task,
        planned_steps: list[Step],
        *,
        expected_version: int,
        plan_payload_ref: str,
        plan_payload: bytes,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> TaskCommit:
        """原子写入有限 Step 投影、计划载荷、任务状态和计划事件。"""

        scope = f"task.plan:{task.task_id}"
        payload_hash = hashlib.sha256(plan_payload).hexdigest()
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                return replay
            projection = self._projection_row(connection, task.task_id)
            if projection["version"] != expected_version or task.version != expected_version + 1:
                raise ProjectionVersionConflict(
                    f"expected task version {expected_version}; stored={projection['version']}, next={task.version}"
                )
            existing_step = connection.execute(
                select(steps.c.step_id).where(steps.c.task_id == task.task_id).limit(1)
            ).first()
            if existing_step is not None:
                raise TaskStoreError("task already has a persisted plan")

            connection.execute(
                insert(task_payloads).values(
                    payload_ref=plan_payload_ref,
                    task_id=task.task_id,
                    content=plan_payload,
                    payload_hash=payload_hash,
                    status="available",
                    sensitivity="private",
                    created_at=utc_now(),
                )
            )
            for step in planned_steps:
                if step.task_id != task.task_id:
                    raise TaskStoreError("planned step belongs to another task")
                connection.execute(
                    insert(steps).values(
                        step_id=step.step_id,
                        task_id=step.task_id,
                        ordinal=step.ordinal,
                        kind=step.kind,
                        acceptance_criteria_json=json.dumps(
                            list(step.acceptance_criteria), ensure_ascii=False, separators=(",", ":")
                        ),
                        dependency_ids_json=json.dumps(
                            list(step.dependency_ids), ensure_ascii=False, separators=(",", ":")
                        ),
                        input_refs_json=json.dumps(
                            list(step.input_refs), ensure_ascii=False, separators=(",", ":")
                        ),
                        status=step.status.value,
                        attempt=step.attempt,
                        max_attempts=step.max_attempts,
                        timeout_seconds=step.timeout_seconds,
                        version=step.version,
                    )
                )

            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=task.task_id,
                sequence=sequence,
                event_type="task.plan_created",
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=payload_hash,
                payload_ref=plan_payload_ref,
            )
            result = connection.execute(
                update(tasks)
                .where(and_(tasks.c.task_id == task.task_id, tasks.c.version == expected_version))
                .values(
                    status=task.status.value,
                    contract_version=task.contract_version,
                    current_step_id=task.current_step_id,
                    version=task.version,
                    updated_at=task.updated_at,
                    deadline_at=task.deadline_at,
                    failure_reason=task.failure_reason,
                    last_event_sequence=sequence,
                    last_event_hash=stored.envelope_hash,
                )
            )
            if result.rowcount != 1:
                raise ProjectionVersionConflict("task projection changed during plan commit")
            self._save_idempotency(connection, scope, idempotency_key, request_hash, task, stored)
            return TaskCommit(task=task, event=stored)

    def commit_step(
        self,
        step: Step,
        *,
        expected_task_version: int,
        expected_step_version: int,
        event_type: str,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> StepCommit:
        """以乐观锁更新 Step，并把状态变化追加到所属任务事件链。"""

        scope = f"step.commit:{step.step_id}:{event_type}"
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                replayed_step = _step_from_row(self._step_row(connection, step.step_id))
                return StepCommit(replay.task, replay.event, replayed_step, True)
            projection = self._projection_row(connection, step.task_id)
            stored_step = self._step_row(connection, step.step_id)
            if projection["version"] != expected_task_version:
                raise ProjectionVersionConflict("task projection version conflict")
            if (
                stored_step["version"] != expected_step_version
                or step.version != expected_step_version + 1
            ):
                raise ProjectionVersionConflict("step projection version conflict")
            step_result = connection.execute(
                update(steps)
                .where(
                    and_(
                        steps.c.step_id == step.step_id,
                        steps.c.version == expected_step_version,
                    )
                )
                .values(**self._step_values(step, include_identity=False))
            )
            if step_result.rowcount != 1:
                raise ProjectionVersionConflict("step changed during commit")
            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=step.task_id,
                sequence=sequence,
                event_type=event_type,
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=step.step_id,
                previous_hash=projection["last_event_hash"],
            )
            task_result = connection.execute(
                update(tasks)
                .where(
                    and_(tasks.c.task_id == step.task_id, tasks.c.version == expected_task_version)
                )
                .values(last_event_sequence=sequence, last_event_hash=stored.envelope_hash)
            )
            if task_result.rowcount != 1:
                raise ProjectionVersionConflict("task changed during step commit")
            task = _task_from_row(projection)
            self._save_idempotency(
                connection, scope, idempotency_key, request_hash, task, stored
            )
            return StepCommit(task, stored, step)

    def propose_tool_call(
        self,
        tool_call: ToolCall,
        approval: Optional[Approval],
        step: Step,
        input_payload: bytes,
        *,
        expected_task_version: int,
        expected_step_version: int,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> ToolCallCommit:
        """原子保存工具提议、可删除输入载荷、可选审批和审计事件。

        该方法只建立可信控制面记录，不会把请求发送给 Worker，也不会产生
        文件、进程或网络副作用。
        """

        scope = f"tool_call.propose:{tool_call.task_id}"
        payload_hash = hashlib.sha256(input_payload).hexdigest()
        try:
            with self.engine.begin() as connection:
                replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
                if replay is not None:
                    replayed_tool = _tool_call_from_row(
                        self._tool_call_row(connection, replay.event.event.causation_id or "")
                    )
                    replayed_approval = None
                    if replayed_tool.approval_id:
                        replayed_approval = _approval_from_row(
                            self._approval_row(connection, replayed_tool.approval_id)
                        )
                    return ToolCallCommit(
                        replay.task, replay.event, replayed_tool, replayed_approval, True
                    )

                projection = self._projection_row(connection, tool_call.task_id)
                if projection["version"] != expected_task_version:
                    raise ProjectionVersionConflict(
                        f"expected task version {expected_task_version}; stored={projection['version']}"
                    )
                if tool_call.task_version != expected_task_version:
                    raise ProjectionVersionConflict("tool call is bound to another task version")
                step_row = self._step_row(connection, tool_call.step_id)
                if step_row["task_id"] != tool_call.task_id:
                    raise TaskStoreError("tool call step does not belong to the task")
                if step_row["version"] != expected_step_version:
                    raise ProjectionVersionConflict("step projection version conflict")
                if step.version not in {expected_step_version, expected_step_version + 1}:
                    raise ProjectionVersionConflict("invalid next step projection version")
                if approval is not None and (
                    approval.task_id != tool_call.task_id
                    or approval.step_id != tool_call.step_id
                    or approval.tool_call_id != tool_call.tool_call_id
                    or approval.approval_id != tool_call.approval_id
                ):
                    raise TaskStoreError("approval binding does not match the tool call")

                connection.execute(
                    insert(task_payloads).values(
                        payload_ref=tool_call.input_payload_ref,
                        task_id=tool_call.task_id,
                        content=input_payload,
                        payload_hash=payload_hash,
                        status="available",
                        sensitivity="private",
                        created_at=utc_now(),
                    )
                )
                connection.execute(insert(tool_calls).values(**self._tool_call_values(tool_call)))
                if approval is not None:
                    connection.execute(insert(approvals).values(**self._approval_values(approval)))
                if step.version == expected_step_version + 1:
                    step_result = connection.execute(
                        update(steps)
                        .where(
                            and_(
                                steps.c.step_id == step.step_id,
                                steps.c.version == expected_step_version,
                            )
                        )
                        .values(**self._step_values(step, include_identity=False))
                    )
                    if step_result.rowcount != 1:
                        raise ProjectionVersionConflict("step changed during tool proposal")

                sequence = projection["last_event_sequence"] + 1
                stored = self._append_event(
                    connection,
                    task_id=tool_call.task_id,
                    sequence=sequence,
                    event_type="tool_call.proposed",
                    actor_type=actor_type,
                    actor_id=actor_id,
                    correlation_id=correlation_id,
                    causation_id=tool_call.tool_call_id,
                    previous_hash=projection["last_event_hash"],
                    payload_hash=payload_hash,
                    payload_ref=tool_call.input_payload_ref,
                )
                result = connection.execute(
                    update(tasks)
                    .where(
                        and_(
                            tasks.c.task_id == tool_call.task_id,
                            tasks.c.version == expected_task_version,
                        )
                    )
                    .values(last_event_sequence=sequence, last_event_hash=stored.envelope_hash)
                )
                if result.rowcount != 1:
                    raise ProjectionVersionConflict("task projection changed during tool proposal")
                task = _task_from_row(projection)
                self._save_idempotency(
                    connection, scope, idempotency_key, request_hash, task, stored
                )
                return ToolCallCommit(task, stored, tool_call, approval)
        except IntegrityError as exc:
            raise TaskStoreError(f"tool call proposal could not be committed: {exc.orig}") from exc

    def commit_approval_decision(
        self,
        approval: Approval,
        tool_call: ToolCall,
        step: Step,
        *,
        expected_approval_version: int,
        expected_tool_call_version: int,
        expected_step_version: int,
        event_type: str,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> ApprovalCommit:
        """原子更新审批和工具投影，并把决定追加到任务事件链。"""

        scope = f"approval.commit:{approval.approval_id}:{event_type}"
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                replayed_approval = _approval_from_row(
                    self._approval_row(connection, replay.event.event.causation_id or "")
                )
                replayed_tool = _tool_call_from_row(
                    self._tool_call_row(connection, replayed_approval.tool_call_id)
                )
                return ApprovalCommit(
                    replay.task, replay.event, replayed_approval, replayed_tool, True
                )

            projection = self._projection_row(connection, approval.task_id)
            stored_approval = self._approval_row(connection, approval.approval_id)
            stored_tool = self._tool_call_row(connection, tool_call.tool_call_id)
            stored_step = self._step_row(connection, step.step_id)
            if (
                stored_approval["version"] != expected_approval_version
                or approval.version != expected_approval_version + 1
            ):
                raise ProjectionVersionConflict("approval projection version conflict")
            if (
                stored_tool["version"] != expected_tool_call_version
                or tool_call.version not in {expected_tool_call_version, expected_tool_call_version + 1}
            ):
                raise ProjectionVersionConflict("tool call projection version conflict")
            if (
                stored_step["version"] != expected_step_version
                or step.version not in {expected_step_version, expected_step_version + 1}
            ):
                raise ProjectionVersionConflict("step projection version conflict")

            approval_result = connection.execute(
                update(approvals)
                .where(
                    and_(
                        approvals.c.approval_id == approval.approval_id,
                        approvals.c.version == expected_approval_version,
                    )
                )
                .values(**self._approval_values(approval, include_identity=False))
            )
            if approval_result.rowcount != 1:
                raise ProjectionVersionConflict("approval changed during decision commit")
            if tool_call.version == expected_tool_call_version + 1:
                tool_result = connection.execute(
                    update(tool_calls)
                    .where(
                        and_(
                            tool_calls.c.tool_call_id == tool_call.tool_call_id,
                            tool_calls.c.version == expected_tool_call_version,
                        )
                    )
                    .values(**self._tool_call_values(tool_call, include_identity=False))
                )
                if tool_result.rowcount != 1:
                    raise ProjectionVersionConflict("tool call changed during approval decision")
            if step.version == expected_step_version + 1:
                step_result = connection.execute(
                    update(steps)
                    .where(
                        and_(
                            steps.c.step_id == step.step_id,
                            steps.c.version == expected_step_version,
                        )
                    )
                    .values(**self._step_values(step, include_identity=False))
                )
                if step_result.rowcount != 1:
                    raise ProjectionVersionConflict("step changed during approval decision")

            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=approval.task_id,
                sequence=sequence,
                event_type=event_type,
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=approval.approval_id,
                previous_hash=projection["last_event_hash"],
            )
            task_result = connection.execute(
                update(tasks)
                .where(
                    and_(tasks.c.task_id == approval.task_id, tasks.c.version == projection["version"])
                )
                .values(last_event_sequence=sequence, last_event_hash=stored.envelope_hash)
            )
            if task_result.rowcount != 1:
                raise ProjectionVersionConflict("task projection changed during approval decision")
            task = _task_from_row(projection)
            self._save_idempotency(
                connection, scope, idempotency_key, request_hash, task, stored
            )
            return ApprovalCommit(task, stored, approval, tool_call)

    def authorize_tool_call(
        self,
        approval: Approval,
        tool_call: ToolCall,
        step: Step,
        *,
        expected_approval_version: int,
        expected_tool_call_version: int,
        expected_step_version: int,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> ApprovalCommit:
        """原子消费一次性审批并把 ToolCall 投影推进到 authorized。"""

        scope = f"tool_call.authorize:{tool_call.tool_call_id}"
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                replayed_tool = _tool_call_from_row(
                    self._tool_call_row(connection, replay.event.event.causation_id or "")
                )
                replayed_approval = _approval_from_row(
                    self._approval_row(connection, replayed_tool.approval_id or "")
                )
                return ApprovalCommit(
                    replay.task, replay.event, replayed_approval, replayed_tool, True
                )

            projection = self._projection_row(connection, tool_call.task_id)
            if projection["version"] != tool_call.task_version:
                raise ProjectionVersionConflict("approval is bound to a stale task version")
            stored_approval = self._approval_row(connection, approval.approval_id)
            stored_tool = self._tool_call_row(connection, tool_call.tool_call_id)
            stored_step = self._step_row(connection, step.step_id)
            if (
                stored_approval["version"] != expected_approval_version
                or approval.version != expected_approval_version + 1
            ):
                raise ProjectionVersionConflict("approval projection version conflict")
            if (
                stored_tool["version"] != expected_tool_call_version
                or tool_call.version != expected_tool_call_version + 1
            ):
                raise ProjectionVersionConflict("tool call projection version conflict")
            if (
                stored_step["version"] != expected_step_version
                or step.version != expected_step_version + 1
            ):
                raise ProjectionVersionConflict("step projection version conflict")

            approval_result = connection.execute(
                update(approvals)
                .where(
                    and_(
                        approvals.c.approval_id == approval.approval_id,
                        approvals.c.version == expected_approval_version,
                    )
                )
                .values(**self._approval_values(approval, include_identity=False))
            )
            tool_result = connection.execute(
                update(tool_calls)
                .where(
                    and_(
                        tool_calls.c.tool_call_id == tool_call.tool_call_id,
                        tool_calls.c.version == expected_tool_call_version,
                    )
                )
                .values(**self._tool_call_values(tool_call, include_identity=False))
            )
            step_result = connection.execute(
                update(steps)
                .where(
                    and_(
                        steps.c.step_id == step.step_id,
                        steps.c.version == expected_step_version,
                    )
                )
                .values(**self._step_values(step, include_identity=False))
            )
            if approval_result.rowcount != 1 or tool_result.rowcount != 1 or step_result.rowcount != 1:
                raise ProjectionVersionConflict("authorization projections changed during commit")

            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=tool_call.task_id,
                sequence=sequence,
                event_type="approval.consumed",
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                causation_id=tool_call.tool_call_id,
                previous_hash=projection["last_event_hash"],
            )
            task_result = connection.execute(
                update(tasks)
                .where(
                    and_(tasks.c.task_id == tool_call.task_id, tasks.c.version == projection["version"])
                )
                .values(last_event_sequence=sequence, last_event_hash=stored.envelope_hash)
            )
            if task_result.rowcount != 1:
                raise ProjectionVersionConflict("task projection changed during authorization")
            task = _task_from_row(projection)
            self._save_idempotency(
                connection, scope, idempotency_key, request_hash, task, stored
            )
            return ApprovalCommit(task, stored, approval, tool_call)

    def delete_payload(
        self,
        task_id: str,
        payload_ref: str,
        *,
        expected_version: int,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        idempotency_key: str,
        request_hash: str,
    ) -> TaskCommit:
        """擦除敏感载荷，同时追加不含原文的删除墓碑事件。

        删除不会提升任务领域版本，因为任务状态没有变化；但会推进事件
        序号与哈希链，确保删除动作本身仍然可以被审计。
        """

        scope = f"payload.delete:{payload_ref}"
        now = utc_now()
        with self.engine.begin() as connection:
            replay = self._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay is not None:
                return replay
            projection = self._projection_row(connection, task_id)
            if projection["version"] != expected_version:
                raise ProjectionVersionConflict(
                    f"expected task version {expected_version}; stored={projection['version']}"
                )
            payload = connection.execute(
                select(task_payloads).where(
                    and_(task_payloads.c.payload_ref == payload_ref, task_payloads.c.task_id == task_id)
                )
            ).mappings().one_or_none()
            if payload is None:
                raise TaskStoreError("payload does not belong to the task")
            if payload["status"] != "available":
                raise TaskStoreError("payload is not available for deletion")
            sequence = projection["last_event_sequence"] + 1
            stored = self._append_event(
                connection,
                task_id=task_id,
                sequence=sequence,
                event_type="task.payload_deleted",
                actor_type=actor_type,
                actor_id=actor_id,
                correlation_id=correlation_id,
                previous_hash=projection["last_event_hash"],
                payload_hash=payload["payload_hash"],
                payload_ref=payload_ref,
            )
            connection.execute(
                # 仅清空可删除载荷；payload_hash 和事件信封用于证明曾发生过删除。
                update(task_payloads)
                .where(task_payloads.c.payload_ref == payload_ref)
                .values(content=None, status="deleted", deleted_at=now)
            )
            connection.execute(
                update(tasks)
                .where(and_(tasks.c.task_id == task_id, tasks.c.version == expected_version))
                .values(last_event_sequence=sequence, last_event_hash=stored.envelope_hash)
            )
            task = _task_from_row(projection)
            self._save_idempotency(connection, scope, idempotency_key, request_hash, task, stored)
            return TaskCommit(task=task, event=stored)

    def get_task(self, task_id: str) -> Task:
        """读取任务当前状态投影。"""

        with self.engine.connect() as connection:
            return _task_from_row(self._projection_row(connection, task_id))

    def list_tasks(self, limit: int = 50) -> list[Task]:
        """按最近更新时间返回任务投影，供任务锚点选择器使用。"""

        with self.engine.connect() as connection:
            rows = connection.execute(
                select(tasks).order_by(tasks.c.updated_at.desc()).limit(limit)
            ).mappings()
            return [_task_from_row(row) for row in rows]

    def replay_idempotency(
        self, scope: str, idempotency_key: str, request_hash: str
    ) -> Optional[TaskCommit]:
        """在执行领域命令前查询幂等结果，支持已成功命令的安全重试。"""

        with self.engine.connect() as connection:
            return self._idempotent_replay(connection, scope, idempotency_key, request_hash)

    def list_events(self, task_id: str) -> list[StoredTaskEvent]:
        """按任务内序号返回完整事件历史。"""

        with self.engine.connect() as connection:
            rows = connection.execute(
                select(task_events)
                .where(task_events.c.task_id == task_id)
                .order_by(task_events.c.sequence)
            ).mappings()
            return [_stored_event_from_row(row) for row in rows]

    def list_steps(self, task_id: str) -> list[Step]:
        """按 ordinal 返回任务的有限计划投影。"""

        with self.engine.connect() as connection:
            self._projection_row(connection, task_id)
            rows = connection.execute(
                select(steps).where(steps.c.task_id == task_id).order_by(steps.c.ordinal)
            ).mappings()
            return [_step_from_row(row) for row in rows]

    def get_step(self, step_id: str) -> Step:
        """读取单个 Step 当前投影。"""

        with self.engine.connect() as connection:
            return _step_from_row(self._step_row(connection, step_id))

    def get_tool_call(self, tool_call_id: str) -> ToolCall:
        """读取单个 ToolCall 当前投影，不读取输入载荷正文。"""

        with self.engine.connect() as connection:
            return _tool_call_from_row(self._tool_call_row(connection, tool_call_id))

    def list_tool_calls(self, task_id: str) -> list[ToolCall]:
        """按创建标识返回任务的 ToolCall 投影。"""

        with self.engine.connect() as connection:
            self._projection_row(connection, task_id)
            rows = connection.execute(
                select(tool_calls)
                .where(tool_calls.c.task_id == task_id)
                .order_by(tool_calls.c.tool_call_id)
            ).mappings()
            return [_tool_call_from_row(row) for row in rows]

    def get_approval(self, approval_id: str) -> Approval:
        """读取一次性审批投影，只返回绑定摘要而非工具输入。"""

        with self.engine.connect() as connection:
            return _approval_from_row(self._approval_row(connection, approval_id))

    def list_approvals(self, task_id: str) -> list[Approval]:
        """返回任务下的审批投影，便于前端展示待处理授权。"""

        with self.engine.connect() as connection:
            self._projection_row(connection, task_id)
            rows = connection.execute(
                select(approvals)
                .where(approvals.c.task_id == task_id)
                .order_by(approvals.c.issued_at)
            ).mappings()
            return [_approval_from_row(row) for row in rows]

    def read_payload(self, payload_ref: str) -> PayloadRecord:
        """读取独立载荷；已删除记录仍保留状态和哈希。"""

        with self.engine.connect() as connection:
            row = connection.execute(
                select(task_payloads).where(task_payloads.c.payload_ref == payload_ref)
            ).mappings().one_or_none()
            if row is None:
                raise TaskStoreError("payload not found")
            return PayloadRecord(
                payload_ref=row["payload_ref"],
                task_id=row["task_id"],
                content=row["content"],
                payload_hash=row["payload_hash"],
                status=row["status"],
                sensitivity=row["sensitivity"],
                created_at=_utc(row["created_at"]),
                deleted_at=_utc(row["deleted_at"]),
            )

    def verify_chain(self, task_id: str) -> ChainVerification:
        """Verify nonempty contiguous envelopes against the same database head.

        One SELECT reads the head and events together, avoiding a false mismatch
        when a concurrent append commits between two separate queries. This is
        local integrity verification, not external authenticity/completeness.
        """
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(task_events,
                       tasks.c.last_event_sequence.label("projection_sequence"),
                       tasks.c.last_event_hash.label("projection_hash"))
                .select_from(tasks.outerjoin(task_events, tasks.c.task_id == task_events.c.task_id))
                .where(tasks.c.task_id == task_id)
                .order_by(task_events.c.sequence)
            ).mappings().all()
        if not rows:
            return ChainVerification(False, 0, reason="task projection missing")
        if rows[0]["event_id"] is None:
            return ChainVerification(False, 0, reason="event chain empty")
        events = [_stored_event_from_row(row) for row in rows]
        previous_hash = None
        for expected_sequence, stored in enumerate(events, 1):
            if stored.event.sequence != expected_sequence:
                return ChainVerification(False, len(events), expected_sequence, "event sequence gap")
            if stored.event.previous_hash != previous_hash:
                return ChainVerification(False, len(events), stored.event.sequence, "previous hash mismatch")
            calculated = _event_hash(stored.event)
            if calculated != stored.envelope_hash:
                return ChainVerification(False, len(events), stored.event.sequence, "envelope hash mismatch")
            previous_hash = stored.envelope_hash
        if rows[0]["projection_sequence"] != len(events):
            return ChainVerification(False, len(events), len(events) + 1, "projection sequence mismatch")
        if rows[0]["projection_hash"] != previous_hash:
            return ChainVerification(False, len(events), len(events), "projection head hash mismatch")
        return ChainVerification(True, len(events))

    @staticmethod
    def _projection_row(connection: Connection, task_id: str) -> RowMapping:
        """在现有事务/连接中读取状态投影，找不到时统一抛领域化异常。"""

        row = connection.execute(select(tasks).where(tasks.c.task_id == task_id)).mappings().one_or_none()
        if row is None:
            raise TaskNotFoundError(task_id)
        return row

    @staticmethod
    def _tool_call_row(connection: Connection, tool_call_id: str) -> RowMapping:
        """在现有事务中读取 ToolCall，不存在时抛出稳定异常。"""

        row = connection.execute(
            select(tool_calls).where(tool_calls.c.tool_call_id == tool_call_id)
        ).mappings().one_or_none()
        if row is None:
            raise ToolCallNotFoundError(tool_call_id)
        return row

    @staticmethod
    def _step_row(connection: Connection, step_id: str) -> RowMapping:
        """在现有事务中读取 Step，找不到时使用稳定的存储异常。"""

        row = connection.execute(
            select(steps).where(steps.c.step_id == step_id)
        ).mappings().one_or_none()
        if row is None:
            raise TaskStoreError("step not found")
        return row

    @staticmethod
    def _approval_row(connection: Connection, approval_id: str) -> RowMapping:
        """在现有事务中读取 Approval，不存在时抛出稳定异常。"""

        row = connection.execute(
            select(approvals).where(approvals.c.approval_id == approval_id)
        ).mappings().one_or_none()
        if row is None:
            raise ApprovalNotFoundError(approval_id)
        return row

    @staticmethod
    def _tool_call_values(tool_call: ToolCall, *, include_identity: bool = True) -> dict:
        """生成投影写入值；元组使用确定性 JSON，保证跨进程恢复一致。"""

        values = {
            "task_id": tool_call.task_id,
            "step_id": tool_call.step_id,
            "tool_id": tool_call.tool_id,
            "tool_version": tool_call.tool_version,
            "input_schema_version": tool_call.input_schema_version,
            "input_payload_ref": tool_call.input_payload_ref,
            "parameter_hash": tool_call.parameter_hash,
            "resource_scope_json": json.dumps(
                list(tool_call.resource_scope), ensure_ascii=False, separators=(",", ":")
            ),
            "risk_level": tool_call.risk_level.value,
            "dry_run": int(tool_call.dry_run),
            "idempotency_key": tool_call.idempotency_key,
            "timeout_seconds": tool_call.timeout_seconds,
            "worker_profile": tool_call.worker_profile,
            "status": tool_call.status.value,
            "task_version": tool_call.task_version,
            "version": tool_call.version,
            "approval_id": tool_call.approval_id,
            "started_at": tool_call.started_at,
            "finished_at": tool_call.finished_at,
            "output_payload_ref": tool_call.output_payload_ref,
            "error_code": tool_call.error_code,
        }
        if include_identity:
            values["tool_call_id"] = tool_call.tool_call_id
        return values

    @staticmethod
    def _step_values(step: Step, *, include_identity: bool = True) -> dict:
        """生成 Step 投影写入值，列表字段统一采用确定性 JSON。"""

        values = {
            "task_id": step.task_id,
            "ordinal": step.ordinal,
            "kind": step.kind,
            "acceptance_criteria_json": json.dumps(
                list(step.acceptance_criteria), ensure_ascii=False, separators=(",", ":")
            ),
            "dependency_ids_json": json.dumps(
                list(step.dependency_ids), ensure_ascii=False, separators=(",", ":")
            ),
            "input_refs_json": json.dumps(
                list(step.input_refs), ensure_ascii=False, separators=(",", ":")
            ),
            "status": step.status.value,
            "attempt": step.attempt,
            "max_attempts": step.max_attempts,
            "timeout_seconds": step.timeout_seconds,
            "version": step.version,
        }
        if include_identity:
            values["step_id"] = step.step_id
        return values

    @staticmethod
    def _approval_values(approval: Approval, *, include_identity: bool = True) -> dict:
        """生成审批投影写入值，所有精确授权绑定字段均不可省略。"""

        values = {
            "task_id": approval.task_id,
            "step_id": approval.step_id,
            "tool_call_id": approval.tool_call_id,
            "tool_version": approval.tool_version,
            "task_version": approval.task_version,
            "parameter_hash": approval.parameter_hash,
            "resource_scope_hash": approval.resource_scope_hash,
            "risk_level": approval.risk_level.value,
            "decision": approval.decision.value,
            "issued_by": approval.issued_by,
            "issued_at": approval.issued_at,
            "expires_at": approval.expires_at,
            "nonce": approval.nonce,
            "version": approval.version,
            "consumed_at": approval.consumed_at,
            "revoked_at": approval.revoked_at,
            "reason": approval.reason,
        }
        if include_identity:
            values["approval_id"] = approval.approval_id
        return values

    @staticmethod
    def _append_event(
        connection: Connection,
        *,
        task_id: str,
        sequence: int,
        event_type: str,
        actor_type: str,
        actor_id: str,
        correlation_id: str,
        previous_hash: Optional[str],
        causation_id: Optional[str] = None,
        payload_hash: Optional[str] = None,
        payload_ref: Optional[str] = None,
        schema_version: int = 1,
    ) -> StoredTaskEvent:
        """构造、哈希并追加一条事件；调用方负责提供正确的序号和前序哈希。"""

        task_event = TaskEvent(
            event_id=new_uuid7(),
            task_id=task_id,
            sequence=sequence,
            event_type=event_type,
            occurred_at=utc_now(),
            actor_type=actor_type,
            actor_id=actor_id,
            correlation_id=correlation_id,
            causation_id=causation_id,
            previous_hash=previous_hash,
            payload_hash=payload_hash,
            payload_ref=payload_ref,
            schema_version=schema_version,
        )
        envelope_hash = _event_hash(task_event)
        connection.execute(
            insert(task_events).values(**asdict(task_event), envelope_hash=envelope_hash)
        )
        return StoredTaskEvent(task_event, envelope_hash)

    @staticmethod
    def _idempotent_replay(
        connection: Connection, scope: str, idempotency_key: str, request_hash: str
    ) -> Optional[TaskCommit]:
        """命中相同请求时回放当时结果，参数不同时拒绝复用幂等键。"""

        row = connection.execute(
            select(idempotency_records).where(
                and_(
                    idempotency_records.c.scope == scope,
                    idempotency_records.c.idempotency_key == idempotency_key,
                )
            )
        ).mappings().one_or_none()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyConflict("idempotency key was already used with different input")
        event_row = connection.execute(
            select(task_events).where(task_events.c.event_id == row["result_event_id"])
        ).mappings().one()
        return TaskCommit(
            task=_task_from_json(row["result_json"]),
            event=_stored_event_from_row(event_row),
            replayed=True,
        )

    @staticmethod
    def _save_idempotency(
        connection: Connection,
        scope: str,
        idempotency_key: str,
        request_hash: str,
        task: Task,
        stored: StoredTaskEvent,
    ) -> None:
        """保存命令首次执行的任务快照和对应事件，供后续精确回放。"""

        connection.execute(
            insert(idempotency_records).values(
                scope=scope,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                task_id=task.task_id,
                result_event_id=stored.event.event_id,
                result_json=_task_to_json(task),
                created_at=utc_now(),
            )
        )
