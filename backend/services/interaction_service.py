"""已确认 GUI 操作与本地网易云音乐交互服务。

本模块实现具体交互，但不自行产生授权；调用方必须先消费一次性确认状态。
自动化历史仅记录操作类型、目标和结果，不记录用户聊天正文或敏感输入。
"""

from runtime.execution_policy import deny_legacy_action
import json
from pathlib import Path
import re
import secrets
from types import SimpleNamespace
import time
from typing import Any, Callable, Dict, List, Optional

from runtime.permissions import pending_gui_actions, pending_music_searches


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


def create_interaction_services(
    *,
    data_access_provider: Callable[[], Any],
    windows_automation_provider: Callable[[], Any],
    get_saved_application_index: Callable[[], Dict[str, str]],
    psutil: Any,
    logger: Any,
) -> SimpleNamespace:
    """装配 GUI、应用和音乐交互函数，供路由以稳定接口调用。"""

    data_access = _ProviderProxy(data_access_provider)
    windows_automation = _ProviderProxy(windows_automation_provider)

    def record_chat_automation(intent: Dict[str, Any]) -> None:
        """Persist a completed local chat automation so it appears in the dashboard."""
        history = intent.get("automation_history")
        if not data_access or not history:
            return

        action_type = intent.get("type")
        action_names = {
            "launch_app": "打开软件",
            "kill_app": "关闭软件",
            "scan_software": "扫描软件",
            "system_info": "读取系统信息",
        }
        if action_type not in action_names:
            return

        target_name = intent.get("app_name") or ""
        task_name = f"聊天指令：{action_names[action_type]}{(' ' + target_name) if target_name else ''}"
        action = {"type": action_type}
        if intent.get("app_path"):
            action["app_path"] = intent["app_path"]
        if target_name:
            action["app_name"] = target_name

        try:
            task = data_access.create_automation_task({
                "task_name": task_name,
                "actions": [action],
                "status": "completed" if history["status"] == "success" else "failed",
            })
            data_access.save_automation_history(task["task_id"], history)
        except Exception:
            logger.warning("无法保存聊天自动化历史", exc_info=True)


    @deny_legacy_action
    def request_gui_automation(session_id: str, message: str) -> Optional[str]:
        """Parse a small, explicit GUI command grammar and require confirmation before execution."""
        click_match = re.search(r"在[「\"']?(.+?)[」\"']?中点击[「\"']?(.+?)[」\"']?$", message.strip())
        type_match = re.search(r"在[「\"']?(.+?)[」\"']?中向[「\"']?(.+?)[」\"']?输入[「\"']?(.+?)[」\"']?$", message.strip())
        focus_match = re.search(r"(?:聚焦|切换到)[「\"']?(.+?)[」\"']?窗口?$", message.strip())
        if not any((click_match, type_match, focus_match)):
            return None
        if type_match and any(word in type_match.group(3).lower() for word in ("密码", "password", "验证码", "verification code")):
            return "为保护账号安全，不能自动输入密码或验证码；请在窗口中手动输入。"
        if click_match:
            plan = {"action": "click", "window": click_match.group(1), "control": click_match.group(2)}
        elif type_match:
            plan = {"action": "type", "window": type_match.group(1), "control": type_match.group(2), "text": type_match.group(3)}
        else:
            plan = {"action": "focus", "window": focus_match.group(1)}
        pending_gui_actions[session_id] = plan
        return "__GUI_CONFIRM__:" + json.dumps(plan, ensure_ascii=False)


    @deny_legacy_action
    def request_netease_music_search(session_id: str, message: str) -> Optional[str]:
        """Create a short-lived confirmation for an explicit NetEase music search."""
        text = message.strip()
        if not any(name in text for name in ("网易云", "网易云音乐")):
            return None
        # Support both explicit search wording and natural commands such as
        # “打开网易云播放周杰伦的晴天”.  Plain “播放音乐/当前队列” remains
        # a media-resume command and deliberately does not invent a search term.
        match = re.search(r"(?:搜索|搜一下|查找)(?:歌曲|音乐)?[：:\\s]*[「\"']?(.+?)[」\"']?$", text)
        if not match:
            match = re.search(r"(?:播放|放)(?:歌曲|音乐)?[：：\\s]*[「\"']?(.+?)[」\"']?$", text)
        if not match:
            return None
        query = match.group(1).strip(" 。！？!?，,")
        generic_play_requests = {"音乐", "歌", "歌曲", "当前音乐", "当前歌曲", "当前队列", "一首歌"}
        if query.casefold() in generic_play_requests:
            return None
        if not query or len(query) > 80:
            return "请输入不超过 80 个字符的歌曲、歌手或专辑关键词。"
        token = secrets.token_urlsafe(18)
        pending_music_searches[session_id] = {"token": token, "query": query, "created_at": time.time()}
        return "__MUSIC_SEARCH_CONFIRM__:" + json.dumps({"token": token, "query": query}, ensure_ascii=False)


    def _find_netease_music_window():
        """Return a visible NetEase window through Windows UI Automation, if present."""
        from pywinauto import Desktop
        desktop = Desktop(backend="uia")
        for window in desktop.windows(title_re=r".*(网易云|NetEase Cloud Music).*", visible_only=True):
            try:
                if window.is_visible():
                    return window
            except Exception:
                continue
        # Some NetEase builds expose an empty or dynamic window title.  Fall back
        # to the verified CloudMusic process instead of relying solely on title.
        process_ids = []
        for process in psutil.process_iter(["pid", "name"]):
            try:
                process_name = (process.info.get("name") or "").casefold()
                if "cloudmusic" in process_name or "netease" in process_name:
                    process_ids.append(process.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        for process_id in process_ids:
            try:
                for window in desktop.windows(process=process_id, visible_only=True):
                    if window.is_visible():
                        return window
            except Exception:
                continue
        return None


    def _ensure_netease_music_window():
        """Find the logged-in client or start its verified executable once."""
        window = _find_netease_music_window()
        if window:
            return window
        if not windows_automation:
            raise RuntimeError("本地自动化服务尚未启动")
        applications = get_saved_application_index()
        app_path = applications.get("cloudmusic") or applications.get("netease-cloud-music")
        if not app_path:
            for path in applications.values():
                if "cloudmusic" in Path(path).name.lower():
                    app_path = path
                    break
        if not app_path:
            discovered = windows_automation.scanner.scan_installed_software(keywords=["cloudmusic"])
            app_path = discovered.get("cloudmusic")
        if not app_path:
            raise RuntimeError("未找到已验证的网易云音乐程序，请先在软件库扫描或添加路径")
        result = windows_automation.launch_app(app_path, [])
        if result.get("status") != "running":
            raise RuntimeError(result.get("error", "网易云音乐启动失败"))
        # Start-up is bounded.  A missing window becomes a clear error rather than
        # continuing to send keyboard input to another application.
        deadline = time.time() + 8
        while time.time() < deadline:
            window = _find_netease_music_window()
            if window:
                return window
            time.sleep(0.5)
        raise RuntimeError("网易云音乐窗口未在 8 秒内就绪")


    def _visible_netease_candidates(window, query: str) -> List[Dict[str, str]]:
        """Extract up to five visible, non-navigation labels from the result view."""
        ignored_labels = {
            "发现音乐", "播客", "视频", "关注", "直播", "私人FM", "我的音乐", "本地与下载",
            "最近播放", "创建的歌单", "收藏的歌单", "搜索", "音乐", "歌手", "专辑", "歌单",
            "用户", "综合", "单曲", "播放全部", "收藏", "下载", "评论", "分享",
        }
        labels: List[str] = []
        try:
            controls = window.descendants()
        except Exception:
            controls = []
        for control in controls:
            try:
                text = control.window_text().strip()
                visible = control.is_visible()
            except Exception:
                continue
            if (not visible or len(text) < 2 or len(text) > 100 or text in ignored_labels
                    or text == query or text in labels):
                continue
            labels.append(text)
            if len(labels) >= 5:
                break
        return [{"index": index, "title": title} for index, title in enumerate(labels, start=1)]


    class MusicSearchError(RuntimeError):
        """A user-safe error that identifies which local UI-automation stage failed."""

        def __init__(self, stage: str, message: str):
            super().__init__(message)
            self.stage = stage


    @deny_legacy_action
    def search_netease_music(query: str) -> List[Dict[str, str]]:
        """Search a user-confirmed query in the existing client without reading account data."""
        from pywinauto.keyboard import send_keys
        try:
            window = _ensure_netease_music_window()
        except Exception as exc:
            raise MusicSearchError("定位网易云窗口", str(exc)) from exc
        try:
            window.set_focus()
        except Exception as exc:
            raise MusicSearchError("聚焦网易云窗口", f"无法聚焦网易云窗口：{exc}") from exc
        try:
            # Ctrl+F is NetEase Cloud Music's search shortcut.  vk_packet enables
            # Unicode song and artist keywords without touching the clipboard.
            send_keys("^f")
            time.sleep(0.4)
            send_keys("^a")
            send_keys(query, vk_packet=True)
            send_keys("{ENTER}")
        except Exception as exc:
            raise MusicSearchError("输入搜索关键词", f"无法向网易云发送搜索快捷键：{exc}") from exc
        time.sleep(2)
        try:
            candidates = _visible_netease_candidates(window, query)
        except Exception as exc:
            raise MusicSearchError("读取搜索结果", f"无法读取网易云搜索结果：{exc}") from exc
        if not candidates:
            raise MusicSearchError(
                "读取搜索结果",
                "已发送搜索指令，但当前网易云版本没有向 Windows 提供可读取的歌曲结果控件",
            )
        return candidates


    @deny_legacy_action
    def play_netease_candidate(title: str) -> None:
        """Double-click the user-selected visible result; no coordinates or hidden controls are used."""
        window = _ensure_netease_music_window()
        window.set_focus()
        matches = []
        for control in window.descendants():
            try:
                if control.is_visible() and control.window_text().strip() == title:
                    matches.append(control)
            except Exception:
                continue
        if not matches:
            raise RuntimeError("搜索结果已变化，未能重新定位该歌曲；请重新搜索后选择")
        try:
            matches[0].double_click_input()
        except Exception as exc:
            raise RuntimeError(f"无法点击所选歌曲：{exc}") from exc


    def record_music_automation(status: str, message: str, started_at: float) -> None:
        """Record only result metadata; never persist the song-search query or title."""
        if not data_access:
            return
        try:
            task = data_access.create_automation_task({
                "task_name": "聊天指令：网易云音乐搜索/播放",
                "actions": [{"type": "netease_music_search"}],
                "status": "completed" if status == "success" else "failed",
            })
            data_access.save_automation_history(task["task_id"], {
                "status": status, "message": message,
                "execution_time": time.perf_counter() - started_at,
            })
        except Exception:
            logger.warning("无法保存网易云自动化历史", exc_info=True)


    @deny_legacy_action
    def execute_confirmed_gui_action(plan: Dict[str, str]) -> Dict[str, Any]:
        """Execute one confirmed UIA action. No coordinates, passwords or arbitrary scripts are accepted."""
        window_title = plan.get("window", "").strip()
        if not window_title:
            return {"status": "failed", "error": "未提供窗口名称"}
        try:
            from pywinauto import Desktop
            window = Desktop(backend="uia").window(title_re=f".*{re.escape(window_title)}.*")
            window.wait("visible", timeout=10)
            window.set_focus()
            if plan["action"] == "focus":
                return {"status": "success", "message": f"已聚焦窗口：{window_title}"}
            control_name = plan.get("control", "").strip()
            if not control_name:
                return {"status": "failed", "error": "未提供控件名称"}
            control = window.child_window(title=control_name)
            control.wait("enabled", timeout=5)
            if plan["action"] == "click":
                control.click_input()
                return {"status": "success", "message": f"已点击：{control_name}"}
            control.set_edit_text(plan.get("text", ""))
            return {"status": "success", "message": f"已向 {control_name} 输入文本"}
        except Exception as exc:
            return {"status": "failed", "error": str(exc)}



    return SimpleNamespace(
        record_chat_automation=record_chat_automation,
        request_gui_automation=request_gui_automation,
        request_netease_music_search=request_netease_music_search,
        search_netease_music=search_netease_music,
        play_netease_candidate=play_netease_candidate,
        record_music_automation=record_music_automation,
        execute_confirmed_gui_action=execute_confirmed_gui_action,
    )
