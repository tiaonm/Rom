"""可信任务内核的应用服务。

本层位于 HTTP 路由和领域/持久化之间：路由不直接操作数据库，事件存储也
不解析用户命令。所有状态变化必须先经过领域状态机，再以同一事务写入事件
和当前状态投影。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from domain.task_kernel import (
    Approval,
    ApprovalDecision,
    RiskLevel,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    ToolCall,
    ToolCallStatus,
    consume_approval,
    decide_approval,
    expire_approval,
    hash_resource_scope,
    new_uuid7,
    revoke_approval,
    transition_task,
    transition_step,
    transition_tool_call,
    utc_now,
)
from infrastructure.task_event_store import (
    ApprovalCommit,
    StoredTaskEvent,
    StepCommit,
    TaskCommit,
    TaskEventStore,
    ToolCallCommit,
)


def _request_hash(payload: dict) -> str:
    """计算服务端可信请求哈希，不能直接接受客户端声称的哈希值。"""

    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class PlanStepInput:
    """创建有限计划所需的客户端无关输入。"""

    kind: str
    acceptance_criteria: tuple[str, ...]
    dependency_ordinals: tuple[int, ...] = ()
    input_refs: tuple[str, ...] = ()
    max_attempts: int = 1
    timeout_seconds: int = 60


@dataclass(frozen=True, slots=True)
class PlannedTask:
    """计划命令提交结果及对应 Step 当前投影。"""

    commit: TaskCommit
    steps: tuple[Step, ...]


@dataclass(frozen=True, slots=True)
class ToolCallProposalInput:
    """创建工具调用提议所需的受限输入，不包含客户端自报哈希。"""

    step_id: str
    tool_id: str
    tool_version: str
    input_schema_version: int
    input_payload: dict
    resource_scope: tuple[str, ...]
    risk_level: RiskLevel
    dry_run: bool
    timeout_seconds: int
    worker_profile: str
    approval_ttl_seconds: int = 300


class TaskApplicationService:
    """编排任务创建、查询和受版本保护的状态命令。"""

    _COMMANDS = {
        "pause": (TaskStatus.PAUSED, "task.paused"),
        "resume": (TaskStatus.RUNNING, "task.resumed"),
        "cancel": (TaskStatus.CANCELLED, "task.cancelled"),
        # 超时由服务端预算触发并持久化，不能只作为前端提示存在。
        "timeout": (TaskStatus.TIMED_OUT, "task.timed_out"),
    }

    def __init__(self, store: TaskEventStore, application_registry: Any | None = None) -> None:
        self.store = store
        # 生产环境注入经过用户双确认的本地白名单；测试可省略以保持纯领域测试。
        self.application_registry = application_registry

    def create_task(
        self,
        *,
        goal: str,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
        deadline_at: Optional[datetime] = None,
        contract_version: int = 1,
    ) -> TaskCommit:
        """创建任务及首个事件；重复请求回放首次创建结果。"""

        normalized_goal = goal.strip()
        if not normalized_goal:
            raise ValueError("任务目标不能为空")
        if len(normalized_goal) > 10_000:
            raise ValueError("任务目标不能超过 10000 个字符")

        task = Task(
            task_id=new_uuid7(),
            goal_payload_ref=f"payload:{new_uuid7()}",
            contract_version=contract_version,
            deadline_at=deadline_at,
        )
        request_hash = _request_hash(
            {
                "command": "create",
                "goal": normalized_goal,
                "deadline_at": deadline_at,
                "contract_version": contract_version,
            }
        )
        return self.store.create_task(
            task,
            normalized_goal.encode("utf-8"),
            actor_type="user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def get_task(self, task_id: str) -> Task:
        """读取任务状态投影，不返回目标正文。"""

        return self.store.get_task(task_id)

    def list_tasks(self, limit: int = 50) -> list[Task]:
        """返回任务投影摘要；目标正文仍不随列表接口返回。"""

        if not 1 <= limit <= 100:
            raise ValueError("任务列表条数必须为 1 到 100")
        return self.store.list_tasks(limit)

    def list_events(self, task_id: str) -> list[StoredTaskEvent]:
        """返回任务的不可变事件信封历史。"""

        # 先读取投影，让不存在的任务统一返回 TaskNotFoundError。
        self.store.get_task(task_id)
        return self.store.list_events(task_id)

    def list_steps(self, task_id: str) -> list[Step]:
        """读取任务的有限计划投影。"""

        return self.store.list_steps(task_id)

    def get_step(self, step_id: str) -> Step:
        """读取单个 Step 当前投影。"""

        return self.store.get_step(step_id)

    def transition_step(
        self,
        task_id: str,
        step_id: str,
        command: str,
        *,
        expected_task_version: int,
        expected_step_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
    ) -> StepCommit:
        """执行目前可由控制面安全决定的 ready/cancel Step 命令。"""

        if command not in {"ready", "cancel"}:
            raise ValueError("不支持的步骤命令")
        request_hash = _request_hash(
            {
                "command": f"step.{command}",
                "task_id": task_id,
                "step_id": step_id,
                "expected_task_version": expected_task_version,
                "expected_step_version": expected_step_version,
            }
        )
        scope = f"step.commit:{step_id}:step.{command}"
        replay = self.store.replay_idempotency(scope, idempotency_key, request_hash)
        if replay is not None:
            return StepCommit(replay.task, replay.event, self.store.get_step(step_id), True)

        task = self.store.get_task(task_id)
        if task.version != expected_task_version:
            raise ValueError("任务版本冲突")
        current = self.store.get_step(step_id)
        if current.task_id != task_id:
            raise ValueError("step_id 不属于该任务")
        if command == "ready":
            dependency_states = {
                item.step_id: item.status for item in self.store.list_steps(task_id)
            }
            dependencies_succeeded = all(
                dependency_states.get(value) is StepStatus.SUCCEEDED
                for value in current.dependency_ids
            )
            updated = transition_step(
                current,
                StepStatus.READY,
                expected_version=expected_step_version,
                dependencies_succeeded=dependencies_succeeded,
            )
        else:
            if current.status not in {
                StepStatus.PENDING,
                StepStatus.READY,
                StepStatus.AWAITING_APPROVAL,
            }:
                raise ValueError("运行中或已结束步骤不能由控制面直接取消")
            updated = transition_step(
                current,
                StepStatus.CANCELLED,
                expected_version=expected_step_version,
            )
        return self.store.commit_step(
            updated,
            expected_task_version=expected_task_version,
            expected_step_version=expected_step_version,
            event_type=f"step.{command}",
            actor_type="user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def get_tool_call(self, tool_call_id: str) -> ToolCall:
        """读取工具调用投影；输入正文仍留在可删除载荷层。"""

        return self.store.get_tool_call(tool_call_id)

    def list_tool_calls(self, task_id: str) -> list[ToolCall]:
        """读取任务下的全部工具调用投影。"""

        return self.store.list_tool_calls(task_id)

    def get_approval(self, approval_id: str) -> Approval:
        """读取审批绑定与决定，不返回工具输入正文。"""

        return self.store.get_approval(approval_id)

    def list_approvals(self, task_id: str) -> list[Approval]:
        """读取任务下的审批投影。"""

        return self.store.list_approvals(task_id)

    def propose_tool_call(
        self,
        task_id: str,
        proposal: ToolCallProposalInput,
        *,
        expected_task_version: int,
        expected_step_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
        approval_issuer: str | None = None,
    ) -> ToolCallCommit:
        """建立 ToolCall 与可选 Approval，绝不在本方法执行真实工具。"""

        tool_id = proposal.tool_id.strip()
        tool_version = proposal.tool_version.strip()
        worker_profile = proposal.worker_profile.strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", tool_id):
            raise ValueError("tool_id 格式无效")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", tool_version):
            raise ValueError("tool_version 格式无效")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", worker_profile):
            raise ValueError("worker_profile 格式无效")
        if not 1 <= proposal.input_schema_version <= 10_000:
            raise ValueError("input_schema_version 超出限制")
        if not 1 <= proposal.timeout_seconds <= 3600:
            raise ValueError("工具超时必须为 1 到 3600 秒")
        if not 30 <= proposal.approval_ttl_seconds <= 900:
            raise ValueError("审批有效期必须为 30 到 900 秒")

        resource_scope = tuple(
            dict.fromkeys(value.strip() for value in proposal.resource_scope if value.strip())
        )
        if not 1 <= len(resource_scope) <= 32 or any(len(value) > 1024 for value in resource_scope):
            raise ValueError("资源范围必须包含 1 到 32 个、每个不超过 1024 字的精确条目")
        if not isinstance(proposal.input_payload, dict):
            raise ValueError("工具输入必须是 JSON 对象")
        # 服务端可在真实执行前注入经过验证的预演清单；审批哈希绑定注入后的完整参数。
        effective_input_payload = dict(proposal.input_payload)
        input_payload = json.dumps(
            effective_input_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(input_payload) > 256 * 1024:
            raise ValueError("工具输入不能超过 256 KiB")

        if tool_id == "file.organize" and tool_version == "1":
            # 文件工具使用单一绝对根目录；精确授权不能扩大为多个模糊目录。
            root_value = effective_input_payload.get("root_path")
            moves = effective_input_payload.get("moves")
            if not isinstance(root_value, str) or not Path(root_value).expanduser().is_absolute():
                raise ValueError("file.organize root_path 必须是绝对路径")
            normalized_root = Path(root_value).expanduser().resolve(strict=False)
            if resource_scope != (f"directory:{normalized_root}",):
                raise ValueError("file.organize 必须精确授权唯一根目录")
            if not isinstance(moves, list) or not 1 <= len(moves) <= 100:
                raise ValueError("file.organize 必须包含 1 到 100 条移动计划")
            for item in moves:
                if not isinstance(item, dict):
                    raise ValueError("file.organize 移动计划必须是对象")
                for key in ("source", "destination"):
                    relative = item.get(key)
                    if not isinstance(relative, str) or not relative.strip() or Path(relative).is_absolute():
                        raise ValueError("file.organize 只接受根目录内的相对路径")
                    try:
                        (normalized_root / relative).resolve(strict=False).relative_to(normalized_root)
                    except ValueError as exc:
                        raise ValueError("file.organize 路径越过授权根目录") from exc
            if not proposal.dry_run:
                # 真实移动必须引用已经验证的预演清单；当前 Adapter 仍会拒绝执行。
                manifest_hash = effective_input_payload.get("preflight_manifest_hash")
                preflight_id = effective_input_payload.get("preflight_tool_call_id")
                if proposal.risk_level not in {RiskLevel.HIGH, RiskLevel.CRITICAL}:
                    raise ValueError("真实文件整理必须进入高风险精确审批")
                if not isinstance(manifest_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_hash):
                    raise ValueError("真实文件整理必须绑定预演清单哈希")
                if not isinstance(preflight_id, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{8,96}", preflight_id):
                    raise ValueError("真实文件整理必须绑定预演 ToolCall")
                if effective_input_payload.get("rollback_required") is not True:
                    raise ValueError("真实文件整理必须要求回滚清单")
                # 不接受客户端凭空声明的哈希：必须能追溯到已通过独立验证的 dry-run。
                from domain.task_kernel import VerificationVerdict
                from infrastructure.verification_store import VerificationStore

                try:
                    preflight = self.store.get_tool_call(preflight_id)
                    verification = VerificationStore(self.store).get_for_tool_call(preflight_id)
                    preflight_input_record = self.store.read_payload(preflight.input_payload_ref)
                    preflight_output_record = self.store.read_payload(preflight.output_payload_ref or "")
                    preflight_input = json.loads((preflight_input_record.content or b"").decode("utf-8"))
                    preflight_output = json.loads((preflight_output_record.content or b"").decode("utf-8"))
                except Exception as exc:
                    raise ValueError("找不到可复核的文件整理预演结果") from exc
                if (
                    preflight.tool_id != tool_id
                    or preflight.tool_version != tool_version
                    or not preflight.dry_run
                    or preflight.status is not ToolCallStatus.SUCCEEDED
                    or verification is None
                    or verification.verdict is not VerificationVerdict.PASSED
                ):
                    raise ValueError("预演 ToolCall 尚未通过独立验证")
                if (
                    preflight_input.get("root_path") != root_value
                    or preflight_input.get("moves") != moves
                    or preflight.resource_scope != resource_scope
                    or preflight_output.get("operation_manifest_hash") != manifest_hash
                ):
                    raise ValueError("真实文件整理参数与已验证预演清单不一致")
                effective_input_payload["operation_manifest"] = preflight_output.get(
                    "operation_manifest"
                )
                effective_input_payload["rollback_manifest"] = preflight_output.get(
                    "rollback_manifest"
                )

        if tool_id == "application.launch" and tool_version == "1":
            application_id = str(effective_input_payload.get("application_id", "")).strip()
            arguments = effective_input_payload.get("arguments", [])
            if not re.fullmatch(r"[A-Za-z0-9._ -]{1,96}", application_id):
                raise ValueError("application.launch application_id 格式无效")
            if (
                not isinstance(arguments, list)
                or len(arguments) > 32
                or any(not isinstance(value, str) or len(value) > 512 for value in arguments)
            ):
                raise ValueError("application.launch arguments 超出限制")
            if resource_scope != (f"application:{application_id}",):
                raise ValueError("application.launch 必须精确授权唯一应用")
            if worker_profile != "process":
                raise ValueError("application.launch 必须由 process Worker 执行")

            if proposal.dry_run:
                if self.application_registry is not None:
                    # 路径和文件指纹只能从持久白名单生成，客户端不能自行指定可执行文件。
                    entry = self.application_registry.get_allowed(application_id)
                    if entry is None:
                        raise ValueError("应用尚未加入或已不再满足持久白名单")
                    executable = Path(entry["path"]).resolve(strict=True)
                    stat = executable.stat()
                    launch_manifest = {
                        "schema_version": 1,
                        "tool_id": tool_id,
                        "tool_version": tool_version,
                        "application_id": application_id,
                        "executable_path": str(executable),
                        "executable_sha256": self.application_registry.calculate_sha256(executable),
                        "file_size": stat.st_size,
                        "file_mtime_ns": stat.st_mtime_ns,
                        "arguments": arguments,
                    }
                    effective_input_payload["launch_manifest"] = launch_manifest
                    effective_input_payload["launch_manifest_hash"] = hashlib.sha256(
                        json.dumps(
                            launch_manifest,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ).encode("utf-8")
                    ).hexdigest()
            else:
                if proposal.risk_level not in {RiskLevel.HIGH, RiskLevel.CRITICAL}:
                    raise ValueError("真实应用启动必须进入高风险精确审批")
                preflight_id = effective_input_payload.get("preflight_tool_call_id")
                manifest_hash = effective_input_payload.get("preflight_manifest_hash")
                if not isinstance(preflight_id, str) or not re.fullmatch(
                    r"[A-Za-z0-9:_-]{8,96}", preflight_id
                ):
                    raise ValueError("真实应用启动必须绑定预演 ToolCall")
                if not isinstance(manifest_hash, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", manifest_hash
                ):
                    raise ValueError("真实应用启动必须绑定预演清单哈希")
                from domain.task_kernel import VerificationVerdict
                from infrastructure.verification_store import VerificationStore

                try:
                    preflight = self.store.get_tool_call(preflight_id)
                    verification = VerificationStore(self.store).get_for_tool_call(preflight_id)
                    preflight_input = json.loads(
                        (self.store.read_payload(preflight.input_payload_ref).content or b"").decode("utf-8")
                    )
                    preflight_output = json.loads(
                        (self.store.read_payload(preflight.output_payload_ref or "").content or b"").decode("utf-8")
                    )
                except Exception as exc:
                    raise ValueError("找不到可复核的应用启动预演结果") from exc
                launch_manifest = preflight_output.get("launch_manifest")
                if (
                    preflight.tool_id != tool_id
                    or preflight.tool_version != tool_version
                    or not preflight.dry_run
                    or preflight.status is not ToolCallStatus.SUCCEEDED
                    or verification is None
                    or verification.verdict is not VerificationVerdict.PASSED
                ):
                    raise ValueError("应用启动预演尚未通过独立验证")
                if (
                    preflight_input.get("application_id") != application_id
                    or preflight_input.get("arguments", []) != arguments
                    or preflight.resource_scope != resource_scope
                    or preflight_output.get("launch_manifest_hash") != manifest_hash
                    or not isinstance(launch_manifest, dict)
                ):
                    raise ValueError("真实应用启动参数与已验证预演清单不一致")
                # 审批参数哈希绑定服务端复制的完整清单，无法被客户端换成其他 EXE。
                effective_input_payload["launch_manifest"] = launch_manifest
                effective_input_payload["launch_manifest_hash"] = manifest_hash

        # 报告能力也校验通用 ToolCall 入口，防止绕过编排接口自降风险或换目录。
        from services.read_report_service import REPORT_TOOLS, validate_proposal
        if tool_id in REPORT_TOOLS:
            validate_proposal(self.store, task_id, proposal, resource_scope)

        # 策略校验和服务端清单注入完成后重新生成正文；授权哈希覆盖最终执行参数。
        input_payload = json.dumps(
            effective_input_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(input_payload) > 256 * 1024:
            raise ValueError("工具输入不能超过 256 KiB")

        request_hash = _request_hash(
            {
                "command": "tool_call.propose",
                **({"approval_issuer": approval_issuer} if approval_issuer is not None else {}),
                "task_id": task_id,
                "expected_task_version": expected_task_version,
                "expected_step_version": expected_step_version,
                "step_id": proposal.step_id,
                "tool_id": tool_id,
                "tool_version": tool_version,
                "input_schema_version": proposal.input_schema_version,
                "input_payload": effective_input_payload,
                "resource_scope": resource_scope,
                "risk_level": proposal.risk_level.value,
                "dry_run": proposal.dry_run,
                "timeout_seconds": proposal.timeout_seconds,
                "worker_profile": worker_profile,
                "approval_ttl_seconds": proposal.approval_ttl_seconds,
            }
        )
        # 提议成功后 Step 会离开 READY，因此必须在状态校验前处理安全重放。
        replay = self.store.replay_idempotency(
            f"tool_call.propose:{task_id}", idempotency_key, request_hash
        )
        if replay is not None:
            replayed_tool = self.store.get_tool_call(replay.event.event.causation_id or "")
            replayed_approval = (
                self.store.get_approval(replayed_tool.approval_id)
                if replayed_tool.approval_id
                else None
            )
            return ToolCallCommit(
                replay.task, replay.event, replayed_tool, replayed_approval, True
            )

        task = self.store.get_task(task_id)
        if task.version != expected_task_version:
            raise ValueError(
                f"任务版本冲突: expected={expected_task_version}, stored={task.version}"
            )
        try:
            planned_step = self.store.get_step(proposal.step_id)
        except Exception:
            raise ValueError("step_id 不属于该任务的有限计划")
        if planned_step.task_id != task_id:
            raise ValueError("step_id 不属于该任务的有限计划")
        if planned_step.status is not StepStatus.READY:
            raise ValueError("只有 READY 步骤可以提出工具调用")
        if planned_step.version != expected_step_version:
            raise ValueError("步骤版本冲突")

        parameter_hash = hashlib.sha256(input_payload).hexdigest()
        tool_call_id = new_uuid7()
        approval_id = None if proposal.risk_level is RiskLevel.LOW else new_uuid7()
        status = (
            ToolCallStatus.AUTHORIZED
            if proposal.risk_level is RiskLevel.LOW
            else ToolCallStatus.AWAITING_APPROVAL
        )
        tool_call = ToolCall(
            tool_call_id=tool_call_id,
            task_id=task_id,
            step_id=proposal.step_id,
            tool_id=tool_id,
            tool_version=tool_version,
            input_schema_version=proposal.input_schema_version,
            input_payload_ref=f"payload:{new_uuid7()}",
            parameter_hash=parameter_hash,
            resource_scope=resource_scope,
            risk_level=proposal.risk_level,
            dry_run=proposal.dry_run,
            idempotency_key=idempotency_key,
            timeout_seconds=proposal.timeout_seconds,
            worker_profile=worker_profile,
            status=status,
            task_version=expected_task_version,
            approval_id=approval_id,
        )
        approval = None
        if approval_id is not None:
            now = utc_now()
            approval = Approval(
                approval_id=approval_id,
                task_id=task_id,
                step_id=proposal.step_id,
                tool_call_id=tool_call_id,
                tool_version=tool_version,
                task_version=expected_task_version,
                parameter_hash=parameter_hash,
                resource_scope_hash=hash_resource_scope(resource_scope),
                risk_level=proposal.risk_level,
                decision=ApprovalDecision.PENDING,
                # 调度者和审批主体分离；参数只由服务端编排器提供，HTTP 输入无此字段。
                issued_by=approval_issuer or actor_id,
                issued_at=now,
                expires_at=now + timedelta(seconds=proposal.approval_ttl_seconds),
                nonce=secrets.token_urlsafe(32),
            )

        # 中高风险调用进入等待审批；低风险调用保持 READY，等待后续调度入队。
        persisted_step = planned_step
        if approval is not None:
            persisted_step = transition_step(
                planned_step,
                StepStatus.AWAITING_APPROVAL,
                expected_version=expected_step_version,
            )

        return self.store.propose_tool_call(
            tool_call,
            approval,
            persisted_step,
            input_payload,
            expected_task_version=expected_task_version,
            expected_step_version=expected_step_version,
            actor_type="user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def decide_approval(
        self,
        approval_id: str,
        action: str,
        *,
        expected_approval_version: int,
        expected_tool_call_version: int,
        expected_step_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
        reason: Optional[str] = None,
    ) -> ApprovalCommit:
        """审批、拒绝、撤销或显式过期一次性授权。"""

        if actor_id.startswith("model:"):
            raise ValueError("模型身份不得形成安全授权")
        normalized_reason = (reason or "").strip() or None
        if normalized_reason is not None and len(normalized_reason) > 500:
            raise ValueError("审批原因不能超过 500 个字符")
        if action not in {"approve", "deny", "revoke", "expire"}:
            raise ValueError("不支持的审批动作")
        request_hash = _request_hash(
            {
                "command": f"approval.{action}",
                "approval_id": approval_id,
                "expected_approval_version": expected_approval_version,
                "expected_tool_call_version": expected_tool_call_version,
                "expected_step_version": expected_step_version,
                "reason": normalized_reason,
            }
        )
        # 事件类型按命令命名，保证“批准时恰好过期”的重试仍命中同一幂等作用域。
        event_type = f"approval.{action}"
        scope = f"approval.commit:{approval_id}:{event_type}"
        replay = self.store.replay_idempotency(scope, idempotency_key, request_hash)
        if replay is not None:
            current_approval = self.store.get_approval(approval_id)
            return ApprovalCommit(
                replay.task,
                replay.event,
                current_approval,
                self.store.get_tool_call(current_approval.tool_call_id),
                True,
            )

        current = self.store.get_approval(approval_id)
        tool_call = self.store.get_tool_call(current.tool_call_id)
        step = self.store.get_step(current.step_id)
        if action == "approve":
            updated = decide_approval(
                current,
                ApprovalDecision.APPROVED_ONCE,
                actor_id=actor_id,
                expected_version=expected_approval_version,
                reason=normalized_reason,
            )
        elif action == "deny":
            updated = decide_approval(
                current,
                ApprovalDecision.DENIED,
                actor_id=actor_id,
                expected_version=expected_approval_version,
                reason=normalized_reason,
            )
        elif action == "revoke":
            updated = revoke_approval(
                current,
                actor_id=actor_id,
                expected_version=expected_approval_version,
                reason=normalized_reason,
            )
        else:
            updated = expire_approval(current, expected_version=expected_approval_version)

        updated_tool = tool_call
        updated_step = step
        if updated.decision in {
            ApprovalDecision.DENIED,
            ApprovalDecision.REVOKED,
            ApprovalDecision.EXPIRED,
        }:
            updated_tool = transition_tool_call(
                tool_call,
                ToolCallStatus.CANCELLED,
                expected_version=expected_tool_call_version,
            )
            updated_step = transition_step(
                step,
                StepStatus.READY,
                expected_version=expected_step_version,
            )
        elif tool_call.version != expected_tool_call_version:
            raise ValueError("工具调用版本冲突")
        elif step.version != expected_step_version:
            raise ValueError("步骤版本冲突")
        return self.store.commit_approval_decision(
            updated,
            updated_tool,
            updated_step,
            expected_approval_version=expected_approval_version,
            expected_tool_call_version=expected_tool_call_version,
            expected_step_version=expected_step_version,
            event_type=event_type,
            actor_type="user" if action != "expire" else "system",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def authorize_tool_call(
        self,
        tool_call_id: str,
        *,
        approval_nonce: str,
        expected_tool_call_version: int,
        expected_approval_version: int,
        expected_step_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
    ) -> ApprovalCommit:
        """消费匹配的一次性审批；只授权，不把调用交给 Worker。"""

        if actor_id.startswith("model:"):
            raise ValueError("模型身份不得形成安全授权")
        request_hash = _request_hash(
            {
                "command": "tool_call.authorize",
                "tool_call_id": tool_call_id,
                # nonce 本身不能进入请求哈希快照或审计事件，只绑定其摘要。
                "approval_nonce_hash": hashlib.sha256(approval_nonce.encode("utf-8")).hexdigest(),
                "expected_tool_call_version": expected_tool_call_version,
                "expected_approval_version": expected_approval_version,
                "expected_step_version": expected_step_version,
            }
        )
        scope = f"tool_call.authorize:{tool_call_id}"
        replay = self.store.replay_idempotency(scope, idempotency_key, request_hash)
        if replay is not None:
            current_tool = self.store.get_tool_call(tool_call_id)
            if not current_tool.approval_id:
                raise ValueError("工具调用没有可消费的审批")
            return ApprovalCommit(
                replay.task,
                replay.event,
                self.store.get_approval(current_tool.approval_id),
                current_tool,
                True,
            )

        tool_call = self.store.get_tool_call(tool_call_id)
        if not tool_call.approval_id:
            raise ValueError("低风险工具已由策略授权，不需要消费用户审批")
        approval = self.store.get_approval(tool_call.approval_id)
        step = self.store.get_step(tool_call.step_id)
        consumed = consume_approval(
            approval,
            nonce=approval_nonce,
            parameter_hash=tool_call.parameter_hash,
            resource_scope_hash=hash_resource_scope(tool_call.resource_scope),
            tool_version=tool_call.tool_version,
            task_version=tool_call.task_version,
            expected_version=expected_approval_version,
        )
        authorized = transition_tool_call(
            tool_call,
            ToolCallStatus.AUTHORIZED,
            expected_version=expected_tool_call_version,
            approval=consumed,
        )
        ready_step = transition_step(
            step,
            StepStatus.READY,
            expected_version=expected_step_version,
        )
        return self.store.authorize_tool_call(
            consumed,
            authorized,
            ready_step,
            expected_approval_version=expected_approval_version,
            expected_tool_call_version=expected_tool_call_version,
            expected_step_version=expected_step_version,
            actor_type="user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def create_plan(
        self,
        task_id: str,
        plan_inputs: tuple[PlanStepInput, ...],
        *,
        expected_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
    ) -> PlannedTask:
        """校验有限 DAG，并原子提交 Step、Task.PLANNING 和计划事件。"""

        if not 1 <= len(plan_inputs) <= 8:
            raise ValueError("计划必须包含 1 到 8 个步骤")

        normalized_inputs: list[PlanStepInput] = []
        for ordinal, item in enumerate(plan_inputs):
            kind = item.kind.strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", kind):
                raise ValueError(f"步骤 {ordinal} 的 kind 格式无效")
            criteria = tuple(value.strip() for value in item.acceptance_criteria if value.strip())
            if not 1 <= len(criteria) <= 8 or any(len(value) > 500 for value in criteria):
                raise ValueError(f"步骤 {ordinal} 必须包含 1 到 8 条、每条不超过 500 字的验收条件")
            dependencies = tuple(dict.fromkeys(item.dependency_ordinals))
            if any(value < 0 or value >= ordinal for value in dependencies):
                raise ValueError(f"步骤 {ordinal} 只能依赖此前步骤")
            input_refs = tuple(value.strip() for value in item.input_refs if value.strip())
            if len(input_refs) > 16 or any(len(value) > 256 for value in input_refs):
                raise ValueError(f"步骤 {ordinal} 的输入引用超出限制")
            if not 1 <= item.max_attempts <= 3:
                raise ValueError(f"步骤 {ordinal} 的最大尝试次数必须为 1 到 3")
            if not 1 <= item.timeout_seconds <= 3600:
                raise ValueError(f"步骤 {ordinal} 的超时必须为 1 到 3600 秒")
            normalized_inputs.append(
                PlanStepInput(
                    kind=kind,
                    acceptance_criteria=criteria,
                    dependency_ordinals=dependencies,
                    input_refs=input_refs,
                    max_attempts=item.max_attempts,
                    timeout_seconds=item.timeout_seconds,
                )
            )

        request_hash = _request_hash(
            {
                "command": "plan",
                "task_id": task_id,
                "expected_version": expected_version,
                "steps": [
                    {
                        "kind": item.kind,
                        "acceptance_criteria": item.acceptance_criteria,
                        "dependency_ordinals": item.dependency_ordinals,
                        "input_refs": item.input_refs,
                        "max_attempts": item.max_attempts,
                        "timeout_seconds": item.timeout_seconds,
                    }
                    for item in normalized_inputs
                ],
            }
        )
        replay = self.store.replay_idempotency(
            f"task.plan:{task_id}", idempotency_key, request_hash
        )
        if replay is not None:
            return PlannedTask(replay, tuple(self.store.list_steps(task_id)))

        current = self.store.get_task(task_id)
        planning = transition_task(
            current,
            TaskStatus.PLANNING,
            expected_version=expected_version,
        )
        step_ids = [new_uuid7() for _ in normalized_inputs]
        planned_steps = tuple(
            Step(
                step_id=step_ids[ordinal],
                task_id=task_id,
                ordinal=ordinal,
                kind=item.kind,
                acceptance_criteria=item.acceptance_criteria,
                dependency_ids=tuple(step_ids[index] for index in item.dependency_ordinals),
                input_refs=item.input_refs,
                max_attempts=item.max_attempts,
                timeout_seconds=item.timeout_seconds,
            )
            for ordinal, item in enumerate(normalized_inputs)
        )
        planning = replace(planning, current_step_id=planned_steps[0].step_id)
        plan_document = {
            "task_id": task_id,
            "steps": [
                {
                    "step_id": step.step_id,
                    "ordinal": step.ordinal,
                    "kind": step.kind,
                    "acceptance_criteria": step.acceptance_criteria,
                    "dependency_ids": step.dependency_ids,
                    "input_refs": step.input_refs,
                    "max_attempts": step.max_attempts,
                    "timeout_seconds": step.timeout_seconds,
                }
                for step in planned_steps
            ],
        }
        payload_ref = f"payload:{new_uuid7()}"
        commit = self.store.create_plan(
            planning,
            list(planned_steps),
            expected_version=expected_version,
            plan_payload_ref=payload_ref,
            plan_payload=json.dumps(
                plan_document, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8"),
            actor_type="user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        return PlannedTask(commit, planned_steps)

    def execute_command(
        self,
        task_id: str,
        command: str,
        *,
        expected_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
    ) -> TaskCommit:
        """执行暂停、恢复、取消或系统超时命令，并原子追加相应事件。"""

        if command not in self._COMMANDS:
            raise ValueError(f"不支持的任务命令: {command}")
        target_status, event_type = self._COMMANDS[command]
        request_hash = _request_hash(
            {
                "command": command,
                "task_id": task_id,
                "expected_version": expected_version,
            }
        )
        # 重试可能发生在投影已经前进之后，因此必须先回放，再校验当前版本。
        replay = self.store.replay_idempotency(
            f"task.commit:{task_id}:{event_type}",
            idempotency_key,
            request_hash,
        )
        if replay is not None:
            return replay

        current = self.store.get_task(task_id)
        updated = transition_task(
            current,
            target_status,
            expected_version=expected_version,
        )
        return self.store.commit_task(
            updated,
            expected_version=expected_version,
            event_type=event_type,
            actor_type="system" if command == "timeout" else "user",
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
