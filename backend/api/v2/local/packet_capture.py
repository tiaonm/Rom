"""必须明确确认的本机抓包接口。

接口只允许调用已发现的受控抓包工具，并限制网卡、时长和输出目录。准备结果
不能直接开始抓包，必须由同一会话使用未过期令牌确认。
"""

import asyncio
from collections import Counter
import ipaddress
from pathlib import Path
import re
import secrets
import socket
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException

from runtime.permissions import packet_capture_sessions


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


def create_packet_capture_router(
    *,
    local_task_runtime: Any,
    security_sandbox_provider: Callable[[], Any],
    captures_directory: Callable[[], Path],
    find_tshark: Callable[[], Optional[str]],
    find_colasoft_capsa: Callable[[], Optional[str]],
    psutil: Any,
) -> APIRouter:
    """创建抓包路由，集中处理工具发现、网卡过滤和一次性确认。"""

    router = APIRouter()
    security_sandbox = _ProviderProxy(security_sandbox_provider)

    def get_physical_default_route_ips() -> set[str]:
        """Read IPv4 default-route source addresses without changing network state.

        A proxy adapter can install its own lowest-metric route.  We still use the
        route list, but later exclude known virtual adapters so the UI recommends
        the actual physical uplink (for this machine, WLAN) rather than a tunnel.
        """
        try:
            result = subprocess.run(["route", "print", "-4"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return set()
        route_ips: set[str] = set()
        for line in result.stdout.splitlines():
            match = re.match(r"\s*0\.0\.0\.0\s+0\.0\.0\.0\s+\S+\s+(\d+\.\d+\.\d+\.\d+)\s+\d+", line)
            if match:
                route_ips.add(match.group(1))
        return route_ips


    def get_tshark_interfaces(tshark: str) -> List[Dict[str, Any]]:
        """读取 TShark 网卡并与 Windows 实际适配器匹配，避免默认选中虚拟网卡。"""
        result = subprocess.run([tshark, "-D"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "无法读取抓包网卡")
        addresses = psutil.net_if_addrs()
        adapter_stats = psutil.net_if_stats()
        default_route_ips = get_physical_default_route_ips()
        virtual_keywords = ("virtual", "virtualbox", "vmware", "loopback", "flclash", "本地连接*", "usb")
        interfaces: List[Dict[str, Any]] = []
        for line in result.stdout.splitlines():
            match = re.match(r"\s*(\d+)\.\s+(.*)", line)
            if match:
                raw_name = match.group(2).strip()
                # tshark Windows 输出通常形如 "\\Device\\NPF_{GUID} (WLAN)"。
                friendly_match = re.search(r"\(([^()]*)\)\s*$", raw_name)
                friendly_name = friendly_match.group(1).strip() if friendly_match else raw_name
                ipv4 = [
                    address.address for address in addresses.get(friendly_name, [])
                    if getattr(address, "family", None) == socket.AF_INET and address.address
                ]
                is_up = bool(adapter_stats.get(friendly_name) and adapter_stats[friendly_name].isup)
                friendly_lower = friendly_name.lower()
                is_virtual = any(keyword in friendly_lower for keyword in virtual_keywords)
                # 只推荐处于 Windows 默认路由上的实体网卡，避免误选 VMware、
                # VirtualBox、FlClash 等能联网但不是用户真实出口的虚拟适配器。
                recommended = is_up and not is_virtual and any(value in default_route_ips for value in ipv4)
                display_name = friendly_name
                if ipv4:
                    display_name = f"{friendly_name} · {ipv4[0]}"
                if recommended:
                    display_name += "（推荐）"
                elif is_virtual:
                    display_name += "（虚拟/代理）"
                interfaces.append({
                    "id": match.group(1), "name": raw_name, "friendly_name": friendly_name,
                    "display_name": display_name, "ipv4": ipv4, "is_up": is_up,
                    "is_virtual": is_virtual, "recommended": recommended,
                })
        # 推荐物理网卡优先，其次是在线实体网卡，最后才是虚拟与离线接口。
        interfaces.sort(key=lambda item: (0 if item["recommended"] else 1 if item["is_up"] and not item["is_virtual"] else 2 if item["is_up"] else 3, int(item["id"])))
        return interfaces


    def get_system_network_interfaces() -> List[Dict[str, Any]]:
        """Return Windows adapter names and addresses for selection in external tools.

        These are system adapter labels only, not capture handles.  They let the
        user match the adapter shown in this platform with the adapter selector in
        Capsa when Capsa is used as the capture provider.
        """
        counters = psutil.net_io_counters(pernic=True)
        addresses = psutil.net_if_addrs()
        interfaces: List[Dict[str, Any]] = []
        for name in sorted(set(counters) | set(addresses)):
            ipv4 = []
            for address in addresses.get(name, []):
                if getattr(address, "family", None) == socket.AF_INET and address.address:
                    ipv4.append(address.address)
            interfaces.append({
                "name": name,
                "ipv4": ipv4,
                "active": bool(counters.get(name) and (counters[name].bytes_sent or counters[name].bytes_recv)),
            })
        return interfaces










    def get_capture_history() -> List[Dict[str, Any]]:
        """List local capture metadata only; packet contents are never read here."""
        sessions_by_path = {str(item.get("path")): (capture_id, item) for capture_id, item in packet_capture_sessions.items()}
        records: List[Dict[str, Any]] = []
        for capture_path in sorted(captures_directory().glob("*.pcapng"), key=lambda item: item.stat().st_mtime, reverse=True):
            capture_id, session = sessions_by_path.get(str(capture_path), (None, None))
            running = bool(session and session.get("process") and session["process"].poll() is None)
            stat = capture_path.stat()
            records.append({
                "filename": capture_path.name,
                "capture_id": capture_id,
                "size": stat.st_size,
                "created_at": stat.st_mtime,
                "running": running,
                "interface_id": session.get("interface_id") if session else None,
                "duration": session.get("duration") if session else None,
            })
        return records


    def get_capture_path_from_filename(filename: str) -> Path:
        """Resolve a history filename strictly inside the managed capture directory."""
        candidate = Path(str(filename))
        if candidate.name != str(filename) or candidate.suffix.lower() != ".pcapng":
            raise HTTPException(status_code=400, detail="无效的抓包文件名")
        path = captures_directory() / candidate.name
        if not path.is_file():
            raise HTTPException(status_code=404, detail="抓包文件不存在或已删除")
        return path






    def get_packet_capture_status_data(capture_id: str, session: Dict[str, Any]) -> Dict[str, Any]:
        """Synchronize a TShark session with the controlled task runtime."""
        process = session["process"]
        running = process.poll() is None
        runtime_task_id = session.get("runtime_task_id")
        runtime_task = local_task_runtime.get_task(runtime_task_id) if runtime_task_id else None
        if not running and runtime_task and runtime_task.get("status") in {"queued", "running", "capturing", "analysing"}:
            if session.get("cancelled"):
                runtime_task = local_task_runtime.update_external_task(
                    runtime_task_id, "cancelled", "抓包已由用户停止，已保留当前抓包文件",
                    result={**(runtime_task.get("result") or {}), "capture_id": capture_id},
                )
            elif process.returncode not in {0, None}:
                runtime_task = local_task_runtime.update_external_task(
                    runtime_task_id, "failed", "抓包进程异常结束", error=f"TShark 退出码 {process.returncode}",
                )
            else:
                runtime_task = local_task_runtime.update_external_task(
                    runtime_task_id, "completed", "抓包完成，可生成态势报告",
                    result={**(runtime_task.get("result") or {}), "capture_id": capture_id},
                )
        path = session["path"]
        return {
            "capture_id": capture_id, "running": running, "cancelled": bool(session.get("cancelled")),
            "path": str(path), "size": path.stat().st_size if path.exists() else 0,
            "duration": session["duration"], "started_at": session["started_at"],
            "runtime_task": runtime_task,
        }








    def localize_tshark_verbose_text(raw_text: str) -> str:
        """Add Chinese labels to TShark's verbose field names without touching bytes.

        TShark has no Chinese locale for its ``-V`` packet tree.  This is a
        presentation-only translation of common protocol/field labels; packet
        values, hex dump and application payload remain exactly as captured.
        """
        replacements = {
            "Internet Protocol Version 6": "互联网协议版本 6 [Internet Protocol Version 6]",
            "Internet Protocol Version 4": "互联网协议版本 4 [Internet Protocol Version 4]",
            "Transmission Control Protocol": "传输控制协议 [Transmission Control Protocol]",
            "User Datagram Protocol": "用户数据报协议 [User Datagram Protocol]",
            "Simple Service Discovery Protocol": "简单服务发现协议 [Simple Service Discovery Protocol]",
            "Domain Name System": "域名系统 [Domain Name System]",
            "Transport Layer Security": "传输层安全协议 [Transport Layer Security]",
            "Hypertext Transfer Protocol": "超文本传输协议 [Hypertext Transfer Protocol]",
            "Ethernet II": "以太网 II [Ethernet II]",
            "Frame ": "数据包信息 [Frame] ",
            "Arrival Time": "到达时间 [Arrival Time]",
            "Epoch Time": "Unix 时间戳 [Epoch Time]",
            "Frame Number": "数据包编号 [Frame Number]",
            "Frame Length": "数据包长度 [Frame Length]",
            "Capture Length": "捕获长度 [Capture Length]",
            "Source Address": "源地址 [Source Address]",
            "Destination Address": "目标地址 [Destination Address]",
            "Source Port": "源端口 [Source Port]",
            "Destination Port": "目标端口 [Destination Port]",
            "Header Length": "首部长度 [Header Length]",
            "Total Length": "总长度 [Total Length]",
            "Identification": "标识 [Identification]",
            "Time to Live": "生存时间 [Time to Live]",
            "Header Checksum": "首部校验和 [Header Checksum]",
            "Checksum": "校验和 [Checksum]",
            "Fragment offset": "分片偏移 [Fragment Offset]",
            "Flags": "分段标志 [Flags]",
            "Version": "版本 [Version]",
            "Protocol": "协议 [Protocol]",
            "Length": "长度 [Length]",
            "Source:": "源地址:",
            "Destination:": "目标地址:",
            "Src:": "源地址:",
            "Dst:": "目标地址:",
        }
        # A single regex pass prevents a shorter label such as ``Length`` from
        # changing the English reference retained inside ``[Total Length]``.
        pattern = "|".join(re.escape(label) for label in sorted(replacements, key=len, reverse=True))
        return re.sub(pattern, lambda match: replacements[match.group(0)], raw_text)





    return router
