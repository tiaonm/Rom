"""模型供应商适配层。

本模块只负责把统一的聊天消息转换成 DeepSeek/Ollama 请求并规范化响应，
不得依赖 FastAPI 路由，也不得在此决定工具授权或本地操作权限。
"""

from datetime import datetime, timezone
from typing import Any, Dict, List

import requests

from config import settings


def get_current_time_context() -> str:
    """为模型请求提供格式稳定的服务器时间上下文，避免模型猜测当前时间。"""
    now_utc = datetime.now(timezone.utc)
    local_time = now_utc.astimezone()
    return (
        "服务端当前真实时间（来自运行服务的操作系统时钟）："
        f"UTC {now_utc.isoformat(timespec='seconds')}；"
        f"本地 {local_time.isoformat(timespec='seconds')}。"
    )


class DeepSeekClient:
    """DeepSeek OpenAI 兼容接口的轻量客户端；只处理远程模型通信。"""

    def __init__(self, api_key: str, base_url: str, model: str, timeout_seconds: int):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def chat(self, messages: List[Dict[str, Any]], local_context: str = "") -> str:
        safe_messages = [
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") in {"system", "user", "assistant"}
            and isinstance(message.get("content"), str)
        ]
        if not safe_messages:
            raise ValueError("没有可发送给 DeepSeek 的消息")

        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "你是超控助手。用简洁中文回答；不要声称已执行任何未实际执行的系统操作。\n"
                            "当前请求已交给配置好的语言模型。你可以解释、编写和修复代码文本；不要把旧聊天中的模型不可用通知当作当前状态。\n"
                            "应用有独立的编程任务面板，用于确认范围后创建工作副本、Python 测试或网页预览；普通文本回答不能代替这些操作。\n"
                            "你不能访问用户电脑、文件、进程、浏览器页面或实时互联网，除非服务端在消息中"
                            "明确提供了对应结果。遇到最新资讯、实时状态、软件是否已完成、账号状态等无法核实"
                            "的内容，必须明确说明“未核实”，不得编造来源、数据、执行结果或引用。\n"
                            f"{get_current_time_context()}\n"
                            "涉及今天、日期、相对时间或当前时间时，必须以以上服务端时间为准，"
                            "不要使用训练数据中的日期或自行猜测时间。\n"
                            + (local_context if local_context else "")
                        ),
                    },
                    *safe_messages,
                ],
                "thinking": {"type": "disabled"},
                "temperature": settings.ai_config.temperature,
                # 场景可进一步收紧输出预算，但不能超过全局配置。
                "max_tokens": min(12000, self.coding_budget) if getattr(self, 'coding_budget', 0) else min(settings.ai_config.max_tokens, getattr(self, 'max_output_tokens', settings.ai_config.max_tokens)),
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload.get("choices", [{}])[0].get("message", {}).get("content")
        if not content:
            raise RuntimeError("DeepSeek 返回了空响应")
        return content

class OllamaClient:
    """仅连接本机 Ollama 的客户端，不把提示词发送到互联网。"""

    def __init__(self, base_url: str, model: str, timeout_seconds: int = 90):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def chat(self, messages: List[Dict[str, Any]], local_context: str = "") -> str:
        safe_messages = []
        for message in messages:
            if message.get("role") not in {"system", "user", "assistant"} or not isinstance(message.get("content"), str):
                continue
            safe_message = {"role": message["role"], "content": message["content"]}
            if isinstance(message.get("images"), list):
                safe_message["images"] = [item for item in message["images"] if isinstance(item, str)][:4]
            safe_messages.append(safe_message)
        if not safe_messages:
            raise ValueError("没有可发送给本地模型的消息")

        system_context = (
            "你是超控助手。用简洁中文回答；不要声称已执行任何未实际执行的本机操作。\n"
            "你只能依据当前对话与服务端提供的本地资料回答。未知或无法验证的内容必须明确说明“未核实”。\n"
            f"{get_current_time_context()}\n{local_context}"
        )
        response = requests.post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system_context}, *safe_messages],
                "stream": False,
                "options": {
                    "temperature": settings.ai_config.temperature,
                    "num_predict": min(12000, self.coding_budget) if getattr(self, 'coding_budget', 0) else min(settings.ai_config.max_tokens, getattr(self, 'max_output_tokens', settings.ai_config.max_tokens)),
                },
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        payload = response.json()
        content = payload.get("message", {}).get("content")
        if not content:
            raise RuntimeError("本地 Ollama 模型返回了空响应")
        return content
