"""Explicitly confirmed local packet-capture API."""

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


    @router.get("/api/v1/security/packet_capture/providers")
    async def get_packet_capture_providers():
        """Report capture integrations without initiating any network capture."""
        capsa = find_colasoft_capsa()
        tshark = find_tshark()
        return {
            "code": 200,
            "message": "抓包工具状态读取成功",
            "data": {
                "colasoft": {
                    "available": bool(capsa),
                    "path": capsa,
                    "mode": "desktop",
                    "notice": "科来将以独立窗口抓包；平台不读取其实时通信内容。",
                    "interfaces": get_system_network_interfaces(),
                },
                "tshark": {"available": bool(tshark), "path": tshark, "mode": "command_line"},
            },
        }


    @router.post("/api/v1/security/packet_capture/colasoft/launch")
    async def launch_colasoft_capture():
        """Open the installed Capsa application after an explicit user action."""
        capsa = find_colasoft_capsa()
        if not capsa:
            raise HTTPException(status_code=503, detail="未找到科来网络分析系统，请先完成安装")
        try:
            process = subprocess.Popen(
                [capsa],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"无法启动科来：{exc}")
        if security_sandbox:
            security_sandbox.audit_operation(
                "colasoft_launch",
                True,
                "用户确认后启动科来网络分析系统",
                {"application_name": "Csnas.exe", "process_id": process.pid, "launch_status": "started"},
            )
        return {
            "code": 200,
            "message": "科来网络分析系统已启动，请在科来窗口中选择网卡并开始抓包",
            "data": {"pid": process.pid, "path": capsa},
        }


    @router.get("/api/v1/security/packet_capture/interfaces")
    async def list_packet_capture_interfaces():
        """返回可抓包网卡，不启动抓包。"""
        tshark = find_tshark()
        if not tshark:
            raise HTTPException(status_code=503, detail="未找到 Wireshark/TShark，请安装 Wireshark（含 Npcap）")
        try:
            interfaces = get_tshark_interfaces(tshark)
            recommended = next((item["id"] for item in interfaces if item["recommended"]), interfaces[0]["id"] if interfaces else None)
            return {"code": 200, "message": "读取抓包网卡成功", "data": {"tshark": tshark, "interfaces": interfaces, "default_interface_id": recommended}}
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            raise HTTPException(status_code=500, detail=f"读取抓包网卡失败：{exc}")


    @router.post("/api/v1/security/packet_capture/start")
    async def start_packet_capture(request: dict):
        """开始用户明确确认过的短时抓包；参数经约束且不使用 shell。"""
        tshark = find_tshark()
        if not tshark:
            raise HTTPException(status_code=503, detail="未找到 Wireshark/TShark")
        interface_id = str(request.get("interface_id", "")).strip()
        duration = int(request.get("duration_seconds", 30))
        capture_filter = str(request.get("capture_filter", "")).strip()
        if duration < 5 or duration > 300:
            raise HTTPException(status_code=400, detail="抓包时长应为 5 到 300 秒")
        if len(capture_filter) > 200 or any(character in capture_filter for character in "\r\n"):
            raise HTTPException(status_code=400, detail="抓包过滤条件无效")
        interfaces = get_tshark_interfaces(tshark)
        if interface_id not in {item["id"] for item in interfaces}:
            raise HTTPException(status_code=400, detail="请选择有效网卡")
        queued = local_task_runtime.create_external_task(
            "packet_capture", f"packet_capture:{interface_id}", "抓包任务已排队",
            {"interface_id": interface_id, "duration_seconds": duration, "filter_enabled": bool(capture_filter)},
        )
        if queued["deduplicated"]:
            existing = queued["task"] or {}
            capture_id = (existing.get("result") or {}).get("capture_id")
            return {
                "code": 200,
                "message": "该网卡已有抓包任务在运行，已返回现有任务",
                "data": {"capture_id": capture_id, "runtime_task": existing, "deduplicated": True},
            }
        runtime_task = queued["task"]
        capture_dir = captures_directory()
        capture_id = secrets.token_urlsafe(10)
        capture_path = capture_dir / f"capture-{int(time.time())}-{capture_id}.pcapng"
        command = [tshark, "-i", interface_id, "-a", f"duration:{duration}", "-w", str(capture_path)]
        if capture_filter:
            command.extend(["-f", capture_filter])
        try:
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            local_task_runtime.update_external_task(runtime_task["task_id"], "failed", "抓包进程启动失败", error=str(exc))
            raise HTTPException(status_code=500, detail=f"无法启动抓包：{exc}")
        runtime_task = local_task_runtime.update_external_task(
            runtime_task["task_id"], "capturing", "正在采集本机网络包头元数据",
            result={"capture_id": capture_id, "interface_id": interface_id, "path": str(capture_path)},
        )
        packet_capture_sessions[capture_id] = {
            "process": process, "path": capture_path, "started_at": time.time(), "duration": duration,
            "interface_id": interface_id, "filter": capture_filter, "runtime_task_id": runtime_task["task_id"],
            "cancelled": False,
        }
        if security_sandbox:
            security_sandbox.audit_operation(
                "packet_capture",
                True,
                f"开始本地抓包：网卡 {interface_id}，时长 {duration} 秒",
                {
                    "interface_id": interface_id,
                    "capture_duration_seconds": duration,
                    "filter_enabled": bool(capture_filter),
                },
            )
        return {"code": 200, "message": "抓包已开始；系统仅在本机保存 pcapng 文件", "data": {"capture_id": capture_id, "duration": duration, "path": str(capture_path), "runtime_task": runtime_task, "deduplicated": False}}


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


    @router.get("/api/v1/security/packet_capture/history")
    async def list_packet_capture_history():
        """Return the managed capture list, excluding packet payloads by design."""
        return {"code": 200, "message": "抓包历史读取成功", "data": {"captures": get_capture_history()}}


    @router.delete("/api/v1/security/packet_capture/history/{filename}")
    async def delete_packet_capture_history(filename: str):
        """Delete one finished managed capture after an explicit UI confirmation."""
        path = get_capture_path_from_filename(filename)
        active_paths = {
            str(item.get("path")) for item in packet_capture_sessions.values()
            if item.get("process") and item["process"].poll() is None
        }
        if str(path) in active_paths:
            raise HTTPException(status_code=409, detail="抓包仍在进行，不能删除")
        size = path.stat().st_size
        try:
            path.unlink()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"删除抓包文件失败：{exc}")
        if security_sandbox:
            security_sandbox.audit_operation(
                "packet_capture_delete",
                True,
                "用户确认后删除本地抓包文件",
                {"operation_status": "deleted", "file_size_bytes": size},
            )
        return {"code": 200, "message": "抓包文件已删除", "data": {"filename": path.name, "deleted_bytes": size}}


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


    @router.get("/api/v1/security/packet_capture/{capture_id}")
    async def get_packet_capture_status(capture_id: str):
        session = packet_capture_sessions.get(capture_id)
        if not session:
            raise HTTPException(status_code=404, detail="抓包会话不存在或已失效")
        data = get_packet_capture_status_data(capture_id, session)
        if data["running"]:
            message = "抓包进行中"
        elif data["cancelled"]:
            message = "抓包已停止，已保留当前文件"
        else:
            message = "抓包已完成"
        return {"code": 200, "message": message, "data": data}


    @router.post("/api/v1/security/packet_capture/{capture_id}/cancel")
    async def cancel_packet_capture(capture_id: str):
        """Stop one active capture while preserving any safely written pcapng data."""
        session = packet_capture_sessions.get(capture_id)
        if not session:
            raise HTTPException(status_code=404, detail="抓包会话不存在或已失效")
        process = session["process"]
        if process.poll() is None:
            try:
                process.terminate()
                await asyncio.to_thread(process.wait, 5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, 3)
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f"停止抓包失败：{exc}")
        session["cancelled"] = True
        runtime_task_id = session.get("runtime_task_id")
        if runtime_task_id:
            local_task_runtime.update_external_task(
                runtime_task_id, "cancelled", "抓包已由用户停止，已保留当前抓包文件",
                result={"capture_id": capture_id, "path": str(session["path"]), "interface_id": session["interface_id"]},
            )
        if security_sandbox:
            security_sandbox.audit_operation(
                "packet_capture_cancel", True, "用户停止本地抓包并保留已有文件",
                {"interface_id": session["interface_id"], "capture_id": capture_id},
            )
        return {"code": 200, "message": "抓包已停止，当前已写入的数据已保留", "data": get_packet_capture_status_data(capture_id, session)}


    @router.get("/api/v1/security/packet_capture/{capture_id}/report")
    async def get_packet_capture_report(capture_id: str, filename: Optional[str] = None):
        """以中文汇总协议、地址和域名等元数据；不读取任何报文载荷。"""
        session = packet_capture_sessions.get(capture_id)
        tshark = find_tshark()
        if not tshark:
            raise HTTPException(status_code=404, detail="未找到 TShark，无法生成抓包报告")
        if session and session["process"].poll() is None:
            raise HTTPException(status_code=409, detail="抓包尚未完成，请稍后再生成报告")
        if session:
            path = session["path"]
        elif filename:
            # 历史 pcapng 即便跨服务重启仍保留在受管理目录，可重新分析其元数据。
            path = get_capture_path_from_filename(filename)
        else:
            raise HTTPException(status_code=404, detail="抓包会话已失效；请从本地抓包档案选择文件重新分析")
        if not path.exists():
            raise HTTPException(status_code=404, detail="抓包文件不存在")
        # Extract only protocol and connection metadata. Payload, URLs, request
        # bodies, credentials and Cookie values are intentionally excluded.
        fields = [
            "frame.time_epoch", "frame.len", "frame.protocols", "ip.src", "ip.dst",
            "tcp.srcport", "tcp.dstport", "udp.srcport", "udp.dstport",
            "dns.qry.name", "tls.handshake.extensions_server_name", "http.request.method",
            "http.response.code", "frame.number", "ipv6.src", "ipv6.dst", "tcp.flags",
        ]
        command = [tshark, "-n", "-r", str(path), "-T", "fields", "-E", "separator=\t", "-E", "occurrence=f", "-c", "10000"] + [value for field in fields for value in ("-e", field)]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=result.stderr.strip() or "无法分析抓包文件")
        protocol_counts: Counter[str] = Counter()
        domains: set[str] = set()
        remote_hosts: Dict[str, Dict[str, Any]] = {}
        ports: Counter[str] = Counter()
        transport_counts: Counter[str] = Counter()
        http_statuses: Counter[str] = Counter()
        timeline: Counter[int] = Counter()
        flow_records: Dict[str, Dict[str, Any]] = {}
        packet_samples: List[Dict[str, Any]] = []
        layer_counters: Dict[str, Counter[str]] = {
            "链路层": Counter(), "网络层": Counter(), "传输层": Counter(), "应用层": Counter(),
        }
        total_frames = 0
        total_bytes = 0
        capture_times: List[float] = []
        local_ips = {"127.0.0.1", "::1"}
        for addresses in psutil.net_if_addrs().values():
            for address in addresses:
                if getattr(address, "family", None) in {socket.AF_INET, socket.AF_INET6} and address.address:
                    local_ips.add(address.address.split("%")[0])
        meaningful_protocols = {"HTTP", "HTTP2", "HTTP3", "TLS", "QUIC", "DNS", "MDNS", "SSDP", "DHCP", "ICMP", "ICMPV6", "ARP", "TCP", "UDP"}
        link_protocols = {"ETH", "ETHERNET", "SLL", "SLL2", "WLAN", "NULL", "LOOP"}
        network_protocols = {"IP", "IPV6", "ARP"}
        transport_protocols = {"TCP", "UDP", "ICMP", "ICMPV6", "SCTP"}
        non_application_protocols = link_protocols | network_protocols | transport_protocols | {"ETHERTYPE", "DATA"}
        for line in result.stdout.splitlines():
            values = line.split("\t")
            # tshark 对没有该字段的报文会留空；补齐位置以确保字段索引稳定。
            values.extend([""] * (len(fields) - len(values)))
            total_frames += 1
            try:
                timestamp = float(values[0])
                capture_times.append(timestamp)
                timeline[int(timestamp)] += 1
            except (TypeError, ValueError, IndexError):
                pass
            frame_bytes = 0
            try:
                frame_bytes = max(0, int(values[1]))
                total_bytes += frame_bytes
            except (TypeError, ValueError, IndexError):
                pass
            stack = [value.upper() for value in (values[2].split(":") if len(values) > 2 and values[2] else [])]
            protocol_counts[next((value for value in reversed(stack) if value in meaningful_protocols), "OTHER")] += 1
            if "TCP" in stack:
                transport_counts["TCP"] += 1
            if "UDP" in stack:
                transport_counts["UDP"] += 1
            # IPv4 优先；当报文只有 IPv6 时同样保留源/目标地址。
            source = values[3] or values[14]
            target = values[4] or values[15]
            source_port = values[5] or values[7]
            target_port = values[6] or values[8]
            link_layer = next((value for value in stack if value in link_protocols), "其他链路协议")
            network_layer = next((value for value in stack if value in network_protocols), "无网络层地址")
            transport_layer = next((value for value in stack if value in transport_protocols), "未识别传输层")
            application_layer = next((value for value in reversed(stack) if value not in non_application_protocols), "未识别应用协议")
            layer_counters["链路层"][link_layer] += 1
            layer_counters["网络层"][network_layer] += 1
            layer_counters["传输层"][transport_layer] += 1
            layer_counters["应用层"][application_layer] += 1
            protocol_stack = " → ".join(stack) if stack else "未识别协议栈"
            remote_ip, remote_port, direction = "", "", ""
            if source in local_ips and target:
                remote_ip, remote_port, direction = target, target_port, "出站"
            elif target in local_ips and source:
                remote_ip, remote_port, direction = source, source_port, "入站"
            if remote_ip:
                try:
                    is_public = ipaddress.ip_address(remote_ip).is_global
                except ValueError:
                    is_public = False
                host = remote_hosts.setdefault(remote_ip, {"remote_ip": remote_ip, "frames": 0, "bytes": 0, "directions": Counter(), "is_public": is_public})
                host["frames"] += 1
                host["bytes"] += frame_bytes
                host["directions"][direction] += 1
                if remote_port:
                    ports[remote_port] += 1
            # 会话流以源/目标 IP、端口和传输协议聚合，方便直接定位通信双方。
            if source or target:
                flow_key = "|".join([source or "-", source_port or "-", target or "-", target_port or "-", transport_layer])
                flow = flow_records.setdefault(flow_key, {
                    "source_ip": source or "-", "source_port": source_port or "-",
                    "destination_ip": target or "-", "destination_port": target_port or "-",
                    "transport": transport_layer, "application": application_layer,
                    "protocol_stack": protocol_stack, "frames": 0, "bytes": 0,
                })
                flow["frames"] += 1
                flow["bytes"] += frame_bytes
            # 只保留包头元数据的有限样本，绝不返回载荷、Cookie、账号或聊天正文。
            if len(packet_samples) < 200:
                packet_samples.append({
                    "number": values[13] or total_frames, "timestamp": values[0], "bytes": frame_bytes,
                    "source_ip": source or "-", "source_port": source_port or "-",
                    "destination_ip": target or "-", "destination_port": target_port or "-",
                    "protocol_stack": protocol_stack,
                    "layers": {"link": link_layer, "network": network_layer, "transport": transport_layer, "application": application_layer},
                    "tcp_flags": values[16] or "-",
                })
            for value in values[9:11]:
                if value:
                    domains.add(value)
            status = values[12] if len(values) > 12 else ""
            if status:
                http_statuses[status] += 1
        translations = {"TCP": "传输控制协议", "UDP": "用户数据报协议", "DNS": "域名解析", "TLS": "加密握手", "HTTP": "网页请求", "HTTP2": "加密网页传输", "HTTP3": "基于 QUIC 的网页传输", "QUIC": "快速加密传输", "ARP": "局域网地址解析", "ICMP": "网络连通性控制", "ICMPV6": "IPv6 连通性控制", "SSDP": "局域网设备发现", "MDNS": "局域网名称发现", "DHCP": "自动获取网络地址", "OTHER": "其他或未分类协议"}
        protocols = [{"protocol": name, "chinese": translations.get(name, "其他协议"), "frames": count} for name, count in protocol_counts.most_common(10)]
        findings = []
        if protocol_counts.get("HTTP"):
            findings.append({"level": "notice", "title": "发现未加密网页流量", "description": f"检测到 {protocol_counts['HTTP']} 帧 HTTP 元数据；公开网络中建议优先使用 HTTPS。"})
        if protocol_counts.get("SSDP") or protocol_counts.get("MDNS"):
            findings.append({"level": "info", "title": "存在局域网设备发现流量", "description": "SSDP 或 mDNS 常用于投屏、打印机等设备发现，通常属于正常现象。"})
        if protocol_counts.get("TLS") or protocol_counts.get("QUIC") or protocol_counts.get("HTTP3"):
            findings.append({"level": "success", "title": "主要网页流量使用加密传输", "description": "TLS、QUIC 或 HTTP/3 仅显示连接元数据，系统不会解密或展示通信正文。"})
        if not findings:
            findings.append({"level": "info", "title": "未发现明确异常规则", "description": "报告用于辅助理解流量结构，不能替代专业安全研判。"})
        service_names = {"53": "DNS", "80": "HTTP", "123": "NTP 时间同步", "443": "HTTPS", "445": "SMB 文件共享", "3389": "远程桌面", "5353": "mDNS 设备发现", "1900": "SSDP 设备发现"}
        endpoint_records = []
        for host in sorted(remote_hosts.values(), key=lambda item: (item["bytes"], item["frames"]), reverse=True)[:12]:
            directions = " / ".join(f"{name} {count}" for name, count in host["directions"].items())
            endpoint_records.append({"remote_ip": host["remote_ip"], "frames": host["frames"], "bytes": host["bytes"], "directions": directions, "scope": "公网地址" if host["is_public"] else "局域网/组播地址"})
        four_layer_summary = [
            {"layer": layer, "items": [{"protocol": name, "frames": count} for name, count in counter.most_common(5)]}
            for layer, counter in layer_counters.items()
        ]
        top_flows = sorted(flow_records.values(), key=lambda item: (item["bytes"], item["frames"]), reverse=True)[:30]
        return {"code": 200, "message": "中文抓包报告生成完成", "data": {
            "file": path.name, "size": path.stat().st_size, "protocols": protocols,
            "summary": {"total_frames": total_frames, "total_bytes": total_bytes, "unique_endpoints": len(remote_hosts), "domain_count": len(domains), "duration_seconds": round(max(capture_times) - min(capture_times), 2) if len(capture_times) > 1 else 0},
            "domains": sorted(domains)[:100],
            "top_endpoints": endpoint_records,
            "top_ports": [{"port": port, "service": service_names.get(port, "未知/应用自定义端口"), "frames": count} for port, count in ports.most_common(10)],
            "four_layer_summary": four_layer_summary,
            "top_flows": top_flows,
            "packet_samples": packet_samples,
            "transport": [{"protocol": name, "frames": count} for name, count in transport_counts.most_common()],
            "http_statuses": [{"status": name, "frames": count} for name, count in http_statuses.most_common(8)],
            "timeline": [{"timestamp": timestamp, "frames": count} for timestamp, count in sorted(timeline.items())[-30:]],
            "findings": findings,
            "notice": "报告仅分析协议、IP、端口和域名等元数据，不包含或翻译密码、Cookie、聊天正文及 HTTPS 加密内容。",
        }}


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


    @router.get("/api/v1/security/packet_capture/{capture_id}/packet/{packet_number}/raw")
    async def get_packet_capture_raw_packet(capture_id: str, packet_number: int, filename: Optional[str] = None):
        """Temporarily render one locally captured raw frame after explicit user confirmation.

        The endpoint deliberately accepts only an in-memory capture id and numeric
        frame number.  It never saves raw bytes in the audit database or sends them
        to a third party; the browser receives a bounded local-only TShark view.
        """
        session = packet_capture_sessions.get(capture_id)
        tshark = find_tshark()
        if not tshark:
            raise HTTPException(status_code=404, detail="未找到 TShark，无法读取原始帧")
        if packet_number < 1 or packet_number > 1000000:
            raise HTTPException(status_code=400, detail="无效的数据包编号")
        if session and session["process"].poll() is None:
            raise HTTPException(status_code=409, detail="抓包尚未完成，暂不能读取原始帧")
        if session:
            path = session["path"]
        elif filename:
            # 服务重启后会话内存会清空，但用户保留的受管理 pcapng 仍可安全读取。
            path = get_capture_path_from_filename(filename)
        else:
            raise HTTPException(status_code=404, detail="抓包会话已失效；请返回抓包档案重新选择文件，或重新生成报告")
        if not path.exists():
            raise HTTPException(status_code=404, detail="抓包文件不存在或已被清理")
        # The filter is built solely from an integer path parameter, not user shell input.
        # Do not use ``-c 1`` here: TShark applies that read limit before the
        # display filter, which makes every requested frame except frame 1 appear
        # missing.  ``frame.number`` is unique, so the display filter itself
        # already guarantees that at most one frame is rendered.
        command = [tshark, "-n", "-r", str(path), "-Y", f"frame.number == {packet_number}", "-V", "-x"]
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="读取原始帧超时")
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=result.stderr.strip() or "无法读取原始帧")
        raw_text = result.stdout.strip()
        if not raw_text:
            raise HTTPException(status_code=404, detail="未找到该数据包；它可能不在当前抓包文件中")
        # Keep a responsive upper bound for the browser. The underlying pcap remains unchanged.
        max_characters = 180000
        truncated = len(raw_text) > max_characters
        if truncated:
            raw_text = raw_text[:max_characters]
        if security_sandbox:
            security_sandbox.audit_operation(
                "packet_raw_view",
                True,
                "用户确认后在本机查看单个数据包的原始帧",
                {"packet_number": packet_number, "view_mode": "local_only", "content_saved": False, "capture_file": path.name},
            )
        return {"code": 200, "message": "原始帧读取完成", "data": {
            "packet_number": packet_number, "raw_text": raw_text,
            "localized_text": localize_tshark_verbose_text(raw_text), "truncated": truncated,
            "notice": "此内容可能包含敏感通信数据，仅在当前浏览器会话中临时显示；不会写入审计数据库或上传。",
            "translation_notice": "中文视图仅翻译协议与字段名称；IP、端口、十六进制字节及报文正文均保持原始值。",
        }}



    return router
