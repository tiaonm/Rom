"""Local chat, attachment, OCR, history, and completion HTTP API."""

import asyncio
from io import BytesIO
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
import requests

from integrations.model_clients import OllamaClient
from runtime.permissions import pending_application_permissions, session_application_permissions


class _ProviderProxy:
    def __init__(self, provider: Callable[[], Any]):
        self._provider = provider

    def __bool__(self) -> bool:
        return self._provider() is not None

    def __getattr__(self, name: str) -> Any:
        target = self._provider()
        if target is None:
            raise RuntimeError("服务尚未初始化")
        return getattr(target, name)


def create_chat_router(
    *,
    data_access_provider: Callable[[], Any],
    ai_engine_provider: Callable[[], Any],
    deepseek_client_provider: Callable[[], Any],
    security_sandbox_provider: Callable[[], Any],
    chat_uploads_directory: Callable[[], Path],
    configure_local_tesseract: Callable[[Any], None],
    prepare_chat_image_for_ocr: Callable[[Any], Any],
    get_runtime_ai_settings: Callable[[], Dict[str, Any]],
    build_local_knowledge_context: Callable[[str], Any],
    load_local_chat_vision_images: Callable[[Any], Any],
    create_authorized_directory: Callable[[str, str], Any],
    create_authorized_react_login_project: Callable[[str, str], Any],
    open_authorized_website: Callable[[str, str], Any],
    request_authorized_deletion: Callable[[str, str], Any],
    request_gui_automation: Callable[[str, str], Any],
    request_netease_music_search: Callable[[str, str], Any],
    run_authorized_web_search: Callable[[str, str], Any],
    record_chat_automation: Callable[[Dict[str, Any]], None],
    build_chat_execution_report: Callable[..., Dict[str, Any]],
    build_model_unavailable_response: Callable[[], str],
    timestamp_provider: Callable[[], str],
    logger: Any,
) -> APIRouter:
    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    ai_engine = _ProviderProxy(ai_engine_provider)
    deepseek_client = _ProviderProxy(deepseek_client_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    get_current_timestamp = timestamp_provider

    @router.get("/api/v1/chat/ocr/status")
    async def get_chat_ocr_status():
        """Expose only local OCR availability and installed language codes to the UI."""
        try:
            import pytesseract
            configure_local_tesseract(pytesseract)
            languages = await asyncio.to_thread(pytesseract.get_languages)
            return {"code": 200, "message": "本机 OCR 可用", "data": {"available": True, "languages": languages}}
        except Exception as exc:
            return {"code": 200, "message": "本机 OCR 暂不可用", "data": {"available": False, "languages": [], "reason": type(exc).__name__}}


    @router.post("/api/v1/chat/attachments")
    async def save_chat_image_attachment(session_id: str = Form(...), image: UploadFile = File(...)):
        """Store a pasted image locally without OCR for a vision-capable model."""
        allowed_types = {"image/png", "image/jpeg", "image/webp", "image/bmp"}
        if image.content_type not in allowed_types:
            raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、WEBP 或 BMP 图片")
        raw = await image.read()
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片不能为空且不能超过 8 MB")
        try:
            from PIL import Image, UnidentifiedImageError
            from io import BytesIO
            with Image.open(BytesIO(raw)) as source:
                source.verify()
            with Image.open(BytesIO(raw)) as source:
                width, height = source.size
        except (ImportError, UnidentifiedImageError, OSError) as exc:
            raise HTTPException(status_code=400, detail=f"无法读取图片：{exc}")
        suffix = Path(image.filename or "image.png").suffix.lower() or ".png"
        attachment_id = secrets.token_urlsafe(12)
        target = chat_uploads_directory() / f"{int(time.time())}-{attachment_id}{suffix}"
        target.write_bytes(raw)
        security_sandbox.audit_operation("chat_image_attachment", True, "保存本机聊天图片附件（未执行 OCR）", {"attachment_id": attachment_id, "bytes": len(raw), "width": width, "height": height})
        return {"code": 200, "message": "图片已保存到本机，将按当前模型能力处理", "data": {"attachment_id": attachment_id, "name": image.filename or "image", "size": len(raw), "width": width, "height": height}}


    @router.post("/api/v1/chat/ocr")
    async def extract_chat_image_text(
        session_id: str = Form(...),
        image: UploadFile = File(...),
        languages: str = Form("chi_sim+eng"),
    ):
        allowed_types = {"image/png", "image/jpeg", "image/webp", "image/bmp"}
        if image.content_type not in allowed_types:
            raise HTTPException(status_code=400, detail="仅支持 PNG、JPG、WEBP 或 BMP 图片")
        raw = await image.read()
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="图片不能为空且不能超过 8 MB")
        try:
            from PIL import Image, UnidentifiedImageError
            from io import BytesIO
            with Image.open(BytesIO(raw)) as source:
                source.verify()
            with Image.open(BytesIO(raw)) as source:
                width, height = source.size
        except (ImportError, UnidentifiedImageError, OSError) as exc:
            raise HTTPException(status_code=400, detail=f"无法读取图片：{exc}")

        suffix = Path(image.filename or "image.png").suffix.lower() or ".png"
        attachment_id = secrets.token_urlsafe(12)
        target = chat_uploads_directory() / f"{int(time.time())}-{attachment_id}{suffix}"
        target.write_bytes(raw)
        try:
            import pytesseract
            from PIL import Image
            requested_languages = [item.strip().lower() for item in languages.split("+") if item.strip()]
            if not requested_languages or len(requested_languages) > 6 or any(not re.fullmatch(r"[a-z0-9_]+", item) for item in requested_languages):
                raise HTTPException(status_code=400, detail="OCR 语言参数无效")
            configure_local_tesseract(pytesseract)
            installed_languages = await asyncio.to_thread(pytesseract.get_languages)
            missing_languages = sorted(set(requested_languages) - set(installed_languages))
            if missing_languages:
                raise HTTPException(status_code=400, detail=f"未安装 OCR 语言包：{', '.join(missing_languages)}")
            with Image.open(target) as source:
                prepared_source = prepare_chat_image_for_ocr(source)
                ocr_text = await asyncio.to_thread(
                    pytesseract.image_to_string,
                    prepared_source,
                    lang="+".join(requested_languages),
                )
        except ImportError:
            ocr_text = ""
            ocr_status = "unavailable"
            ocr_message = "本机未安装 pytesseract；请安装依赖并安装 Tesseract OCR（含中文语言包）后重试。"
        except pytesseract.TesseractNotFoundError:
            ocr_text = ""
            ocr_status = "unavailable"
            ocr_message = "未检测到本机 Tesseract OCR 程序；图片已保存在本机，但尚未识别文字。"
        except HTTPException:
            raise
        except Exception as exc:
            logger.info("本地 OCR 未完成: %s", exc)
            ocr_text = ""
            ocr_status = "failed"
            # Return a bounded diagnostic to the owner. This makes local OCR setup
            # actionable without exposing an unbounded subprocess error or file data.
            diagnostic = " ".join(str(exc).split())[:360]
            ocr_message = f"本地 OCR 识别失败：{type(exc).__name__}{f'：{diagnostic}' if diagnostic else ''}"
        else:
            ocr_text = "\n".join(line.strip() for line in ocr_text.splitlines() if line.strip())[:12000]
            ocr_status = "completed"
            ocr_message = "已使用本机 Tesseract 完成文字识别" if ocr_text else "未在图片中识别到可读取文字"
        security_sandbox.audit_operation("chat_image_ocr", ocr_status == "completed", "处理本机聊天图片附件", {"attachment_id": attachment_id, "bytes": len(raw), "width": width, "height": height, "ocr_status": ocr_status, "languages": languages, "preprocessed": True})
        return {"code": 200, "message": ocr_message, "data": {"attachment_id": attachment_id, "name": image.filename or "image", "size": len(raw), "width": width, "height": height, "ocr_status": ocr_status, "ocr_text": ocr_text, "languages": requested_languages, "preprocessed": True}}


    @router.get("/api/v1/chat/history")
    async def get_chat_history(conversation_id: str, limit: int = 80):
        if not re.fullmatch(r"chat-[A-Za-z0-9_-]{8,80}", conversation_id or ""):
            raise HTTPException(status_code=400, detail="会话标识无效")
        history = data_access.get_interaction_history(conversation_id, limit=max(1, min(limit, 200)))
        messages = []
        for item in history:
            messages.extend([
                {"role": "user", "content": item["user_input"], "timestamp": item["created_at"]},
                {"role": "assistant", "content": item["ai_response"], "timestamp": item["created_at"]},
            ])
        return {"code": 200, "message": "读取历史聊天成功", "data": {"conversation_id": conversation_id, "messages": messages}}


    @router.get("/api/v1/chat/conversations")
    async def list_chat_conversations():
        return {"code": 200, "message": "读取本机聊天会话成功", "data": data_access.list_chat_conversations()}


    # AI对话接口
    @router.post("/api/v1/chat/completions")
    async def chat_completions(request: dict):
        """AI对话接口"""
        try:
            messages = request.get("messages", [])
            session_id = request.get("session_id", "default")
            conversation_id = str(request.get("conversation_id", session_id)).strip()
            if not re.fullmatch(r"chat-[A-Za-z0-9_-]{8,80}", conversation_id):
                conversation_id = session_id
            
            if not messages:
                raise HTTPException(status_code=400, detail="消息不能为空")
            
            # 获取最后一条用户消息
            user_message = None
            latest_user_message: Optional[Dict[str, Any]] = None
            for msg in reversed(messages):
                if msg.get("role") == "user":
                    user_message = msg.get("content")
                    latest_user_message = msg
                    break
            
            if not user_message:
                raise HTTPException(status_code=400, detail="未找到用户消息")
            vision_images = load_local_chat_vision_images(latest_user_message.get("attachments") if latest_user_message else [])
            
            # Explicit file creation is separately session-authorized; it never
            # falls through to the chat model.
            intent: Optional[Dict[str, Any]] = None
            file_response = request_netease_music_search(session_id, user_message)
            if file_response is None:
                file_response = request_gui_automation(session_id, user_message)
            if file_response is None:
                file_response = open_authorized_website(session_id, user_message)
            if file_response is None:
                file_response = run_authorized_web_search(session_id, user_message)
            if file_response is None:
                file_response = request_authorized_deletion(session_id, user_message)
            if file_response is None:
                file_response = create_authorized_react_login_project(session_id, user_message)
            if file_response is None:
                file_response = create_authorized_directory(session_id, user_message)
            if file_response is not None:
                response = file_response
                model_name = "local-file-operation"
            # 系统自动化指令走本地、受白名单保护的实现；普通对话交给 DeepSeek。
            else:
                intent = ai_engine.parse_intent(user_message)
                if intent["type"] != "unknown" or intent["action"] is not None:
                    app_path = intent.get("app_path")
                    temporarily_allowed = app_path and app_path.lower() in session_application_permissions.get(session_id, set())
                    if intent["type"] in {"launch_app", "launch_and_play_media"} and app_path and not temporarily_allowed and not security_sandbox.check_application_safety(app_path):
                        pending_application_permissions[session_id] = app_path
                        response = f"__APP_ALLOW_CONFIRM__:{app_path}"
                        model_name = "local-permission"
                    else:
                        response = ai_engine.manage_dialog(session_id, user_message, intent=intent)
                        record_chat_automation(intent)
                        model_name = "local-automation"
                else:
                    # 普通对话只使用用户显式选择的模型提供方。默认不会因本地模型
                    # 暂不可用而把内容悄悄发送到云端。
                    try:
                        runtime_ai = get_runtime_ai_settings()
                        knowledge_context, knowledge_evidence = build_local_knowledge_context(user_message)
                        if runtime_ai["provider"] == "ollama":
                            client = OllamaClient(runtime_ai["ollama_base_url"], runtime_ai["model"])
                            model_messages = [dict(message) for message in messages]
                            if vision_images:
                                for message in reversed(model_messages):
                                    if message.get("role") == "user":
                                        message["images"] = vision_images
                                        break
                            response = await asyncio.to_thread(client.chat, model_messages, knowledge_context)
                            model_name = f"ollama:{runtime_ai['model']}"
                        elif deepseek_client:
                            if vision_images:
                                response = (
                                    "当前配置的 DeepSeek 对话模型是文本模型，不能可靠地接收原图。"
                                    "图片已留在本机，未上传到云端；请点击“图片识别”后发送文字，"
                                    "或在设置中切换到支持图片的本地 Ollama 视觉模型。"
                                )
                                model_name = "deepseek-text-only"
                            else:
                                deepseek_client.model = runtime_ai["model"]
                                response = await asyncio.to_thread(deepseek_client.chat, messages, knowledge_context)
                                model_name = f"deepseek:{runtime_ai['model']}"
                        else:
                            response = build_model_unavailable_response()
                            model_name = "model-unavailable"
                        if knowledge_evidence:
                            intent = {"type": "knowledge_answer", "action": None, "message": "根据本地知识库回答", "execution_report": {
                                "state": "completed", "verified": True,
                                "verification": "回答已引用本机知识库资料；资料内容仍应按原文核验。"
                            }, "execution_evidence": [{"label": "本地资料", "value": item["title"]} for item in knowledge_evidence]}
                    except requests.RequestException as exc:
                        logger.error("AI provider request failed: %s", exc)
                        provider_name = "本地 Ollama" if 'runtime_ai' in locals() and runtime_ai.get("provider") == "ollama" else "DeepSeek"
                        raise HTTPException(status_code=502, detail=f"{provider_name} 暂时不可用，请检查模型服务后重试")
                    except (ValueError, RuntimeError) as exc:
                        logger.error("AI provider response failed: %s", exc)
                        raise HTTPException(status_code=502, detail=f"模型配置或返回无效：{exc}")
            
            execution_report = build_chat_execution_report(response, model_name, intent)

            # 保存交互记录
            interaction_data = {
                # Conversation identity is for local history only; it is never
                # reused as an authorization token for filesystem or automation.
                "session_id": conversation_id,
                "user_input": user_message,
                "ai_response": response,
                "quality_score": 0.9,
                "timestamp": get_current_timestamp()
            }
            data_access.save_interaction(interaction_data)
            
            return {
                "code": 200,
                "message": "success",
                "data": {
                    "id": f"chatcmpl-{session_id}-{int(time.time())}",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": model_name,
                    "execution": execution_report,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": response
                            },
                            "finish_reason": "stop"
                        }
                    ],
                    "usage": {
                        "prompt_tokens": len(user_message),
                        "completion_tokens": len(response),
                        "total_tokens": len(user_message) + len(response)
                    }
                },
                "timestamp": get_current_timestamp()
            }
            
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"AI对话失败: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"AI对话失败: {str(e)}")


    # 命令执行接口

    return router
