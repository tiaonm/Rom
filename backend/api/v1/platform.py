"""Bootstrap, health, controlled command, and system-status API."""

import os
import sys
import time
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse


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


def create_platform_router(
    *,
    local_control_token: str,
    local_control_session_id: str,
    is_loopback_request: Callable[[Request], bool],
    is_allowed_frontend_origin: Callable[[Request], bool],
    data_access_provider: Callable[[], Any],
    ai_engine_provider: Callable[[], Any],
    windows_automation_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    is_admin: Callable[[], bool],
    timestamp_provider: Callable[[], str],
    psutil: Any,
    pywinauto: Any,
    logger: Any,
) -> APIRouter:
    router = APIRouter()
    LOCAL_CONTROL_TOKEN = local_control_token
    LOCAL_CONTROL_SESSION_ID = local_control_session_id
    _is_loopback_request = is_loopback_request
    _is_allowed_frontend_origin = is_allowed_frontend_origin
    data_access = _ProviderProxy(data_access_provider)
    ai_engine = _ProviderProxy(ai_engine_provider)
    windows_automation = _ProviderProxy(windows_automation_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    @router.get("/api/v1/auth/bootstrap")
    async def bootstrap_local_control(request: Request):
        """Return this process's ephemeral token to the trusted local renderer.

        This endpoint deliberately accepts neither arbitrary origins nor remote
        clients.  The token is only a browser-to-local-service boundary; native
        malware running as the same Windows user is outside that boundary and is
        addressed separately through least privilege and Windows isolation.
        """
        if not _is_loopback_request(request) or not _is_allowed_frontend_origin(request):
            raise HTTPException(status_code=403, detail="仅允许本机桌面界面初始化本地控制会话")
        return JSONResponse(
            content={"code": 200, "data": {
                "token": LOCAL_CONTROL_TOKEN,
                "session_id": LOCAL_CONTROL_SESSION_ID,
            }},
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )


    @router.get("/")
    async def root():
        """根路径健康检查"""
        return {
            "code": 200,
            "message": "超控智能助手后端服务运行正常",
            "data": {
                "service": "chao-kong-backend",
                "version": "1.0.0",
                "status": "running",
                "admin_rights": is_admin(),
                "python_version": sys.version,
                "dependencies": {
                    "psutil": psutil.__version__,
                    "pywinauto": pywinauto.__version__ if hasattr(pywinauto, '__version__') else "unknown"
                }
            },
            "timestamp": get_current_timestamp()
        }


    @router.get("/health")
    async def health_check():
        """健康检查接口"""
        services_status = {
            "database": bool(data_access),
            "ai_engine": bool(ai_engine),
            "windows_automation": bool(windows_automation),
            "security_sandbox": bool(security_sandbox)
        }
        
        return {
            "code": 200,
            "message": "服务状态检查完成",
            "data": {
                "status": "healthy" if all(services_status.values()) else "degraded",
                "services": services_status,
                "admin_rights": is_admin()
            },
            "timestamp": get_current_timestamp()
        }


    @router.post("/api/v1/commands/execute")
    async def execute_command(request: dict):
        """执行系统命令"""
        try:
            command = request.get("command")
            timeout = request.get("timeout", 30)
            session_id = request.get("session_id", "default")
            
            if not command:
                raise HTTPException(status_code=400, detail="命令不能为空")
            
            # 检查命令安全性
            if not security_sandbox.check_command_safety(command):
                raise HTTPException(status_code=403, detail=f"命令不在白名单中：{command}")
            
            # 执行命令
            result = windows_automation.execute_command(command, timeout)
            
            # 审计日志
            security_sandbox.audit_operation(
                "command_execution",
                result.exit_code == 0,
                # Never retain the full command line: it may contain a path,
                # argument or credential supplied by the user.  The executable
                # name and result are sufficient for an audit trail.
                f"执行受控命令：{os.path.basename(str(command).strip().split()[0])}，退出码：{result.exit_code}",
                {
                    "command_name": os.path.basename(str(command).strip().split()[0]),
                    "exit_code": result.exit_code,
                    "duration_ms": round(result.execution_time * 1000, 2),
                },
            )
            
            return {
                "code": 200,
                "message": "命令执行成功",
                "data": {
                    "command_id": f"cmd_{session_id}_{int(time.time())}",
                    "status": "completed",
                    "exit_code": result.exit_code,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "execution_time": result.execution_time
                },
                "timestamp": get_current_timestamp()
            }
            
        except Exception as e:
            logger.error(f"命令执行失败: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"命令执行失败: {str(e)}")


    # 系统信息接口
    @router.get("/api/v1/system/status")
    async def get_system_status():
        """获取系统状态"""
        try:
            system_info = windows_automation.get_system_info()
            security_status = security_sandbox.get_security_status()
            
            return {
                "code": 200,
                "message": "success",
                "data": {
                    "system_info": system_info,
                    "security_status": security_status,
                    "service_status": {
                        "api_server": "running",
                        "ai_engine": "running" if ai_engine else "stopped",
                        "automation_service": "running" if windows_automation else "stopped",
                        "security_service": "running" if security_sandbox else "stopped"
                    },
                    "admin_rights": is_admin()
                },
                "timestamp": get_current_timestamp()
            }
            
        except Exception as e:
            logger.error(f"获取系统状态失败: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"获取系统状态失败: {str(e)}")



    return router
