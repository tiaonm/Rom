"""独立 Worker 进程入口。

环境变量只包含派生 Worker 令牌，不包含控制面根密钥或 UI 会话令牌。
application.launch 与 file.organize 的真实执行都通过各自的持久化日志收口。
"""

from __future__ import annotations

import argparse
import json
import os
import time
import threading
import psutil
import urllib.error
import urllib.request

from runtime.tool_adapters import ToolAdapterRegistry, ToolExecutionRequest


def _required_environment(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing worker environment: {name}")
    return value


class WorkerClient:
    """只调用 Worker 专用租约端点的最小 HTTP 客户端。"""

    def __init__(self) -> None:
        self.base_url = _required_environment("ASTRACORE_WORKER_API_URL").rstrip("/")
        self.worker_id = _required_environment("ASTRACORE_WORKER_ID")
        self.worker_profile = _required_environment("ASTRACORE_WORKER_PROFILE")
        token = _required_environment("ASTRACORE_WORKER_TOKEN")
        self.headers = {
            "Content-Type": "application/json",
            "X-Worker-ID": self.worker_id,
            "X-Worker-Profile": self.worker_profile,
            "X-Worker-Token": token,
        }
        self.adapters = ToolAdapterRegistry()

    def post(self, path: str, payload: dict) -> dict:
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self.headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def run_once(self) -> bool:
        """领取并处理一个任务；返回 False 表示当前队列为空。"""

        leased = self.post(
            "/api/v2/execution-jobs/lease",
            {"worker_profile": self.worker_profile, "lease_seconds": 300,
             "orchestrated_only": os.environ.get("ASTRACORE_WORKER_ORCHESTRATED_ONLY") == "1"},
        ).get("data")
        if not leased:
            return False
        job = leased["job"]
        envelope = leased["execution"]
        journal = None
        process_journal = None
        if envelope["tool_id"] == "file.organize" and not envelope["dry_run"]:
            journal = HttpFileOperationJournal(self, job["job_id"], leased["lease_token"])
        if envelope["tool_id"] == "application.launch" and not envelope["dry_run"]:
            process_journal = HttpProcessLaunchJournal(self, job["job_id"], leased["lease_token"])
        request = ToolExecutionRequest(
            job_id=envelope["job_id"],
            tool_call_id=envelope["tool_call_id"],
            tool_id=envelope["tool_id"],
            tool_version=envelope["tool_version"],
            input_schema_version=envelope["input_schema_version"],
            input_payload=envelope["input_payload"],
            resource_scope=tuple(envelope["resource_scope"]),
            dry_run=envelope["dry_run"],
            timeout_seconds=envelope["timeout_seconds"],
            journal=journal,
            process_journal=process_journal,
        )
        result = self.adapters.execute(request)
        if result.succeeded:
            self.post(
                f"/api/v2/execution-jobs/{job['job_id']}/complete",
                {"lease_token": leased["lease_token"], "output_payload": result.output_payload},
            )
        else:
            self.post(
                f"/api/v2/execution-jobs/{job['job_id']}/fail",
                {
                    "lease_token": leased["lease_token"],
                    "error_code": result.error_code or "TOOL_EXECUTION_FAILED",
                },
            )
        return True


class HttpFileOperationJournal:
    """把适配器的逐文件边界同步到控制面的持久化日志。"""

    def __init__(self, client: WorkerClient, job_id: str, lease_token: str) -> None:
        self.client = client
        self.job_id = job_id
        self.lease_token = lease_token

    def _sync(self, payload: dict) -> list[dict]:
        body = self.client.post(
            f"/api/v2/execution-jobs/{self.job_id}/operations/sync",
            {"lease_token": self.lease_token, **payload},
        )
        return body["data"]["operations"]

    def list(self) -> list[dict]:
        return self._sync({"action": "list"})

    def prepare(self, payload: dict) -> dict:
        return self._sync({"action": "prepare", **payload})[0]

    def transition(
        self, ordinal: int, target: str, error_code: str | None = None
    ) -> dict:
        return self._sync(
            {"action": target, "ordinal": ordinal, "error_code": error_code}
        )[0]


class HttpProcessLaunchJournal:
    """把启动前后进程身份同步到控制面，避免 Worker 重启后盲目重复启动。"""

    def __init__(self, client: WorkerClient, job_id: str, lease_token: str) -> None:
        self.client = client
        self.job_id = job_id
        self.lease_token = lease_token

    def _sync(self, payload: dict) -> dict | None:
        body = self.client.post(
            f"/api/v2/execution-jobs/{self.job_id}/process/sync",
            {"lease_token": self.lease_token, **payload},
        )
        return body["data"].get("launch")

    def get(self) -> dict | None:
        return self._sync({"action": "get"})

    def prepare(self, payload: dict) -> dict:
        record = self._sync({"action": "prepare", **payload})
        assert record is not None
        return record

    def transition(
        self,
        target: str,
        *,
        pid: int | None = None,
        process_create_time: str | None = None,
        error_code: str | None = None,
    ) -> dict:
        record = self._sync(
            {
                "action": target,
                "pid": pid,
                "process_create_time": process_create_time,
                "error_code": error_code,
            }
        )
        assert record is not None
        return record


def main() -> int:
    parser = argparse.ArgumentParser(description="AstraCore isolated worker")
    parser.add_argument("--once", action="store_true", help="poll once and exit")
    args = parser.parse_args()
    if os.environ.get("ASTRACORE_WORKER_PARENT_PID"):
        # 后端被强制关闭时不遗留自动 Worker；创建时间同时防止 PID 被复用。
        parent_pid = int(os.environ["ASTRACORE_WORKER_PARENT_PID"])
        parent_created = float(os.environ["ASTRACORE_WORKER_PARENT_CREATED"])

        def watch_parent():
            while True:
                try:
                    alive = psutil.Process(parent_pid).create_time() == parent_created
                except psutil.Error:
                    alive = False
                if not alive:
                    # 日志先于副作用持久化，未结租约下次按日志恢复，不能盲目重做。
                    os._exit(0)
                time.sleep(1)

        threading.Thread(target=watch_parent, daemon=True).start()
    client = WorkerClient()
    while True:
        try:
            processed = client.run_once()
        except (OSError, urllib.error.HTTPError, ValueError, RuntimeError):
            # 日志不得包含 Worker 令牌或完整输入正文。
            processed = False
        if args.once:
            return 0 if processed else 2
        if not processed:
            time.sleep(1.0)


if __name__ == "__main__":
    raise SystemExit(main())
