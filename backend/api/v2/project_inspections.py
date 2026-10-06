"""S0.5 静态能力入口；本机控制会话授权读取，不赋予脚本执行权限。"""
import asyncio
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from runtime.execution_policy import PolicyDenied
from services.project_inspection_service import ProjectInspectionService


class InspectionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    root_path: str = Field(min_length=1, max_length=1024)
    allow_read: bool = Field(default=False, strict=True)


def create_project_inspection_router():
    router = APIRouter(tags=['project-inspection-v2'])
    gate = asyncio.Lock()
    service = ProjectInspectionService()

    @router.post('/api/v2/project-inspections')
    async def inspect_project(request: InspectionRequest):
        if gate.locked():
            raise HTTPException(429, '已有静态检查正在运行，请稍后重试')
        # 有界同步读取在工作线程运行。持有锁直至线程真正退出，断开连接不释放预算。
        await gate.acquire()
        pending = asyncio.create_task(asyncio.to_thread(service.inspect, request.root_path, allow_read=request.allow_read))
        def release(future):
            gate.release()
            if not future.cancelled():
                future.exception()
        pending.add_done_callback(release)
        try:
            return {'data': await asyncio.shield(pending)}
        except PolicyDenied as exc:
            raise HTTPException(403, {'error_code': 'POLICY_DENIED', 'message': str(exc)})
        except (ValueError, OSError):
            raise HTTPException(400, '请选择可读取的本机具体项目目录')
    return router
