"""记忆账本与编译上下文的纯领域对象。

第一版记忆只属于一个任务，不跨任务推断用户画像；任何记忆都携带来源、
置信度、敏感等级和生命周期，模型输出不能直接把自己写成可信记忆。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class MemoryEntry:
    memory_id: str
    task_id: str
    kind: str
    subject_key: str | None
    content: str | None
    content_hash: str
    source_type: str
    source_ref: str | None
    confidence: float
    sensitivity: str
    status: str
    supersedes_memory_id: str | None
    created_by: str
    created_at: datetime
    expires_at: datetime | None
    deleted_at: datetime | None
    version: int
    usage_count: int
    last_used_at: datetime | None
    replayed: bool = False

    @property
    def available(self) -> bool:
        """编译器只消费仍有正文且生命周期有效的记忆。"""

        return self.status == "available" and self.content is not None


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """尚未获得用户确认的记忆候选，不能被 Context Compiler 消费。"""

    candidate_id: str
    task_id: str
    subject_key: str
    kind: str
    content: str | None
    content_hash: str
    source_type: str
    source_ref: str | None
    confidence: float
    sensitivity: str
    status: str
    conflict_memory_ids: tuple[str, ...]
    proposed_by: str
    created_at: datetime
    expires_at: datetime
    reviewed_by: str | None
    reviewed_at: datetime | None
    decision: str | None
    decision_reason: str | None
    accepted_memory_id: str | None
    version: int
    replayed: bool = False

    @property
    def pending(self) -> bool:
        return self.status == "pending" and self.content is not None


@dataclass(frozen=True, slots=True)
class ContextPackage:
    context_id: str
    task_id: str
    task_version: int
    anchor_version: int | None
    compiler_version: str
    purpose: str
    max_chars: int
    actual_chars: int
    memory_ids: tuple[str, ...]
    source_manifest: tuple[dict, ...]
    content: str | None
    content_hash: str
    created_by: str
    created_at: datetime
    expires_at: datetime
    deleted_at: datetime | None
    status: str
    available: bool = True
    replayed: bool = False
