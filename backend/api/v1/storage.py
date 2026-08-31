"""Storage policy and explicit local cleanup API."""

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from services.storage_service import DEFAULT_STORAGE_POLICY, STORAGE_RETENTION_OPTIONS, StorageService


def create_storage_router(service: StorageService) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/storage/summary")
    async def get_storage_summary():
        if not service.data_access:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        return {
            "code": 200,
            "message": "本地存储统计读取成功",
            "data": service.summary(),
        }

    @router.put("/api/v1/storage/policy")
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

    @router.post("/api/v1/storage/cleanup")
    async def cleanup_local_storage(request: dict):
        retention_days = int(request.get("retention_days", 365))
        capture_retention_hours = int(request.get("capture_retention_hours", 24))
        if retention_days not in STORAGE_RETENTION_OPTIONS:
            raise HTTPException(status_code=400, detail="不支持的记录保留期限")
        if not 1 <= capture_retention_hours <= 24 * 30:
            raise HTTPException(status_code=400, detail="抓包保留时间应在 1 小时到 30 天之间")
        deleted = service.cleanup(retention_days, capture_retention_hours)
        return {"code": 200, "message": "本地缓存清理完成", "data": {"deleted": deleted}}

    @router.get("/api/v1/storage/backup")
    async def download_storage_backup():
        backup_path = service.create_backup()
        return FileResponse(backup_path, media_type="application/zip", filename=backup_path.name)

    return router
