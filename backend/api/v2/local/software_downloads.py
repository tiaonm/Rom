"""固定官方软件目录的确认式下载接口。

下载地址只能来自后端白名单目录，用户输入不能覆盖 URL；准备接口产生短期
确认令牌，确认后才允许写入用户下载目录。
"""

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
    """创建官方软件下载路由，并保持“准备—确认—下载”的两阶段流程。"""

    router = APIRouter()

    @router.get("/api/v2/software_downloads/catalog")
    async def get_official_software_catalog():
        return {"code": 200, "message": "官方软件目录", "data": [
            {"id": key, "name": item["name"], "publisher": item["publisher"], "source": urllib.parse.urlparse(item["url"]).netloc}
            for key, item in catalog.items()
        ]}



    return router
