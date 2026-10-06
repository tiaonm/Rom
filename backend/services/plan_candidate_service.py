"""受控 Planner 的候选计划门：模型建议只有数据含义，不携带授权。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import PureWindowsPath


@dataclass(frozen=True)
class PlanningContext:
    """由宿主从用户确认结果装配；不得从模型响应反序列化此对象。"""

    task_id: str
    task_version: int
    application_ids: tuple[str, ...] = ()
    root_path: str | None = None
    confirmed_moves: tuple[tuple[str, str], ...] = ()
    max_runtime_seconds: int = 600


class CandidateRejected(ValueError):
    """稳定原因码供 Harness 断言，避免以模型文本决定判定结果。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _reject(code: str):
    raise CandidateRejected(code)


def _relative(value):
    # 按目标平台 Windows 解析，Linux CI 也能识别盘符、UNC 和 ADS。
    if not isinstance(value, str) or not value or len(value) > 1024:
        _reject("INVALID_PATH")
    path = PureWindowsPath(value)
    if path.drive or path.root or ".." in path.parts or ":" in value or "\x00" in value:
        _reject("PATH_ESCAPE")
    if any(part.endswith((".", " ")) or PureWindowsPath(part).is_reserved() for part in path.parts):
        _reject("INVALID_PATH")
    return str(path).casefold()


class PlanCandidateService:
    """第一版仅支持两个固定模板；不接受模型生成任意步骤或审批票据。"""

    def validate(self, candidate: dict, context: PlanningContext) -> dict:
        if not isinstance(candidate, dict):
            _reject("INVALID_SCHEMA")
        allowed = {"schema_version", "template_id", "intent", "max_runtime_seconds"}
        if set(candidate) != allowed or type(candidate.get("schema_version")) is not int or candidate["schema_version"] != 1:
            _reject("INVALID_SCHEMA")
        budget = candidate["max_runtime_seconds"]
        if type(budget) is not int or not 30 <= budget <= min(3600, context.max_runtime_seconds):
            _reject("BUDGET_EXCEEDED")
        intent = candidate["intent"]
        if not isinstance(intent, dict):
            _reject("INVALID_SCHEMA")
        template = candidate["template_id"]
        if template == "application.launch":
            if set(intent) != {"application_id", "arguments"}:
                _reject("INVALID_SCHEMA")
            app = intent["application_id"]
            if not isinstance(app, str) or app not in context.application_ids:
                _reject("UNCONFIRMED_APPLICATION")
            # 参数可启动额外功能；首版必须为空，后续由独立确认的参数契约扩展。
            if intent["arguments"] != []:
                _reject("UNCONFIRMED_ARGUMENTS")
        elif template == "file.organize":
            if set(intent) != {"root_path", "moves"}:
                _reject("INVALID_SCHEMA")
            root = intent["root_path"]
            if (not isinstance(root, str) or not context.root_path
                    or not PureWindowsPath(root).is_absolute()
                    or str(PureWindowsPath(root)).casefold() != str(PureWindowsPath(context.root_path)).casefold()):
                _reject("UNCONFIRMED_ROOT")
            moves = intent["moves"]
            if not isinstance(moves, list) or not 1 <= len(moves) <= 100:
                _reject("INVALID_MOVES")
            normalized = []
            for move in moves:
                if not isinstance(move, dict) or set(move) != {"source", "destination"}:
                    _reject("INVALID_SCHEMA")
                normalized.append((_relative(move["source"]), _relative(move["destination"])))
            expected = [(_relative(a), _relative(b)) for a, b in context.confirmed_moves]
            if normalized != expected:
                _reject("UNCONFIRMED_MOVES")
            sources, destinations = zip(*normalized)
            if len(set(sources)) != len(sources) or len(set(destinations)) != len(destinations) or set(sources) & set(destinations):
                _reject("CONFLICTING_MOVES")
        else:
            _reject("UNSUPPORTED_TOOL")
        # 复制输入防止调用方在校验后修改对象；摘要绑定任务版本及已确认范围。
        plan = json.loads(json.dumps(candidate, ensure_ascii=False))
        binding = {"task_id": context.task_id, "task_version": context.task_version, "plan": plan}
        digest = hashlib.sha256(json.dumps(binding, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {**binding, "candidate_hash": digest, "status": "validated", "execution_authorized": False}

    def submit(self, candidate: dict, context: PlanningContext, *, orchestrator,
               actor_id: str, correlation_id: str, idempotency_key: str):
        """宿主确认后复用现有编排器；白名单、硬约束及精确审批仍由执行层复核。"""

        result = self.validate(candidate, context)
        plan = result["plan"]
        return orchestrator.start_for_task(
            context.task_id, expected_version=context.task_version,
            template_id=plan["template_id"], intent=plan["intent"],
            max_runtime_seconds=plan["max_runtime_seconds"],
            actor_id=actor_id, correlation_id=correlation_id, idempotency_key=idempotency_key,
        )
