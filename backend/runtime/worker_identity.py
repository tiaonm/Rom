"""独立 Worker 身份令牌。

后端持有根密钥；每个 Worker 只接收绑定自身 ID 与 profile 的派生令牌，
因此一个 Worker 不能通过修改请求头冒充其他执行隔离域。
"""

from __future__ import annotations

import hashlib
import hmac


def derive_worker_token(root_secret: str, worker_id: str, worker_profile: str) -> str:
    """派生固定身份令牌；根密钥绝不能传入普通 Worker。"""

    identity = f"v1\n{worker_id}\n{worker_profile}".encode("utf-8")
    return hmac.new(root_secret.encode("utf-8"), identity, hashlib.sha256).hexdigest()


def verify_worker_token(
    root_secret: str,
    worker_id: str,
    worker_profile: str,
    supplied_token: str,
) -> bool:
    expected = derive_worker_token(root_secret, worker_id, worker_profile)
    return hmac.compare_digest(expected, supplied_token)


def is_worker_endpoint(method: str, path: str) -> bool:
    """仅执行进程使用的端点；入队、查询和恢复仍属于 UI 控制面。"""

    if method.upper() == "POST" and path == "/api/v2/execution-jobs/lease":
        return True
    if method.upper() != "POST" or not path.startswith("/api/v2/execution-jobs/"):
        return False
    return path.endswith(
        ("/heartbeat", "/complete", "/fail", "/operations/sync", "/process/sync")
    )
