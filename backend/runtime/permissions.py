"""Ephemeral permission and confirmation state for the current backend process."""

from pathlib import Path
from typing import Any, Dict


# These grants intentionally remain memory-only. Restarting the backend revokes
# them and prevents a stale renderer session from retaining local capabilities.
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
