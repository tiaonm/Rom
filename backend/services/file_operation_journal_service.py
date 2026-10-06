"""Worker 逐文件日志的输入校验服务。"""

from __future__ import annotations

import re

from infrastructure.file_operation_journal_store import FileOperationJournalStore


class FileOperationJournalService:
    def __init__(self, store: FileOperationJournalStore) -> None:
        self.store = store

    def list(self, job_id: str, worker_id: str, lease_token: str):
        self._lease_token(lease_token)
        return self.store.list_with_lease(job_id, worker_id, lease_token)

    def prepare(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        ordinal: int,
        source_path_hash: str,
        destination_path_hash: str,
        source_size: int,
        source_mtime_ns: str,
        created_parent_count: int,
    ):
        self._lease_token(lease_token)
        for name, value in (
            ("source_path_hash", source_path_hash),
            ("destination_path_hash", destination_path_hash),
        ):
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{name} 格式无效")
        if not re.fullmatch(r"[0-9]{1,32}", source_mtime_ns):
            raise ValueError("source_mtime_ns 格式无效")
        if not 0 <= ordinal < 100 or source_size < 0 or not 0 <= created_parent_count <= 32:
            raise ValueError("逐文件日志数值超出限制")
        return self.store.prepare(
            job_id,
            worker_id,
            lease_token,
            ordinal=ordinal,
            source_path_hash=source_path_hash,
            destination_path_hash=destination_path_hash,
            source_size=source_size,
            source_mtime_ns=source_mtime_ns,
            created_parent_count=created_parent_count,
        )

    def transition(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        ordinal: int,
        target: str,
        error_code: str | None,
    ):
        self._lease_token(lease_token)
        if target not in {"moved", "rolled_back", "rollback_failed", "needs_attention"}:
            raise ValueError("不支持的逐文件日志状态")
        if error_code is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,96}", error_code):
            raise ValueError("error_code 格式无效")
        return self.store.transition(
            job_id,
            worker_id,
            lease_token,
            ordinal=ordinal,
            target=target,
            error_code=error_code,
        )

    @staticmethod
    def _lease_token(value: str) -> None:
        if not 32 <= len(value) <= 128:
            raise ValueError("租约令牌格式无效")
