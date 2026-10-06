"""独立验证与 Evidence Package 元数据接口。"""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, Header, HTTPException

from domain.task_kernel import VerificationResult
from infrastructure.task_event_store import TaskStoreError, ToolCallNotFoundError
from services.verification_service import VerificationService


def _verification_data(result: VerificationResult) -> dict[str, Any]:
    """只返回证据引用和摘要，不通过查询接口泄露证据正文。"""

    return {
        "verification_id": result.verification_id,
        "task_id": result.task_id,
        "step_id": result.step_id,
        "tool_call_id": result.tool_call_id,
        "verifier_id": result.verifier_id,
        "verifier_version": result.verifier_version,
        "criteria_version": result.criteria_version,
        "verdict": result.verdict.value,
        "checked_at": result.checked_at.isoformat(),
        "observations": list(result.observations),
        "evidence_refs": list(result.evidence_refs),
        "failure_codes": list(result.failure_codes),
        "payload_hash": result.payload_hash,
    }


def create_verification_router(
    *, service_provider: Callable[[], Optional[VerificationService]],
) -> APIRouter:
    router = APIRouter(tags=["verifications-v2"])

    def require_service() -> VerificationService:
        service = service_provider()
        if service is None:
            raise HTTPException(status_code=503, detail="验证服务尚未初始化")
        return service

    @router.post("/api/v2/tool-calls/{tool_call_id}/verify")
    async def verify_tool_call(
        tool_call_id: str,
        correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    ):
        """运行服务端确定性 Verifier；请求体不能指定判定或证据。"""

        from domain.task_kernel import new_uuid7

        correlation = (correlation_id or new_uuid7()).strip()
        if not correlation or len(correlation) > 64:
            raise HTTPException(status_code=400, detail="关联 ID 格式无效")
        try:
            commit = require_service().verify_tool_call(
                tool_call_id, correlation_id=correlation
            )
        except ToolCallNotFoundError as exc:
            raise HTTPException(status_code=404, detail="ToolCall 不存在") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TaskStoreError as exc:
            raise HTTPException(status_code=500, detail="独立验证失败") from exc
        return {
            "code": 200,
            "message": "验证结果已存在" if commit.replayed else "独立验证完成",
            "data": {
                "verification": _verification_data(commit.verification),
                "task_status": commit.task.status.value,
                "task_version": commit.task.version,
                "step_status": commit.step.status.value,
                "step_version": commit.step.version,
                "replayed": commit.replayed,
            },
        }

    @router.get("/api/v2/tool-calls/{tool_call_id}/verification")
    async def get_verification(tool_call_id: str):
        """读取不可变验证元数据；Evidence Package 正文仍受载荷策略保护。"""

        result = require_service().get_for_tool_call(tool_call_id)
        if result is None:
            raise HTTPException(status_code=404, detail="验证结果不存在")
        return {"code": 200, "message": "验证结果读取成功", "data": _verification_data(result)}

    return router
