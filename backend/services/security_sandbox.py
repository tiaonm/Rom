"""
超控项目 - 安全沙箱模块
负责命令执行的安全检查、权限控制和风险审计
包含SecuritySandbox主类，提供命令白名单校验、路径安全检查、风险等级评估、审计日志记录等功能
"""

import logging
import os
from pathlib import Path
import shlex
import subprocess
import time
from datetime import datetime
from typing import Dict, List, Optional, Any

logger = logging.getLogger(__name__)


class SecurityConfig:
    """安全配置类"""
    
    def __init__(self, config: Dict = None):
        self.config = config or {}
        self.sandbox_enabled = self.config.get("sandbox_enabled", True)
        self.allowed_commands = self.config.get("allowed_commands", [])
        self.max_file_upload_size = self.config.get("max_file_upload_size", 10485760)
        self.allowed_file_extensions = self.config.get("allowed_file_extensions", [])
        self.audit_enabled = self.config.get("audit_enabled", True)
        
        logger.info("安全配置初始化完成")


class AuditLog:
    """审计日志类"""
    
    def __init__(self, event_type: str, event_category: str, user_id: str, 
                 action: str, result: str, risk_level: int = 1, details: Dict = None):
        self.event_type = event_type
        self.event_category = event_category
        self.user_id = user_id
        self.action = action
        self.result = result
        self.risk_level = risk_level
        self.details = details or {}
        self.timestamp = datetime.utcnow()
    
    def to_dict(self) -> Dict:
        """转换为字典格式"""
        return {
            "event_type": self.event_type,
            "event_category": self.event_category,
            "user_id": self.user_id,
            "action": self.action,
            "result": self.result,
            "risk_level": self.risk_level,
            "details": self.details,
            "timestamp": self.timestamp.isoformat()
        }


