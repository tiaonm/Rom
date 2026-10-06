"""Windows 安全状态的只读采集与告警策略服务。

PowerShell 命令均为代码中固定的只读查询，不接受用户拼接命令；读取失败时返回
可解释的降级状态，不能因为安全组件不可用而伪造“安全”结论。
"""

from datetime import datetime, timezone
import json
import re
import subprocess
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException


class SecurityPolicyStore:
    """持久化有边界的告警策略，并执行固定的 Windows 安全查询。"""

    def __init__(self, data_access_provider: Callable[[], Any], logger: Any) -> None:
        self.data_access_provider = data_access_provider
        self.logger = logger

    @staticmethod
    def read_powershell_json(command: str) -> Optional[Any]:
        try:
            utf8_command = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); " + command
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", utf8_command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                check=False,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            return json.loads(result.stdout.strip())
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return None

    def upsert_events(self, candidates: List[Dict[str, Any]]) -> None:
        data_access = self.data_access_provider()
        if not data_access:
            return
        for candidate in candidates:
            try:
                data_access.upsert_security_event(candidate)
            except Exception as exc:
                self.logger.warning("写入安全事件失败: %s", exc)

    def get_alert_policy(self) -> Dict[str, Any]:
        defaults = {
            "connection_warning_threshold": 20,
            "signature_stale_days": 7,
            "pending_updates_warning_threshold": 1,
            "monitor_defender_events": True,
            "monitor_connection_count": True,
            "monitor_sensitive_ports": True,
        }
        data_access = self.data_access_provider()
        if not data_access:
            return defaults
        saved = data_access.get_settings("security_alert_policy") or {}
        return {**defaults, **{key: saved[key] for key in defaults if key in saved}}

    def validate_alert_policy(self, raw_policy: Dict[str, Any]) -> Dict[str, Any]:
        policy = self.get_alert_policy()
        policy.update({key: value for key, value in raw_policy.items() if key in policy})
        policy["connection_warning_threshold"] = int(policy["connection_warning_threshold"])
        policy["signature_stale_days"] = int(policy["signature_stale_days"])
        policy["pending_updates_warning_threshold"] = int(policy["pending_updates_warning_threshold"])
        if not 1 <= policy["connection_warning_threshold"] <= 500:
            raise ValueError("单进程连接告警阈值应在 1 到 500 之间")
        if not 1 <= policy["signature_stale_days"] <= 60:
            raise ValueError("病毒库过期天数应在 1 到 60 之间")
        if not 1 <= policy["pending_updates_warning_threshold"] <= 100:
            raise ValueError("待更新告警阈值应在 1 到 100 之间")
        for key in ("monitor_defender_events", "monitor_connection_count", "monitor_sensitive_ports"):
            policy[key] = bool(policy[key])
        return policy

    @staticmethod
    def parse_windows_timestamp(value: Any) -> Optional[datetime]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None


class _ProviderProxy:
    def __init__(self, provider: Callable[[], Any]):
        self._provider = provider

    def __bool__(self) -> bool:
        return self._provider() is not None

    def __getattr__(self, name: str) -> Any:
        target = self._provider()
        if target is None:
            raise RuntimeError("服务尚未初始化")
        return getattr(target, name)


