"""任务锚点的纯领域契约。

TaskFrame 描述系统当前如何理解任务，TaskContract 描述怎样才算完成。
两者只表达用户意图，绝不能被执行层当作安全授权。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class EntityBinding:
    entity_id: str
    label: str
    entity_type: str
    value: str
    source: str
    confidence: float


@dataclass(frozen=True, slots=True)
class TaskFrame:
    task_id: str
    version: int
    current_understanding: str
    entities: tuple[EntityBinding, ...]
    confirmed_decisions: tuple[str, ...]
    hard_constraints: tuple[str, ...]
    soft_preferences: tuple[str, ...]
    prohibitions: tuple[str, ...]
    open_questions: tuple[str, ...]
    source_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TaskContract:
    task_id: str
    version: int
    acceptance_conditions: tuple[str, ...]
    expected_outputs: tuple[str, ...]
    completion_definition: str


@dataclass(frozen=True, slots=True)
class TaskAnchor:
    anchor_id: str
    task_id: str
    version: int
    frame: TaskFrame | None
    contract: TaskContract | None
    payload_hash: str
    created_by: str
    created_at: datetime
    available: bool = True
    replayed: bool = False


def entity_from_dict(value: dict[str, Any]) -> EntityBinding:
    """把已经过应用层校验的 JSON 转换为不可变领域对象。"""

    return EntityBinding(
        entity_id=str(value["entity_id"]),
        label=str(value["label"]),
        entity_type=str(value["entity_type"]),
        value=str(value["value"]),
        source=str(value["source"]),
        confidence=float(value["confidence"]),
    )
