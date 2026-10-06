"""存储策略和显式本地清理接口。

实际统计、备份和删除均由 StorageService 执行；路由只负责校验输入并把服务
异常转换为稳定的 `/api/v2` 响应。
"""

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from services.storage_service import DEFAULT_STORAGE_POLICY, STORAGE_RETENTION_OPTIONS, StorageService


def create_storage_router(service: StorageService) -> APIRouter:
    """创建存储管理路由，所有文件生命周期操作统一委托给服务层。"""

    router = APIRouter()

    @router.get("/api/v2/storage/summary")
    async def get_storage_summary():
        if not service.data_access:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        return {
            "code": 200,
            "message": "本地存储统计读取成功",
            "data": service.summary(),
        }

    @router.put("/api/v2/storage/policy")
    async def update_storage_policy(request: dict):
        try:
            policy = service.save_policy(
                int(request.get("retention_days", DEFAULT_STORAGE_POLICY["retention_days"])),
                int(request.get("capture_retention_hours", DEFAULT_STORAGE_POLICY["capture_retention_hours"])),
            )
            return {"code": 200, "message": "保留策略已保存", "data": policy}
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc))



    return router
