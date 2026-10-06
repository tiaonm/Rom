"""Worker 进程启动日志的边界校验服务。"""

from __future__ import annotations

import re

from infrastructure.process_launch_journal_store import ProcessLaunchJournalStore


class ProcessLaunchJournalService:
    """校验 Worker 输入后推进持久化启动状态机。"""

    def __init__(self, store: ProcessLaunchJournalStore) -> None:
        self.store = store

    def get(self, job_id: str, worker_id: str, lease_token: str):
        self._lease_token(lease_token)
        return self.store.get_with_lease(job_id, worker_id, lease_token)

    def prepare(self, job_id: str, worker_id: str, lease_token: str, **payload):
        self._lease_token(lease_token)
        application_id = str(payload.get("application_id", ""))
        if not re.fullmatch(r"[A-Za-z0-9._ -]{1,96}", application_id):
            raise ValueError("application_id 格式无效")
        for key in ("executable_path_hash", "executable_sha256", "arguments_hash"):
            if not re.fullmatch(r"[0-9a-f]{64}", str(payload.get(key, ""))):
                raise ValueError(f"{key} 格式无效")
        raw_pids = payload.get("baseline_pids", [])
        if not isinstance(raw_pids, list) or len(raw_pids) > 1024:
            raise ValueError("baseline_pids 超出限制")
        baseline_pids = tuple(sorted(set(int(value) for value in raw_pids)))
        if any(value <= 0 for value in baseline_pids):
            raise ValueError("baseline_pids 格式无效")
        return self.store.prepare(
            job_id, worker_id, lease_token,
            application_id=application_id,
            executable_path_hash=payload["executable_path_hash"],
            executable_sha256=payload["executable_sha256"],
            arguments_hash=payload["arguments_hash"],
            baseline_pids=baseline_pids,
        )

    def transition(
        self, job_id: str, worker_id: str, lease_token: str, *, target: str,
        pid: int | None, process_create_time: str | None, error_code: str | None,
    ):
        self._lease_token(lease_token)
        if target not in {"started", "start_failed", "needs_attention"}:
            raise ValueError("不支持的进程启动日志状态")
        if pid is not None and pid <= 0:
            raise ValueError("pid 格式无效")
        if process_create_time is not None and not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,9})?", process_create_time):
            raise ValueError("process_create_time 格式无效")
        if error_code is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", error_code):
            raise ValueError("error_code 格式无效")
        return self.store.transition(
            job_id, worker_id, lease_token, target=target, pid=pid,
            process_create_time=process_create_time, error_code=error_code,
        )

    @staticmethod
    def _lease_token(value: str) -> None:
        if not 32 <= len(value) <= 128:
            raise ValueError("租约令牌格式无效")
