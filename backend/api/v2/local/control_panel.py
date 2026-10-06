"""用户偏好、本地知识、模型状态和设置接口。

路由负责参数校验与 HTTP 错误映射；配置持久化、模型访问和安全检查通过显式
依赖注入完成，禁止再次直接引用 ``main.py`` 中的全局可变对象。
"""

import asyncio
import json
import logging
import urllib.parse
from typing import Any, Callable, Dict, List

import requests
from fastapi import APIRouter, HTTPException


def create_control_panel_router(
    *,
    settings: Any,
    data_access_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    deepseek_client_provider: Callable[[], Any],
    runtime_ai_settings_provider: Callable[[], Dict[str, Any]],
    timestamp_provider: Callable[[], str],
    logger: logging.Logger,
) -> APIRouter:
    """使用显式运行时依赖创建兼容旧前端的控制面板路由。"""
    router = APIRouter()

    def require_data_access():
        data_access = data_access_provider()
        if data_access is None:
            raise HTTPException(status_code=503, detail="数据库尚未初始化")
        return data_access

    @router.get("/api/v2/user/preferences")
    async def get_user_preferences(user_id: str = "default"):
        try:
            preferences = require_data_access().get_user_preferences(user_id)
            return {
                "code": 200,
                "message": "success",
                "data": preferences,
                "timestamp": timestamp_provider(),
            }
        except Exception as exc:
            logger.error("获取用户偏好失败: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"获取用户偏好失败: {exc}")

    @router.put("/api/v2/user/preferences")
    async def update_user_preferences(request: dict):
        try:
            user_id = request.get("user_id", "default")
            preferences = request.get("preferences", {})
            success = require_data_access().update_user_preferences(user_id, preferences)
            if success:
                return {
                    "code": 200,
                    "message": "用户偏好更新成功",
                    "data": None,
                    "timestamp": timestamp_provider(),
                }
            raise HTTPException(status_code=500, detail="更新用户偏好失败")
        except Exception as exc:
            logger.error("更新用户偏好失败: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"更新用户偏好失败: {exc}")

    @router.get("/api/v2/knowledge/documents")
    async def list_knowledge_documents():
        documents = require_data_access().list_knowledge_documents()
        return {"code": 200, "message": "读取本地知识库成功", "data": documents}

    @router.post("/api/v2/knowledge/documents")
    async def create_knowledge_document(request: dict):
        title = str(request.get("title", "")).strip()
        content = str(request.get("content", "")).strip()
        raw_tags = request.get("tags", [])
        tags = (
            raw_tags
            if isinstance(raw_tags, list)
            else [item.strip() for item in str(raw_tags).split(",") if item.strip()]
        )
        if not title or not content:
            raise HTTPException(status_code=400, detail="知识资料需要标题和内容")
        if len(content) > 50000:
            raise HTTPException(status_code=400, detail="单条知识资料不能超过 50000 个字符")
        document = require_data_access().create_knowledge_document(
            {"title": title, "content": content, "tags": tags[:20]}
        )
        sandbox = security_sandbox_provider()
        if sandbox:
            sandbox.audit_operation(
                "knowledge_document",
                True,
                "已新增本地知识资料",
                {"document_id": document["document_id"]},
            )
        return {"code": 200, "message": "已保存到本地知识库", "data": document}

    @router.delete("/api/v2/knowledge/documents/{document_id}")
    async def delete_knowledge_document(document_id: int):
        if not require_data_access().delete_knowledge_document(document_id):
            raise HTTPException(status_code=404, detail="知识资料不存在或已删除")
        sandbox = security_sandbox_provider()
        if sandbox:
            sandbox.audit_operation(
                "knowledge_document",
                True,
                "已删除本地知识资料",
                {"document_id": document_id},
            )
        return {"code": 200, "message": "已从本地知识库删除"}

    @router.get("/api/v2/ai/status")
    async def get_ai_status():
        runtime = runtime_ai_settings_provider()
        result = {
            "provider": runtime["provider"],
            "model": runtime["model"],
            "local_only": runtime["provider"] == "ollama",
            "available": False,
            "detail": "未检测",
        }
        if runtime["provider"] == "ollama":
            try:
                response = await asyncio.to_thread(
                    requests.get,
                    f"{runtime['ollama_base_url']}/api/tags",
                    timeout=3,
                )
                response.raise_for_status()
                models = [item.get("name") for item in response.json().get("models", [])]
                result.update(
                    {
                        "available": runtime["model"] in models,
                        "detail": "本地服务已连接" if runtime["model"] in models else "Ollama 已启动，但未找到所选模型",
                        "installed_models": models,
                    }
                )
            except requests.RequestException:
                result["detail"] = "无法连接本地 Ollama 服务"
        else:
            client = deepseek_client_provider()
            result.update(
                {
                    "available": bool(client),
                    "detail": "云端模型已配置" if client else "未配置云端模型密钥",
                }
            )
        return {"code": 200, "message": "读取模型状态成功", "data": result}

    def get_default_application_settings() -> Dict[str, Any]:
        return {
            "appName": settings.app_name,
            "language": "zh-CN",
            "theme": "light",
            "notificationsEnabled": True,
            "soundEnabled": True,
            "emailNotifications": False,
            "aiProvider": "deepseek",
            "aiModel": settings.deepseek.model,
            "ollamaBaseUrl": "http://127.0.0.1:11434",
            "newsSearchMode": "domestic_browser",
            "domesticSearchEngine": "baidu",
            "maxTokens": settings.ai_config.max_tokens,
            "temperature": settings.ai_config.temperature,
            "autoSave": True,
            "backupInterval": 30,
            "logLevel": logging.getLevelName(logger.getEffectiveLevel()).lower(),
            "debugMode": settings.debug,
            "experimentalFeatures": False,
            "apiEndpoint": f"http://localhost:{settings.port}",
            "customConfig": "",
        }

    def validate_and_apply_settings(raw_settings: Dict[str, Any]) -> tuple[Dict[str, Any], List[str], List[str]]:
        allowed_themes = {"light", "dark", "auto"}
        allowed_languages = {"zh-CN", "en-US", "ja-JP"}
        allowed_levels = {"debug", "info", "warn", "error"}
        allowed_ai_providers = {"deepseek", "ollama"}
        allowed_news_modes = {"domestic_browser", "verified_rss"}
        allowed_domestic_engines = {"baidu", "sogou", "360"}
        saved = get_default_application_settings()
        saved.update({key: value for key, value in raw_settings.items() if key in saved})
        saved["appName"] = str(saved["appName"]).strip()[:80]
        if not saved["appName"]:
            raise ValueError("应用名称不能为空")
        if saved["theme"] not in allowed_themes or saved["language"] not in allowed_languages:
            raise ValueError("主题或语言设置无效")
        saved["aiProvider"] = str(saved.get("aiProvider", "deepseek")).lower()
        if saved["aiProvider"] not in allowed_ai_providers:
            raise ValueError("模型提供方无效")
        saved["newsSearchMode"] = str(saved.get("newsSearchMode", "domestic_browser"))
        saved["domesticSearchEngine"] = str(saved.get("domesticSearchEngine", "baidu")).lower()
        if saved["newsSearchMode"] not in allowed_news_modes or saved["domesticSearchEngine"] not in allowed_domestic_engines:
            raise ValueError("新闻搜索设置无效")
        saved["ollamaBaseUrl"] = str(saved.get("ollamaBaseUrl", "http://127.0.0.1:11434")).strip().rstrip("/")
        parsed_ollama = urllib.parse.urlparse(saved["ollamaBaseUrl"])
        if parsed_ollama.scheme not in {"http", "https"} or parsed_ollama.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("本地模型地址只能使用 localhost 或 127.0.0.1")
        saved["maxTokens"] = int(saved["maxTokens"])
        saved["temperature"] = float(saved["temperature"])
        if not 100 <= saved["maxTokens"] <= 4000:
            raise ValueError("最大 Token 数应在 100 到 4000 之间")
        if not 0 <= saved["temperature"] <= 2:
            raise ValueError("温度参数应在 0 到 2 之间")
        saved["logLevel"] = str(saved["logLevel"]).lower()
        if saved["logLevel"] not in allowed_levels:
            raise ValueError("日志级别无效")
        if saved.get("customConfig"):
            json.loads(str(saved["customConfig"]))

        settings.app_name = saved["appName"]
        settings.ai_config.max_tokens = saved["maxTokens"]
        settings.ai_config.temperature = saved["temperature"]
        settings.debug = bool(saved["debugMode"])
        if saved["aiModel"]:
            settings.deepseek.model = str(saved["aiModel"]).strip()
            client = deepseek_client_provider()
            if client:
                client.model = settings.deepseek.model
        level_map = {
            "debug": logging.DEBUG,
            "info": logging.INFO,
            "warn": logging.WARNING,
            "error": logging.ERROR,
        }
        logging.getLogger().setLevel(level_map[saved["logLevel"]])
        logger.setLevel(level_map[saved["logLevel"]])
        applied = ["应用名称", "AI 提供方", "AI 模型", "新闻搜索方式", "最大 Token 数", "温度参数", "日志级别", "调试模式"]
        preferences_only = ["主题", "语言", "通知与声音偏好", "自动保存与备份偏好", "实验性功能偏好"]
        return saved, applied, preferences_only

    @router.get("/api/v2/settings")
    async def get_settings(setting_id: str = "default"):
        try:
            settings_data = get_default_application_settings()
            settings_data.update(require_data_access().get_settings(setting_id))
            return {
                "code": 200,
                "message": "获取设置成功",
                "data": settings_data,
                "timestamp": timestamp_provider(),
            }
        except Exception as exc:
            logger.error("获取设置失败: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"获取设置失败: {exc}")

    @router.post("/api/v2/settings")
    async def save_settings(request: dict, setting_id: str = "default"):
        try:
            settings_data, applied, preferences_only = validate_and_apply_settings(request)
            success = require_data_access().save_settings(setting_id, settings_data)
            if success:
                return {
                    "code": 200,
                    "message": "设置已真实保存；支持的运行时配置已立即生效",
                    "data": {
                        "settings": settings_data,
                        "applied": applied,
                        "preferences_only": preferences_only,
                    },
                    "timestamp": timestamp_provider(),
                }
            raise HTTPException(status_code=500, detail="保存设置失败")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=f"设置无效：{exc}")
        except Exception as exc:
            logger.error("保存设置失败: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"保存设置失败: {exc}")

    return router