def create_security_status_reader(
    *,
    data_access_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    get_security_alert_policy: Callable[[], Dict[str, Any]],
    read_powershell_json: Callable[[str], Optional[Any]],
    parse_windows_timestamp: Callable[[Any], Any],
    upsert_local_security_events: Callable[[List[Dict[str, Any]]], None],
    timestamp_provider: Callable[[], str],
) -> Callable[[int], Any]:
    """创建安全快照读取器，集中完成采集、规范化、告警和审计。"""

    data_access = _ProviderProxy(data_access_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    async def get_real_security_status(days: int = 1):
        """Read Windows protection state and this app's audit log without changing any setting."""
        alert_policy = get_security_alert_policy()
        if days not in {1, 3, 7, 30, 180, 365}:
            raise HTTPException(status_code=400, detail="不支持的审计时间范围")
        defender = read_powershell_json(
            "Get-MpComputerStatus | Select-Object AMServiceEnabled,AntivirusEnabled,RealTimeProtectionEnabled,BehaviorMonitorEnabled,IoavProtectionEnabled,NISEnabled,AntivirusSignatureLastUpdated,AntivirusSignatureVersion,QuickScanStartTime,FullScanStartTime | ConvertTo-Json -Compress"
        )
        firewall_profiles = read_powershell_json(
            "Get-NetFirewallProfile | Select-Object Name,Enabled,DefaultInboundAction,DefaultOutboundAction,NotifyOnListen | ConvertTo-Json -Compress"
        )
        updates = read_powershell_json(
            "Get-HotFix | Measure-Object | Select-Object Count | ConvertTo-Json -Compress"
        )
        pending_updates = read_powershell_json(
            "$session = New-Object -ComObject Microsoft.Update.Session; $result = $session.CreateUpdateSearcher().Search('IsInstalled=0 and Type=\"Software\"'); [PSCustomObject]@{ PendingCount=$result.Updates.Count; Titles=@($result.Updates | Select-Object -First 10 -ExpandProperty Title) } | ConvertTo-Json -Compress"
        )
        uac = read_powershell_json(
            "Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System' | Select-Object EnableLUA | ConvertTo-Json -Compress"
        )
        secure_boot = read_powershell_json("try { [PSCustomObject]@{ Supported=$true; Enabled=[bool](Confirm-SecureBootUEFI) } | ConvertTo-Json -Compress } catch { [PSCustomObject]@{ Supported=$false; Enabled=$false } | ConvertTo-Json -Compress }")
        bitlocker = read_powershell_json("Get-BitLockerVolume | Select-Object MountPoint,VolumeStatus,ProtectionStatus,EncryptionPercentage | ConvertTo-Json -Compress")
        defender_events = read_powershell_json("Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-Windows Defender/Operational'; StartTime=(Get-Date).AddDays(-1)} -MaxEvents 15 -ErrorAction SilentlyContinue | Select-Object TimeCreated,Id,LevelDisplayName,ProviderName,Message | ConvertTo-Json -Compress")

        profiles = firewall_profiles if isinstance(firewall_profiles, list) else ([firewall_profiles] if firewall_profiles else [])
        firewall_enabled = bool(profiles) and all(bool(item.get("Enabled")) for item in profiles)
        antivirus_enabled = bool(defender and defender.get("AntivirusEnabled"))
        realtime_enabled = bool(defender and defender.get("RealTimeProtectionEnabled"))
        uac_enabled = bool(uac and uac.get("EnableLUA"))
        secure_boot_enabled = bool(secure_boot and secure_boot.get("Supported") and secure_boot.get("Enabled"))
        score_evidence = [
            {"name": "Windows Defender", "enabled": antivirus_enabled, "weight": 25},
            {"name": "实时防护", "enabled": realtime_enabled, "weight": 25},
            {"name": "Windows 防火墙", "enabled": firewall_enabled, "weight": 20},
            {"name": "UAC", "enabled": uac_enabled, "weight": 10},
            {"name": "安全启动", "enabled": secure_boot_enabled, "weight": 10},
            {"name": "本程序安全沙箱", "enabled": bool(security_sandbox and security_sandbox.config.sandbox_enabled), "weight": 10},
        ]
        score = sum(item["weight"] for item in score_evidence if item["enabled"])

        baseline_events = []
        # Do not turn an unavailable privileged query into a false security incident.
        # Only a successfully read, explicitly disabled control becomes an event.
        for name, available, enabled, severity, key in [
            ("Windows Defender 防病毒", defender is not None, antivirus_enabled, "high", "defender_antivirus_disabled"),
            ("Windows Defender 实时防护", defender is not None, realtime_enabled, "high", "defender_realtime_disabled"),
            ("Windows 防火墙", bool(profiles), firewall_enabled, "high", "firewall_disabled"),
            ("UAC 用户帐户控制", uac is not None, uac_enabled, "medium", "uac_disabled"),
        ]:
            if available and not enabled:
                baseline_events.append({
                    "event_key": f"baseline:{key}", "category": "baseline", "severity": severity,
                    "title": f"{name}未启用或无法确认", "description": f"当前无法确认{name}处于启用状态，请检查系统设置或以管理员身份运行本地服务。",
                    "evidence": {"control": name, "enabled": False},
                })
        signature_time = parse_windows_timestamp(defender.get("AntivirusSignatureLastUpdated") if defender else None)
        signature_age_days = round((datetime.now(timezone.utc) - signature_time).total_seconds() / 86400, 1) if signature_time else None
        if signature_age_days is not None and signature_age_days > alert_policy["signature_stale_days"]:
            baseline_events.append({
                "event_key": "maintenance:defender_signature_stale", "category": "maintenance", "severity": "medium",
                "title": f"Defender 病毒库超过 {alert_policy['signature_stale_days']} 天未更新", "description": f"当前签名距最近更新时间约 {signature_age_days} 天，建议检查网络连接后更新 Windows 安全中心。",
                "evidence": {"signature_age_days": signature_age_days, "signature_version": defender.get("AntivirusSignatureVersion")},
            })
        pending_count = int(pending_updates.get("PendingCount", 0)) if isinstance(pending_updates, dict) else 0
        if pending_count >= alert_policy["pending_updates_warning_threshold"]:
            baseline_events.append({
                "event_key": "maintenance:windows_updates_pending", "category": "maintenance", "severity": "medium",
                "title": f"Windows 有 {pending_count} 项待安装更新", "description": "待安装更新通常不是入侵事件，但可能包含安全修复；建议在合适时间通过 Windows Update 完成更新。",
                "evidence": {"pending_update_count": pending_count, "titles": (pending_updates.get("Titles") or [])[:10]},
            })
        for event in (defender_events if isinstance(defender_events, list) else ([defender_events] if defender_events else [])) if alert_policy["monitor_defender_events"] else []:
            event_time = str(event.get("TimeCreated", ""))
            event_id = event.get("Id", "unknown")
            level = str(event.get("LevelDisplayName", "Information"))
            severity = "high" if level.lower() in {"error", "critical"} else "medium" if level.lower() == "warning" else "info"
            description = re.sub(r"\s+", " ", str(event.get("Message", "Windows Defender 事件"))).strip()[:500]
            baseline_events.append({
                "event_key": f"defender_event:{event_id}:{event_time}", "category": "defender", "severity": severity,
                "title": f"Defender 事件 {event_id} · {level}", "description": description or "Windows Defender 记录了一条事件。",
                "evidence": {"event_id": event_id, "provider": event.get("ProviderName"), "event_time": event_time},
            })
        upsert_local_security_events(baseline_events)

        audit_events = []
        if data_access:
            for event in data_access.get_audit_logs(100, days=days):
                audit_events.append({
                    "id": event["id"],
                    "type": event["event_type"],
                    "success": event["result"] == "success",
                    "message": event["action"],
                    "timestamp": event["created_at"],
                    "details": event.get("details", {}),
                })
        elif security_sandbox:
            for index, event in enumerate(reversed(security_sandbox.audit_log[-50:]), start=1):
                audit_events.append({
                    "id": index,
                    "type": event.get("type", "operation"),
                    "success": bool(event.get("success")),
                    "message": event.get("message", ""),
                    "timestamp": event.get("timestamp"),
                })

        return {
            "code": 200,
            "message": "读取真实安全状态成功",
            "data": {
                "score": score,
                "defender": {
                    "available": defender is not None,
                    "antivirus_enabled": antivirus_enabled,
                    "realtime_enabled": realtime_enabled,
                    "behavior_monitor_enabled": bool(defender and defender.get("BehaviorMonitorEnabled")),
                    "download_protection_enabled": bool(defender and defender.get("IoavProtectionEnabled")),
                    "network_inspection_enabled": bool(defender and defender.get("NISEnabled")),
                    "signature_updated": defender.get("AntivirusSignatureLastUpdated") if defender else None,
                    "signature_version": defender.get("AntivirusSignatureVersion") if defender else None,
                    "quick_scan_started": defender.get("QuickScanStartTime") if defender else None,
                    "full_scan_started": defender.get("FullScanStartTime") if defender else None,
                },
                "firewall": {"available": bool(profiles), "enabled": firewall_enabled, "profiles": profiles},
                "uac": {"available": uac is not None, "enabled": uac_enabled},
                "secure_boot": {"available": secure_boot is not None and bool(secure_boot.get("Supported")), "enabled": secure_boot_enabled},
                "bitlocker": {"available": bitlocker is not None, "volumes": bitlocker if isinstance(bitlocker, list) else ([bitlocker] if bitlocker else [])},
                "updates": {"available": updates is not None, "installed_count": updates.get("Count") if updates else None, "pending_available": pending_updates is not None, "pending_count": pending_count, "pending_titles": (pending_updates.get("Titles") or [])[:10] if isinstance(pending_updates, dict) else []},
                "alert_policy": alert_policy,
                "score_evidence": score_evidence,
                "defender_events": defender_events if isinstance(defender_events, list) else ([defender_events] if defender_events else []),
                "security_events": data_access.get_security_events(100) if data_access else [],
                "sandbox": security_sandbox.get_security_status() if security_sandbox else {},
                "audit_events": audit_events,
                "checked_at": get_current_timestamp(),
            },
        }



    return get_real_security_status
