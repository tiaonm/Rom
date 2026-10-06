"""聊天中可识别的显式文件与网页命令。

文本识别只生成候选命令；涉及创建、删除、打开网页等副作用时仍须校验会话、
授权目录或确认令牌。禁止把普通聊天内容直接拼接成 shell 命令。
"""

from runtime.execution_policy import deny_legacy_action
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
import time
from typing import Any, Callable, Dict, List, Optional
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET

import requests

from runtime.permissions import file_operation_permissions, network_search_permissions, pending_file_deletions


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


def create_chat_command_services(
    *,
    data_access_provider: Callable[[], Any],
    file_policy: Any,
    logger: Any,
) -> SimpleNamespace:
    """创建聊天命令处理集合，共享同一文件策略与审计记录入口。"""

    data_access = _ProviderProxy(data_access_provider)
    _is_within = file_policy.is_within
    is_protected_system_path = file_policy.is_protected_system_path

    def record_file_automation(task_name: str, action: Dict[str, Any], status: str, message: str, started_at: float) -> None:
        """将实际文件操作写入自动化历史；仅记录路径和结果，不记录文件内容。"""
        if not data_access:
            return
        try:
            task = data_access.create_automation_task({
                "task_name": task_name,
                "actions": [action],
                "status": "completed" if status == "success" else "failed",
            })
            data_access.save_automation_history(task["task_id"], {
                "status": status,
                "message": message,
                "execution_time": time.perf_counter() - started_at,
            })
        except Exception:
            logger.warning("无法保存文件操作自动化历史", exc_info=True)


    @deny_legacy_action
    def create_authorized_directory(session_id: str, message: str) -> Optional[str]:
        """解析中文创建目录指令。

        此函数只执行受控文件操作：目标必须落在已授权目录中，
        且桌面关键字会被转换为 Windows 实际 Desktop 路径，而非中文显示名称。
        """
        if not re.search(r"(?:创建|新建).{0,30}(?:文件夹|目录)", message):
            return None
        started_at = time.perf_counter()
        root = file_operation_permissions.get(session_id)
        if root is None:
            return "未获文件操作授权。请先点击“授权文件”，选择允许操作的根目录后再试。"

        name_match = re.search(r"(?:名为|名称为|叫)\s*[“\"']?([^“”\"'，。；;]+)", message)
        direct_match = re.search(r"(?:创建|新建)\s*(?:一个)?\s*(?:文件夹|目录)\s+([^，。；;]+)", message)
        folder_name = (name_match or direct_match)
        folder_name = folder_name.group(1).strip() if folder_name else "新建文件夹"
        folder_name = re.sub(r"(?:的)?(?:文件夹|目录)$", "", folder_name).strip()
        if not folder_name or any(part in {".", ".."} for part in Path(folder_name).parts):
            return "文件夹名称无效，请提供一个简单名称，例如：创建名为 项目资料 的文件夹。"

        base_directory = root
        if "桌面" in message:
            desktop_candidates = [Path.home() / "Desktop"]
            one_drive = os.environ.get("OneDrive")
            if one_drive:
                desktop_candidates.append(Path(one_drive) / "Desktop")
            base_directory = next((path for path in desktop_candidates if path.is_dir()), Path.home() / "Desktop")

        target = (base_directory / folder_name).resolve(strict=False)
        target = target.resolve(strict=False)
        if not _is_within(target, root):
            return "拒绝创建：目标路径超出本次授权的根目录。"
        try:
            target.mkdir(parents=True, exist_ok=False)
            result_message = f"已实际创建文件夹：{target}"
            record_file_automation(
                f"聊天指令：创建文件夹 {target.name}",
                {"type": "create_directory", "path": str(target)},
                "success",
                result_message,
                started_at,
            )
            return result_message
        except FileExistsError:
            result_message = f"未创建：同名文件夹已存在：{target}"
            record_file_automation(
                f"聊天指令：创建文件夹 {target.name}",
                {"type": "create_directory", "path": str(target)},
                "failed",
                result_message,
                started_at,
            )
            return result_message
        except OSError as exc:
            result_message = f"创建文件夹失败：{exc}"
            record_file_automation(
                f"聊天指令：创建文件夹 {target.name}",
                {"type": "create_directory", "path": str(target)},
                "failed",
                result_message,
                started_at,
            )
            return result_message


    @deny_legacy_action
    def create_authorized_react_login_project(session_id: str, message: str) -> Optional[str]:
        """Generate a small React login-page project and optionally open VS Code."""
        text = message.lower()
        if not ("react" in text and ("登录" in message or "login" in text) and ("创建" in message or "生成" in message)):
            return None
        root = file_operation_permissions.get(session_id)
        if root is None:
            return "未获文件操作授权。请先点击“授权文件”后，再创建项目。"

        project = root / "react-login-page"
        if project.exists():
            return f"未创建：项目目录已存在，为避免覆盖文件，请先更换名称或处理该目录：{project}"
        try:
            (project / "src").mkdir(parents=True)
            files = {
                "package.json": json.dumps({"name": "react-login-page", "private": True, "version": "1.0.0", "scripts": {"dev": "vite", "build": "vite build"}, "dependencies": {"@vitejs/plugin-react": "latest", "vite": "latest", "react": "latest", "react-dom": "latest"}, "devDependencies": {}}, ensure_ascii=False, indent=2),
                "index.html": '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"/><meta name="viewport" content="width=device-width, initial-scale=1.0"/><title>登录</title></head><body><div id="root"></div><script type="module" src="/src/main.jsx"></script></body></html>',
                "src/main.jsx": "import React from 'react';\nimport { createRoot } from 'react-dom/client';\nimport App from './App';\nimport './styles.css';\n\ncreateRoot(document.getElementById('root')).render(<App />);\n",
                "src/App.jsx": "import { useState } from 'react';\n\nexport default function App() {\n  const [email, setEmail] = useState('');\n  const [password, setPassword] = useState('');\n  const [notice, setNotice] = useState('');\n  const submit = (event) => { event.preventDefault(); setNotice(`欢迎，${email || '用户'}！`); };\n  return <main className=\"page\"><form className=\"card\" onSubmit={submit}><h1>欢迎回来</h1><p>登录以继续使用服务</p><label>邮箱<input value={email} onChange={(e) => setEmail(e.target.value)} type=\"email\" required placeholder=\"you@example.com\" /></label><label>密码<input value={password} onChange={(e) => setPassword(e.target.value)} type=\"password\" required placeholder=\"请输入密码\" /></label><button type=\"submit\">登录</button>{notice && <output>{notice}</output>}</form></main>;\n}\n",
                "src/styles.css": "*{box-sizing:border-box}body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f3f7ff}.page{min-height:100vh;display:grid;place-items:center;padding:24px}.card{width:min(100%,380px);padding:32px;border-radius:16px;background:#fff;box-shadow:0 16px 40px #1e3a6a22}.card h1{margin:0 0 8px}.card p{color:#667085}.card label{display:grid;gap:7px;margin:18px 0;color:#344054}.card input{padding:12px;border:1px solid #d0d5dd;border-radius:8px;font:inherit}.card button{width:100%;padding:12px;border:0;border-radius:8px;background:#1677ff;color:#fff;font:inherit;font-weight:700;cursor:pointer}.card output{display:block;margin-top:16px;color:#067647}"
            }
            for relative_path, content in files.items():
                (project / relative_path).write_text(content, encoding="utf-8")
        except OSError as exc:
            return f"创建 React 项目失败：{exc}"

        code_candidates = [
            shutil.which("code"),
            os.path.expandvars(r"%LOCALAPPDATA%\\Programs\\Microsoft VS Code\\Code.exe"),
            r"C:\\Program Files\\Microsoft VS Code\\Code.exe",
        ]
        code_executable = next((candidate for candidate in code_candidates if candidate and os.path.isfile(candidate)), None)
        if code_executable and ("vs code" in text or "vscode" in text or "visual studio code" in text):
            try:
                subprocess.Popen([code_executable, str(project)], cwd=str(project), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return f"已创建 React 登录页项目：{project}\n已打开 VS Code。下一步可在该目录运行 npm install 和 npm run dev。"
            except OSError as exc:
                return f"已创建 React 登录页项目：{project}\n打开 VS Code 失败：{exc}"
        return f"已创建 React 登录页项目：{project}\n未检测到 VS Code，项目未被自动打开。"


    @deny_legacy_action
    def request_authorized_deletion(session_id: str, message: str) -> Optional[str]:
        # 删除永远不在解析指令时执行；这里只保存待删目标并返回确认标记，
        # 前端确认后才会调用 delete_confirm 接口真正删除。
        if not any(term in message for term in ("删除", "移除")):
            return None
        root = file_operation_permissions.get(session_id)
        if root is None:
            return "未获文件操作授权。请先点击“授权文件”后，再请求删除。"
        if "react" in message.lower() and ("登录" in message or "login" in message.lower()):
            target = root / "react-login-page"
        else:
            name_match = re.search(r"(?:名为|名称为|叫)\s*[“\"']?([^“”\"'，。；;]+)", message)
            direct_match = re.search(r"(?:删除|移除)\s*(?:文件夹|目录|项目)\s+([^，。；;]+)", message)
            target_name_match = name_match or direct_match
            if not target_name_match or not target_name_match.group(1).strip():
                return "请说明要删除的文件夹或项目名称。"
            target_name = target_name_match.group(1).strip()
            target_name = re.sub(r"(?:的)?(?:文件夹|目录|项目)$", "", target_name).strip()
            if not target_name or Path(target_name).name != target_name:
                return "删除目标名称无效，请只提供文件夹或项目名称。"
            base_directory = root
            if "桌面" in message:
                desktop_candidates = [Path.home() / "Desktop"]
                one_drive = os.environ.get("OneDrive")
                if one_drive:
                    desktop_candidates.append(Path(one_drive) / "Desktop")
                base_directory = next((path for path in desktop_candidates if path.is_dir()), Path.home() / "Desktop")
            target = base_directory / target_name
        target = target.resolve(strict=False)
        if not _is_within(target, root) or target == root or is_protected_system_path(target):
            return "拒绝删除：目标必须位于本次授权目录内，且不能是授权根目录本身。"
        if not target.exists():
            return f"未找到要删除的目标：{target}"
        pending_file_deletions[session_id] = target
        return f"__DELETE_CONFIRM__:{target}"


    def _normalise_news_query(message: str) -> str:
        """Remove conversational prefixes without altering the user's actual topic."""
        query = re.sub(
            r"^(?:帮我|请|麻烦|给我|我要|我想|现在)?\\s*(?:搜索|搜一下|查找|获取|查看|了解)?\\s*",
            "",
            message,
        ).strip()
        return query or message.strip()


    def _fetch_news_items(query: str) -> tuple[List[Dict[str, str]], List[str]]:
        """Read public RSS feeds with source fallback and keep only verifiable fields.

        Search results are intentionally not generated by the language model.  Every
        displayed item carries an original title, source, publication time and link,
        so a user can open the source to verify it independently.
        """
        sources = [
            ("Google 新闻", "https://news.google.com/rss/search?" + urllib.parse.urlencode({
                "q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans",
            })),
            ("Bing 新闻", "https://www.bing.com/news/search?" + urllib.parse.urlencode({
                "q": query, "format": "rss", "mkt": "zh-CN",
            })),
        ]
        headers = {"User-Agent": "ChaokongAssistant/1.0 (+local-news-reader)"}
        errors: List[str] = []
        collected: List[Dict[str, str]] = []
        seen_links: set[str] = set()

        for source_name, rss_url in sources:
            try:
                response = requests.get(rss_url, timeout=12, headers=headers)
                response.raise_for_status()
                root = ET.fromstring(response.content)
                items = root.findall("./channel/item")
                if not items:
                    errors.append(f"{source_name}未返回可读取的 RSS 条目")
                    continue
                for item in items:
                    link = (item.findtext("link") or "").strip()
                    title = (item.findtext("title") or "无标题").strip()
                    if not link or link in seen_links:
                        continue
                    seen_links.add(link)
                    collected.append({
                        "title": title,
                        "link": link,
                        "published": (item.findtext("pubDate") or "未提供发布时间").strip(),
                        "source": (item.findtext("source") or source_name).strip(),
                        "provider": source_name,
                    })
                    if len(collected) >= 5:
                        return collected, errors
            except (requests.RequestException, ET.ParseError) as exc:
                logger.info("新闻源不可用: %s: %s", source_name, exc)
                errors.append(f"{source_name}不可用（{type(exc).__name__}）")
        return collected, errors


    @deny_legacy_action
    def run_authorized_web_search(session_id: str, message: str) -> Optional[str]:
        if not any(term in message for term in ("搜索", "搜一下", "新闻", "查找")):
            return None
        if session_id not in network_search_permissions:
            return "未获本次会话的联网搜索授权。请先点击“授权联网”，再发送搜索指令。"
        query = _normalise_news_query(message)
        saved_settings = data_access.get_settings("default") if data_access else {}
        search_mode = str(saved_settings.get("newsSearchMode", "domestic_browser")).strip()
        domestic_engine = str(saved_settings.get("domesticSearchEngine", "baidu")).strip().lower()
        domestic_engines = {
            "baidu": ("百度新闻", "https://news.baidu.com/ns?"),
            "sogou": ("搜狗新闻", "https://news.sogou.com/news?"),
            "360": ("360 新闻", "https://news.so.com/ns?"),
        }
        if search_mode == "domestic_browser":
            engine_name, base_url = domestic_engines.get(domestic_engine, domestic_engines["baidu"])
            parameter = {"word": query, "tn": "news", "cl": "2", "rn": "20"} if domestic_engine == "baidu" else {"query" if domestic_engine == "sogou" else "q": query}
            url = base_url + urllib.parse.urlencode(parameter)
            try:
                # ``os.startfile`` delegates to the user's Windows default browser.
                # It therefore never hard-codes Chrome, Edge or a foreign browser.
                os.startfile(url)
                task = data_access.create_automation_task({"task_name": f"国内新闻搜索：{query}", "actions": [{"type": "domestic_news_search", "query": query, "engine": engine_name, "url": url}], "status": "completed"})
                data_access.save_automation_history(task["task_id"], {"status": "success", "message": f"已在默认浏览器中打开 {engine_name}", "execution_time": 0})
                return f"已在你的默认浏览器中打开 {engine_name} 搜索：{query}\n{url}\n浏览器中的搜索结果由该平台实时提供；本程序不会伪造或读取你的登录信息。"
            except OSError as exc:
                return f"无法调用默认浏览器打开 {engine_name}：{exc}。请确认 Windows 已设置默认浏览器后重试。"

        items, source_errors = _fetch_news_items(query)
        if not items:
            detail = "；".join(source_errors) or "所有已配置新闻源均未返回数据"
            return f"搜索任务未获得可验证的公开新闻结果。原因：{detail}。请检查网络/代理后重试，或换一个更具体的关键词。"

        lines = [f"已检索到可验证的公开新闻：{query}", "以下内容来自 RSS 原文，不由模型生成；请打开链接核验全文。"]
        for index, item in enumerate(items, 1):
            lines.append(f"{index}. {item['title']}\n来源：{item['source']}｜发布时间：{item['published']}｜检索源：{item['provider']}\n{item['link']}")
        if source_errors:
            lines.append("部分新闻源不可用：" + "；".join(source_errors))
        result = "\n\n".join(lines)
        try:
            task = data_access.create_automation_task({"task_name": f"网页搜索：{query}", "actions": [{"type": "web_search", "query": query, "sources": [item["provider"] for item in items]}], "status": "completed"})
            data_access.save_automation_history(task["task_id"], {"status": "success", "message": f"网页搜索完成，获得 {len(items)} 条可验证结果", "execution_time": 0})
        except Exception:
            logger.warning("无法记录网页搜索自动化历史", exc_info=True)
        return result


    @deny_legacy_action
    def open_authorized_website(session_id: str, message: str) -> Optional[str]:
        # 网站打开在“启动本地同名软件”之前处理，例如“打开 QQ 官网”不能启动 QQ 客户端。
        if not any(term in message for term in ("打开", "访问")):
            return None
        websites = {
            "知网": ("https://www.cnki.net", "中国知网"),
            "中国知网": ("https://www.cnki.net", "中国知网"),
            "广西城市职业大学": ("https://www.gxcc.edu.cn", "广西城市职业大学官网"),
            "qq官网": ("https://im.qq.com", "QQ官网"),
            "qq的官网": ("https://im.qq.com", "QQ官网"),
            "腾讯qq官网": ("https://im.qq.com", "QQ官网"),
            "微信官网": ("https://weixin.qq.com/", "微信官网"),
            "微信的官网": ("https://weixin.qq.com/", "微信官网"),
        }
        target = next((value for name, value in websites.items() if name in message.lower()), None)
        if target is None:
            return None
        if session_id not in network_search_permissions:
            return "未获本次会话的联网授权。请先点击“授权联网”，再打开网站。"
        url, name = target
        try:
            browser_candidates = [
                r"C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\\Microsoft\\Edge\\Application\\msedge.exe"),
                r"C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
            ]
            browser = next((path for path in browser_candidates if os.path.isfile(path)), None)
            if browser:
                # Edge's launcher normally exits after forwarding the URL to an
                # existing Edge process.  That is successful, not a failure.
                subprocess.Popen([browser, "--new-window", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return f"已交给 Microsoft Edge 打开{name}：{url}"
            if webbrowser.open(url, new=2):
                return f"已请求默认浏览器打开{name}：{url}"
            return f"无法调用浏览器打开{name}。"
        except Exception as exc:
            return f"打开{name}失败：{exc}"

    # ========== AI引擎类（支持任意软件识别+执行） ==========
    # ========== 关键修改2：封装真实的Windows自动化服务 ==========
    # ========== 新增：自动化任务模型 ==========

    return SimpleNamespace(
        record_file_automation=record_file_automation,
        create_authorized_directory=create_authorized_directory,
        create_authorized_react_login_project=create_authorized_react_login_project,
        request_authorized_deletion=request_authorized_deletion,
        run_authorized_web_search=run_authorized_web_search,
        open_authorized_website=open_authorized_website,
    )
