"""TaskFrame/TaskContract 的应用层校验与版本编排。"""

from __future__ import annotations

import hashlib
import json
import re

from infrastructure.task_anchor_store import TaskAnchorStore
from infrastructure.conversation_anchor_lifecycle import ConversationAnchorLifecycle


class TaskAnchorService:
    """限制锚点大小和结构，并将一次修订原子写入两个可删除载荷。"""

    _LIST_FIELDS = {
        "confirmed_decisions": 32,
        "hard_constraints": 32,
        "soft_preferences": 32,
        "prohibitions": 32,
        "open_questions": 32,
        "source_refs": 32,
    }

    def __init__(self, store: TaskAnchorStore) -> None:
        self.store = store
        self.conversation = ConversationAnchorLifecycle(store.task_store)

    def current(self, task_id: str):
        return self.store.current(task_id)

    def get_version(self, task_id: str, version: int):
        """读取计划绑定时的锚点版本，供验收条件逐项展示。"""

        return self.store.get_version(task_id, version)

    def history(self, task_id: str, limit: int = 50):
        if not 1 <= limit <= 100:
            raise ValueError("任务锚点历史条数必须为 1 到 100")
        return self.store.history(task_id, limit)

    def revise(
        self,
        task_id: str,
        *,
        expected_version: int,
        frame: dict,
        contract: dict,
        idempotency_key: str,
        actor_id: str,
        correlation_id: str,
    ):
        if expected_version < 0:
            raise ValueError("任务锚点版本不能为负数")
        normalized_frame = self._frame(frame)
        normalized_contract = self._contract(contract)
        frame_payload = self._canonical(normalized_frame)
        contract_payload = self._canonical(normalized_contract)
        if len(frame_payload) > 64 * 1024 or len(contract_payload) > 32 * 1024:
            raise ValueError("任务锚点内容超出限制")
        combined = self._canonical(
            {"frame": normalized_frame, "contract": normalized_contract}
        )
        combined_hash = hashlib.sha256(combined).hexdigest()
        request_hash = hashlib.sha256(
            self._canonical(
                {
                    "task_id": task_id,
                    "expected_version": expected_version,
                    "payload_hash": combined_hash,
                }
            )
        ).hexdigest()
        return self.store.append(
            task_id,
            expected_version=expected_version,
            frame_payload=frame_payload,
            contract_payload=contract_payload,
            combined_hash=combined_hash,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
            actor_id=actor_id,
            correlation_id=correlation_id,
        )

    def _frame(self, value: dict) -> dict:
        if not isinstance(value, dict):
            raise ValueError("TaskFrame 必须是对象")
        understanding = self._text(
            value.get("current_understanding"), "当前理解", required=True, limit=4000
        )
        normalized = {"current_understanding": understanding}
        for field, maximum in self._LIST_FIELDS.items():
            normalized[field] = self._strings(value.get(field, []), field, maximum)
        entities = value.get("entities", [])
        if not isinstance(entities, list) or len(entities) > 64:
            raise ValueError("实体绑定最多 64 项")
        normalized_entities = []
        seen_ids = set()
        for item in entities:
            if not isinstance(item, dict):
                raise ValueError("实体绑定必须是对象")
            entity_id = self._text(item.get("entity_id"), "entity_id", True, 96)
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", entity_id) or entity_id in seen_ids:
                raise ValueError("entity_id 格式无效或重复")
            seen_ids.add(entity_id)
            confidence = item.get("confidence", 1.0)
            if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                raise ValueError("实体置信度必须在 0 到 1 之间")
            normalized_entities.append(
                {
                    "entity_id": entity_id,
                    "label": self._text(item.get("label"), "实体名称", True, 120),
                    "entity_type": self._text(item.get("entity_type"), "实体类型", True, 64),
                    "value": self._text(item.get("value"), "实体值", True, 1000),
                    "source": self._text(item.get("source", "user"), "实体来源", True, 200),
                    "confidence": float(confidence),
                }
            )
        normalized["entities"] = normalized_entities
        return normalized

    def _contract(self, value: dict) -> dict:
        if not isinstance(value, dict):
            raise ValueError("TaskContract 必须是对象")
        acceptance = self._strings(
            value.get("acceptance_conditions", []), "验收条件", 32
        )
        if not acceptance:
            raise ValueError("TaskContract 至少需要一条验收条件")
        return {
            "acceptance_conditions": acceptance,
            "expected_outputs": self._strings(
                value.get("expected_outputs", []), "预期输出", 32
            ),
            "completion_definition": self._text(
                value.get("completion_definition"), "完成定义", True, 2000
            ),
        }

    def _strings(self, value, name: str, maximum: int) -> list[str]:
        if not isinstance(value, list) or len(value) > maximum:
            raise ValueError(f"{name}最多 {maximum} 项")
        return [self._text(item, name, True, 1000) for item in value]

    @staticmethod
    def _text(value, name: str, required: bool, limit: int) -> str:
        if not isinstance(value, str):
            raise ValueError(f"{name}必须是字符串")
        normalized = value.strip()
        if required and not normalized:
            raise ValueError(f"{name}不能为空")
        if len(normalized) > limit:
            raise ValueError(f"{name}不能超过 {limit} 个字符")
        return normalized

    @staticmethod
    def _canonical(value: dict) -> bytes:
        return json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
