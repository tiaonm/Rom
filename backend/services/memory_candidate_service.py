"""记忆候选工作流：提出、检测冲突、由用户明确裁决。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from infrastructure.memory_candidate_store import MemoryCandidateStore
from services.memory_context_service import MEMORY_KINDS, SENSITIVITY_LEVELS, MemoryLedgerService


def _hash(value: dict) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class MemoryCandidateService:
    """候选服务从不直接信任模型；只有 review 接口能触发正式记忆写入。"""

    DECISIONS = {"accept_new", "replace_existing", "keep_existing", "task_exception"}

    def __init__(self, store: MemoryCandidateStore, ledger: MemoryLedgerService) -> None:
        self.store = store
        self.ledger = ledger

    def propose(self, task_id: str, *, content: str, subject_key: str, kind: str,
                source_type: str, source_ref: str | None, confidence: float,
                sensitivity: str, retention_hours: int, idempotency_key: str,
                actor_id: str, correlation_id: str):
        normalized = re.sub(r"\s+", " ", content).strip() if isinstance(content, str) else ""
        subject_key = subject_key.strip().lower() if isinstance(subject_key, str) else ""
        if not normalized or len(normalized) > 4000:
            raise ValueError("候选内容必须为 1 到 4000 个字符")
        if not re.fullmatch(r"[a-z0-9._:-]{1,96}", subject_key):
            raise ValueError("候选主题键格式无效")
        if kind not in MEMORY_KINDS:
            raise ValueError("候选记忆类型不受支持")
        if source_type not in {"model_suggestion", "user_suggestion"}:
            raise ValueError("候选来源类型不受支持")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise ValueError("候选置信度必须为 0 到 1")
        if sensitivity not in SENSITIVITY_LEVELS:
            raise ValueError("候选敏感等级不受支持")
        if not 1 <= retention_hours <= 168:
            raise ValueError("候选保留期限必须为 1 到 168 小时")
        source_ref = source_ref.strip() if isinstance(source_ref, str) else None
        if source_ref and len(source_ref) > 256:
            raise ValueError("候选来源引用不能超过 256 个字符")
        self.store.expire(task_id)
        content_bytes = normalized.encode("utf-8")
        content_hash = hashlib.sha256(content_bytes).hexdigest()
        conflicts = self.store.conflicts(task_id, subject_key=subject_key, kind=kind)
        expires_at = datetime.now(timezone.utc) + timedelta(hours=retention_hours)
        request = {"task_id": task_id, "content_hash": content_hash, "subject_key": subject_key,
                   "kind": kind, "source_type": source_type, "source_ref": source_ref,
                   "confidence_millis": round(float(confidence) * 1000), "sensitivity": sensitivity,
                   "retention_hours": retention_hours}
        return self.store.propose(
            task_id, content=content_bytes, content_hash=content_hash, subject_key=subject_key,
            kind=kind, source_type=source_type, source_ref=source_ref,
            confidence_millis=request["confidence_millis"], sensitivity=sensitivity,
            conflict_memory_ids=conflicts, expires_at=expires_at, idempotency_key=idempotency_key,
            request_hash=_hash(request), actor_id=actor_id, correlation_id=correlation_id,
        )

    def list(self, task_id: str, *, include_inactive: bool = False, limit: int = 100):
        if not 1 <= limit <= 200:
            raise ValueError("候选条数必须为 1 到 200")
        self.store.expire(task_id)
        return self.store.list(task_id, include_inactive=include_inactive, limit=limit)

    def review(self, task_id: str, candidate_id: str, *, expected_version: int,
               decision: str, selected_memory_id: str | None, reason: str | None,
               idempotency_key: str, actor_id: str, correlation_id: str):
        if decision not in self.DECISIONS:
            raise ValueError("候选审查决定不受支持")
        reason = reason.strip() if isinstance(reason, str) else None
        if reason and len(reason) > 512:
            raise ValueError("审查说明不能超过 512 个字符")
        candidate = self.store.get(task_id, candidate_id)
        request = {"task_id": task_id, "candidate_id": candidate_id,
                   "expected_version": expected_version, "decision": decision,
                   "selected_memory_id": selected_memory_id, "reason": reason}
        request_hash = _hash(request)
        # 已处理候选交给存储层做幂等重放，不重复创建正式记忆。
        if candidate.status != "pending":
            return self.store.review(
                task_id, candidate_id, expected_version=expected_version, decision=decision,
                decision_reason=reason, accepted_memory_id=None, idempotency_key=idempotency_key,
                request_hash=request_hash, actor_id=actor_id, correlation_id=correlation_id,
            )
        # 审查时重新读取冲突，防止候选提出后又新增同主题记忆造成竞态漏检。
        current_conflicts = self.store.conflicts(
            task_id, subject_key=candidate.subject_key, kind=candidate.kind
        )
        if decision == "accept_new" and current_conflicts:
            raise ValueError("候选与现有记忆冲突，请选择替换、保留旧值或建立任务例外")
        if decision == "replace_existing" and selected_memory_id not in current_conflicts:
            raise ValueError("替换决定必须精确指定一条冲突记忆")
        accepted = None
        if decision in {"accept_new", "replace_existing", "task_exception"}:
            accepted = self.ledger.record(
                task_id, content=candidate.content or "", kind=candidate.kind,
                subject_key=candidate.subject_key, source_type="user",
                source_ref=f"candidate:{candidate.candidate_id}", confidence=candidate.confidence,
                sensitivity=candidate.sensitivity, expires_at=None,
                supersedes_memory_id=selected_memory_id if decision == "replace_existing" else None,
                idempotency_key=f"candidate-accept:{candidate.candidate_id}:{idempotency_key}",
                actor_id=actor_id, correlation_id=correlation_id,
            )
        return self.store.review(
            task_id, candidate_id, expected_version=expected_version, decision=decision,
            decision_reason=reason, accepted_memory_id=accepted.memory_id if accepted else None,
            idempotency_key=idempotency_key, request_hash=request_hash,
            actor_id=actor_id, correlation_id=correlation_id,
        )
