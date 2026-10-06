"""执行政策集中定义：声明不是操作系统隔离，未实现的执行能力默认拒绝。"""
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Callable


class PolicyDenied(PermissionError):
    code = 'POLICY_DENIED'


@dataclass(frozen=True)
class ExecutionPolicy:
    """宿主签发的资源预算；模型和 HTTP 请求不能自行选择隔离等级。"""
    working_directory: Path
    read_only_roots: tuple[Path, ...]
    writable_roots: tuple[Path, ...] = ()
    allow_subprocess: bool = False
    allow_network: bool = False
    allow_credentials: bool = False
    timeout_seconds: int = 20
    memory_limit_mb: int = 128
    max_file_bytes: int = 512 * 1024
    max_total_bytes: int = 4 * 1024 * 1024
    max_entries: int = 1000
    external_writes: bool = False
    isolation_adapter: str = 'static-read-only'

    def require_static(self):
        # 静态读取不能通过调用方提供的宽松参数偷偷升级成执行或网络工具。
        if (self.allow_subprocess or self.allow_network or self.allow_credentials
                or self.writable_roots or self.external_writes
                or self.isolation_adapter != 'static-read-only'):
            raise PolicyDenied('静态分析只允许本机有界读取')
        if not (0 < self.max_file_bytes <= 512 * 1024
                and self.max_file_bytes <= self.max_total_bytes <= 4 * 1024 * 1024
                and 0 < self.max_entries <= 1000 and 0 < self.timeout_seconds <= 20):
            raise PolicyDenied('静态分析预算超出支持范围')


def require_capability(tool_id: str, version: str = '1'):
    """只有经过评审的适配器可被分派。S2 隔离未就绪时绝不执行项目命令。"""
    if version != '1' or tool_id not in {'application.launch', 'file.organize', 'project.inspect', 'materials.digest'}:
        raise PolicyDenied('能力未发布或隔离条件未满足：' + tool_id)


def require_application_dispatch(payload: dict):
    """交互应用不是脚本隔离器，拒绝借应用能力执行解释器及命令参数。"""
    from pathlib import PureWindowsPath
    manifest = payload.get('launch_manifest') or {}
    executable = PureWindowsPath(str(manifest.get('executable_path', ''))).stem.casefold()
    command_hosts = {'cmd', 'powershell', 'pwsh', 'python', 'pythonw', 'python3', 'py',
                     'node', 'npm', 'npx', 'bash', 'sh', 'wscript', 'cscript', 'mshta',
                     'rundll32', 'regsvr32', 'msiexec', 'dotnet', 'java', 'javaw', 'ruby', 'perl'}
    if executable in command_hosts or payload.get('arguments'):
        raise PolicyDenied('应用启动仅支持无参数的已授信交互应用；代码执行需要独立隔离能力')


def application_environment():
    """应用不能继承 Worker 令牌和模型密钥；保留 Windows GUI 必需的环境。"""
    import os
    allowed = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'PATH', 'TEMP', 'TMP',
               'LOCALAPPDATA', 'APPDATA', 'USERPROFILE', 'COMSPEC', 'HOME', 'DISPLAY', 'LANG'}
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def deny_legacy_action(function: Callable):
    """拦截服务直接调用和后台分支；仅拦 HTTP 会留下聊天及进程内绕行。"""
    @wraps(function)
    def denied(*args, **kwargs):
        raise PolicyDenied('旧执行入口已停用，请通过可信任务预演、审批和验证')
    return denied


def legacy_chat_notice(text: str, intent: dict) -> str | None:
    """普通问答继续可用；旧意图不得调用 manage_dialog 的执行分支。"""
    import re
    if intent.get('type') not in {'unknown', 'system_info', 'scan_software'}:
        return '该操作尚未接入可信任务流程，当前未执行。应用启动和 PDF 整理请使用任务面板。'
    if re.match(r'^(?:请|帮我|麻烦|帮忙|给我|\s)*(?:删除|新建|创建|复制|移动|重命名|点击|输入|播放|搜索|打开|运行|执行)', text):
        return '当前聊天只提供回答和已发布的任务入口；此操作没有执行，也不会自动改用旧工具。'
    return None
