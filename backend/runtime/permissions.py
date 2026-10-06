"""当前后端进程内的临时授权和确认状态。

这些授权故意不持久化：后端重启即撤销，避免旧前端会话继续持有本地能力。
它们属于 V1 兼容层，不能替代后续与参数哈希、资源范围绑定的 Approval。
"""

from pathlib import Path
from typing import Any, Dict


# 只保存在内存中；进程重启会主动回收旧 renderer 会话的本地能力。
file_operation_permissions: Dict[str, Path] = {}
pending_file_deletions: Dict[str, Path] = {}
network_search_permissions: set[str] = set()
pending_application_permissions: Dict[str, str] = {}
session_application_permissions: Dict[str, set[str]] = {}
pending_gui_actions: Dict[str, Dict[str, str]] = {}
pending_automation_plans: Dict[str, Dict[str, Any]] = {}
active_automation_controls: Dict[int, Dict[str, Any]] = {}
pending_software_downloads: Dict[str, Dict[str, Any]] = {}
packet_capture_sessions: Dict[str, Dict[str, Any]] = {}
pending_music_searches: Dict[str, Dict[str, Any]] = {}
pending_music_results: Dict[str, Dict[str, Any]] = {}
pending_application_whitelist_changes: Dict[str, Dict[str, Any]] = {}