class SecuritySandbox:
    """安全沙箱主类"""
    
    def __init__(self, config: SecurityConfig):
        """初始化安全沙箱"""
        self.config = config
        self.audit_logs = []
        self.restricted_processes = {}
        
        logger.info("安全沙箱初始化完成")
    
    def create_restricted_process(self, command: str, working_directory: str = None) -> Dict:
        """创建受限进程"""
        try:
            logger.info(f"创建受限进程: {command}")
            
            # 检查命令安全性
            if not self.check_command_safety(command):
                self._audit_operation(
                    "process_creation", 
                    "failed", 
                    f"命令不在白名单中: {command}",
                    risk_level=3
                )
                raise SecurityError(f"命令不在白名单中: {command}")
            
            # 设置工作目录
            if working_directory and not os.path.exists(working_directory):
                working_directory = None
            
            # 创建进程
            arguments = shlex.split(command, posix=False)
            if not arguments:
                raise SecurityError("命令不能为空")
            process = subprocess.Popen(
                arguments,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=working_directory
            )
            
            # 记录进程信息
            process_info = {
                "process_id": process.pid,
                "command": command,
                "working_directory": working_directory,
                "started_at": time.time(),
                "process": process
            }
            
            self.restricted_processes[process.pid] = process_info
            
            # 审计日志
            self._audit_operation(
                "process_creation",
                "success",
                f"创建受限进程: {command}",
                risk_level=1,
                details={"process_id": process.pid}
            )
            
            logger.info(f"受限进程创建成功，进程ID: {process.pid}")
            
            return {
                "process_id": process.pid,
                "status": "running",
                "started_at": process_info["started_at"]
            }
            
        except Exception as e:
            logger.error(f"创建受限进程失败: {e}")
            self._audit_operation(
                "process_creation",
                "failed",
                f"创建受限进程失败: {str(e)}",
                risk_level=2
            )
            raise
    
    def check_command_safety(self, command: str) -> bool:
        """检查命令安全性"""
        try:
            logger.info(f"检查命令安全性: {command}")
            
            # 如果沙箱未启用，允许所有命令
            if not self.config.sandbox_enabled:
                return True
            
            if not command or any(char in command for char in ("&", "|", ";", ">", "<", "\r", "\n", "`")):
                logger.warning("命令包含不允许的 shell 控制字符")
                return False
            arguments = shlex.split(command, posix=False)
            if not arguments:
                return False
            executable = Path(arguments[0].strip('"')).name.lower()
            allowed_executables = {
                Path(str(allowed_cmd).strip('"')).name.lower()
                for allowed_cmd in self.config.allowed_commands
                if str(allowed_cmd).strip()
            }
            if executable in allowed_executables:
                logger.info(f"命令在白名单中: {executable}")
                return True
            
            logger.warning(f"命令不在白名单中: {command}")
            return False
            
        except Exception as e:
            logger.error(f"检查命令安全性失败: {e}")
            return False
    
    def _is_system_command(self, command: str) -> bool:
        """Shell 内置命令不应绕过显式的可执行文件白名单。"""
        return False
    
    def enforce_permissions(self, process_id: int, permissions: List[str]) -> bool:
        """强制执行权限控制"""
        try:
            logger.info(f"强制执行权限控制，进程ID: {process_id}, 权限: {permissions}")
            
            if process_id not in self.restricted_processes:
                logger.error(f"进程不存在: {process_id}")
                return False
            
            # 模拟权限控制
            # 实际项目中会使用Windows安全API设置权限
            
            process_info = self.restricted_processes[process_id]
            process_info["permissions"] = permissions
            
            self._audit_operation(
                "permission_enforcement",
                "success",
                f"为进程 {process_id} 设置权限: {permissions}",
                risk_level=1
            )
            
            logger.info(f"权限控制执行成功，进程ID: {process_id}")
            return True
            
        except Exception as e:
            logger.error(f"强制执行权限控制失败: {e}")
            self._audit_operation(
                "permission_enforcement",
                "failed",
                f"为进程 {process_id} 设置权限失败: {str(e)}",
                risk_level=2
            )
            return False
    
    def audit_operation(self, operation: str, result: bool, details: str = None) -> None:
        """审计操作"""
        try:
            status = "success" if result else "failed"
            
            audit_log = AuditLog(
                event_type="operation",
                event_category="system",
                user_id="system",
                action=operation,
                result=status,
                risk_level=1,
                details={"details": details} if details else {}
            )
            
            self.audit_logs.append(audit_log)
            
            # 如果审计日志过多，清理旧日志
            if len(self.audit_logs) > 1000:
                self.audit_logs = self.audit_logs[-500:]
            
            logger.info(f"操作审计记录: {operation} - {status}")
            
        except Exception as e:
            logger.error(f"审计操作失败: {e}")
    
    def _audit_operation(self, operation: str, result: str, details: str = None, risk_level: int = 1) -> None:
        """内部审计操作"""
        if not self.config.audit_enabled:
            return
        
        self.audit_operation(operation, result == "success", details)
    
    def get_audit_logs(self, start_time: datetime = None, end_time: datetime = None) -> List[Dict]:
        """获取审计日志"""
        try:
            logger.info("获取审计日志")
            
            filtered_logs = self.audit_logs
            
            # 按时间过滤
            if start_time:
                filtered_logs = [log for log in filtered_logs if log.timestamp >= start_time]
            if end_time:
                filtered_logs = [log for log in filtered_logs if log.timestamp <= end_time]
            
            # 转换为字典格式
            logs_dict = [log.to_dict() for log in filtered_logs]
            
            logger.info(f"获取到 {len(logs_dict)} 条审计日志")
            return logs_dict
            
        except Exception as e:
            logger.error(f"获取审计日志失败: {e}")
            return []
    
    def check_file_safety(self, file_path: str, operation: str = "read") -> bool:
        """检查文件操作安全性"""
        try:
            logger.info(f"检查文件操作安全性: {operation} - {file_path}")
            
            # 检查文件扩展名
            if not self._check_file_extension(file_path):
                self._audit_operation(
                    "file_operation",
                    "failed",
                    f"文件扩展名不被允许: {file_path}",
                    risk_level=2
                )
                return False
            
            # 检查文件大小（对于上传操作）
            if operation == "upload":
                file_size = os.path.getsize(file_path)
                if file_size > self.config.max_file_upload_size:
                    self._audit_operation(
                        "file_operation",
                        "failed",
                        f"文件大小超过限制: {file_path} ({file_size} bytes)",
                        risk_level=2
                    )
                    return False
            
            # 检查文件路径安全性
            if not self._check_file_path_safety(file_path):
                self._audit_operation(
                    "file_operation",
                    "failed",
                    f"文件路径不安全: {file_path}",
                    risk_level=3
                )
                return False
            
            logger.info(f"文件操作安全检查通过: {operation} - {file_path}")
            return True
            
        except Exception as e:
            logger.error(f"检查文件操作安全性失败: {e}")
            return False
    
    def _check_file_extension(self, file_path: str) -> bool:
        """检查文件扩展名"""
        if not self.config.allowed_file_extensions:
            return True
        
        file_ext = os.path.splitext(file_path)[1].lower().lstrip('.')
        return file_ext in self.config.allowed_file_extensions
    
    def _check_file_path_safety(self, file_path: str) -> bool:
        """检查文件路径安全性"""
        # 检查是否为系统关键路径
        system_paths = [
            "C:\\Windows\\", "C:\\Program Files\\", "C:\\ProgramData\\",
            "C:\\System32\\", "C:\\SysWOW64\\"
        ]
        
        file_path_abs = os.path.abspath(file_path)
        
        for system_path in system_paths:
            if file_path_abs.startswith(system_path):
                return False
        
        return True
    
    def monitor_process(self, process_id: int) -> Dict:
        """监控进程状态"""
        try:
            if process_id not in self.restricted_processes:
                return {"status": "not_found"}
            
            process_info = self.restricted_processes[process_id]
            process = process_info["process"]
            
            # 检查进程状态
            return_code = process.poll()
            
            if return_code is None:
                status = "running"
            else:
                status = "completed"
                # 清理已完成的进程
                del self.restricted_processes[process_id]
            
            return {
                "process_id": process_id,
                "status": status,
                "return_code": return_code,
                "running_time": time.time() - process_info["started_at"]
            }
            
        except Exception as e:
            logger.error(f"监控进程失败: {e}")
            return {"status": "error", "error": str(e)}
    
    def terminate_process(self, process_id: int) -> bool:
        """终止进程"""
        try:
            if process_id not in self.restricted_processes:
                logger.error(f"进程不存在: {process_id}")
                return False
            
            process_info = self.restricted_processes[process_id]
            process = process_info["process"]
            
            # 终止进程
            process.terminate()
            
            # 等待进程结束
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            
            # 清理进程记录
            del self.restricted_processes[process_id]
            
            self._audit_operation(
                "process_termination",
                "success",
                f"终止进程: {process_id}",
                risk_level=1
            )
            
            logger.info(f"进程终止成功: {process_id}")
            return True
            
        except Exception as e:
            logger.error(f"终止进程失败: {e}")
            self._audit_operation(
                "process_termination",
                "failed",
                f"终止进程失败: {process_id} - {str(e)}",
                risk_level=2
            )
            return False
    
    def get_security_status(self) -> Dict:
        """获取安全状态"""
        return {
            "sandbox_enabled": self.config.sandbox_enabled,
            "audit_enabled": self.config.audit_enabled,
            "active_processes": len(self.restricted_processes),
            "total_audit_logs": len(self.audit_logs),
            "allowed_commands_count": len(self.config.allowed_commands),
            "max_file_upload_size": self.config.max_file_upload_size
        }


