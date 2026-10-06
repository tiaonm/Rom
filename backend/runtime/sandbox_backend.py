"""隔离后端契约。配置生成和运行就绪是两回事，禁止回退到主机 Shell。

当前阶段增加了 WSL2 的“能力探测适配器”。它只负责判断机器是否具备候选
运行时，仍不会执行用户代码；未完成网络、文件映射、超时和回传验收前，所有
真实执行都会保持 fail-closed。
"""
from dataclasses import dataclass
import os
import platform
import shutil
import subprocess
from typing import Protocol
import xml.etree.ElementTree as ET

from domain.sandbox import SandboxDenied, SandboxPolicy


@dataclass(frozen=True)
class SandboxResult:
    status: str
    reason: str
    executed: bool = False
    exit_code: int | None = None


class SandboxBackend(Protocol):
    def readiness(self) -> SandboxResult: ...
    def execute(self, job_directory, policy: SandboxPolicy) -> SandboxResult: ...


class WindowsSandboxBackend:
    """首个后端的安全门。未完成真实启动、超时与回传验证前不可执行。"""
    def readiness(self):
        return SandboxResult('unavailable', 'ISOLATED_RUNNER_NOT_VALIDATED')

    def execute(self, job_directory, policy):
        policy.validate()
        # 即便组件已安装也不能自动解锁；禁止 subprocess 或应用启动绕行。
        return self.readiness()

    @staticmethod
    def smoke_configuration(policy=None):
        policy = policy or SandboxPolicy()
        policy.validate()
        root = ET.Element('Configuration')
        for name in ('vGPU', 'Networking', 'AudioInput', 'VideoInput', 'PrinterRedirection', 'ClipboardRedirection'):
            ET.SubElement(root, name).text = 'Disable'
        ET.SubElement(root, 'ProtectedClient').text = 'Enable'
        ET.SubElement(root, 'MemoryInMB').text = str(policy.memory_mb)
        # 就绪检查不携带映射目录和登录命令，因此不能意外运行项目内容。
        return ET.tostring(root, encoding='unicode')


class Wsl2SandboxBackend:
    """WSL2 候选后端的安全门。

    WSL2 可以作为独立的 Linux 虚拟化运行时，但默认配置并不自动等于
    “不可逃逸的代码沙箱”：它可能启用 Windows 路径挂载、Linux/Windows
    互操作和网络。因此本类只做只读就绪检查，并且即使发现发行版也不会
    解锁执行。后续必须完成专用发行版加固、输入传输、输出回传和终止验收，
    才能替换 execute() 的拒绝结果。
    """

    def __init__(self, distribution=None, *, command=None, runner=None, platform_name=None):
        self.distribution = distribution or os.environ.get('ASTRACORE_WSL_DISTRIBUTION', '').strip()
        self.command = command or 'wsl.exe'
        self._runner = runner or subprocess.run
        self._platform_name = platform_name or platform.system()

    @staticmethod
    def _decode(raw):
        """WSL 在 Windows 控制台常返回 UTF-16LE；同时兼容测试桩和 UTF-8。"""
        if isinstance(raw, str):
            return raw
        if not raw:
            return ''
        for encoding in ('utf-16-le', 'utf-8') if b'\x00' in raw[:32] else ('utf-8', 'utf-16-le'):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return ''

    def _call(self, args):
        try:
            return self._runner([self.command, *args], capture_output=True, timeout=3, check=False)
        except (OSError, subprocess.SubprocessError):
            return None

    def _distributions(self):
        result = self._call(['--list', '--quiet'])
        if result is None:
            return None
        output = self._decode(getattr(result, 'stdout', b'') or getattr(result, 'stderr', b''))
        if getattr(result, 'returncode', 1) != 0:
            # 没有发行版时 WSL 会返回安装提示；这不是执行后端故障，
            # 应向用户显示“没有发行版”，而不是误报 WSL 命令不存在。
            if 'install' in output.casefold() or 'distribution' in output.casefold():
                return []
            return None
        names = []
        for line in self._decode(getattr(result, 'stdout', b'')).splitlines():
            name = line.replace('\x00', '').strip().lstrip('*').strip()
            if name and name not in names:
                names.append(name)
        return names

    def readiness(self):
        """返回候选能力状态；不读取用户项目，也不执行项目命令。"""
        if self._platform_name != 'Windows':
            return SandboxResult('unavailable', 'WSL_REQUIRES_WINDOWS')
        # 测试桩不需要真实 PATH；生产环境必须先找到 wsl.exe。
        if self._runner is subprocess.run and shutil.which(self.command) is None:
            return SandboxResult('unavailable', 'WSL_NOT_INSTALLED')
        status = self._call(['--status'])
        distributions = self._distributions()
        if distributions is None:
            if status is None or getattr(status, 'returncode', 1) != 0:
                return SandboxResult('unavailable', 'WSL_STATUS_UNAVAILABLE')
            return SandboxResult('unavailable', 'WSL_DISTRIBUTIONS_UNAVAILABLE')
        if not self.distribution:
            return SandboxResult('unavailable', 'WSL_NO_DISTRIBUTION')
        if self.distribution not in distributions:
            return SandboxResult('unavailable', 'WSL_DISTRIBUTION_NOT_FOUND')
        # 明确的环境变量只是后续部署脚本的人工验收标记，不是安全证明。
        if os.environ.get('ASTRACORE_WSL_SANDBOX_ATTESTED') != '1':
            return SandboxResult('unavailable', 'WSL_ISOLATION_NOT_ATTESTED')
        return SandboxResult('unavailable', 'WSL_EXECUTOR_NOT_RELEASED')

    def execute(self, job_directory, policy):
        """即使发行版存在也拒绝执行，防止误把普通 WSL 当成安全边界。"""
        policy.validate()
        return self.readiness()


def create_sandbox_backend():
    """按宿主显式配置选择候选后端；未知配置直接拒绝启动。

    默认仍是 WindowsSandboxBackend 的 fail-closed 门。只有部署者明确设置
    ``ASTRACORE_SANDBOX_BACKEND=wsl2`` 才会使用 WSL2 探测器，不会因为机器
    恰好安装 WSL 就自动改变执行路径。
    """
    backend_name = os.environ.get('ASTRACORE_SANDBOX_BACKEND', 'windows').strip().casefold()
    if backend_name in {'windows', 'windows-sandbox'}:
        return WindowsSandboxBackend()
    if backend_name == 'wsl2':
        return Wsl2SandboxBackend()
    if backend_name == 'appcontainer':
        from runtime.appcontainer_backend import AppContainerPythonBackend
        return AppContainerPythonBackend.from_environment()
    raise SandboxDenied('UNKNOWN_SANDBOX_BACKEND')
