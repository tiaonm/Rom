"""本地候选生成 HTTP 边界；全局 V2 中间件负责令牌和会话鉴权。"""
import asyncio
import hashlib
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ConfigDict

from api.v2.tasks import _raise_task_error
from integrations.model_clients import OllamaClient, DeepSeekClient
from config import settings
from services.plan_candidate_service import PlanningContext
from services.planner_generation_service import PlannerGenerationService


class MoveScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1, max_length=1024)
    destination: str = Field(min_length=1, max_length=1024)


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    application_id: str = Field(default="", max_length=96)
    root_path: str | None = Field(default=None, max_length=1024)
    moves: list[MoveScope] = Field(default_factory=list, max_length=100)
    clarification: str = Field(default="", max_length=2000)
    allow_cloud: bool = Field(default=False, strict=True)


def create_planner_router(*, service_provider, settings_provider, client_factory=OllamaClient,
                          cloud_factory=None):
    router = APIRouter(tags=["planner-v2"])
    # 单个在途调用；请求断开也必须等线程结束再释放，避免绕过并发上限。
    gate = asyncio.Lock()

    @router.post("/api/v2/tasks/{task_id}/plan-candidate")
    async def generate_candidate(task_id: str, request: CandidateRequest):
        service = service_provider()
        if service is None:
            raise HTTPException(503, "任务服务尚未初始化")
        try:
            task = service.get_task(task_id)
            record = service.store.read_payload(task.goal_payload_ref)
        except Exception as exc:
            _raise_task_error(exc)
        if task.version != request.expected_version or task.status.value != "created":
            raise HTTPException(409, "任务已变化或已经开始执行，请刷新任务")
        if (record.task_id != task_id or record.status != "available" or record.content is None
                or hashlib.sha256(record.content).hexdigest() != record.payload_hash):
            raise HTTPException(409, "任务目标已删除或不可用")
        config = settings_provider()
        provider = config.get("provider")
        if provider == "deepseek":
            # 每次请求都需显式同意，不因密钥存在或本地失败而自动外发。
            if not request.allow_cloud:
                raise HTTPException(400, "请先勾选允许本次向 DeepSeek 发送任务目标、补充说明和操作范围")
        elif provider == "ollama":
            url = urlsplit(config["ollama_base_url"])
            if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
                    or url.username or url.password or url.query or url.fragment):
                raise HTTPException(400, "候选生成只允许本机 Ollama 地址")
        else:
            raise HTTPException(400, "不支持的模型提供方")
        if gate.locked():
            raise HTTPException(429, "已有候选生成请求，请稍后再试")
        await gate.acquire()
        try:
            client = (cloud_factory(config["model"]) if cloud_factory else cloud_client(config["model"])) if provider == "deepseek" else client_factory(config["ollama_base_url"], config["model"], timeout_seconds=30)
            context = PlanningContext(task_id, task.version,
                (request.application_id,) if request.application_id else (), request.root_path,
                tuple((m.source, m.destination) for m in request.moves))
            goal = record.content.decode("utf-8")
            if request.clarification:
                goal += "\n用户补充（不能替代原任务目标）：\n" + request.clarification
            if len(goal) > 10_000:
                raise HTTPException(400, "任务目标与补充说明合计过长，请缩短补充说明")
            pending = asyncio.create_task(asyncio.to_thread(
                PlannerGenerationService(client).generate, goal, context))
        except Exception:
            gate.release()
            raise
        def finished(future):
            gate.release()
            if not future.cancelled():
                future.exception()  # 客户端离开后仍消费后台异常，避免未处理任务警告。
        pending.add_done_callback(finished)
        try:
            result = await asyncio.wait_for(asyncio.shield(pending), timeout=35)
        except asyncio.TimeoutError:
            raise HTTPException(504, "模型超时，请稍后重试；云端请求可能已计费")
        # 生成期间发生状态变化或目标删除时，丢弃迟到候选。
        current = service.get_task(task_id)
        latest = service.store.read_payload(task.goal_payload_ref)
        if (current.version != task.version or latest.status != "available"
                or latest.content != record.content):
            raise HTTPException(409, "生成期间任务已变化，请重新生成")
        return {"code": 200, "message": "候选不包含执行授权", "data": result}

    return router


def cloud_client(model):
    """密钥只从后端配置读取；首版只允许官方 HTTPS 地址，避免误发到代理。"""
    if not settings.deepseek.api_key:
        raise HTTPException(503, "未配置 DeepSeek 密钥，请配置 backend/.env 后重启后端")
    if settings.deepseek.base_url.rstrip("/") not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
        raise HTTPException(400, "候选生成仅支持 DeepSeek 官方 HTTPS 地址")
    return DeepSeekClient(settings.deepseek.api_key, settings.deepseek.base_url, model, 30)
