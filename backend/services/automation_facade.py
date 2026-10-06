"""Windows 自动化兼容门面。

统一包装底层自动化、文件扫描和应用启动结果，保持 `/api/v2` 响应结构
稳定。新增安全校验应放在明确的授权边界，而不是散落到各个路由中。
"""

from runtime.execution_policy import deny_legacy_action
import ctypes
import logging
import os
import sys
from typing import Any, Dict

from services.windows_automation import FileScanner, WindowsAutomation as RealWindowsAutomation


logger = logging.getLogger(__name__)


class WindowsAutomationService:
    """把底层 Windows 自动化能力适配为旧 API 依赖的稳定服务接口。"""

    def __init__(self, sandbox):
        self.sandbox = sandbox
        self.automation = RealWindowsAutomation()
        self.scanner = FileScanner()

    @deny_legacy_action
    def execute_command(self, command, timeout):
        """执行系统命令（调用真实实现）"""
        try:
            result = self.automation.execute_command(command, timeout)
            return result
        except Exception as e:
            # 兼容模拟返回格式
            return type('obj', (object,), {
                "exit_code": -1,
                "stdout": "",
                "stderr": str(e),
                "execution_time": 0
            })

    @deny_legacy_action
    def launch_app(self, app_path, args):
        """启动应用程序（调用真实实现）。

        这里不通过窗口标题判断成功，以避免不同软件版本窗口类名不同导致
        “软件已启动但页面报失败”的误判。
        """
        try:
            if app_path == "settings":
                os.startfile("ms-settings:")
                return {"status": "running", "process_id": None, "app_path": "ms-settings:"}
            # 如果传入的是应用名（如notepad），自动扫描路径
            if not os.path.exists(app_path):
                software_paths = self.scanner.scan_installed_software(keywords=[app_path])
                if app_path in software_paths:
                    app_path = software_paths[app_path]
                else:
                    # 兼容cloudmusic
                    if app_path == "netease-cloud-music" and "cloudmusic" in software_paths:
                        app_path = software_paths["cloudmusic"]
                    else:
                        return {
                            "status": "failed",
                            "error": f"未找到应用程序：{app_path}"
                        }

            # 启动应用（优先用类名）
            window_class = None
            if "notepad" in app_path.lower():
                window_class = "Notepad"
            elif "cloudmusic" in app_path.lower():
                window_class = "Chrome_WidgetWin_0"  # 网易云音乐窗口类名
            elif "wechat" in app_path.lower():
                window_class = "WeChatMainWndForPC"  # 新增：微信窗口类名
            elif "qq" in app_path.lower():
                window_class = "TXGuiFoundation"     # 新增：QQ窗口类名
            elif "huorong" in app_path.lower():
                window_class = "HuorongMainFrame"    # 新增：火绒窗口类名

            result = self.automation.launch_app(
                app_path=app_path,
                args=args,
                # A process remaining alive is the reliable cross-application
                # launch signal.  Window class names vary by version and a
                # mismatch must not terminate a successfully launched program.
                wait_for_window=False,
                window_class=None,
                timeout=15
            )
            return result
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e),
                "process_id": None,
                "app_path": app_path
            }

    @deny_legacy_action
    def play_media(self) -> Dict[str, Any]:
        """Send the Windows media-play key without reading or controlling app UI."""
        try:
            # VK_MEDIA_PLAY_PAUSE is handled by Windows' media session.  It is
            # intentionally limited to playback and cannot type into a window.
            media_play_pause = 0xB3
            key_up = 0x0002
            ctypes.windll.user32.keybd_event(media_play_pause, 0, 0, 0)
            ctypes.windll.user32.keybd_event(media_play_pause, 0, key_up, 0)
            return {"status": "success", "message": "已发送 Windows 媒体播放指令"}
        except Exception as exc:
            logger.error("发送媒体播放指令失败: %s", exc)
            return {"status": "failed", "error": str(exc)}

    def get_system_info(self):
        """获取系统信息（调用真实实现）"""
        try:
            return self.automation.get_system_info()
        except Exception as e:
            # 降级返回基础信息
            import psutil

            return {
                "cpu_usage": psutil.cpu_percent(interval=1),
                "memory_usage": psutil.virtual_memory().percent,
                "os": "Windows 10/11",
                "python_version": sys.version,
                "error": str(e)
            }

    def scan_software(self, keywords=None, refresh: bool = False, deep_scan_d_drive: bool = False, progress_callback=None):
        """新增：扫描已安装软件"""
        try:
            if not keywords:
                keywords = ["notepad", "chrome", "word", "excel", "ppt", "edge", "cloudmusic", "wechat", "qq", "huorong"]
            software_paths = self.scanner.scan_installed_software(keywords=keywords, refresh=refresh, deep_scan_d_drive=deep_scan_d_drive, progress_callback=progress_callback)
            verification = {}
            software_items = list(software_paths.items())
            for item_index, (name, path) in enumerate(software_items, start=1):
                verification[name] = self.scanner.get_application_verification(name, path)
                if progress_callback:
                    progress_callback({
                        "progress": 94 + round((item_index / max(1, len(software_items))) * 5),
                        "stage": "正在静态验证软件路径",
                        "current_path": path,
                        "completed_steps": item_index,
                        "total_steps": len(software_items),
                        "software": dict(software_paths),
                    })
            return {
                "status": "success",
                "software": software_paths,
                "verification": verification
            }
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e)
            }

    @deny_legacy_action
    def kill_app(self, process_id):
        """终止应用程序"""
        try:
            success = self.automation.kill_process(process_id)
            return {
                "status": "success" if success else "failed",
                "process_id": process_id
            }
        except Exception as e:
            return {
                "status": "failed",
                "error": str(e),
                "process_id": process_id
            }
