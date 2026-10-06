"""意图识别和旧版对话执行服务。

从 ``main.py`` 拆出后，本模块负责理解文本并生成候选操作；它不能把模型
输出当作安全授权，真正的本地执行仍须经过安全沙箱或明确确认流程。
"""

import re
import time
from pathlib import Path

from services.windows_automation import FileScanner


class AIEngine:
    """兼容现有行为的意图引擎，集中维护规则识别与旧版对话编排。"""

    def __init__(
        self,
        model_path,
        config,
        application_index_provider,
        application_preferences_provider,
    ):
        self.model_path = model_path
        self.config = config
        self.scanner = FileScanner()
        self._application_index_provider = application_index_provider
        self._application_preferences_provider = application_preferences_provider
        self.automation_service = None

    def set_automation_service(self, service):
        """新增：注入自动化服务实例（关键）"""
        self.automation_service = service

    def load_model(self):
        pass

    def parse_intent(self, user_message):
        """核心：解析用户指令的意图（支持任意软件）"""
        user_msg = user_message.lower().strip()
        intent = {
            "type": "unknown",
            "action": None,
            "app_name": None,
            "app_path": None,
            "message": "无法识别的指令"
        }

        # 只有明确的祈使句才允许进入自动化。诸如“为什么打不开微信”、
        # “能否打开设置”是咨询而非执行请求，不能因包含“打开”就触发本机操作。
        question_markers = ("为什么", "为何", "怎么", "如何", "能否", "是否", "可不可以", "无法", "打不开", "不能", "失败", "原因", "问题")
        command_pattern = r"^(?:帮我|请|麻烦|给我|我要|我想|现在)?\s*(?:打开|启动|运行|关闭|退出|终止|扫描软件|显示系统信息|查看系统信息|获取系统信息)"
        narrative_markers = ("以后", "之后", "的时候", "时会", "卡住", "闪退", "无响应")
        if any(marker in user_msg for marker in question_markers + narrative_markers) or not re.match(command_pattern, user_msg):
            return intent

        # 定义「软件名称-关键词」映射（可自定义添加）
        app_keywords = {
            "notepad": ["记事本", "notepad"],
            "chrome": ["谷歌浏览器", "chrome", "浏览器"],
            "edge": ["edge", "微软浏览器", "edge浏览器"],
            "calc": ["计算器", "calc"],
            "word": ["word", "文字", "文档"],
            "excel": ["excel", "表格"],
            "ppt": ["ppt", "演示文稿"],
            "settings": ["设置", "系统设置", "windows 设置"],
            "cmd": ["cmd", "命令提示符", "命令行"],
            "powershell": ["powershell", "电源外壳"],
            "paint": ["画图", "paint"],
            "winrar": ["winrar", "压缩包", "解压"],
            "cloudmusic": ["网易云音乐", "网易云"],  # 修正关键词为cloudmusic
            "netease-cloud-music": ["网易云音乐", "网易云"],
            "wechat": ["微信", "微信电脑版"],  # 新增：微信关键词
            "qq": ["QQ", "腾讯QQ", "扣扣"],    # 新增：QQ关键词
            "huorong": ["火绒", "火绒安全", "火绒杀毒"]  # 新增：火绒关键词
        }

        # 1. 识别「打开应用」意图
        if any(key in user_msg for key in ["打开", "启动", "运行"]):
            # 匹配软件名称
            target_app = None
            for app_name, keywords in app_keywords.items():
                if any(kw.lower() in user_msg for kw in keywords):
                    target_app = app_name
                    break

            # Also recognize applications saved by an explicit scan.  This
            # lets users open software that was not hard-coded in app_keywords.
            discovered_apps = self._application_index_provider()
            if not target_app:
                preferences = self._application_preferences_provider()
                for alias, app_name in preferences.get("aliases", {}).items():
                    if alias.casefold() in user_msg and app_name in discovered_apps:
                        target_app = app_name
                        break
            if not target_app:
                for app_name, app_path in discovered_apps.items():
                    aliases = {app_name.lower(), Path(app_path).stem.lower()}
                    if any(alias and alias in user_msg for alias in aliases):
                        target_app = app_name
                        break

            if not target_app:
                intent["action"] = "launch"
                intent["message"] = "未识别到具体软件名称，请说明要打开的软件（如：打开浏览器、打开Word）"
                return intent

            # Mark this as a local automation request even when the executable
            # is not installed, so it does not fall through to the chat model.
            intent["action"] = "launch"
            intent["app_name"] = target_app

            if target_app == "settings":
                intent["type"] = "launch_app"
                intent["app_path"] = "settings"
                intent["message"] = "识别到指令：打开 Windows 设置"
                return intent

            # 扫描该软件的路径
            # 优先使用已扫描/手动确认的索引，避免每次“打开软件”都重新遍历磁盘。
            software_paths = dict(discovered_apps)
            if target_app not in software_paths:
                software_paths = self.scanner.scan_installed_software(keywords=[target_app])
            if target_app not in software_paths:
                # 兼容cloudmusic和netease-cloud-music
                if target_app == "netease-cloud-music" and "cloudmusic" in software_paths:
                    target_app = "cloudmusic"
                else:
                    intent["message"] = f"未找到「{target_app}」软件，请确认是否安装"
                    return intent

            # 构造意图（显示友好名称）
            friendly_name = next((kw for kw in app_keywords.get(target_app, []) if not kw.islower()), target_app)
            # 网易云已登录时，“打开并播放”可通过 Windows 的媒体播放键
            # 恢复当前队列；不涉及账号、搜索关键词或音乐内容。
            play_requested = target_app in {"cloudmusic", "netease-cloud-music"} and any(
                word in user_msg for word in ("播放", "放歌", "听歌")
            )
            intent["type"] = "launch_and_play_media" if play_requested else "launch_app"
            intent["action"] = "launch_and_play" if play_requested else "launch"
            intent["app_name"] = target_app
            intent["app_path"] = software_paths[target_app]
            intent["message"] = (
                f"识别到指令：打开「{friendly_name}」并播放当前音乐队列"
                if play_requested else f"识别到指令：打开「{friendly_name}」，路径：{software_paths[target_app]}"
            )
            return intent

        # 2. 识别「关闭应用」意图
        elif any(key in user_msg for key in ["关闭", "退出", "终止"]):
            # 匹配软件名称
            target_app = None
            for app_name, keywords in app_keywords.items():
                if any(kw.lower() in user_msg for kw in keywords):
                    target_app = app_name
                    break

            if not target_app:
                intent["message"] = "未识别到具体软件名称，请说明要关闭的软件（如：关闭记事本、关闭浏览器）"
                return intent

            intent["type"] = "kill_app"
            intent["action"] = "kill"
            intent["app_name"] = target_app
            friendly_name = next(kw for kw in app_keywords[target_app] if not kw.islower())
            intent["message"] = f"识别到指令：关闭「{friendly_name}」"
            return intent

        # 3. 识别「系统信息」意图
        elif any(key in user_msg for key in ["系统信息", "cpu", "内存", "状态"]):
            intent["type"] = "system_info"
            intent["action"] = "system_info"
            intent["message"] = "识别到指令：获取系统信息"
            return intent

        # 4. 识别「扫描软件」意图
        elif "扫描软件" in user_msg:
            intent["type"] = "scan_software"
            intent["action"] = "scan_software"
            intent["message"] = "识别到指令：扫描已安装软件"
            return intent

        return intent

    def manage_dialog(self, session_id, user_message, intent=None):
        """增强版：识别意图 + 执行操作 + 返回结果（核心）"""
        # 1. 解析意图。调用方可传入已解析的 intent，避免权限检查后重复解析。
        intent = intent or self.parse_intent(user_message)
        # 服务直接调用也不能绕回旧执行逻辑；状态查询和软件扫描仍可用。
        if intent.get('type') not in {'unknown', 'system_info', 'scan_software'}:
            return '旧执行入口已停用，请通过可信任务预演、审批和验证。'
        started_at = time.perf_counter()
        history_status = None
        history_message = ""

        # 2. 执行操作（如果有自动化服务）
        execution_result = ""
        if self.automation_service and intent["type"] != "unknown":
            try:
                if intent["type"] in {"launch_app", "launch_and_play_media"}:
                    # 执行：打开应用
                    result = self.automation_service.launch_app(
                        app_path=intent["app_path"],
                        args=[]
                    )
                    if result["status"] == "running":
                        # 创建进程是可验证的事实；它不代表窗口已加载完成或
                        # 软件内部任务已完成，因此不能把它表述成“全部完成”。
                        intent["execution_evidence"] = [{
                            "label": "进程标识",
                            "value": str(result.get("process_id") or "系统协议启动（未返回 PID）"),
                        }]
                        if intent["type"] == "launch_and_play_media":
                            # Give the application a short, bounded time to restore its
                            # already-signed-in main window, then send the system media
                            # key.  This resumes the existing queue without inspecting UI.
                            time.sleep(2)
                            playback = self.automation_service.play_media()
                            if playback["status"] == "success":
                                execution_result = f"\n✅ 操作结果：已打开「{intent['app_name']}」并发送播放指令"
                                history_status = "success"
                                history_message = f"已启动 {intent['app_name']} 并播放当前队列"
                            else:
                                execution_result = f"\n⚠️ 已打开「{intent['app_name']}」，但播放指令未发送：{playback['error']}"
                                history_status = "failed"
                                history_message = playback["error"]
                        else:
                            execution_result = f"\n✅ 操作结果：成功打开「{intent['app_name']}」，进程ID：{result['process_id']}"
                            history_status = "success"
                            history_message = f"已启动 {intent['app_name']}"
                    else:
                        execution_result = f"\n❌ 操作结果：打开失败，原因：{result['error']}"
                        history_status = "failed"
                        history_message = result.get("error", "启动失败")

                elif intent["type"] == "kill_app":
                    # 执行：关闭应用（先找进程ID）
                    processes = self.automation_service.automation.list_processes()
                    target_pid = None
                    app_name = intent["app_name"]
                    # 兼容cloudmusic进程名
                    if app_name == "netease-cloud-music":
                        app_name = "cloudmusic"

                    for proc in processes:
                        if proc.get("name") and app_name in proc.get("name").lower():
                            target_pid = proc.get("pid")
                            break

                    if target_pid:
                        result = self.automation_service.kill_app(target_pid)
                        if result["status"] == "success":
                            execution_result = f"\n✅ 操作结果：成功关闭「{intent['app_name']}」，进程ID：{target_pid}"
                            history_status = "success"
                            history_message = f"已关闭 {intent['app_name']}"
                        else:
                            execution_result = f"\n❌ 操作结果：关闭失败，原因：{result['error']}"
                            history_status = "failed"
                            history_message = result.get("error", "关闭失败")
                    else:
                        execution_result = f"\n❌ 操作结果：未找到「{intent['app_name']}」的运行进程"
                        history_status = "failed"
                        history_message = f"未找到 {intent['app_name']} 的运行进程"

                elif intent["type"] == "system_info":
                    # 执行：获取系统信息
                    sys_info = self.automation_service.get_system_info()
                    execution_result = f"\n✅ 系统信息：\nCPU使用率：{sys_info.get('cpu_usage', 0)}%\n内存使用率：{sys_info.get('memory_usage', {}).get('percent', 0)}%\n系统：{sys_info.get('os', 'Windows')}"
                    history_status = "success"
                    history_message = "系统信息读取完成"

                elif intent["type"] == "scan_software":
                    # 执行：扫描软件
                    scan_result = self.automation_service.scan_software()
                    if scan_result["status"] == "success":
                        software_list = "\n".join([f"- {name}: {path}" for name, path in scan_result["software"].items()])
                        execution_result = f"\n✅ 扫描结果：\n{software_list}"
                        history_status = "success"
                        history_message = f"扫描到 {len(scan_result['software'])} 个软件"
                    else:
                        execution_result = f"\n❌ 扫描失败：{scan_result['error']}"
                        history_status = "failed"
                        history_message = scan_result.get("error", "扫描失败")

            except Exception as e:
                execution_result = f"\n❌ 操作执行失败：{str(e)}"
                history_status = "failed"
                history_message = str(e)

        # 3. 拼接回复（意图说明 + 操作结果）
        final_response = intent["message"] + execution_result
        if history_status:
            intent["automation_history"] = {
                "status": history_status,
                "message": history_message,
                "execution_time": time.perf_counter() - started_at,
            }
            execution_type = intent.get("type")
            if history_status == "success" and execution_type in {"launch_app", "launch_and_play_media"}:
                # A launched process can still be on a login/loading screen.
                intent["execution_report"] = {
                    "state": "process_started",
                    "verified": False,
                    "verification": "已确认本机启动调用返回运行状态；尚未验证窗口可交互或软件内部任务完成。",
                }
            elif history_status == "success":
                intent["execution_report"] = {
                    "state": "completed",
                    "verified": True,
                    "verification": "本机接口已返回成功结果。",
                }
            else:
                intent["execution_report"] = {
                    "state": "failed",
                    "verified": True,
                    "verification": "本机接口已返回失败结果，未将操作标记为完成。",
                }
        return final_response
