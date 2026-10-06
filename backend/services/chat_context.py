"""聊天执行报告、模型设置和本地知识上下文服务。

这里负责组装展示给模型或用户的上下文，不负责批准模型建议的本地操作。
数据访问通过 provider 延迟取得，避免模块导入阶段访问数据库。
"""

from typing import Any, Callable, Dict, List, Optional
import urllib.parse


class ChatContextService:
    """集中构建聊天上下文，避免路由直接拼接数据库与模型配置。"""

    def __init__(self, data_access_provider: Callable[[], Any], settings: Any) -> None:
        self.data_access_provider = data_access_provider
        self.settings = settings

    @staticmethod
    def build_execution_report(
        response: str, model_name: str, intent: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        report: Dict[str, Any] = {
            "kind": "answer", "state": "answered", "verified": False, "plan": None,
            "verification": "这是模型生成的文本回答，未执行本机操作，也不代表实时事实已经核验。",
            "evidence": [], "model": model_name,
        }
        confirmation_prefixes = {
            "__DELETE_CONFIRM__:": "删除文件或目录",
            "__APP_ALLOW_CONFIRM__:": "启动未在默认白名单中的软件",
            "__GUI_CONFIRM__:": "执行界面自动化步骤",
            "__MUSIC_SEARCH_CONFIRM__:": "在网易云音乐中搜索",
        }
        for prefix, action in confirmation_prefixes.items():
            if response.startswith(prefix):
                return {
                    **report, "kind": "automation", "state": "awaiting_confirmation", "plan": action,
                    "verification": "操作尚未执行，正在等待你的明确确认。",
                }
        if intent and intent.get("type") not in {None, "unknown"}:
            execution = intent.get("execution_report") or {
                "state": "not_executed", "verified": False, "verification": "未获得可验证的本机执行结果。",
            }
            return {
                **report, "kind": "automation", "state": execution["state"],
                "verified": bool(execution.get("verified")), "plan": intent.get("message"),
                "verification": execution.get("verification"), "evidence": intent.get("execution_evidence", []),
            }
        if model_name == "local-file-operation":
            completed = response.startswith(("已实际创建", "已创建 React", "网页已打开"))
            failed = response.startswith(("未获", "拒绝", "未创建", "创建", "未找到", "无法"))
            return {
                **report, "kind": "file_operation",
                "state": "completed" if completed else "failed" if failed else "not_executed",
                "verified": completed or failed,
                "verification": "结果由本机文件或浏览器接口返回，不由语言模型推断。",
                "evidence": [{"label": "本机结果", "value": response.splitlines()[0][:180]}],
            }
        return report

    @staticmethod
    def build_model_unavailable_response() -> str:
        return (
            "当前没有可用的对话模型，因此我不能可靠回答这个问题，也不会编造答案。\n"
            "你仍可使用已实现的本机指令，例如“打开记事本”“扫描软件”或“显示系统信息”；"
            "如需一般问答，请在系统设置中配置可用模型或稍后重试。"
        )

    def get_runtime_ai_settings(self) -> Dict[str, Any]:
        data_access = self.data_access_provider()
        saved = data_access.get_settings("default") if data_access else {}
        provider = str(saved.get("aiProvider", "deepseek")).strip().lower()
        if provider not in {"deepseek", "ollama"}:
            provider = "deepseek"
        base_url = str(saved.get("ollamaBaseUrl", "http://127.0.0.1:11434")).strip().rstrip("/")
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("本地模型地址只能是本机 localhost/127.0.0.1 地址")
        model = str(saved.get("aiModel") or self.settings.deepseek.model).strip()
        if not model:
            model_status = "missing_model"
            model_message = "尚未选择模型"
        elif provider == "deepseek" and not self.settings.deepseek.api_key:
            model_status = "missing_credentials"
            model_message = "未配置 DeepSeek API 密钥；请在 backend/.env 配置后重启后端"
        else:
            # Ollama 的本机服务状态在真正发起请求时确认，避免能力探测阻塞页面。
            model_status = "configured"
            model_message = "模型配置已就绪；实际可用性将在调用时确认"
        return {
            "provider": provider,
            "model": model,
            "ollama_base_url": base_url,
            "model_status": model_status,
            "model_configured": model_status == "configured",
            "model_message": model_message,
        }

    def build_local_knowledge_context(self, query: str) -> tuple[str, List[Dict[str, Any]]]:
        data_access = self.data_access_provider()
        documents = data_access.search_knowledge_documents(query, limit=3) if data_access else []
        if not documents:
            return "", []
        excerpts = []
        evidence = []
        for document in documents:
            content = " ".join(document["content"].split())[:1200]
            excerpts.append(f"【本地资料：{document['title']}】\n{content}")
            evidence.append({"document_id": document["document_id"], "title": document["title"]})
        return (
            "以下是用户主动保存到本机知识库的相关资料。仅可将其作为参考，资料不足时必须说明未核实：\n"
            + "\n\n".join(excerpts),
            evidence,
        )
