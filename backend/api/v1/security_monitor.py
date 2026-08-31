"""Security status cache, incident, policy, and connection-metadata API."""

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
    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    @router.get("/api/v1/security/real_status")
    async def get_real_security_status(days: int = 1):
        return await real_security_status_reader(days)

    @router.get("/api/v1/security/status_snapshot")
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
            },
        }


    @router.post("/api/v1/security/status_checks")
    async def queue_security_status_check(request: dict):
        """Queue a deduplicated background security check instead of blocking UI."""
        days = int(request.get("days", 1))
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        queued = await local_task_runtime.run_security_check(days, force=bool(request.get("force", False)))
        return {"code": 200, "message": "安全检查已调度", "data": queued}


    @router.get("/api/v1/security/status_checks/{task_id}")
    async def get_security_status_check(task_id: str):
        """Expose non-sensitive status for one queued local security check."""
        task = local_task_runtime.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="安全检查任务不存在或已过期")
        return {"code": 200, "message": "安全检查任务读取成功", "data": task}


    @router.get("/api/v1/security/events")
    async def list_security_events(status: Optional[str] = None, limit: int = 100):
        """Return persisted local incident summaries, never raw network payloads."""
        if not data_access:
            raise HTTPException(status_code=503, detail="安全事件数据库尚未初始化")
        if status and status not in {"open", "acknowledged", "resolved", "ignored"}:
            raise HTTPException(status_code=400, detail="不支持的事件状态")
        return {"code": 200, "message": "安全事件读取成功", "data": {"events": data_access.get_security_events(max(1, min(limit, 200)), status)}}


    @router.patch("/api/v1/security/events/{event_id}")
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


    @router.delete("/api/v1/security/events/processed")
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


    @router.get("/api/v1/security/alert_policy")
    async def get_alert_policy():
        """Return the local, persisted alert policy currently used by collectors."""
        return {"code": 200, "message": "告警规则读取成功", "data": get_security_alert_policy()}


    @router.put("/api/v1/security/alert_policy")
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


    @router.get("/api/v1/security/network_monitor")
    async def get_network_monitor(limit: int = 50, interface: str = "all"):
        """读取网卡流量、连接元数据及有限的异常规则，不抓包、不读取通信载荷。"""
        global network_monitor_snapshot
        alert_policy = get_security_alert_policy()
        limit = max(1, min(int(limit), 100))
        interface_counters = psutil.net_io_counters(pernic=True)
        interfaces = [{"name": name, "sent": value.bytes_sent, "received": value.bytes_recv}
                      for name, value in sorted(interface_counters.items())]
        if interface != "all" and interface not in interface_counters:
            raise HTTPException(status_code=400, detail="所选网卡不存在，请刷新后重试")
        counters = psutil.net_io_counters() if interface == "all" else interface_counters[interface]
        now = time.time()
        current = {"timestamp": now, "sent": counters.bytes_sent, "received": counters.bytes_recv, "interface": interface}
        previous = network_monitor_snapshot if network_monitor_snapshot and network_monitor_snapshot.get("interface") == interface else None
        if previous and now - previous["timestamp"] > NETWORK_MONITOR_CACHE_TTL_SECONDS:
            previous = None
        network_monitor_snapshot = current
        elapsed = max(now - previous["timestamp"], 0.001) if previous else 0
        upload_rate = max((current["sent"] - previous["sent"]) / elapsed, 0) if previous else 0
        download_rate = max((current["received"] - previous["received"]) / elapsed, 0) if previous else 0
        # 仅保留最近 15 分钟的速率数值；进程、地址和报文内容均不进入趋势缓存。
        network_monitor_history.append({"timestamp": now, "upload_rate": round(upload_rate, 2), "download_rate": round(download_rate, 2)})
        while network_monitor_history and now - network_monitor_history[0]["timestamp"] > NETWORK_MONITOR_CACHE_TTL_SECONDS:
            network_monitor_history.popleft()

        connections = []
        # Aggregate by executable *and PID*.  Grouping only by file name made two
        # different browser/helper processes appear as one ambiguous alert.
        process_totals: Dict[str, Dict[str, Any]] = {}
        try:
            for item in psutil.net_connections(kind="inet"):
                if not item.raddr or item.status not in {"ESTABLISHED", "SYN_SENT", "SYN_RECV", "TIME_WAIT"}:
                    continue
                process_name = "系统/未知进程"
                process_path = None
                process_started_at = None
                if item.pid:
                    try:
                        process = psutil.Process(item.pid)
                        process_name = process.name()
                        # 路径与启动时间是本机归因证据，不进入长期速率缓存。
                        try:
                            process_path = process.exe()
                        except (psutil.AccessDenied, psutil.NoSuchProcess):
                            process_path = None
                        try:
                            process_started_at = process.create_time()
                        except (psutil.AccessDenied, psutil.NoSuchProcess):
                            process_started_at = None
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        process_name = "受保护进程"
                remote_ip = getattr(item.raddr, "ip", item.raddr[0] if isinstance(item.raddr, tuple) else "")
                remote_port = getattr(item.raddr, "port", item.raddr[1] if isinstance(item.raddr, tuple) and len(item.raddr) > 1 else "")
                local_ip = getattr(item.laddr, "ip", item.laddr[0] if isinstance(item.laddr, tuple) else "")
                local_port = getattr(item.laddr, "port", item.laddr[1] if isinstance(item.laddr, tuple) and len(item.laddr) > 1 else "")
                protocol = "TCP" if item.type == 1 else "UDP"
                try:
                    remote_scope = "公网" if ipaddress.ip_address(str(remote_ip)).is_global else "局域网/保留地址"
                except ValueError:
                    remote_scope = "未知地址"
                connections.append({"pid": item.pid, "process": process_name, "process_path": process_path, "process_started_at": process_started_at,
                                    "protocol": protocol, "status": item.status, "local_ip": local_ip, "local_port": local_port,
                                    "remote_ip": remote_ip, "remote_port": remote_port, "remote_scope": remote_scope})
                process_key = f"{process_name}:{item.pid if item.pid is not None else 'unknown'}"
                process_total = process_totals.setdefault(process_key, {
                    "process": process_name, "pid": item.pid, "process_path": process_path,
                    "process_started_at": process_started_at, "connections": 0, "entries": [],
                })
                process_total["connections"] += 1
                # The snapshot is deliberately bounded and contains connection
                # metadata only: no packet body, hostname lookup or application
                # content is collected here.
                if len(process_total["entries"]) < 30:
                    process_total["entries"].append(connections[-1])
        except (psutil.AccessDenied, OSError) as exc:
            logger.warning("读取网络连接受限: %s", exc)

        connections.sort(key=lambda entry: (entry["process"], str(entry["remote_ip"])))
        top_processes = sorted(process_totals.values(), key=lambda entry: entry["connections"], reverse=True)[:10]
        alerts = []
        # Expire deduplication markers after the same 15-minute monitoring window
        # used by the in-memory traffic trend.
        network_monitor_alert_signatures_copy = list(network_monitor_alert_signatures.items())
        for key, detected_at in network_monitor_alert_signatures_copy:
            if now - detected_at > NETWORK_MONITOR_CACHE_TTL_SECONDS:
                network_monitor_alert_signatures.pop(key, None)
        for item in top_processes:
            if alert_policy["monitor_connection_count"] and item["connections"] >= alert_policy["connection_warning_threshold"]:
                connection_samples = item.get("entries", [])
                protocol_counts = Counter(entry["protocol"] for entry in connection_samples)
                remote_ports = Counter(str(entry["remote_port"]) for entry in connection_samples if entry.get("remote_port") not in {None, ""})
                remote_ips = sorted({str(entry["remote_ip"]) for entry in connection_samples if entry.get("remote_ip")})
                local_ips = sorted({str(entry["local_ip"]) for entry in connection_samples if entry.get("local_ip")})
                public_connections = sum(1 for entry in connection_samples if entry.get("remote_scope") == "公网")
                alerts.append({
                    "level": "warning",
                    "rule": "连接数量异常",
                    "message": f"{item['process']}（PID {item['pid'] or '未知'}）当前有 {item['connections']} 个活动外联连接",
                    "process": item["process"],
                    "pid": item["pid"], "process_path": item.get("process_path"),
                    "process_started_at": item.get("process_started_at"),
                    "connection_count": item["connections"],
                    "connection_samples": connection_samples,
                    "unique_remote_ips": len(remote_ips), "remote_ips": remote_ips[:20],
                    "local_ips": local_ips[:10], "public_connection_count": public_connections,
                    "protocol_distribution": [{"protocol": name, "connections": count} for name, count in protocol_counts.most_common()],
                    "top_remote_ports": [{"port": port, "connections": count} for port, count in remote_ports.most_common(10)],
                    "detected_at": now,
                    "key": f"many:{item['process']}:{item['pid'] or 'unknown'}",
                })
        for item in connections:
            try:
                is_private = ipaddress.ip_address(str(item["remote_ip"])).is_private
            except ValueError:
                is_private = True
            if alert_policy["monitor_sensitive_ports"] and not is_private and item["remote_port"] in {23, 445, 3389}:
                alerts.append({
                    "level": "notice",
                    "rule": "敏感远程端口",
                    "message": f"{item['process']} 连接到公网地址 {item['remote_ip']}:{item['remote_port']}",
                    "process": item["process"],
                    "pid": item["pid"],
                    "protocol": item["protocol"],
                    "remote_ip": item["remote_ip"],
                    "remote_port": item["remote_port"],
                    "local_port": item["local_port"],
                    "detected_at": now,
                    "key": f"port:{item['process']}:{item['remote_ip']}:{item['remote_port']}",
                })
        upsert_local_security_events([
            {
                "event_key": f"network:{alert['key']}", "category": "network", "severity": alert["level"],
                "title": alert["rule"], "description": alert["message"],
                "evidence": {key: alert.get(key) for key in ("process", "pid", "process_path", "process_started_at", "protocol", "remote_ip", "remote_port", "local_port", "connection_count", "unique_remote_ips", "remote_ips", "local_ips", "public_connection_count", "protocol_distribution", "top_remote_ports", "connection_samples") if alert.get(key) is not None},
            }
            for alert in alerts
        ])
        # 同一告警只审计一次，防止 30 秒轮询导致审计日志膨胀。
        for alert in alerts:
            if alert["key"] not in network_monitor_alert_signatures:
                network_monitor_alert_signatures[alert["key"]] = now
                if security_sandbox:
                    security_sandbox.audit_operation(
                        "network_alert",
                        False,
                        alert["message"],
                        {key: alert.get(key) for key in ("rule", "process", "pid", "protocol", "connection_count", "unique_remote_ips", "public_connection_count", "remote_port")},
                    )
            alert.pop("key", None)
        return {"code": 200, "message": "读取本机网络元数据成功", "data": {
            "total_sent": counters.bytes_sent, "total_received": counters.bytes_recv,
            "upload_rate": round(upload_rate, 2), "download_rate": round(download_rate, 2),
            "sample_interval": round(elapsed, 2), "active_connections": len(connections),
            "interfaces": interfaces, "selected_interface": interface,
            "trend": list(network_monitor_history), "alerts": alerts, "alert_policy": alert_policy,
            "connections": connections[:limit],
            "top_processes": [{key: value for key, value in item.items() if key != "entries"} for item in top_processes],
            "checked_at": get_current_timestamp(),
        }}



    @router.delete("/api/v1/security/audit_logs")
    async def delete_security_audit_logs(days: int = 1):
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        if not data_access:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        deleted = data_access.delete_audit_logs(days)
        return {"code": 200, "message": f"已删除最近 {days} 天的审计记录", "data": {"deleted": deleted}}

    @router.get("/api/v1/security/audit_logs/export")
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
