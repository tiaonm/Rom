"""安全状态缓存、事件、策略与连接元数据接口。

该路由只读取系统状态和应用审计，不修改 Windows 安全设置。耗时采集通过
本地任务协调器执行，快照接口只返回最近一次已完成结果。
"""

from collections import Counter, deque
import csv
import io
import ipaddress
import json
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response


class _ProviderProxy:
    """Resolve lifespan-owned dependencies only when an endpoint uses them."""

    def __init__(self, provider: Callable[[], Any]):
        self._provider = provider

    def __bool__(self) -> bool:
        return self._provider() is not None

    def __getattr__(self, name: str) -> Any:
        target = self._provider()
        if target is None:
            raise RuntimeError("服务尚未初始化")
        return getattr(target, name)


NETWORK_MONITOR_CACHE_TTL_SECONDS = 15 * 60
network_monitor_snapshot: Optional[Dict[str, Any]] = None
network_monitor_history = deque(maxlen=30)
network_monitor_alert_signatures: Dict[str, float] = {}


def create_security_monitor_router(
    *,
    local_task_runtime: Any,
    data_access_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    real_security_status_reader: Callable[[int], Any],
    get_security_alert_policy: Callable[[], Dict[str, Any]],
    validate_security_alert_policy: Callable[[Dict[str, Any]], Dict[str, Any]],
    upsert_local_security_events: Callable[[list[Dict[str, Any]]], None],
    timestamp_provider: Callable[[], str],
    psutil: Any,
    logger: Any,
) -> APIRouter:
    """创建安全监控路由，统一注入采集器、策略校验器与审计依赖。"""

    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider


    @router.get("/api/v2/security/status_snapshot")
    async def get_security_status_snapshot(days: int = 1):
        """Return the latest completed security snapshot without rerunning checks."""
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        snapshot = local_task_runtime.get_snapshot(days)
        active_task_id = local_task_runtime.active_keys.get(f"security_status:{days}")
        return {
            "code": 200,
            "message": "安全状态缓存读取成功",
            "data": {
                "snapshot": snapshot.get("data") if snapshot else None,
                "cached_at": snapshot.get("cached_at") if snapshot else None,
                "age_seconds": round(time.time() - snapshot["cached_at"], 1) if snapshot else None,
                "task": local_task_runtime.get_task(active_task_id) if active_task_id else None,
                "collection_available": False,
                "network_collection_available": False,
                "records": {
                    "security_events": data_access.get_security_events(100) if data_access else [],
                    "audit_events": [{"id": e["id"], "type": e["event_type"],
                        "success": e["result"] == "success", "message": e["action"],
                        "timestamp": e["created_at"], "details": e.get("details", {})}
                        for e in (data_access.get_audit_logs(100, days=days) if data_access else [])],
                },
            },
        }




    @router.get("/api/v2/security/status_checks/{task_id}")
    async def get_security_status_check(task_id: str):
        """Expose non-sensitive status for one queued local security check."""
        task = local_task_runtime.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="安全检查任务不存在或已过期")
        return {"code": 200, "message": "安全检查任务读取成功", "data": task}


    @router.get("/api/v2/security/events")
    async def list_security_events(status: Optional[str] = None, limit: int = 100):
        """Return persisted local incident summaries, never raw network payloads."""
        if not data_access:
            raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
        if status and status not in {"open", "acknowledged", "resolved", "ignored"}:
            raise HTTPException(status_code=400, detail="不支持的事件状态")
        return {"code": 200, "message": "安全事件读取成功", "data": {"events": data_access.get_security_events(max(1, min(limit, 200)), status)}}


    @router.patch("/api/v2/security/events/{event_id}")
    async def update_security_event(event_id: int, request: dict):
        """Apply an explicit investigator status; this never performs system remediation."""
        if not data_access:
            raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
        status = str(request.get("status", ""))
        updated = data_access.update_security_event_status(event_id, status)
        if not updated:
            raise HTTPException(status_code=404, detail="安全事件不存在或状态无效")
        if security_sandbox:
            security_sandbox.audit_operation("security_event_status", True, f"用户更新安全事件状态为 {status}", {"event_id": event_id, "operation_status": status})
        return {"code": 200, "message": "安全事件状态已更新", "data": updated}


    @router.delete("/api/v2/security/events/processed")
    async def delete_processed_security_events():
        """Permanently remove closed local events while preserving active alerts."""
        if not data_access:
            raise HTTPException(status_code=503, detail="Security event database is unavailable")
        deleted = data_access.delete_processed_security_events()
        if security_sandbox:
            security_sandbox.audit_operation(
                "security_event_cleanup", True, "Cleared processed security events", {"deleted": deleted}
            )
        return {"code": 200, "message": "Processed security events cleared", "data": {"deleted": deleted}}


    @router.get("/api/v2/security/alert_policy")
    async def get_alert_policy():
        """Return the local, persisted alert policy currently used by collectors."""
        return {"code": 200, "message": "告警规则读取成功", "data": get_security_alert_policy()}


    @router.put("/api/v2/security/alert_policy")
    async def save_alert_policy(request: dict):
        """Validate and persist user-selected alert thresholds and toggles."""
        if not data_access:
            raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
        try:
            policy = validate_security_alert_policy(request)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"告警规则无效：{exc}")
        if not data_access.save_settings("security_alert_policy", policy):
            raise HTTPException(status_code=500, detail="告警规则保存失败")
        if security_sandbox:
            security_sandbox.audit_operation(
                "security_alert_policy", True, "更新本地安全告警规则", {"policy": policy}
            )
        return {"code": 200, "message": "告警规则已保存并立即生效", "data": policy}





    @router.delete("/api/v2/security/audit_logs")
    async def delete_security_audit_logs(days: int = 1):
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        if not data_access:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        deleted = data_access.delete_audit_logs(days)
        return {"code": 200, "message": f"已删除最近 {days} 天的审计记录", "data": {"deleted": deleted}}

    @router.get("/api/v2/security/audit_logs/export")
    async def export_security_audit_logs(days: int = 1):
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        if not data_access:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["编号", "时间", "操作类型", "结果", "说明", "技术详情"])
        for event in data_access.get_audit_logs(1000, days=days):
            writer.writerow([
                event.get("id"), event.get("created_at"), event.get("event_type"), event.get("result"),
                event.get("action"), json.dumps(event.get("details", {}), ensure_ascii=False),
            ])
        filename = f"astracore-audit-{days}days.csv"
        return Response(
            content="\ufeff" + output.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return router
