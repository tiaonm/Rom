"""隔离 Worker 队列的纯领域投影。

本模块不启动进程、不访问文件，只描述可恢复租约的持久化状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Optional

from domain.task_kernel import DomainInvariantError


class ExecutionJobStatus(str, Enum):
    QUEUED = "queued"
    LEASED = "leased"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class ExecutionJob:
    """一个 ToolCall 对应一个持久化执行任务。"""

    job_id: str
    task_id: str
    step_id: str
    tool_call_id: str
    worker_profile: str
    status: ExecutionJobStatus
    attempt: int
    max_attempts: int
    available_at: datetime
    version: int
    created_at: datetime
    updated_at: datetime
    leased_at: Optional[datetime] = None
    lease_expires_at: Optional[datetime] = None
    lease_token_hash: Optional[str] = None
    worker_id: Optional[str] = None
    last_error_code: Optional[str] = None

    def __post_init__(self) -> None:
        for name in ("job_id", "task_id", "step_id", "tool_call_id", "worker_profile"):
            if not str(getattr(self, name)).strip():
                raise DomainInvariantError(f"{name} must not be empty")
        if self.attempt < 0 or self.max_attempts < 1 or self.attempt > self.max_attempts:
            raise DomainInvariantError("execution attempt budget is invalid")
        if self.version < 1:
            raise DomainInvariantError("execution job version must be positive")
        for name in ("available_at", "created_at", "updated_at", "leased_at", "lease_expires_at"):
            value = getattr(self, name)
            if value is not None and (value.tzinfo is None or value.utcoffset() != timedelta(0)):
                raise DomainInvariantError(f"{name} must be timezone-aware UTC")
        if self.status is ExecutionJobStatus.LEASED:
            if not self.lease_token_hash or not self.worker_id or self.lease_expires_at is None:
                raise DomainInvariantError("leased job needs worker, token hash and expiry")
