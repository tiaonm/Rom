"""Pure domain contracts for the minimal trusted task kernel.

No function in this module performs I/O. Transitions return new immutable
objects so persistence can append an event before replacing a projection.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional, Tuple


class DomainInvariantError(ValueError):
    """Raised when a command would violate a domain contract."""


class TaskStatus(str, Enum):
    CREATED = "created"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    PAUSED = "paused"
    VERIFYING = "verifying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class StepStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    VERIFYING = "verifying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class ToolCallStatus(str, Enum):
    PROPOSED = "proposed"
    AWAITING_APPROVAL = "awaiting_approval"
    AUTHORIZED = "authorized"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ApprovalDecision(str, Enum):
    PENDING = "pending"
    APPROVED_ONCE = "approved_once"
    DENIED = "denied"
    EXPIRED = "expired"
    REVOKED = "revoked"
    CONSUMED = "consumed"


class VerificationVerdict(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid7(unix_time_ms: Optional[int] = None) -> str:
    """Return an RFC 9562 UUIDv7 using a millisecond timestamp and CSPRNG bits."""
    timestamp_ms = int(time.time() * 1000) if unix_time_ms is None else int(unix_time_ms)
    if not 0 <= timestamp_ms < 1 << 48:
        raise DomainInvariantError("UUIDv7 timestamp is outside the 48-bit range")
    value = timestamp_ms << 80
    value |= 0x7 << 76
    value |= secrets.randbits(12) << 64
    value |= 0b10 << 62
    value |= secrets.randbits(62)
    return str(uuid.UUID(int=value))


def _require_non_empty(name: str, value: str) -> None:
    if not str(value).strip():
        raise DomainInvariantError(f"{name} must not be empty")


def _require_utc(name: str, value: Optional[datetime]) -> None:
    if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
        raise DomainInvariantError(f"{name} must be timezone-aware UTC")


def hash_resource_scope(resource_scope: Tuple[str, ...]) -> str:
    canonical = json.dumps(list(resource_scope), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    goal_payload_ref: str
    status: TaskStatus = TaskStatus.CREATED
    contract_version: int = 1
    current_step_id: Optional[str] = None
    version: int = 1
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    deadline_at: Optional[datetime] = None
    failure_reason: Optional[str] = None

    def __post_init__(self) -> None:
        _require_non_empty("task_id", self.task_id)
        _require_non_empty("goal_payload_ref", self.goal_payload_ref)
        if self.contract_version < 1 or self.version < 1:
            raise DomainInvariantError("task versions must be positive")
        _require_utc("created_at", self.created_at)
        _require_utc("updated_at", self.updated_at)
        _require_utc("deadline_at", self.deadline_at)


@dataclass(frozen=True, slots=True)
class Step:
    step_id: str
    task_id: str
    ordinal: int
    kind: str
    acceptance_criteria: Tuple[str, ...]
    dependency_ids: Tuple[str, ...] = ()
    input_refs: Tuple[str, ...] = ()
    status: StepStatus = StepStatus.PENDING
    attempt: int = 0
    max_attempts: int = 1
    timeout_seconds: int = 60
    version: int = 1

    def __post_init__(self) -> None:
        for name, value in (("step_id", self.step_id), ("task_id", self.task_id), ("kind", self.kind)):
            _require_non_empty(name, value)
        if self.ordinal < 0 or self.attempt < 0 or self.max_attempts < 1 or self.timeout_seconds < 1 or self.version < 1:
            raise DomainInvariantError("step counters, timeout, and version are invalid")
        if self.attempt > self.max_attempts:
            raise DomainInvariantError("step attempt exceeds max_attempts")
        if not self.acceptance_criteria:
            raise DomainInvariantError("step needs at least one acceptance criterion")


@dataclass(frozen=True, slots=True)
class TaskEvent:
    event_id: str
    task_id: str
    sequence: int
    event_type: str
    occurred_at: datetime
    actor_type: str
    actor_id: str
    correlation_id: str
    causation_id: Optional[str]
    previous_hash: Optional[str]
    payload_hash: Optional[str]
    payload_ref: Optional[str]
    schema_version: int = 1

    def __post_init__(self) -> None:
        for name, value in (
            ("event_id", self.event_id), ("task_id", self.task_id),
            ("event_type", self.event_type), ("actor_type", self.actor_type),
            ("actor_id", self.actor_id), ("correlation_id", self.correlation_id),
        ):
            _require_non_empty(name, value)
        if self.sequence < 1 or self.schema_version < 1:
            raise DomainInvariantError("event sequence and schema version must be positive")
        _require_utc("occurred_at", self.occurred_at)


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool_call_id: str
    task_id: str
    step_id: str
    tool_id: str
    tool_version: str
    input_schema_version: int
    input_payload_ref: str
    parameter_hash: str
    resource_scope: Tuple[str, ...]
    risk_level: RiskLevel
    dry_run: bool
    idempotency_key: str
    timeout_seconds: int
    worker_profile: str
    status: ToolCallStatus = ToolCallStatus.PROPOSED
    task_version: int = 1
    version: int = 1
    approval_id: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    output_payload_ref: Optional[str] = None
    error_code: Optional[str] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("tool_call_id", self.tool_call_id), ("task_id", self.task_id),
            ("step_id", self.step_id), ("tool_id", self.tool_id),
            ("tool_version", self.tool_version), ("input_payload_ref", self.input_payload_ref),
            ("parameter_hash", self.parameter_hash), ("idempotency_key", self.idempotency_key),
            ("worker_profile", self.worker_profile),
        ):
            _require_non_empty(name, value)
        if self.input_schema_version < 1 or self.timeout_seconds < 1 or self.task_version < 1 or self.version < 1:
            raise DomainInvariantError("tool schema, task, projection versions and timeout must be positive")
        if not self.resource_scope:
            raise DomainInvariantError("tool call needs an explicit resource scope")
        _require_utc("started_at", self.started_at)
        _require_utc("finished_at", self.finished_at)


@dataclass(frozen=True, slots=True)
class Approval:
    approval_id: str
    task_id: str
    step_id: str
    tool_call_id: str
    tool_version: str
    task_version: int
    parameter_hash: str
    resource_scope_hash: str
    risk_level: RiskLevel
    decision: ApprovalDecision
    issued_by: str
    issued_at: datetime
    expires_at: datetime
    nonce: str
    version: int = 1
    consumed_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("approval_id", self.approval_id), ("task_id", self.task_id),
            ("step_id", self.step_id), ("tool_call_id", self.tool_call_id), ("tool_version", self.tool_version),
            ("parameter_hash", self.parameter_hash), ("resource_scope_hash", self.resource_scope_hash),
            ("issued_by", self.issued_by), ("nonce", self.nonce),
        ):
            _require_non_empty(name, value)
        _require_utc("issued_at", self.issued_at)
        _require_utc("expires_at", self.expires_at)
        _require_utc("consumed_at", self.consumed_at)
        _require_utc("revoked_at", self.revoked_at)
        if self.expires_at <= self.issued_at:
            raise DomainInvariantError("approval must expire after it is issued")
        if self.task_version < 1 or self.version < 1:
            raise DomainInvariantError("approval task and projection versions must be positive")


@dataclass(frozen=True, slots=True)
class VerificationResult:
    verification_id: str
    task_id: str
    step_id: str
    tool_call_id: str
    verifier_id: str
    verifier_version: str
    criteria_version: int
    verdict: VerificationVerdict
    checked_at: datetime
    observations: Tuple[str, ...]
    evidence_refs: Tuple[str, ...]
    failure_codes: Tuple[str, ...]
    payload_hash: str

    def __post_init__(self) -> None:
        for name, value in (
            ("verification_id", self.verification_id), ("task_id", self.task_id),
            ("step_id", self.step_id), ("tool_call_id", self.tool_call_id),
            ("verifier_id", self.verifier_id), ("verifier_version", self.verifier_version),
            ("payload_hash", self.payload_hash),
        ):
            _require_non_empty(name, value)
        if self.criteria_version < 1:
            raise DomainInvariantError("verification criteria version must be positive")
        _require_utc("checked_at", self.checked_at)
        if self.verdict is VerificationVerdict.PASSED and not self.evidence_refs:
            raise DomainInvariantError("a passed verification requires independent evidence")


TASK_TRANSITIONS = {
    # 保存规格后、创建计划前崩溃的任务也必须遵守截止时间。
    TaskStatus.CREATED: {TaskStatus.PLANNING, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
    TaskStatus.PLANNING: {TaskStatus.AWAITING_APPROVAL, TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
    TaskStatus.AWAITING_APPROVAL: {TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
    TaskStatus.RUNNING: {TaskStatus.AWAITING_APPROVAL, TaskStatus.PAUSED, TaskStatus.VERIFYING, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
    TaskStatus.PAUSED: {TaskStatus.PLANNING, TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
    TaskStatus.VERIFYING: {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT},
}

STEP_TRANSITIONS = {
    StepStatus.PENDING: {StepStatus.READY, StepStatus.SKIPPED, StepStatus.CANCELLED},
    StepStatus.READY: {StepStatus.AWAITING_APPROVAL, StepStatus.RUNNING, StepStatus.SKIPPED, StepStatus.CANCELLED},
    # 审批被消费或拒绝后回到 READY，由调度器决定重新提议还是开始执行。
    StepStatus.AWAITING_APPROVAL: {StepStatus.READY, StepStatus.RUNNING, StepStatus.FAILED, StepStatus.CANCELLED},
    # RUNNING -> READY 仅供 Worker 租约失效且仍有重试预算时恢复。
    StepStatus.RUNNING: {StepStatus.READY, StepStatus.VERIFYING, StepStatus.FAILED, StepStatus.CANCELLED},
    StepStatus.VERIFYING: {StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.READY, StepStatus.CANCELLED},
}

TOOL_CALL_TRANSITIONS = {
    ToolCallStatus.PROPOSED: {ToolCallStatus.AWAITING_APPROVAL, ToolCallStatus.AUTHORIZED, ToolCallStatus.CANCELLED},
    ToolCallStatus.AWAITING_APPROVAL: {ToolCallStatus.AUTHORIZED, ToolCallStatus.CANCELLED},
    ToolCallStatus.AUTHORIZED: {ToolCallStatus.RUNNING, ToolCallStatus.CANCELLED},
    # RUNNING -> AUTHORIZED 仅用于可证明未完成的租约超时重试。
    ToolCallStatus.RUNNING: {ToolCallStatus.AUTHORIZED, ToolCallStatus.SUCCEEDED, ToolCallStatus.FAILED, ToolCallStatus.TIMED_OUT, ToolCallStatus.CANCELLED},
}


def transition_task(task: Task, target: TaskStatus, *, expected_version: int, verification: Optional[VerificationResult] = None, now: Optional[datetime] = None) -> Task:
    if task.version != expected_version:
        raise DomainInvariantError("task version conflict")
    if target not in TASK_TRANSITIONS.get(task.status, set()):
        raise DomainInvariantError(f"invalid task transition: {task.status.value} -> {target.value}")
    if target is TaskStatus.SUCCEEDED:
        if verification is None or verification.task_id != task.task_id or verification.verdict is not VerificationVerdict.PASSED:
            raise DomainInvariantError("task success requires a passed verification for the same task")
    failure_reason = task.failure_reason
    if target in {TaskStatus.FAILED, TaskStatus.TIMED_OUT} and not failure_reason:
        failure_reason = target.value
    return replace(task, status=target, version=task.version + 1, updated_at=now or utc_now(), failure_reason=failure_reason)


def transition_step(step: Step, target: StepStatus, *, expected_version: int, dependencies_succeeded: bool = True) -> Step:
    if step.version != expected_version:
        raise DomainInvariantError("step version conflict")
    if target not in STEP_TRANSITIONS.get(step.status, set()):
        raise DomainInvariantError(f"invalid step transition: {step.status.value} -> {target.value}")
    if target is StepStatus.READY and step.dependency_ids and not dependencies_succeeded:
        raise DomainInvariantError("step dependencies have not succeeded")
    attempt = step.attempt
    if target is StepStatus.RUNNING:
        attempt += 1
        if attempt > step.max_attempts:
            raise DomainInvariantError("step retry budget exhausted")
    return replace(step, status=target, attempt=attempt, version=step.version + 1)


def transition_tool_call(tool_call: ToolCall, target: ToolCallStatus, *, expected_version: int, approval: Optional[Approval] = None, now: Optional[datetime] = None) -> ToolCall:
    if tool_call.version != expected_version:
        raise DomainInvariantError("tool call version conflict")
    if target not in TOOL_CALL_TRANSITIONS.get(tool_call.status, set()):
        raise DomainInvariantError(f"invalid tool transition: {tool_call.status.value} -> {target.value}")
    approval_id = tool_call.approval_id
    if target is ToolCallStatus.AUTHORIZED and tool_call.risk_level is not RiskLevel.LOW:
        if approval is None or approval.decision is not ApprovalDecision.CONSUMED:
            raise DomainInvariantError("non-low-risk tool call requires a consumed approval")
        if (
            approval.tool_call_id != tool_call.tool_call_id
            or approval.parameter_hash != tool_call.parameter_hash
            or approval.resource_scope_hash != hash_resource_scope(tool_call.resource_scope)
            or approval.tool_version != tool_call.tool_version
            or approval.task_version != tool_call.task_version
        ):
            raise DomainInvariantError("approval does not match the tool call")
        approval_id = approval.approval_id
    timestamp = now or utc_now()
    changes = {"status": target, "approval_id": approval_id, "version": tool_call.version + 1}
    if target is ToolCallStatus.RUNNING:
        changes["started_at"] = timestamp
    if target in {ToolCallStatus.SUCCEEDED, ToolCallStatus.FAILED, ToolCallStatus.TIMED_OUT, ToolCallStatus.CANCELLED}:
        changes["finished_at"] = timestamp
    return replace(tool_call, **changes)


def decide_approval(approval: Approval, decision: ApprovalDecision, *, actor_id: str, expected_version: int, now: Optional[datetime] = None, reason: Optional[str] = None) -> Approval:
    timestamp = now or utc_now()
    if approval.version != expected_version:
        raise DomainInvariantError("approval version conflict")
    if approval.decision is not ApprovalDecision.PENDING:
        raise DomainInvariantError("approval has already been decided")
    if decision not in {ApprovalDecision.APPROVED_ONCE, ApprovalDecision.DENIED, ApprovalDecision.REVOKED}:
        raise DomainInvariantError("invalid initial approval decision")
    if actor_id != approval.issued_by:
        raise DomainInvariantError("approval actor does not match the trusted issuer")
    if timestamp >= approval.expires_at:
        return replace(approval, decision=ApprovalDecision.EXPIRED, reason="expired before decision", version=approval.version + 1)
    return replace(
        approval,
        decision=decision,
        revoked_at=timestamp if decision is ApprovalDecision.REVOKED else None,
        reason=reason,
        version=approval.version + 1,
    )


def consume_approval(
    approval: Approval,
    *,
    nonce: str,
    parameter_hash: str,
    resource_scope_hash: str,
    tool_version: str,
    task_version: int,
    expected_version: int,
    now: Optional[datetime] = None,
) -> Approval:
    timestamp = now or utc_now()
    if approval.version != expected_version:
        raise DomainInvariantError("approval version conflict")
    if approval.decision is not ApprovalDecision.APPROVED_ONCE:
        raise DomainInvariantError("approval is not available for one-time use")
    if timestamp >= approval.expires_at:
        raise DomainInvariantError("approval has expired")
    if not secrets.compare_digest(approval.nonce, nonce):
        raise DomainInvariantError("approval nonce mismatch")
    if not secrets.compare_digest(approval.parameter_hash, parameter_hash):
        raise DomainInvariantError("approval parameter hash mismatch")
    if not secrets.compare_digest(approval.resource_scope_hash, resource_scope_hash):
        raise DomainInvariantError("approval resource scope mismatch")
    if approval.tool_version != tool_version or approval.task_version != task_version:
        raise DomainInvariantError("approval version binding mismatch")
    return replace(approval, decision=ApprovalDecision.CONSUMED, consumed_at=timestamp, version=approval.version + 1)


def revoke_approval(
    approval: Approval,
    *,
    actor_id: str,
    expected_version: int,
    now: Optional[datetime] = None,
    reason: Optional[str] = None,
) -> Approval:
    """在一次性授权被消费前撤销它。

    ``APPROVED_ONCE`` 仍只是尚未使用的授权票据，因此必须允许用户撤销；
    已消费、拒绝或过期的审批不可再次改变。
    """

    timestamp = now or utc_now()
    if approval.version != expected_version:
        raise DomainInvariantError("approval version conflict")
    if approval.decision not in {ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE}:
        raise DomainInvariantError("approval is no longer revocable")
    if actor_id != approval.issued_by:
        raise DomainInvariantError("approval actor does not match the trusted issuer")
    return replace(
        approval,
        decision=ApprovalDecision.REVOKED,
        revoked_at=timestamp,
        reason=reason,
        version=approval.version + 1,
    )


def expire_approval(
    approval: Approval,
    *,
    expected_version: int,
    now: Optional[datetime] = None,
) -> Approval:
    """把超过有效期且尚未消费的审批显式投影为 expired。"""

    timestamp = now or utc_now()
    if approval.version != expected_version:
        raise DomainInvariantError("approval version conflict")
    if approval.decision not in {ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE}:
        raise DomainInvariantError("approval is no longer expirable")
    if timestamp < approval.expires_at:
        raise DomainInvariantError("approval has not expired")
    return replace(
        approval,
        decision=ApprovalDecision.EXPIRED,
        reason="approval expired",
        version=approval.version + 1,
    )
