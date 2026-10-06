"""开发后端的独立 Worker 生命周期管理，不持有 UI 授权或执行工具。"""
import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit

import psutil

from runtime.worker_identity import derive_worker_token


class WorkerSupervisor:
    """每个隔离域一个子进程；崩溃退避重启，未完成租约由持久化队列恢复。"""

    def __init__(self, root_secret, base_url, *, enabled=True, backend_root=None):
        self.root_secret = root_secret
        endpoint = urlsplit(base_url)
        if (endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1", "localhost", "::1")
                or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                or endpoint.path not in ("", "/")):
            raise ValueError("managed Worker requires a loopback HTTP endpoint")
        self.base_url = base_url
        self.enabled = enabled and not getattr(sys, "frozen", False)
        self.reason = "packaged_worker_not_configured" if getattr(sys, "frozen", False) else None
        self.backend_root = Path(backend_root or Path(__file__).resolve().parents[1])
        self.session = uuid.uuid4().hex[:16]
        self.children = {}
        self.restarts = {profile: 0 for profile in ("process", "filesystem")}
        self.retry_at = {profile: 0.0 for profile in self.restarts}
        self.started_at = {}
        self.stopped = asyncio.Event()

    def environment(self, profile):
        # 最小环境不继承 API 密钥、控制令牌、数据库地址或 PYTHONPATH。
        allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATH", "TEMP", "TMP",
                   "LOCALAPPDATA", "APPDATA", "USERPROFILE", "COMSPEC"}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        identity = f"managed:{self.session}:{profile}"
        env.update(ASTRACORE_WORKER_API_URL=self.base_url,
                   ASTRACORE_WORKER_ID=identity, ASTRACORE_WORKER_PROFILE=profile,
                   ASTRACORE_WORKER_TOKEN=derive_worker_token(self.root_secret, identity, profile),
                   ASTRACORE_WORKER_ORCHESTRATED_ONLY="1", PYTHONUNBUFFERED="1",
                   PYTHONUTF8="1", ASTRACORE_WORKER_PARENT_PID=str(os.getpid()),
                   ASTRACORE_WORKER_PARENT_CREATED=str(psutil.Process().create_time()))
        return env

    def tick(self):
        if not self.enabled or self.stopped.is_set():
            return
        now = time.monotonic()
        for profile in self.restarts:
            child = self.children.get(profile)
            if child is not None and child.poll() is None:
                continue
            if child is not None:
                child.wait()
                self.children.pop(profile)
                stable = now - self.started_at.get(profile, now) > 60
                self.restarts[profile] = 1 if stable else self.restarts[profile] + 1
                self.retry_at[profile] = now + min(30, 2 ** min(5, self.restarts[profile]))
            if now < self.retry_at[profile]:
                continue
            try:
                # 不使用 shell；无输出管道以免日志堵塞。状态经控制面暴露，不记录凭据。
                self.children[profile] = subprocess.Popen(
                    [sys.executable, "-m", "runtime.worker_process"], cwd=self.backend_root,
                    env=self.environment(profile), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.started_at[profile] = now
            except OSError:
                self.restarts[profile] += 1
                self.retry_at[profile] = now + 30

    def status(self):
        return {"enabled": self.enabled, "reason": self.reason,
                "workers": [{"profile": profile,
                    "pid": self.children[profile].pid if profile in self.children else None,
                    "state": "running" if profile in self.children and self.children[profile].poll() is None
                    else "restarting" if self.enabled else "disabled",
                    "restarts": self.restarts[profile]} for profile in self.restarts]}

    async def run(self):
        try:
            while not self.stopped.is_set():
                self.tick()
                try:
                    await asyncio.wait_for(self.stopped.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
        finally:
            # 只关闭自己创建的 Worker，不终止 Worker 已启动的用户应用。
            await asyncio.to_thread(self.close)

    def stop(self):
        self.stopped.set()

    def close(self):
        self.stopped.set()
        for child in self.children.values():
            if child.poll() is None:
                child.terminate()
        for child in self.children.values():
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        self.children.clear()
