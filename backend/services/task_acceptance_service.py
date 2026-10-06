"""把逐工具验证汇总为可解释、可确认的任务级验收。"""

from __future__ import annotations

import hashlib
import json

from domain.task_kernel import StepStatus, TaskStatus, VerificationVerdict
from infrastructure.task_acceptance_store import TaskAcceptanceStore
from infrastructure.task_event_store import TaskEventStore, TaskStoreError
from infrastructure.verification_store import VerificationStore
from services.task_anchor_service import TaskAnchorService


class TaskAcceptanceService:
    """机器只证明可确定检查；自然语言契约必须由用户明确验收。"""

    def __init__(self, task_store: TaskEventStore, verification_store: VerificationStore,
                 anchors: TaskAnchorService | None = None) -> None:
        self.tasks = task_store
        self.verifications = verification_store
        self.anchors = anchors
        self.store = TaskAcceptanceStore(task_store)

    def summary(self, task_id: str, *, anchor_version: int | None,
                anchor_hash: str | None, policy_version: str) -> dict:
        persisted = self.store.get(task_id)
        if persisted is not None:
            # 历史验收事实保持不变，当前证据可用性每次查询重新计算。
            return self._evidence_availability(persisted)
        task = self.tasks.get_task(task_id)
        steps = self.tasks.list_steps(task_id)
        tools = self.tasks.list_tool_calls(task_id)
        verification_items = [
            self.verifications.get_for_tool_call(item.tool_call_id) for item in tools
        ]
        machine_checks = []
        for index, tool in enumerate(tools):
            verification = verification_items[index]
            passed = bool(
                verification is not None
                and verification.verdict is VerificationVerdict.PASSED
            )
            machine_checks.append({
                "check_id": f"tool:{tool.tool_call_id}",
                "label": "安全预演通过独立验证" if tool.dry_run else "真实执行通过独立验证",
                "status": "passed" if passed else "pending",
                "source": "machine",
                "evidence_refs": list(verification.evidence_refs) if verification else [],
            })
        contract_checks = []
        if anchor_version is not None:
            if self.anchors is None:
                raise TaskStoreError("task anchor service is unavailable")
            anchor = self.anchors.get_version(task_id, anchor_version)
            if (
                anchor is None or not anchor.available or anchor.payload_hash != anchor_hash
                or anchor.contract is None
            ):
                raise TaskStoreError("bound task contract is unavailable or changed")
            contract_checks = [{
                "check_id": f"contract:{index}", "label": condition,
                "status": "awaiting_user", "source": "human", "evidence_refs": [],
            } for index, condition in enumerate(anchor.contract.acceptance_conditions)]
        ready = bool(
            steps and tools and len(tools) == len(steps)
            and all(item.status is StepStatus.SUCCEEDED for item in steps)
            and all(item is not None and item.verdict is VerificationVerdict.PASSED
                    for item in verification_items)
            and task.status in {TaskStatus.VERIFYING, TaskStatus.SUCCEEDED}
        )
        return self._evidence_availability({
            "task_id": task_id, "status": "awaiting_user" if ready and contract_checks else "pending",
            "ready": ready, "requires_human_confirmation": bool(contract_checks),
            "anchor_version": anchor_version, "anchor_hash": anchor_hash,
            "policy_version": policy_version, "checks": machine_checks + contract_checks,
            "evidence_count": sum(len(item["evidence_refs"]) for item in machine_checks),
            "limitations": [] if ready else ["仍有步骤或独立验证尚未完成"],
        })

    def _evidence_availability(self, summary):
        unavailable = 0
        checks = []
        for check in summary.get("checks", []):
            updated = dict(check)
            available = True
            for ref in check.get("evidence_refs", []):
                try:
                    record = self.tasks.read_payload(ref)
                    valid = (record.task_id == summary["task_id"] and record.status == "available"
                             and record.content is not None
                             and hashlib.sha256(record.content).hexdigest() == record.payload_hash)
                except TaskStoreError:
                    valid = False
                if not valid:
                    unavailable += 1
                    available = False
            updated["evidence_available"] = available
            checks.append(updated)
        available = summary.get("evidence_available", True) and unavailable == 0
        limitations = list(summary.get("limitations", []))
        if not available:
            limitations.append("部分证据已删除、失效或损坏，当前无法完整复核历史结果")
        return {**summary, "checks": checks, "evidence_available": available,
                "unavailable_evidence_count": unavailable,
                "ready": summary.get("ready", False) and available, "limitations": limitations}

    def complete(self, task_id: str, *, expected_task_version: int,
                 anchor_version: int | None, anchor_hash: str | None,
                 policy_version: str, human_confirmed: bool, actor_id: str,
                 correlation_id: str, idempotency_key: str) -> dict:
        request_hash = hashlib.sha256(json.dumps({
            "task_id": task_id, "expected_task_version": expected_task_version,
            "anchor_version": anchor_version, "anchor_hash": anchor_hash,
            "human_confirmed": human_confirmed,
        }, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")).hexdigest()
        # 必须先校验请求身份，不能因为任务已经成功就吞掉冲突请求。
        # 保留原哈希格式兼容已保存结果；确认人由存储层单独核对。
        replay = self.store.replay(task_id, idempotency_key=idempotency_key,
                                   request_hash=request_hash, actor_id=actor_id)
        if replay is not None:
            if replay.get("policy_version") != policy_version:
                raise TaskStoreError("acceptance policy differs from original request")
            return self._evidence_availability(replay)
        summary = self.summary(
            task_id, anchor_version=anchor_version, anchor_hash=anchor_hash,
            policy_version=policy_version,
        )
        if not summary["ready"]:
            raise TaskStoreError("task evidence is not ready for acceptance")
        if summary["requires_human_confirmation"] and not human_confirmed:
            raise TaskStoreError("task contract requires explicit user acceptance")
        if not summary["requires_human_confirmation"] and human_confirmed:
            raise TaskStoreError("restricted default task must use machine acceptance")
        if anchor_version is not None:
            current = self.anchors.current(task_id) if self.anchors else None
            if current is None or current.version != anchor_version or current.payload_hash != anchor_hash:
                raise TaskStoreError("task contract changed before acceptance")
        # 用户确认只改变人类可判断条件；机器检查仍以 Verifier 的事实为准。
        checks = [
            {**item, "status": "passed"}
            if item["source"] == "human" else item
            for item in summary["checks"]
        ]
        final_summary = {**summary, "status": "passed", "checks": checks, "limitations": []}
        final_tool = self.tasks.list_tool_calls(task_id)[-1]
        final_verification = self.verifications.get_for_tool_call(final_tool.tool_call_id)
        if final_verification is None:
            raise TaskStoreError("final verification is missing")
        commit = self.store.complete(
            task_id, expected_task_version=expected_task_version,
            summary=final_summary, final_verification=final_verification,
            anchor_version=anchor_version, anchor_hash=anchor_hash,
            policy_version=policy_version,
            confirmation_source="human" if human_confirmed else "machine",
            actor_id=actor_id, correlation_id=correlation_id,
            idempotency_key=idempotency_key, request_hash=request_hash,
        )
        return commit.result
