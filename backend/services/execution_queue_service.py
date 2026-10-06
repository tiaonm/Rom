"""Worker 持久化队列应用服务。

本层校验 HTTP 无关输入并调用事务存储；真实工具适配器必须在独立 Worker
中使用租约领取任务，不能从 API 路由直接执行副作用。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Optional

from infrastructure.execution_queue_store import ExecutionQueueCommit, ExecutionQueueStore


def _request_hash(payload: dict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ExecutionQueueService:
    """编排入队、租约、心跳、结果提交和崩溃恢复。"""

    def __init__(self, store: ExecutionQueueStore) -> None:
        self.store = store

    def enqueue(
        self,
        tool_call_id: str,
        *,
        expected_task_version: int,
        expected_step_version: int,
        expected_tool_call_version: int,
        idempotency_key: str,
        correlation_id: str,
        actor_id: str,
    ) -> ExecutionQueueCommit:
        request_hash = _request_hash(
            {
                "command": "execution_job.enqueue",
                "tool_call_id": tool_call_id,
                "expected_task_version": expected_task_version,
                "expected_step_version": expected_step_version,
                "expected_tool_call_version": expected_tool_call_version,
            }
        )
        return self.store.enqueue(
            tool_call_id,
            expected_task_version=expected_task_version,
            expected_step_version=expected_step_version,
            expected_tool_call_version=expected_tool_call_version,
            actor_id=actor_id,
            correlation_id=correlation_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def lease_next(
        self, worker_profile: str, worker_id: str, *, lease_seconds: int = 30,
        orchestrated_only: bool = False,
    ) -> Optional[ExecutionQueueCommit]:
        profile = self._identifier("worker_profile", worker_profile, 64)
        worker = self._identifier("worker_id", worker_id, 128)
        if not 10 <= lease_seconds <= 300:
            raise ValueError("租约时长必须为 10 到 300 秒")
        return self.store.lease_next(profile, worker, lease_seconds=lease_seconds,
                                     orchestrated_only=orchestrated_only)

    def execution_envelope(self, commit: ExecutionQueueCommit) -> dict:
        """向已认证 Worker 提供输入正文，并在交付前重新校验服务端哈希。"""

        payload = self.store.task_store.read_payload(commit.tool_call.input_payload_ref)
        if payload.status != "available" or payload.content is None:
            raise ValueError("工具输入载荷不可用")
        parameter_hash = hashlib.sha256(payload.content).hexdigest()
        if parameter_hash != commit.tool_call.parameter_hash:
            raise ValueError("工具输入载荷哈希校验失败")
        input_payload = json.loads(payload.content.decode("utf-8"))
        if not isinstance(input_payload, dict):
            raise ValueError("工具输入载荷不是 JSON 对象")
        return {
            "job_id": commit.job.job_id,
            "tool_call_id": commit.tool_call.tool_call_id,
            "tool_id": commit.tool_call.tool_id,
            "tool_version": commit.tool_call.tool_version,
            "input_schema_version": commit.tool_call.input_schema_version,
            "input_payload": input_payload,
            "resource_scope": list(commit.tool_call.resource_scope),
            "dry_run": commit.tool_call.dry_run,
            "timeout_seconds": commit.tool_call.timeout_seconds,
        }

    def heartbeat(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        extend_seconds: int = 30,
    ) -> ExecutionQueueCommit:
        worker = self._identifier("worker_id", worker_id, 128)
        if not 10 <= extend_seconds <= 300:
            raise ValueError("续租时长必须为 10 到 300 秒")
        self._lease_token(lease_token)
        return self.store.heartbeat(
            job_id, worker, lease_token, extend_seconds=extend_seconds
        )

    def complete(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        output_payload: dict,
    ) -> ExecutionQueueCommit:
        worker = self._identifier("worker_id", worker_id, 128)
        self._lease_token(lease_token)
        encoded = json.dumps(
            output_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if len(encoded) > 256 * 1024:
            raise ValueError("Worker 输出不能超过 256 KiB")
        return self.store.settle(
            job_id, worker, lease_token, succeeded=True, output_payload=encoded
        )

    def fail(
        self, job_id: str, worker_id: str, lease_token: str, *, error_code: str
    ) -> ExecutionQueueCommit:
        worker = self._identifier("worker_id", worker_id, 128)
        self._lease_token(lease_token)
        code = self._identifier("error_code", error_code, 96)
        return self.store.settle(
            job_id, worker, lease_token, succeeded=False, error_code=code
        )

    def recover_expired(self, *, now: Optional[datetime] = None) -> list[ExecutionQueueCommit]:
        """供后端启动和维护端点调用，恢复崩溃 Worker 留下的租约。"""

        return self.store.recover_expired(now=now)

    def get_job(self, job_id: str):
        return self.store.get_job(job_id)

    def list_jobs(self, task_id: str):
        return self.store.list_jobs(task_id)

    @staticmethod
    def _identifier(name: str, value: str, limit: int) -> str:
        normalized = value.strip()
        if not re.fullmatch(rf"[A-Za-z0-9._:-]{{1,{limit}}}", normalized):
            raise ValueError(f"{name} 格式无效")
        return normalized

    @staticmethod
    def _lease_token(value: str) -> None:
        if not 32 <= len(value) <= 128:
            raise ValueError("租约令牌格式无效")
