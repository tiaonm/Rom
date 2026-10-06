"""本地操作授权边界与隐私化审计适配器。

所有有副作用的旧版操作都应先经过此层的白名单、路径或会话检查；审计
只记录必要且有界的元数据，禁止把用户文件正文、令牌或完整提示词写入日志。
"""

import os
import shlex
import time
from collections import deque
from typing import Any, Callable, Dict, Optional


class SecurityConfig:
    """本地授权边界使用的运行时安全配置。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        values = config or {}
        self.sandbox_enabled = values.get("sandbox_enabled", True)
        self.allowed_commands = values.get("allowed_commands", [])
        self.max_file_upload_size = values.get("max_file_upload_size", 10 * 1024 * 1024)
        self.allowed_file_extensions = values.get("allowed_file_extensions", [])
        self.audit_enabled = values.get("audit_enabled", True)


class SecuritySandbox:
    """验证本地操作，并输出主动去敏后的审计记录。"""

    def __init__(
        self,
        config: SecurityConfig,
        *,
        audit_sink: Optional[Callable[[Dict[str, Any]], None]] = None,
        application_allow_provider: Optional[Callable[[str], bool]] = None,
    ):
        self.config = config
        self.audit_log = deque(maxlen=1000)
        self._audit_sink = audit_sink
        self._application_allow_provider = application_allow_provider or (lambda _application: False)

    def check_command_safety(self, command: str) -> bool:
        """Allow only one explicitly configured executable without shell syntax."""
        if not isinstance(command, str) or not command.strip():
            return False
        if any(character in command for character in ("&", "|", ";", ">", "<", "\n", "\r", "`")):
            return False
        try:
            executable = os.path.basename(shlex.split(command, posix=False)[0]).lower()
        except ValueError:
            return False
        return executable in {item.lower() for item in self.config.allowed_commands}

    def check_application_safety(self, application: str) -> bool:
        """Validate a launch target against defaults or user-confirmed entries."""
        if not isinstance(application, str) or not application.strip():
            return False
        executable = os.path.basename(application).lower()
        allowed = {item.lower() for item in self.config.allowed_commands}
        allowed_stems = {os.path.splitext(item)[0] for item in allowed}
        return (
            executable in allowed
            or executable in allowed_stems
            or self._application_allow_provider(application)
        )

    def audit_operation(
        self,
        op_type: str,
        success: bool,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Persist bounded audit metadata without request bodies or user content."""
        event = {
            "type": op_type,
            "success": success,
            "message": message,
            "timestamp": time.time(),
        }
        technical_details = {"schema_version": 1, "timestamp": event["timestamp"]}
        if details:
            technical_details.update(
                {key: value for key, value in details.items() if value is not None}
            )
        self.audit_log.append(event)
        if self._audit_sink:
            self._audit_sink(
                {
                    "event_type": op_type,
                    "event_category": "application",
                    "action": message,
                    "result": "success" if success else "failed",
                    "risk_level": 1 if success else 2,
                    "details": technical_details,
                }
            )

    def get_security_status(self) -> Dict[str, Any]:
        return {
            "sandbox_enabled": self.config.sandbox_enabled,
            "audit_enabled": self.config.audit_enabled,
            "audit_log_count": len(self.audit_log),
            "allowed_commands": self.config.allowed_commands,
        }