class SecurityError(Exception):
    """安全异常类"""
    pass


if __name__ == "__main__":
    # 测试安全沙箱
    security_config = SecurityConfig({
        "sandbox_enabled": True,
        "allowed_commands": ["notepad.exe", "calc.exe", "echo"],
        "max_file_upload_size": 10485760,
        "allowed_file_extensions": ["txt", "md", "json"],
        "audit_enabled": True
    })
    
    sandbox = SecuritySandbox(security_config)
    
    # 测试命令安全检查
    safe_commands = ["notepad.exe", "echo Hello World"]
    unsafe_commands = ["format C:", "del C:\\Windows\\system32"]
    
    for cmd in safe_commands:
        is_safe = sandbox.check_command_safety(cmd)
        print(f"命令 '{cmd}' 安全性: {is_safe}")
    
    for cmd in unsafe_commands:
        is_safe = sandbox.check_command_safety(cmd)
        print(f"命令 '{cmd}' 安全性: {is_safe}")
    
    # 测试文件安全检查
    safe_files = ["test.txt", "document.md"]
    unsafe_files = ["malware.exe", "C:\\Windows\\system32\\config\\SAM"]
    
    for file in safe_files:
        is_safe = sandbox.check_file_safety(file, "read")
        print(f"文件 '{file}' 安全性: {is_safe}")
    
    for file in unsafe_files:
        is_safe = sandbox.check_file_safety(file, "read")
        print(f"文件 '{file}' 安全性: {is_safe}")
    
    # 测试创建受限进程
    try:
        process_result = sandbox.create_restricted_process("echo Test Process")
        print(f"受限进程创建结果: {process_result}")
        
        # 监控进程
        process_status = sandbox.monitor_process(process_result["process_id"])
        print(f"进程状态: {process_status}")
        
    except SecurityError as e:
        print(f"安全错误: {e}")
    
    # 获取安全状态
    security_status = sandbox.get_security_status()
    print(f"安全状态: {security_status}")
    
    # 获取审计日志
    audit_logs = sandbox.get_audit_logs()
    print(f"审计日志数量: {len(audit_logs)}")
