"""Confirmed downloads from the fixed official-software catalog."""

import asyncio
from pathlib import Path
import secrets
import time
from typing import Any, Callable
import urllib.parse

from fastapi import APIRouter, HTTPException
import requests

from runtime.permissions import pending_software_downloads


def create_software_download_router(
    *,
    catalog: dict[str, dict[str, str]],
    security_sandbox_provider: Callable[[], Any],
    record_file_automation: Callable[[str, dict[str, Any], str, str, float], None],
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/v1/software_downloads/catalog")
    async def get_official_software_catalog():
        return {"code": 200, "message": "官方软件目录", "data": [
            {"id": key, "name": item["name"], "publisher": item["publisher"], "source": urllib.parse.urlparse(item["url"]).netloc}
            for key, item in catalog.items()
        ]}

    @router.post("/api/v1/software_downloads/prepare")
    async def prepare_software_download(request: dict):
        software_id = str(request.get("software_id", "")).strip()
        item = catalog.get(software_id)
        if not item:
            raise HTTPException(status_code=404, detail="该软件不在官方软件下载白名单中")
        token = secrets.token_urlsafe(24)
        download_dir = Path.home() / "Downloads"
        pending_software_downloads[token] = {"software_id": software_id, "expires": time.time() + 300}
        return {"code": 200, "message": "请确认软件下载", "data": {
            "confirmation_token": token, "name": item["name"], "publisher": item["publisher"],
            "source": urllib.parse.urlparse(item["url"]).netloc, "save_path": str(download_dir / item["filename"]),
        }}

    @router.post("/api/v1/software_downloads/confirm")
    async def confirm_software_download(request: dict):
        token = str(request.get("confirmation_token", ""))
        pending = pending_software_downloads.pop(token, None)
        if not pending or pending["expires"] < time.time():
            raise HTTPException(status_code=404, detail="下载确认已失效，请重新发起下载")
        item = catalog[pending["software_id"]]
        target = Path.home() / "Downloads" / item["filename"]
        target.parent.mkdir(parents=True, exist_ok=True)
        started_at = time.perf_counter()
        try:
            response = await asyncio.to_thread(requests.get, item["url"], stream=True, timeout=60)
            response.raise_for_status()
            total = 0
            with target.open("wb") as output:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        total += len(chunk)
                        if total > 1024 * 1024 * 1024:
                            raise ValueError("下载文件超过 1GB 安全上限")
                        output.write(chunk)
            if target.suffix.lower() not in {".exe", ".msi", ".zip"}:
                target.unlink(missing_ok=True)
                raise ValueError("下载文件类型不符合安全策略")
            result_message = f"已从官方来源下载到：{target}（{total} 字节）"
            record_file_automation(
                f"软件下载：{item['name']}",
                {"type": "official_download", "source": item["url"], "path": str(target)},
                "success", result_message, started_at,
            )
            security_sandbox_provider().audit_operation("software_download", True, result_message)
            return {"code": 200, "message": "下载完成；为安全起见，系统没有自动安装或运行该文件", "data": {"path": str(target), "size": total}}
        except Exception as exc:
            target.unlink(missing_ok=True)
            security_sandbox_provider().audit_operation("software_download", False, f"软件下载失败：{item['name']}：{exc}")
            raise HTTPException(status_code=502, detail=f"官方下载失败：{exc}")

    return router
