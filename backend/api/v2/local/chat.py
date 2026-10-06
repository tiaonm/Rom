"""本地聊天、附件、OCR、历史记录和模型补全接口。

聊天路由可以识别操作意图，但模型输出永远不构成授权。文件、网页、GUI 等
副作用必须调用已注入的受控命令服务，并继续执行会话确认与路径策略。
"""

from runtime.execution_policy import legacy_chat_notice
from services.coding_agent_service import coding_intent

import asyncio
import hashlib
from io import BytesIO
from pathlib import Path
import re
import secrets
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Body, File, Form, Header, HTTPException, UploadFile
import requests

from integrations.model_clients import OllamaClient
from infrastructure.task_event_store import IdempotencyConflict, ProjectionVersionConflict, TaskNotFoundError, TaskStoreError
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
    context_compiler_provider: Callable[[], Any] = lambda: None,
    action_dialogue_provider: Callable[[], Any] = lambda: None,
) -> APIRouter:
    """创建聊天路由，集中编排模型、上下文和受控本地命令依赖。"""

    router = APIRouter()
    data_access = _ProviderProxy(data_access_provider)
    ai_engine = _ProviderProxy(ai_engine_provider)
    deepseek_client = _ProviderProxy(deepseek_client_provider)
    security_sandbox = _ProviderProxy(security_sandbox_provider)
    context_compiler = _ProviderProxy(context_compiler_provider)
    get_current_timestamp = timestamp_provider



    @router.post("/api/v2/chat/attachments")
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




    @router.get("/api/v2/chat/history")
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


    @router.get("/api/v2/chat/conversations")
    async def list_chat_conversations():
        return {"code": 200, "message": "读取本机聊天会话成功", "data": data_access.list_chat_conversations()}

    @router.delete('/api/v2/chat/conversations/{conversation_id}')
    async def delete_chat_conversation(conversation_id: str, confirmed: bool = Body(False, embed=True, strict=True)):
        if confirmed is not True:
            raise HTTPException(409, '请确认删除会话文本；项目、附件和执行审计不会删除')
        if not re.fullmatch(r'chat-[A-Za-z0-9_-]{8,80}', conversation_id):
            raise HTTPException(400, '会话标识无效')
        result = await asyncio.to_thread(data_access.delete_chat_conversation, conversation_id)
        return {'code': 200, 'data': result, 'message': '会话文本已删除'}


    # AI对话接口
    @router.post("/api/v2/chat/completions")
    async def chat_completions(
        request: dict,
        local_session: str = Header(alias="X-Local-Control-Session", min_length=8, max_length=128),
    ):
        """AI对话接口"""
        try:
            messages = request.get("messages", [])
            session_id = request.get("session_id", "default")
            conversation_id = str(request.get("conversation_id", session_id)).strip()
            if not re.fullmatch(r"chat-[A-Za-z0-9_-]{8,80}", conversation_id):
                conversation_id = session_id
            
            if not messages:
                raise HTTPException(status_code=400, detail="消息不能为空")
            task_id = str(request.get("task_id") or "").strip()
            use_task_memory = request.get("use_task_memory", True)
            allow_cloud_task_context = request.get("allow_cloud_task_context", False)
            context_retention_hours = request.get("context_retention_hours", 24)
            context_request_id = str(request.get("context_request_id") or "").strip()
            if task_id and not re.fullmatch(r"[0-9a-fA-F-]{36}", task_id):
                raise HTTPException(status_code=400, detail="任务标识格式无效")
            if task_id and not (8 <= len(context_request_id) <= 128):
                raise HTTPException(status_code=400, detail="选择任务后必须提供上下文请求标识")
            if not isinstance(use_task_memory, bool):
                raise HTTPException(status_code=400, detail="记忆开关必须是布尔值")
            if not isinstance(allow_cloud_task_context, bool):
                raise HTTPException(status_code=400, detail="云端上下文授权必须是布尔值")
            if isinstance(context_retention_hours, bool) or not isinstance(context_retention_hours, int):
                raise HTTPException(status_code=400, detail="上下文保留期限必须是整数小时")
            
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
            if coding_intent(user_message) and not latest_user_message.get('attachments'):
                return {'code': 200, 'data': {'coding_request': {'goal': user_message},
                    'choices': [{'message': {'role': 'assistant', 'content':
                        '已识别编程任务。请在编程任务面板核对项目目录和文件范围，确认后开始开发与验证。'}}],
                    'execution': {'kind': 'answer', 'state': 'not_executed', 'verified': False,
                                  'verification': '已提出开发任务，尚未取得执行范围确认。'}}}
            search_match = re.match(r'^(?:请|帮我|麻烦|帮忙|\s)*(?:联网搜索|上网搜索|搜索新闻|搜新闻)[：:，,\s]*(.+)$', user_message)
            if search_match and not latest_user_message.get('attachments'):
                return {'code': 200, 'data': {'network_request': {'query': search_match.group(1)[:300]},
                    'choices': [{'message': {'role': 'assistant', 'content':
                        '已准备公开搜索，请核对搜索服务与将外发的关键词；确认前不会联网。'}}],
                    'execution': {'kind': 'task', 'state': 'not_executed', 'verified': False}}}
            # 这两类操作必须先进入新任务链；保留旧 HTTP 客户端也不会直接启动程序。
            dialogue = action_dialogue_provider()
            if dialogue and dialogue.classify(user_message):
                result = await asyncio.to_thread(dialogue.turn, user_message)
                return {"code": 200, "data": {"choices": [{"message": {"role": "assistant", "content": result["message"]}}],
                    "trusted_dialogue": result, "execution": {"kind": "task", "state": "not_executed", "verified": False}}}
            vision_images = load_local_chat_vision_images(latest_user_message.get("attachments") if latest_user_message else [])
            compiled_context = None
            
            # Explicit file creation is separately session-authorized; it never
            # falls through to the chat model.
            intent: Optional[Dict[str, Any]] = None
            # 中央政策关闭旧聊天执行链，普通模型回答与可信对话入口继续可用。
            intent = ai_engine.parse_intent(user_message)
            file_response = legacy_chat_notice(user_message, intent)
            if file_response is not None:
                response = file_response
                model_name = "local-policy"
                intent = {'type': 'policy_denied', 'action': None, 'message': file_response,
                          'execution_report': {'state': 'not_executed', 'verified': False,
                                               'verification': '中央策略拒绝旧执行路径'}}
            # 系统自动化指令走本地、受白名单保护的实现；普通对话交给 DeepSeek。
            else:
                intent = ai_engine.parse_intent(user_message)
                if dialogue and intent.get('type') in {'launch_app', 'launch_and_play_media'}:
                    # 旧识别器发现的启动意图也只提出候选，不能绕过新审批入口执行。
                    result = await asyncio.to_thread(dialogue.turn, user_message, None, {'template_id': 'application.launch'})
                    return {"code": 200, "data": {"choices": [{"message": {"role": "assistant", "content": result["message"]}}],
                        "trusted_dialogue": result, "execution": {"kind": "task", "state": "not_executed", "verified": False}}}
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
                        if task_id:
                            if runtime_ai["provider"] == "deepseek" and not allow_cloud_task_context:
                                raise HTTPException(
                                    status_code=400,
                                    detail="当前使用云端模型；请显式允许发送任务上下文，或切换本地 Ollama",
                                )
                            # 任务上下文只在普通模型问答分支编译；它不会参与上面的本机
                            # 意图识别、白名单判断或授权确认，也不能触发任何工具调用。
                            actor_id = "local-ui:" + hashlib.sha256(local_session.encode("utf-8")).hexdigest()[:16]
                            try:
                                compiled_context = await asyncio.to_thread(
                                    context_compiler.compile,
                                    task_id,
                                    purpose=f"chat_model_input:{runtime_ai['provider']}",
                                    max_chars=8000,
                                    kinds=None,
                                    include_memory=use_task_memory,
                                    retention_hours=context_retention_hours,
                                    target_scope="cloud" if runtime_ai["provider"] == "deepseek" else "local",
                                    idempotency_key=context_request_id,
                                    actor_id=actor_id,
                                    correlation_id=context_request_id[:64],
                                )
                            except TaskNotFoundError as exc:
                                raise HTTPException(status_code=404, detail="选择的任务不存在") from exc
                            except (IdempotencyConflict, ProjectionVersionConflict) as exc:
                                raise HTTPException(status_code=409, detail=str(exc)) from exc
                            except (TaskStoreError, ValueError) as exc:
                                raise HTTPException(status_code=400, detail=str(exc)) from exc
                            task_context = compiled_context.content or ""
                            knowledge_context = "\n\n".join(
                                item for item in (
                                    task_context,
                                    f"[LOCAL_KNOWLEDGE]\n{knowledge_context}" if knowledge_context else "",
                                ) if item
                            )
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
                    "context": {
                        "context_id": compiled_context.context_id,
                        "task_id": compiled_context.task_id,
                        "task_version": compiled_context.task_version,
                        "anchor_version": compiled_context.anchor_version,
                        "memory_ids": list(compiled_context.memory_ids),
                        "source_manifest": list(compiled_context.source_manifest),
                        "content_hash": compiled_context.content_hash,
                        "actual_chars": compiled_context.actual_chars,
                        "expires_at": compiled_context.expires_at.isoformat(),
                        "status": compiled_context.status,
                    } if compiled_context else None,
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
