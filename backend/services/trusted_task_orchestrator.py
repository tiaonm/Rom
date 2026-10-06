"""两个可信工具的最小确定性编排器。

它只识别应用启动和文件整理两个固定模板，不接收模型生成的任意步骤。编排器
可以自动推进预演、入队和验证，但真实副作用始终停在精确审批前；Worker 仍是
独立进程，Verifier 仍从服务端保存的载荷独立作出判定。
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

from domain.execution_queue import ExecutionJobStatus
from domain.task_kernel import (
    ApprovalDecision,
    RiskLevel,
    StepStatus,
    TaskStatus,
    ToolCallStatus,
    utc_now,
)
from infrastructure.orchestration_store import OrchestrationNotFoundError, OrchestrationSpec, OrchestrationStore
from infrastructure.task_event_store import ProjectionVersionConflict
from services.execution_queue_service import ExecutionQueueService
from services.task_anchor_service import TaskAnchorService
from services.task_acceptance_service import TaskAcceptanceService
from services.task_application_service import PlanStepInput, TaskApplicationService, ToolCallProposalInput
from services.verification_service import VerificationService
from services.read_report_service import REPORT_TOOLS


def _canonical(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _derived_key(label: str, source: str) -> str:
    """内部命令使用稳定短键，避免外部幂等键加前缀后超过数据库长度。"""

    digest = hashlib.sha256(f"{label}:{source}".encode("utf-8")).hexdigest()
    return f"orch-{label}-{digest[:32]}"


class TrustedTaskOrchestrator:
    """用持久化投影驱动两步可信闭环，不在内存中保存进度。"""

    POLICY_VERSION = "trusted-tools-v1"

    TERMINAL_TASKS = {
        TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT,
    }

    def __init__(self, store: OrchestrationStore, tasks: TaskApplicationService,
                 queue: ExecutionQueueService, verifier: VerificationService,
                 anchors: TaskAnchorService | None = None) -> None:
        self.store = store
        self.tasks = tasks
        self.queue = queue
        self.verifier = verifier
        self.anchors = anchors
        # 验收门复用相同持久化内核，但与逐工具 Verifier 保持独立职责。
        self.acceptance = TaskAcceptanceService(
            tasks.store, verifier.store, anchors,
        )

    def start(self, *, goal: str, template_id: str, intent: dict,
              max_runtime_seconds: int, idempotency_key: str,
              correlation_id: str, actor_id: str) -> dict:
        """创建任务、冻结编排规格并生成固定的“预演→执行”计划。"""

        normalized = self._validate_intent(template_id, intent)
        if not 30 <= max_runtime_seconds <= 3600:
            raise ValueError("编排运行预算必须为 30 到 3600 秒")
        task_commit = self.tasks.create_task(
            goal=goal, idempotency_key=_derived_key("task", idempotency_key),
            correlation_id=correlation_id, actor_id=actor_id,
        )
        return self._configure(
            task_commit.task.task_id, expected_version=task_commit.task.version,
            template_id=template_id, normalized=normalized,
            max_runtime_seconds=max_runtime_seconds, idempotency_key=idempotency_key,
            correlation_id=correlation_id, actor_id=actor_id,
        )

    def start_for_task(self, task_id: str, *, expected_version: int,
                       template_id: str, intent: dict, max_runtime_seconds: int,
                       idempotency_key: str, correlation_id: str, actor_id: str,
                       organizer_metadata: dict | None = None) -> dict:
        """为工作台当前任务配置计划；不创建新 Task，也不覆盖用户原始目标。"""

        normalized = self._validate_intent(template_id, intent)
        # 仅限服务端用户流程注入；公共编排请求无此字段。随规格持久化以便刷新后仍可看明细。
        if organizer_metadata is not None:
            normalized["organizer_metadata"] = json.loads(json.dumps(organizer_metadata))
        if not 30 <= max_runtime_seconds <= 3600:
            raise ValueError("编排运行预算必须为 30 到 3600 秒")
        task = self.tasks.get_task(task_id)
        try:
            self.store.get_for_task(task_id)
        except OrchestrationNotFoundError:
            # 已存在规格时走下面的幂等回放；首次配置必须绑定用户看到的投影版本。
            if task.version != expected_version:
                raise ProjectionVersionConflict("任务已经变化，请刷新后重新确认执行计划")
            if task.status is not TaskStatus.CREATED or self.tasks.list_steps(task_id):
                raise ValueError("只有尚未生成计划的新任务可以配置可信编排")
        return self._configure(
            task_id, expected_version=expected_version, template_id=template_id,
            normalized=normalized, max_runtime_seconds=max_runtime_seconds,
            idempotency_key=idempotency_key, correlation_id=correlation_id, actor_id=actor_id,
        )

    def _configure(self, task_id: str, *, expected_version: int, template_id: str,
                   normalized: dict, max_runtime_seconds: int, idempotency_key: str,
                   correlation_id: str, actor_id: str) -> dict:
        """新旧入口复用同一配置流程；中断重试沿用原来的幂等键和版本。"""

        deadline_at = utc_now() + timedelta(seconds=max_runtime_seconds)
        anchor = self.anchors.current(task_id) if self.anchors is not None else None
        if anchor is not None:
            if not anchor.available or anchor.frame is None or anchor.contract is None:
                raise ValueError("任务锚点正文已删除或不可用，不能生成执行计划")
            if anchor.frame.open_questions:
                raise ValueError("任务锚点仍有待澄清问题，请确认后再生成执行计划")
            self._validate_hard_constraints(
                template_id, normalized, max_runtime_seconds,
                anchor.frame.hard_constraints,
            )
        if template_id == "application.launch":
            registry = getattr(self.tasks, "application_registry", None)
            if registry is not None and registry.get_allowed(normalized["application_id"]) is None:
                # 在规格与计划落库之前拦截未授信应用，避免留下
                # 必然无法完成预演的“半配置”任务。
                raise ValueError("应用尚未加入持久白名单，请先明确授信应用")
        if template_id == 'capability.sequence':
            registry = getattr(self.tasks, 'application_registry', None)
            for action in normalized['actions']:
                if action['tool_id'] == 'application.launch' and registry is not None and registry.get_allowed(action['intent']['application_id']) is None:
                    raise ValueError('组合计划包含尚未授信的应用，请先明确授信')
        rules = self._effective_rules(template_id, normalized, max_runtime_seconds)
        rules_hash = hashlib.sha256(_canonical(rules)).hexdigest()
        intent_bytes = _canonical(normalized)
        request_hash = hashlib.sha256(_canonical({
            "task_id": task_id, "template_id": template_id,
            "intent": normalized, "max_runtime_seconds": max_runtime_seconds,
            "anchor_version": anchor.version if anchor else None,
            "anchor_hash": anchor.payload_hash if anchor else None,
            "policy_version": self.POLICY_VERSION, "rules_hash": rules_hash,
        })).hexdigest()
        spec = self.store.create(
            task_id, template_id=template_id, intent=normalized,
            intent_bytes=intent_bytes, intent_hash=hashlib.sha256(intent_bytes).hexdigest(),
            anchor_version=anchor.version if anchor else None,
            anchor_hash=anchor.payload_hash if anchor else None,
            policy_version=self.POLICY_VERSION, rules_hash=rules_hash,
            max_steps=2 * len(normalized['actions']) if template_id == 'capability.sequence' else 2,
            max_replans=0, max_runtime_seconds=max_runtime_seconds,
            deadline_at=deadline_at,
            idempotency_key=idempotency_key, request_hash=request_hash, actor_id=actor_id,
        )
        self._ensure_plan(
            spec, expected_version=expected_version,
            correlation_id=correlation_id, actor_id=actor_id,
        )
        # 创建后立即推进到首个 Worker 队列，调用方无需手工串联五个接口。
        return self.advance(task_id, correlation_id=correlation_id, actor_id=actor_id)

    def deny(self, task_id: str, *, reason: str | None, idempotency_key: str,
             correlation_id: str, actor_id: str, expected_approval_id: str | None = None) -> dict:
        """拒绝当前精确审批并取消任务，网络重试不会重复决策。"""

        spec = self.store.get_for_task(task_id)
        approvals = self.tasks.list_approvals(task_id)
        if spec.template_id == 'capability.sequence':
            selected = next((a for a in approvals if a.approval_id == expected_approval_id), None)
            if selected is None or selected.decision not in {ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE, ApprovalDecision.DENIED, ApprovalDecision.REVOKED}:
                raise ValueError('拒绝操作必须绑定当前或已拒绝的审批 ID')
        actionable = [item for item in approvals if item.decision in {
            ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE,
        }]
        if len(actionable) > 1:
            raise ValueError("当前任务存在多个可操作审批，请人工复核")
        if actionable:
            approval = actionable[0]
            tool = self.tasks.get_tool_call(approval.tool_call_id)
            step = self.tasks.get_step(approval.step_id)
            # approved_once 表示批准事件已写入但 nonce 尚未消费，此时用 revoke
            # 显式关闭窗口；普通 pending 则记录为 deny。
            action = "revoke" if approval.decision is ApprovalDecision.APPROVED_ONCE else "deny"
            self.tasks.decide_approval(
                approval.approval_id, action,
                expected_approval_version=approval.version,
                expected_tool_call_version=tool.version,
                expected_step_version=step.version,
                idempotency_key=_derived_key(action, idempotency_key),
                correlation_id=correlation_id, actor_id=actor_id, reason=reason,
            )
        elif not any(item.decision in {ApprovalDecision.DENIED, ApprovalDecision.REVOKED}
                     for item in approvals):
            raise ValueError("当前任务没有可拒绝的审批")

        task = self.tasks.get_task(task_id)
        if task.status not in self.TERMINAL_TASKS:
            # 审批拒绝后不留下一个无法继续的 READY 步骤，而是将任务
            # 显式收束为 cancelled；若中间崩溃，同一请求可补齐此命令。
            self.tasks.execute_command(
                task_id, "cancel", expected_version=task.version,
                idempotency_key=_derived_key("deny-task", idempotency_key),
                correlation_id=correlation_id, actor_id=actor_id,
            )
        return self.snapshot(task_id)

    def advance(self, task_id: str, *, correlation_id: str, actor_id: str) -> dict:
        """执行所有无需用户授权的确定性转换，遇到 Worker 或审批边界即停止。"""

        spec = self.store.get_for_task(task_id)
        for _ in range(8):
            task = self.tasks.get_task(task_id)
            if task.status in self.TERMINAL_TASKS:
                return self.snapshot(task_id)
            if task.status is TaskStatus.PAUSED:
                # 暂停不是失败；只读返回当前状态，不能就绪步骤、验证或发放新工作。
                return self.snapshot(task_id, override_phase="paused", override_action="resume")
            binding_error = self._binding_error(spec)
            if binding_error is not None:
                # 锚点或服务端规则变化后，旧计划和旧审批都不再可消费。
                return self.snapshot(task_id, override_phase="stale_contract",
                                     override_action=binding_error)
            if utc_now() >= spec.deadline_at:
                # 预算到期是可恢复、可审计的真实状态转换，重启后仍保持 TIMED_OUT。
                self.tasks.execute_command(
                    task_id, "timeout", expected_version=task.version,
                    idempotency_key=_derived_key("timeout", spec.orchestration_id),
                    correlation_id=correlation_id, actor_id="system:orchestration-budget",
                )
                return self.snapshot(task_id)
            steps = self.tasks.list_steps(task_id)
            if not steps and task.status is TaskStatus.CREATED:
                # 如果进程在“保存规格”与“创建计划”之间中断，重启后
                # 使用原规格幂等键补齐计划，不创建第二个 Task。
                self._ensure_plan(
                    spec, expected_version=task.version,
                    correlation_id=correlation_id, actor_id=actor_id,
                )
                continue
            active = next((item for item in steps if item.status not in {
                StepStatus.SUCCEEDED, StepStatus.SKIPPED, StepStatus.CANCELLED,
            }), None)
            if active is None:
                if task.status is TaskStatus.VERIFYING:
                    summary = self._acceptance_summary(spec)
                    if summary["ready"] and not summary["requires_human_confirmation"]:
                        self.acceptance.complete(
                            task_id, expected_task_version=task.version,
                            anchor_version=spec.anchor_version, anchor_hash=spec.anchor_hash,
                            policy_version=spec.policy_version,
                            human_confirmed=False, actor_id="system:task-acceptance",
                            correlation_id=correlation_id,
                            idempotency_key=_derived_key("accept", task_id),
                        )
                        continue
                return self.snapshot(task_id)
            if active.status is StepStatus.PENDING:
                self.tasks.transition_step(
                    task_id, active.step_id, "ready", expected_task_version=task.version,
                    expected_step_version=active.version,
                    idempotency_key=_derived_key("ready", active.step_id),
                    correlation_id=correlation_id, actor_id=actor_id,
                )
                continue
            tool = next((item for item in self.tasks.list_tool_calls(task_id)
                         if item.step_id == active.step_id), None)
            if tool is None and active.status is StepStatus.READY:
                proposal = self._proposal(spec, active.ordinal)
                self.tasks.propose_tool_call(
                    task_id, proposal, expected_task_version=task.version,
                    expected_step_version=active.version,
                    idempotency_key=_derived_key("tool", active.step_id),
                    correlation_id=correlation_id, actor_id=actor_id,
                    approval_issuer=spec.created_by,
                )
                continue
            if tool is None:
                return self.snapshot(task_id, override_phase="attention_required",
                                     override_action="inspect_projection")
            if tool.status is ToolCallStatus.SUCCEEDED:
                is_final_step = active.ordinal == max(item.ordinal for item in steps)
                self.verifier.verify_tool_call(
                    tool.tool_call_id, correlation_id=correlation_id,
                    finalize_task=not is_final_step,
                )
                continue
            if tool.status is ToolCallStatus.AUTHORIZED:
                self._recheck_execution_policy(spec)
                jobs = self.queue.list_jobs(task_id)
                if not any(item.tool_call_id == tool.tool_call_id for item in jobs):
                    self.queue.enqueue(
                        tool.tool_call_id, expected_task_version=task.version,
                        expected_step_version=active.version,
                        expected_tool_call_version=tool.version,
                        idempotency_key=_derived_key("enqueue", tool.tool_call_id),
                        correlation_id=correlation_id, actor_id=actor_id,
                    )
                return self.snapshot(task_id)
            return self.snapshot(task_id)
        return self.snapshot(task_id, override_phase="attention_required",
                             override_action="advance_limit_reached")

    def approve(self, task_id: str, *, reason: str | None, idempotency_key: str,
                correlation_id: str, actor_id: str, expected_approval_id: str | None = None) -> dict:
        """批准当前精确票据、立即消费 nonce 并入队，nonce 永不返回给前端。"""

        self.store.get_for_task(task_id)
        spec = self.store.get_for_task(task_id)
        if spec.template_id == 'capability.sequence':
            # 组合计划有多个审批点。旧页面/重试绝不能把上一步的点击用于下一步。
            if not expected_approval_id:
                raise ValueError('组合计划审批必须绑定用户看到的 approval_id')
            expected = self.tasks.get_approval(expected_approval_id)
            if expected.task_id != task_id:
                raise ValueError('审批不属于该任务')
            if expected.decision is ApprovalDecision.CONSUMED:
                return self.snapshot(task_id)
            if expected.decision not in {ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE}:
                raise ValueError('审批已失效')
        binding_error = self._binding_error(spec)
        if binding_error is not None:
            raise ValueError("任务契约或执行规则已变化，旧审批已失效，请重新生成计划")
        self._recheck_execution_policy(spec)
        task = self.tasks.get_task(task_id)
        if task.status is TaskStatus.PAUSED or task.status in self.TERMINAL_TASKS:
            raise ValueError("暂停或已结束任务不能批准执行")
        pending = [item for item in self.tasks.list_approvals(task_id)
                   if item.decision in {ApprovalDecision.PENDING, ApprovalDecision.APPROVED_ONCE}]
        if not pending:
            # 网络重试可能发生在 nonce 已成功消费后；此时只返回当前投影，绝不再授权一次。
            consumed = [item for item in self.tasks.list_approvals(task_id)
                        if item.decision is ApprovalDecision.CONSUMED]
            if len(consumed) == 1:
                return self.advance(task_id, correlation_id=correlation_id, actor_id=actor_id)
        if len(pending) != 1:
            raise ValueError("当前任务必须恰好存在一个待处理审批")
        approval = pending[0]
        if spec.template_id == 'capability.sequence' and approval.approval_id != expected_approval_id:
            raise ValueError('当前审批已变化，请刷新后重新确认')
        tool = self.tasks.get_tool_call(approval.tool_call_id)
        step = self.tasks.get_step(approval.step_id)
        if approval.decision is ApprovalDecision.PENDING:
            decision = self.tasks.decide_approval(
                approval.approval_id, "approve",
                expected_approval_version=approval.version,
                expected_tool_call_version=tool.version,
                expected_step_version=step.version,
                idempotency_key=_derived_key("approve", idempotency_key),
                correlation_id=correlation_id, actor_id=actor_id, reason=reason,
            )
            approval, tool, step = decision.approval, decision.tool_call, self.tasks.get_step(step.step_id)
        if approval.decision is ApprovalDecision.APPROVED_ONCE:
            authorized = self.tasks.authorize_tool_call(
                tool.tool_call_id, approval_nonce=approval.nonce,
                expected_tool_call_version=tool.version,
                expected_approval_version=approval.version,
                expected_step_version=step.version,
                idempotency_key=_derived_key("authorize", idempotency_key),
                correlation_id=correlation_id, actor_id=actor_id,
            )
            tool = authorized.tool_call
        return self.advance(task_id, correlation_id=correlation_id, actor_id=actor_id)

    def snapshot(self, task_id: str, *, override_phase: str | None = None,
                 override_action: str | None = None) -> dict:
        """汇总前端所需的任务、预算、审批、队列和证据状态。"""

        spec = self.store.get_for_task(task_id)
        task = self.tasks.get_task(task_id)
        steps = self.tasks.list_steps(task_id)
        tools = self.tasks.list_tool_calls(task_id)
        approvals = self.tasks.list_approvals(task_id)
        jobs = self.queue.list_jobs(task_id)
        verification_items = [self.verifier.get_for_tool_call(item.tool_call_id) for item in tools]
        acceptance = self._acceptance_summary(spec)
        phase, action = self._phase(task, tools, approvals, jobs, acceptance)
        pending = next((item for item in approvals if item.decision is ApprovalDecision.PENDING), None)
        pending_tool = next((item for item in tools if pending and item.tool_call_id == pending.tool_call_id), None)
        return {
            "orchestration_id": spec.orchestration_id,
            "task_id": task_id,
            "template_id": spec.template_id,
            "phase": override_phase or phase,
            "next_action": override_action or action,
            "task_status": task.status.value,
            "task_version": task.version,
            "budget": {
                "max_steps": spec.max_steps, "max_replans": spec.max_replans,
                "max_runtime_seconds": spec.max_runtime_seconds,
                "deadline_at": spec.deadline_at.isoformat(),
            },
            "intent": spec.intent,
            # 产物仍位于可删除的输出载荷中，绝不复制进不可变事件正文。
            "report_result": self._report_result(spec, tools),
            "capability_results": self._capability_results(spec, tools),
            "capability_preview": self._capability_preview(spec, tools) if pending else None,
            "contract_binding": {
                "mode": "anchor" if spec.anchor_version is not None else "restricted_default",
                "anchor_version": spec.anchor_version,
                "anchor_hash": spec.anchor_hash,
                "policy_version": spec.policy_version,
                "rules_hash": spec.rules_hash,
                "valid": self._binding_error(spec) is None,
            },
            "steps": [{"step_id": item.step_id, "ordinal": item.ordinal,
                       "kind": item.kind, "status": item.status.value,
                       "version": item.version} for item in steps],
            "tool_calls": [{"tool_call_id": item.tool_call_id, "step_id": item.step_id,
                            "dry_run": item.dry_run, "status": item.status.value,
                            "parameter_hash": item.parameter_hash,
                            "resource_scope": list(item.resource_scope)} for item in tools],
            "jobs": [{"job_id": item.job_id, "tool_call_id": item.tool_call_id,
                      "status": item.status.value, "attempt": item.attempt,
                      "last_error_code": item.last_error_code} for item in jobs],
            "verifications": [{"tool_call_id": item.tool_call_id,
                               "verdict": item.verdict.value,
                               "evidence_refs": list(item.evidence_refs)}
                              for item in verification_items if item is not None],
            "acceptance": acceptance,
            "pending_approval": None if pending is None else {
                "approval_id": pending.approval_id,
                "expires_at": pending.expires_at.isoformat(),
                "risk_level": pending.risk_level.value,
                "parameter_hash": pending.parameter_hash,
                "resource_scope": list(pending_tool.resource_scope) if pending_tool else [],
            },
        }

    def evidence(self, task_id: str) -> dict:
        """返回任务级验收摘要；接口不暴露 Evidence 正文中的敏感内容。"""

        spec = self.store.get_for_task(task_id)
        return self._acceptance_summary(spec)

    def accept(self, task_id: str, *, expected_task_version: int,
               idempotency_key: str, correlation_id: str, actor_id: str) -> dict:
        """由用户确认自然语言验收条件；这不是执行权限授权。"""

        spec = self.store.get_for_task(task_id)
        binding_error = self._binding_error(spec)
        if binding_error is not None:
            raise ValueError("任务契约或执行规则已变化，不能验收旧结果")
        self.acceptance.complete(
            task_id, expected_task_version=expected_task_version,
            anchor_version=spec.anchor_version, anchor_hash=spec.anchor_hash,
            policy_version=spec.policy_version, human_confirmed=True,
            actor_id=actor_id, correlation_id=correlation_id,
            idempotency_key=idempotency_key,
        )
        return self.snapshot(task_id)

    def _acceptance_summary(self, spec: OrchestrationSpec) -> dict:
        return self.acceptance.summary(
            spec.task_id, anchor_version=spec.anchor_version,
            anchor_hash=spec.anchor_hash, policy_version=spec.policy_version,
        )

    def _capability_preview(self, spec, tools):
        if spec.template_id != 'capability.sequence':
            return None
        for tool in reversed(tools):
            if tool.dry_run and tool.output_payload_ref:
                record = self.tasks.store.read_payload(tool.output_payload_ref)
                available = record.status == 'available' and record.content is not None
                if available:
                    available = hashlib.sha256(record.content).hexdigest() == record.payload_hash
                return {'tool_id': tool.tool_id, 'available': available,
                        'output': json.loads(record.content) if available else None}
        return None

    def _capability_results(self, spec, tools):
        """组合任务的观察和产物按 ToolCall 展示，正文仍受可删除载荷状态约束。"""
        if spec.template_id != 'capability.sequence':
            return []
        results = []
        for tool in tools:
            if tool.dry_run or not tool.output_payload_ref:
                continue
            record = self.tasks.store.read_payload(tool.output_payload_ref)
            available = record.status == 'available' and record.content is not None
            if available:
                available = hashlib.sha256(record.content).hexdigest() == record.payload_hash
            results.append({'tool_call_id': tool.tool_call_id, 'tool_id': tool.tool_id,
                            'available': available, 'output': json.loads(record.content) if available else None})
        return results

    def _report_result(self, spec, tools):
        if spec.template_id not in REPORT_TOOLS:
            return None
        for tool in reversed(tools):
            if tool.output_payload_ref:
                record = self.tasks.store.read_payload(tool.output_payload_ref)
                if record.status != 'available' or record.content is None:
                    return {'available': False, 'reason': '报告正文已删除或不可用'}
                verification = self.verifier.get_for_tool_call(tool.tool_call_id)
                return {'available': True, 'tool_call_id': tool.tool_call_id,
                        'payload_ref': tool.output_payload_ref,
                        'verification': verification.verdict.value if verification else 'pending',
                        **json.loads(record.content)}
        return None

    def _proposal(self, spec: OrchestrationSpec, ordinal: int) -> ToolCallProposalInput:
        if spec.template_id == 'capability.sequence':
            action = spec.intent['actions'][ordinal // 2]
            spec = replace(spec, template_id=action['tool_id'], intent=action['intent'])
        dry_run = ordinal % 2 == 0
        payload = dict(spec.intent)
        if not dry_run:
            preceding_step = self.tasks.list_steps(spec.task_id)[ordinal - 1]
            preflight = next(item for item in self.tasks.list_tool_calls(spec.task_id)
                             if item.dry_run and item.step_id == preceding_step.step_id)
            output_record = self.tasks.store.read_payload(preflight.output_payload_ref or "")
            output = json.loads((output_record.content or b"").decode("utf-8"))
            hash_key = ('source_manifest_hash' if spec.template_id in REPORT_TOOLS else
                        "launch_manifest_hash" if spec.template_id == "application.launch" else "operation_manifest_hash")
            manifest_hash = output.get(hash_key)
            if not isinstance(manifest_hash, str):
                raise ValueError("预演结果缺少可绑定的清单哈希")
            payload.update({
                "preflight_tool_call_id": preflight.tool_call_id,
                "preflight_manifest_hash": manifest_hash,
            })
            # 真实适配器必须拿到预演生成的完整清单并自行重算哈希；
            # 只传一个哈希无法证明当前副作用仍与用户看到的预演一致。
            if spec.template_id == "application.launch":
                payload["launch_manifest"] = output.get("launch_manifest")
                payload["launch_manifest_hash"] = manifest_hash
            if spec.template_id == "file.organize":
                payload["rollback_required"] = True
                payload["operation_manifest"] = output.get("operation_manifest")
                payload["rollback_manifest"] = output.get("rollback_manifest")
                payload["rollback_manifest_hash"] = output.get("rollback_manifest_hash")
        if spec.template_id == "application.launch":
            scope = (f"application:{payload['application_id']}",)
            worker_profile = "process"
        else:
            scope = (f"directory:{Path(payload['root_path']).resolve(strict=False)}",)
            worker_profile = "filesystem"
        return ToolCallProposalInput(
            step_id=self.tasks.list_steps(spec.task_id)[ordinal].step_id,
            tool_id=spec.template_id, tool_version="1", input_schema_version=1,
            input_payload=payload, resource_scope=scope,
            risk_level=RiskLevel.LOW if dry_run else RiskLevel.HIGH,
            dry_run=dry_run, timeout_seconds=min(spec.max_runtime_seconds, 300),
            worker_profile=worker_profile,
        )

    def _ensure_plan(self, spec: OrchestrationSpec, *, expected_version: int,
                     correlation_id: str, actor_id: str) -> None:
        """以规格自带的幂等键创建计划，可用于启动中断后补写。"""

        if spec.template_id == 'capability.sequence':
            # 每项能力仍有独立预演/审批/执行/验证；只在上一步成功后创建后续调用。
            plan = []
            for action in spec.intent['actions']:
                for phase in ('preflight', 'execute'):
                    ordinal = len(plan)
                    plan.append(PlanStepInput(kind=f"{action['tool_id']}.{phase}",
                        acceptance_criteria=('独立 Verifier 通过', '复用精确审批及证据', f'规则哈希 {spec.rules_hash}'),
                        dependency_ordinals=(ordinal - 1,) if ordinal else (),
                        max_attempts=1, timeout_seconds=min(spec.max_runtime_seconds, 300)))
            self.tasks.create_plan(spec.task_id, tuple(plan), expected_version=expected_version,
                idempotency_key=_derived_key('plan', spec.idempotency_key), correlation_id=correlation_id, actor_id=actor_id)
            return
        binding = (
            f"锚点 v{spec.anchor_version} / {spec.anchor_hash}"
            if spec.anchor_version is not None else "无锚点受限兼容模式"
        )
        self.tasks.create_plan(
            spec.task_id,
            (
                PlanStepInput(
                    kind=f"{spec.template_id}.preflight",
                    acceptance_criteria=(
                        "预演输出通过独立 Verifier", "不产生真实副作用",
                        f"计划绑定 {binding}", f"规则哈希 {spec.rules_hash}",
                    ),
                    max_attempts=2, timeout_seconds=min(spec.max_runtime_seconds, 300),
                ),
                PlanStepInput(
                    kind=f"{spec.template_id}.execute",
                    acceptance_criteria=(
                        "执行结果通过独立 Verifier", "Evidence Package 已持久化",
                        f"执行前复核规则哈希 {spec.rules_hash}",
                    ),
                    dependency_ordinals=(0,), max_attempts=1,
                    timeout_seconds=min(spec.max_runtime_seconds, 300),
                ),
            ),
            expected_version=expected_version,
            idempotency_key=_derived_key("plan", spec.idempotency_key),
            correlation_id=correlation_id, actor_id=actor_id,
        )

    def _binding_error(self, spec: OrchestrationSpec) -> str | None:
        """复核计划绑定；返回的字符串同时是前端可操作的原因码。"""

        expected_rules = self._effective_rules(
            spec.template_id, spec.intent, spec.max_runtime_seconds
        )
        if (
            spec.policy_version != self.POLICY_VERSION
            or spec.rules_hash != hashlib.sha256(_canonical(expected_rules)).hexdigest()
        ):
            return "rebuild_plan_for_policy_change"
        if spec.anchor_version is None:
            return None
        if self.anchors is None:
            return "restore_contract_service"
        current = self.anchors.current(spec.task_id)
        if (
            current is None or not current.available
            or current.version != spec.anchor_version
            or current.payload_hash != spec.anchor_hash
        ):
            return "rebuild_plan_for_contract_change"
        return None

    def _recheck_execution_policy(self, spec: OrchestrationSpec) -> None:
        """真实执行入队前再校验可撤销的外部信任状态。"""

        if spec.template_id == 'capability.sequence':
            for action in spec.intent['actions']:
                self._recheck_execution_policy(replace(spec, template_id=action['tool_id'], intent=action['intent']))
            return
        if spec.template_id != "application.launch":
            return
        registry = getattr(self.tasks, "application_registry", None)
        if registry is not None and registry.get_allowed(spec.intent["application_id"]) is None:
            raise ValueError("应用已移出白名单或文件指纹变化，不能继续执行")

    @classmethod
    def _effective_rules(cls, template_id: str, intent: dict,
                         max_runtime_seconds: int) -> dict:
        """将当前服务端硬规则折叠成可哈希的确定性快照。"""

        common = {
            "policy_version": cls.POLICY_VERSION,
            "template_id": template_id,
            "max_runtime_seconds": max_runtime_seconds,
            "max_steps": 2,
            "max_replans": 0,
        }
        if template_id == 'capability.sequence':
            return {**common, 'max_steps': 2 * len(intent['actions']), 'sequence_schema': 1,
                    'actions': [cls._effective_rules(a['tool_id'], a['intent'], max_runtime_seconds) for a in intent['actions']]}
        if template_id in REPORT_TOOLS:
            return {**common, 'root_path': intent['root_path'], 'allow_read': True,
                    'report_schema': 1, 'document_parser_version': 2, 'network': False, 'subprocess': False,
                    'external_writes': False, 'max_entries': 64, 'max_bytes': 512 * 1024}
        if template_id == "application.launch":
            return {
                **common, "application_id": intent["application_id"],
                "arguments_hash": hashlib.sha256(_canonical(intent["arguments"])).hexdigest(),
                "allowlist_required": True, "shell_allowed": False, "max_arguments": 32,
            }
        return {
            **common, "root_path": intent["root_path"], "max_moves": 100,
            "overwrite_allowed": False, "rollback_required": True,
            "path_escape_allowed": False,
        }

    @staticmethod
    def _validate_hard_constraints(template_id: str, intent: dict,
                                   max_runtime_seconds: int,
                                   constraints: tuple[str, ...]) -> None:
        """只接受可确定编译的硬约束；自由文本不能被静默忽略。"""

        for raw in constraints:
            value = raw.strip()
            folded = value.casefold().replace(" ", "")
            if folded.startswith("runtime<=") and folded[9:].isdigit():
                if max_runtime_seconds > int(folded[9:]):
                    raise ValueError(f"运行预算超过硬约束：{value}")
                continue
            if template_id in REPORT_TOOLS:
                if folded == 'read_only=true':
                    continue
                if folded.startswith('root='):
                    expected = str(Path(value.split('=', 1)[1]).expanduser().resolve(strict=False))
                    if expected != intent['root_path']:
                        raise ValueError('报告读取目录与任务硬约束不一致')
                    continue
            if template_id == "file.organize":
                if folded in {"overwrite=false", "禁止覆盖", "不允许覆盖", "不得覆盖", "不覆盖",
                              "rollback=true", "必须回滚", "失败时回滚", "需要回滚"}:
                    continue
                if folded.startswith("root="):
                    expected = str(Path(value.split("=", 1)[1]).expanduser().resolve(strict=False))
                    if expected != intent["root_path"]:
                        raise ValueError("文件整理目录与任务硬约束不一致")
                    continue
                if folded.startswith("moves<=") and folded[7:].isdigit():
                    if len(intent["moves"]) > int(folded[7:]):
                        raise ValueError(f"文件移动数超过硬约束：{value}")
                    continue
            if template_id == "application.launch":
                if folded in {"allowlist=true", "仅允许白名单应用", "必须使用白名单应用",
                              "shell=false", "禁止shell"}:
                    continue
                if folded.startswith("application="):
                    if value.split("=", 1)[1].strip().casefold() != intent["application_id"].casefold():
                        raise ValueError("目标应用与任务硬约束不一致")
                    continue
                if folded.startswith("arguments<=") and folded[11:].isdigit():
                    if len(intent["arguments"]) > int(folded[11:]):
                        raise ValueError(f"启动参数数量超过硬约束：{value}")
                    continue
            raise ValueError(f"硬约束无法由当前可信工具确定性执行，请先澄清：{value}")

    @staticmethod
    def _validate_intent(template_id: str, intent: dict) -> dict:
        if template_id == 'capability.sequence':
            from services.capability_plan import validate_actions
            return validate_actions(intent, TrustedTaskOrchestrator._validate_intent)
        if not isinstance(intent, dict):
            raise ValueError("编排 intent 必须是 JSON 对象")
        if template_id in REPORT_TOOLS:
            from services.pdf_organizer_service import safe_directory
            if intent.get('allow_read') is not True:
                raise ValueError('请先明确允许只读访问所选目录；没有读取或创建任务')
            if not isinstance(intent.get('root_path'), str) or not intent['root_path'].strip():
                raise ValueError('还缺少要读取的资料/项目目录，请补充完整路径')
            if set(intent) != {'root_path', 'allow_read'}:
                raise ValueError('只读报告不接受额外命令、网络或写入参数')
            return {'root_path': str(safe_directory(intent['root_path'])), 'allow_read': True}
        if template_id == "application.launch":
            application_id = str(intent.get("application_id", "")).strip()
            arguments = intent.get("arguments", [])
            if not re.fullmatch(r"[A-Za-z0-9._ -]{1,96}", application_id):
                raise ValueError("application_id 格式无效")
            if (not isinstance(arguments, list) or len(arguments) > 32
                    or any(not isinstance(value, str) or len(value) > 512 for value in arguments)):
                raise ValueError("arguments 必须是不超过 32 项的字符串数组")
            return {"application_id": application_id, "arguments": arguments}
        if template_id == "file.organize":
            root = intent.get("root_path")
            moves = intent.get("moves")
            if not isinstance(root, str) or not Path(root).expanduser().is_absolute():
                raise ValueError("文件整理必须指定绝对 root_path")
            normalized_root = Path(root).expanduser().resolve(strict=False)
            if not isinstance(moves, list) or not 1 <= len(moves) <= 100:
                raise ValueError("文件整理 moves 必须包含 1 到 100 项")
            for item in moves:
                if not isinstance(item, dict):
                    raise ValueError("文件整理移动项必须是对象")
                for key in ("source", "destination"):
                    relative = item.get(key)
                    if not isinstance(relative, str) or not relative.strip() or Path(relative).is_absolute():
                        raise ValueError("文件整理只接受根目录内的相对路径")
                    try:
                        (normalized_root / relative).resolve(strict=False).relative_to(normalized_root)
                    except ValueError as exc:
                        raise ValueError("文件整理路径越过授权根目录") from exc
            return {"root_path": str(normalized_root), "moves": moves}
        raise ValueError("有限 Planner 目前只支持 application.launch 和 file.organize")

    @staticmethod
    def _phase(task, tools, approvals, jobs, acceptance) -> tuple[str, str]:
        if task.status is TaskStatus.SUCCEEDED:
            return "completed", "none"
        if task.status is TaskStatus.PAUSED:
            return "paused", "resume"
        if task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.TIMED_OUT}:
            return task.status.value, "inspect_evidence"
        if acceptance.get("ready") and acceptance.get("requires_human_confirmation"):
            return "awaiting_acceptance", "confirm_result"
        if any(item.decision is ApprovalDecision.PENDING for item in approvals):
            return "awaiting_approval", "approve_or_deny"
        if any(item.status is ExecutionJobStatus.LEASED for item in jobs):
            return "worker_running", "wait_worker"
        if any(item.status is ExecutionJobStatus.QUEUED for item in jobs):
            return "queued", "run_worker"
        if any(item.status is ToolCallStatus.SUCCEEDED for item in tools):
            return "verifying", "advance"
        return "planning", "advance"
