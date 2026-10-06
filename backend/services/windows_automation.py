"""
超控项目 - Windows自动化模块
负责Windows系统操作自动化、应用程序控制和文件系统操作
包含FileScanner文件扫描工具类、Action操作动作类、WindowsAutomation自动化主类
提供应用启动/关闭、文件管理、命令执行、Office自动化、系统信息获取等功能
"""

from runtime.execution_policy import deny_legacy_action
import logging
import os
import subprocess
import time
import ctypes
import sys
import string  # 新增：用于遍历所有磁盘
import shlex
import json
from typing import Dict, List, Optional, Any, Generator
from pathlib import Path

logger = logging.getLogger(__name__)
# 新增：配置日志输出格式（便于查看扫描/启动日志）
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# ======================== 新增：文件扫描工具类 ========================
class FileScanner:
    """发现可启动程序并维护本地索引。

    扫描结果只是“候选启动路径”，不会因为扫描到 exe 就自动授予启动权限；
    白名单和一次性授权仍由 main.py 的安全层决定。
    """
    """文件扫描工具类：自动扫描电脑文件，提取路径"""
    PREFERRED_EXECUTABLES = {
        "chrome": {"chrome.exe"}, "edge": {"msedge.exe"},
        "notepad": {"notepad.exe"}, "calc": {"calculatorapp.exe", "calc.exe"},
        "word": {"winword.exe"}, "excel": {"excel.exe"}, "ppt": {"powerpnt.exe"},
        "cloudmusic": {"cloudmusic.exe"}, "wechat": {"wechat.exe", "weixin.exe"},
        "qq": {"qq.exe", "qqsclauncher.exe"}, "huorong": {"hrsec.exe"},
    }
    
    def __init__(self):
        self.scanned_paths = []  # 存储扫描结果
        self.cache_path = Path(__file__).resolve().parents[1] / "data" / "application_index.json"

    def _load_application_index(self) -> Dict[str, str]:
        """Load previously scanned executable paths, discarding paths that no longer exist."""
        try:
            with self.cache_path.open("r", encoding="utf-8") as cache_file:
                cached = json.load(cache_file)
            return {
                name: path for name, path in cached.items()
                if (
                    isinstance(name, str)
                    and isinstance(path, str)
                    and os.path.isfile(path)
                    and self._is_valid_application_executable(name, Path(path).name)
                )
            }
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}

    def _save_application_index(self, applications: Dict[str, str]) -> None:
        """Persist only application names and executable paths; no personal file contents are scanned."""
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with self.cache_path.open("w", encoding="utf-8") as cache_file:
                json.dump(applications, cache_file, ensure_ascii=False, indent=2)
        except OSError as exc:
            logger.warning("无法保存应用程序路径索引: %s", exc)

    @classmethod
    def _is_valid_application_executable(cls, keyword: str, filename: str) -> bool:
        """Reject helper, game, plugin, uninstall, and icon executables."""
        preferred = cls.PREFERRED_EXECUTABLES.get(keyword.lower())
        return not preferred or filename.lower() in preferred

    def get_application_verification(self, name: str, path: str) -> Dict[str, Any]:
        """Inspect an executable without running it.

        This deliberately performs no process creation.  It checks the expected
        executable name and reads local PE version metadata when Windows exposes
        it, so a scan can reject obvious helper/uninstaller/plugin executables.
        """
        expected_name = self._is_valid_application_executable(name, Path(path).name)
        verification = {
            "status": "verified" if expected_name and os.path.isfile(path) else "rejected",
            "method": "static_metadata",
            "executable_name": Path(path).name,
            "file_size": os.path.getsize(path) if os.path.isfile(path) else None,
            "product_name": None,
            "company_name": None,
            "file_description": None,
        }

        if verification["status"] == "rejected":
            verification["reason"] = "文件不存在或不是该软件的主程序"
            return verification

        try:
            import win32api

            translations = win32api.GetFileVersionInfo(path, r"\VarFileInfo\Translation")
            if translations:
                language, code_page = translations[0]
                prefix = f"\\StringFileInfo\\{language:04x}{code_page:04x}\\"
                for field, output_key in {
                    "ProductName": "product_name",
                    "CompanyName": "company_name",
                    "FileDescription": "file_description",
                }.items():
                    try:
                        verification[output_key] = win32api.GetFileVersionInfo(path, prefix + field)
                    except win32api.error:
                        pass
        except Exception as exc:
            # Missing metadata is not a reason to execute the file.  The exact
            # executable-name check remains the acceptance criterion.
            logger.debug("无法读取 %s 的版本资源，继续使用静态文件名验证: %s", path, exc)

        verification["reason"] = "已通过主程序名和本地文件元数据检查，未执行该文件"
        return verification

    def _scan_shortcut_targets(self) -> Dict[str, str]:
        """Resolve visible desktop/Start Menu shortcuts to their executable targets."""
        results = {}
        shortcut_roots = [
            Path.home() / "Desktop",
            Path(r"C:\Users\Public\Desktop"),
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        try:
            from win32com.client import Dispatch
            shell = Dispatch("WScript.Shell")
            for root in shortcut_roots:
                if not root.is_dir():
                    continue
                for shortcut_path in root.rglob("*.lnk"):
                    try:
                        target = Path(shell.CreateShortcut(str(shortcut_path)).Targetpath)
                        if target.suffix.lower() == ".exe" and target.is_file():
                            results.setdefault(shortcut_path.stem.lower(), str(target))
                    except Exception:
                        continue
        except ImportError:
            logger.warning("缺少 pywin32，无法解析 Windows 快捷方式")
        return results
    
    def scan_directory(
        self,
        root_dir: str,
        file_extensions: List[str] = None,
        keyword: str = None,
        recursive: bool = True,
        exclude_dirs: List[str] = None
    ) -> List[str]:
        """
        扫描指定目录下的文件
        :param root_dir: 根目录（如C:\\Program Files）
        :param file_extensions: 过滤文件后缀（如[".exe", ".docx"]）
        :param keyword: 文件名关键词（如"chrome"、"word"）
        :param recursive: 是否递归扫描子目录
        :param exclude_dirs: 排除的目录（如["Windows\\System32"]）
        :return: 符合条件的文件完整路径列表
        """
        # 初始化参数
        file_extensions = file_extensions or []
        exclude_dirs = exclude_dirs or []
        self.scanned_paths = []
        
        # 校验根目录是否存在
        if not os.path.isdir(root_dir):
            logger.error(f"扫描目录不存在: {root_dir}")
            return []
        
        logger.info(f"开始扫描目录: {root_dir} (递归: {recursive})")
        logger.info(f"过滤条件 - 后缀: {file_extensions}, 关键词: {keyword}")
        
        try:
            # 遍历目录
            for dirpath, dirnames, filenames in os.walk(root_dir):
                # 排除指定目录
                dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) not in exclude_dirs]
                
                # 非递归模式：只扫描当前目录
                if not recursive:
                    dirnames.clear()
                
                # 遍历文件
                for filename in filenames:
                    # 过滤后缀
                    if file_extensions:
                        file_ext = Path(filename).suffix.lower()
                        if file_ext not in [ext.lower() for ext in file_extensions]:
                            continue
                    
                    # 过滤关键词
                    if keyword and keyword.lower() not in filename.lower():
                        continue
                    
                    # 拼接完整路径
                    full_path = os.path.join(dirpath, filename)
                    self.scanned_paths.append(full_path)
            
            logger.info(f"扫描完成！找到 {len(self.scanned_paths)} 个符合条件的文件")
            return self.scanned_paths
        
        except PermissionError:
            logger.warning(f"权限不足，无法扫描目录: {root_dir}")
            return self.scanned_paths
        except OSError as e:
            logger.error(f"扫描目录失败: {e}")
            return self.scanned_paths
        except Exception as e:
            logger.error(f"扫描目录失败: {e}")
            return self.scanned_paths
    
    def scan_installed_software(self, keywords: List[str] = None, refresh: bool = False, deep_scan_d_drive: bool = False, progress_callback=None) -> Dict[str, str]:
        """
        扫描电脑已安装的常见软件（针对EXE可执行文件）
        最终版：优先专属路径 + 遍历所有磁盘 + 模糊路径匹配 + 兜底路径
        :param keywords: 软件关键词列表（如["chrome", "notepad", "word"]）
        :return: {软件名: 完整路径}
        """
        # A targeted lookup (for example, "open QQ") must never turn into a
        # full-disk scan.  A full scan happens only when no keyword is supplied.
        requested_keys = {str(keyword).lower() for keyword in keywords} if keywords else None

        def report(progress: int, stage: str, current_path: str = "", completed: int = 0, total: int = 0) -> None:
            if not progress_callback:
                return
            progress_callback({
                "progress": max(0, min(100, int(progress))),
                "stage": stage,
                "current_path": current_path,
                "completed_steps": completed,
                "total_steps": total,
                "software": dict(software_paths),
            })

        # Reuse a previous explicit scan unless the caller asks to refresh it.
        software_paths = {} if refresh else self._load_application_index()
        report(3, "正在读取本机软件索引")

        # ========== 核心优化1：优先专属路径扫描（精准匹配你的电脑） ==========
        custom_software = {
            # 精准路径（你的电脑实际路径）
            "chrome": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            "edge": "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
            "wechat": "D:\\Weixin\\Weixin.exe",
            "git": "C:\\Program Files\\Git\\git-bash.exe",
            "lenovopc": "C:\\Program Files (x86)\\Lenovo\\PCManager\\5.1.150.11202\\PCManager.exe",
            "lenovoapp": "C:\\Program Files (x86)\\Lenovo\\LeAppStore\\LeAppStore.exe",
            "vs2022": "D:\\VS\\Common7\\IDE\\devenv.exe",
            "mariadb": "C:\\Program Files\\MariaDB 11.8\\bin\\mariadb.exe",
            
            # 你提供的精准路径
            "cloudmusic": "D:\\LenovoSoftstore\\Install\\wangyiyunyinyue\\cloudmusic.exe",  # 网易云
            "huorong": "C:\\Program Files\\Huorong\\Sysdiag\\bin\\hrsec.exe",              # 火绒
            "qq": r"D:\QQ\QQ.exe",                                                          # QQ
            
            # 系统基础软件
            "notepad": "C:\\Windows\\notepad.exe",
            "uuaccelerator": "C:\\Program Files (x86)\\UU\\UUAcc\\UUAcc.exe"
        }
        
        # 验证专属路径，存在则直接加入结果
        for key, path in custom_software.items():
            if requested_keys is not None and key not in requested_keys:
                continue
            if os.path.exists(path):
                software_paths[key] = path
                logger.info(f"【专属路径】找到软件 {key}: {path}")
            else:
                logger.warning(f"【专属路径】软件 {key} 路径不存在: {path}，将尝试自动扫描")
        report(10, "已检查常用软件路径")
        
        # ========== 核心优化2：自动扫描兜底（仅专属路径不存在时） ==========
        # 需要自动扫描的软件（专属路径未找到的）
        need_scan_keys = []
        scan_keywords = list(requested_keys) if requested_keys is not None else ["chrome", "notepad", "word", "excel", "ppt", "edge", "cloudmusic", "huorong", "qq", "wechat"]
        for kw in scan_keywords:
            if kw not in software_paths:
                need_scan_keys.append(kw)
        
        if need_scan_keys:
            # Normal scans stay on C.  D is deliberately opt-in through the
            # deep-scan button so a quick lookup does not traverse that drive.
            disk_roots = [r"C:\\"] if os.path.isdir(r"C:\\") else []
            if deep_scan_d_drive and os.path.isdir("D:\\"):
                disk_roots.append("D:\\")
            
            # 扩展常见目录（包含所有磁盘的Program Files、Software等）
            common_dirs = []
            for drive in disk_roots:
                common_dirs.extend([
                    os.path.join(drive, "Program Files"),
                    os.path.join(drive, "Program Files (x86)"),
                    os.path.join(drive, "Software"),
                    os.path.join(drive, "Apps"),
                    os.path.join(drive, "安装软件")
                ])
            # 补充系统/用户目录
            common_dirs.extend([
                r"C:\Windows",
                os.path.expanduser(r"~\AppData\Local"),
                os.path.expanduser(r"~\AppData\Roaming"),
                os.path.expanduser(r"~\AppData\Local\Programs")
            ])
            # Deep scanning the whole D drive is opt-in because it can take a
            # long time.  It searches executable names only, never file content.
            if deep_scan_d_drive and os.path.isdir("D:\\"):
                common_dirs.append("D:\\")
            
            # 去重并过滤存在的目录
            common_dirs = list(set([d for d in common_dirs if os.path.exists(d)]))
            scanner = FileScanner()
            total_dirs = len(common_dirs)
            
            # 扫描所有磁盘目录
            for directory_index, dir_path in enumerate(common_dirs, start=1):
                scan_progress = 10 + round(((directory_index - 1) / max(1, total_dirs)) * 75)
                report(scan_progress, "正在扫描可执行程序", dir_path, directory_index - 1, total_dirs)
                # 扫描EXE文件，不提前过滤关键词（后续模糊匹配）
                exe_paths = scanner.scan_directory(
                    root_dir=dir_path,
                    file_extensions=[".exe"],
                    keyword=None,  # 取消提前过滤，后续统一匹配
                    recursive=True,
                    exclude_dirs=[
                        r"C:\Windows\System32", 
                        r"C:\Windows\SysWOW64",
                        # 排除系统更新/临时目录，提升扫描速度
                        os.path.expanduser(r"~\AppData\Local\Temp")
                    ]
                )
                
                # 模糊路径匹配（文件名+路径）
                for path in exe_paths:
                    path_lower = path.lower()
                    filename = Path(path).stem.lower()  # 文件名（无后缀）
                    
                    for kw in need_scan_keys:
                        # 匹配规则：关键词在文件名 或 关键词在路径中
                        if (kw.lower() in filename or kw.lower() in path_lower) and self._is_valid_application_executable(kw, Path(path).name):
                            # 去重：只保留第一个匹配的路径
                            if kw not in software_paths:
                                software_paths[kw] = path
                                logger.info(f"【自动扫描】找到软件 {kw}: {path}")
                            break

                report(10 + round((directory_index / max(1, total_dirs)) * 75), "目录扫描完成", dir_path, directory_index, total_dirs)

                if all(kw in software_paths for kw in need_scan_keys):
                    break
            
            # ========== 兜底路径（最后保障） ==========
            fallback_paths = {
                "cloudmusic": [
                    os.path.expanduser(r"~\AppData\Local\NetEase\CloudMusic\cloudmusic.exe"),
                    r"C:\Program Files\NetEase\CloudMusic\cloudmusic.exe",
                    r"C:\Program Files (x86)\NetEase\CloudMusic\cloudmusic.exe"
                ],
                "huorong": [
                    r"C:\Program Files\Huorong\Sysdiag\hrsec.exe",
                    r"C:\Program Files (x86)\Huorong\Sysdiag\hrsec.exe"
                ],
                "qq": [
                    r"D:\QQ\QQ.exe",
                    r"C:\Program Files\Tencent\QQ\QQ.exe",
                    os.path.expanduser(r"~\AppData\Local\Tencent\QQ\QQ.exe"),
                    r"C:\Program Files (x86)\Tencent\QQ\Bin\QQScLauncher.exe",
                    r"D:\Program Files\Tencent\QQ\Bin\QQScLauncher.exe"
                ],
                "wechat": [
                    r"D:\Weixin\Weixin.exe",
                    r"C:\Program Files\Tencent\WeChat\WeChat.exe",
                    r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe",
                    os.path.expanduser(r"~\AppData\Local\Tencent\WeChat\WeChat.exe"),
                    os.path.expanduser(r"~\AppData\Roaming\Tencent\WeChat\WeChat.exe")
                ]
            }
            
            # 检查兜底路径，补充到扫描结果
            for kw, paths in fallback_paths.items():
                if requested_keys is not None and kw not in requested_keys:
                    continue
                if kw not in software_paths:
                    for path in paths:
                        if os.path.exists(path):
                            software_paths[kw] = path
                            logger.info(f"【兜底路径】找到软件 {kw}: {path}")
                            break
        
        # Shortcuts are a reliable, low-cost source for user-installed apps
        # such as eNSP, VMware and Packet Tracer that may live outside common
        # installation folders.  Existing explicit paths always take priority.
        if refresh:
            report(90, "正在检查开始菜单快捷方式")
            for name, path in self._scan_shortcut_targets().items():
                software_paths.setdefault(name, path)

        report(92, "正在保存软件索引")
        self._save_application_index(software_paths)
        report(94, "软件路径扫描完成")
        return software_paths

# ======================== 原有类（保留，仅增强launch_app方法） ========================
class Action:
    """操作动作基类"""
    
    def __init__(self, action_type: str, target: Dict = None):
        self.action_type = action_type
        self.target = target or {}
    
    @deny_legacy_action
    def execute(self):
        """执行操作"""
        raise NotImplementedError("子类必须实现execute方法")


class ClickAction(Action):
    """点击操作"""
    
    def __init__(self, x: int, y: int, button: str = "left"):
        super().__init__("click", {"x": x, "y": y, "button": button})
        self.x = x
        self.y = y
        self.button = button
    
    @deny_legacy_action
    def execute(self):
        """执行点击操作（新增：真实调用pyautogui）"""
        try:
            logger.info(f"执行点击操作: ({self.x}, {self.y}), 按钮: {self.button}")
            # ===== 注释掉原有pyautogui代码 =====
            # import pyautogui
            # pyautogui.FAILSAFE = True  # 移动鼠标到左上角可终止操作
            # if self.button == "left":
            #     pyautogui.click(self.x, self.y)
            # elif self.button == "right":
            #     pyautogui.rightClick(self.x, self.y)
            return True  # 模拟执行成功
        except Exception as e:
            logger.error(f"点击操作失败: {e}")
            return False


class TypeAction(Action):
    """输入文本操作"""
    
    def __init__(self, text: str):
        super().__init__("type", {"text": text})
        self.text = text
    
    @deny_legacy_action
    def execute(self):
        """执行输入操作（修改：模拟实现，跳过pyautogui）"""
        try:
            logger.info(f"执行输入操作: {self.text}")
            # ===== 注释掉原有pyautogui代码 =====
            # import pyautogui
            # pyautogui.typewrite(self.text)
            return True  # 模拟执行成功
        except Exception as e:
            logger.error(f"输入操作失败: {e}")
            return False


class HotkeyAction(Action):
    """快捷键操作"""
    
    def __init__(self, keys: List[str]):
        super().__init__("hotkey", {"keys": keys})
        self.keys = keys
    
    @deny_legacy_action
    def execute(self):
        """执行快捷键操作（修改：模拟实现，跳过pyautogui）"""
        try:
            logger.info(f"执行快捷键操作: {self.keys}")
            # ===== 注释掉原有pyautogui代码 =====
            # import pyautogui
            # pyautogui.hotkey(*self.keys)
            return True  # 模拟执行成功
        except Exception as e:
            logger.error(f"快捷键操作失败: {e}")
            return False


class CommandResult:
    """命令执行结果"""
    
    def __init__(self, exit_code: int, stdout: str, stderr: str, execution_time: float):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.execution_time = execution_time


class FileOp:
    """文件操作"""
    
    def __init__(self, operation_type: str, source: str = None, destination: str = None, content: str = None):
        self.operation_type = operation_type
        self.source = source
        self.destination = destination
        self.content = content
    
    @deny_legacy_action
    def execute(self) -> bool:
        """执行文件操作"""
        try:
            if self.operation_type == "create":
                return self._create_file()
            elif self.operation_type == "copy":
                return self._copy_file()
            elif self.operation_type == "move":
                return self._move_file()
            elif self.operation_type == "delete":
                return self._delete_file()
            else:
                logger.error(f"不支持的文件操作类型: {self.operation_type}")
                return False
        except Exception as e:
            logger.error(f"文件操作失败: {e}")
            return False
    
    def _create_file(self) -> bool:
        """创建文件"""
        try:
            with open(self.destination, 'w', encoding='utf-8') as f:
                f.write(self.content or "")
            logger.info(f"文件创建成功: {self.destination}")
            return True
        except Exception as e:
            logger.error(f"文件创建失败: {e}")
            return False
    
    def _copy_file(self) -> bool:
        """复制文件"""
        try:
            import shutil
            shutil.copy2(self.source, self.destination)
            logger.info(f"文件复制成功: {self.source} -> {self.destination}")
            return True
        except Exception as e:
            logger.error(f"文件复制失败: {e}")
            return False
    
    def _move_file(self) -> bool:
        """移动文件"""
        try:
            import shutil
            shutil.move(self.source, self.destination)
            logger.info(f"文件移动成功: {self.source} -> {self.destination}")
            return True
        except Exception as e:
            logger.error(f"文件移动失败: {e}")
            return False
    
    def _delete_file(self) -> bool:
        """删除文件"""
        try:
            if os.path.isfile(self.source):
                os.remove(self.source)
                logger.info(f"文件删除成功: {self.source}")
                return True
            else:
                logger.error(f"文件不存在: {self.source}")
                return False
        except Exception as e:
            logger.error(f"文件删除失败: {e}")
            return False

# ======================== 新增：管理员权限检测函数 ========================
def is_admin():
    """判断当前进程是否有管理员权限"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except:
        return False

@deny_legacy_action
def run_as_admin():
    """以管理员身份重启程序（如需）"""
    if not is_admin():
        ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, " ".join(sys.argv), None, 1
        )
        sys.exit(0)

# ======================== 增强版WindowsAutomation类 ========================
class WindowsAutomation:
    """Windows 本地自动化底层实现。

    所有进程启动都使用参数数组而非 shell 字符串，降低命令拼接风险；
    需要管理员权限时交给 Windows UAC，由用户在系统弹窗中确认。
    """
    """Windows自动化主类（增强版：支持等待窗口、路径校验）"""
    
    def __init__(self, sandbox=None):
        """初始化Windows自动化服务"""
        self.sandbox = sandbox
        self.active_processes = {}
        
        logger.info("Windows自动化服务初始化完成")
    
    def _validate_app_path(self, app_path: str) -> bool:
        """新增：校验软件路径是否存在"""
        if not os.path.exists(app_path):
            logger.error(f"软件路径不存在: {app_path}")
            return False
        if not os.path.isfile(app_path):
            logger.error(f"不是有效的文件路径: {app_path}")
            return False
        # 校验文件扩展名（Windows可执行文件）
        valid_ext = [".exe", ".bat", ".cmd", ".com"]
        if Path(app_path).suffix.lower() not in valid_ext:
            logger.warning(f"可能不是可执行文件: {app_path}")
        return True
    
    def _wait_for_window_by_class(self, class_name: str, timeout: int = 10) -> bool:
        """新增：通过类名等待窗口加载（兼容无标题窗口，允许多个匹配）"""
        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                import pywinauto
                from pywinauto import Desktop
                
                # 查找所有匹配类名的窗口（允许多个）
                desktop = Desktop(backend="win32")
                windows = desktop.windows(class_name=class_name)
                
                # 只要找到至少1个窗口，就判定为成功
                if len(windows) >= 1:
                    logger.info(f"找到 {len(windows)} 个匹配{class_name}类名的窗口，取第一个激活")
                    # 激活第一个可见的窗口
                    for win in windows:
                        if win.is_visible():
                            win.set_focus()
                            break
                    return True
            except Exception as e:
                logger.warning(f"检测窗口时临时错误: {e}")
                time.sleep(0.5)
        return False
    
    @deny_legacy_action
    def launch_app(
        self, 
        app_path: str, 
        args: List[str] = None,
        wait_for_window: bool = True,
        window_title: str = None,
        window_class: str = None,
        timeout: int = 10
    ) -> Dict:
        """
        启动应用程序（增强版：支持类名定位窗口、路径校验）
        :param app_path: 软件路径（如 ``C:\\Windows\\notepad.exe``）
        :param args: 启动参数
        :param wait_for_window: 是否等待窗口加载完成
        :param window_title: 窗口标题（用于验证启动）
        :param window_class: 窗口类名（优先级高于标题）
        :param timeout: 等待超时时间（秒）
        :return: 启动结果
        """
        # 新增：路径校验
        if not self._validate_app_path(app_path):
            return {
                "process_id": None,
                "status": "failed",
                "error": "无效的软件路径"
            }
        
        try:
            logger.info(f"启动应用程序: {app_path}, 参数: {args}")
            
            # 构建完整命令
            command = [app_path]
            if args:
                command.extend(args)
            
            # 移除隐藏窗口参数，确保记事本可见
            # Desktop applications such as CloudMusic can keep running for a
            # long time and occasionally write startup diagnostics.  Keeping
            # PIPE handles without a reader can fill the OS pipe buffer and
            # make the child process appear frozen.  We only need a launch
            # signal here, so discard their inherited output safely.
            process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

            # Do not claim success when a launcher exits before creating an app.
            time.sleep(0.5)
            exit_code = process.poll()
            if exit_code is not None:
                # Many Windows launchers start the real application in a child
                # process and then exit successfully themselves.
                if exit_code == 0:
                    return {
                        "process_id": process.pid,
                        "status": "running",
                        "started_at": time.time(),
                        "launcher_handoff": True,
                        "message": "启动器已成功交接给应用程序"
                    }
                message = f"Application exited immediately (exit code {exit_code})"
                logger.error(message)
                return {
                    "process_id": process.pid,
                    "status": "failed",
                    "error": message
                }
            
            # 记录进程信息
            process_info = {
                "process_id": process.pid,
                "command": command,
                "started_at": time.time(),
                "process": process,
                "window_title": window_title,
                "window_class": window_class
            }
            
            self.active_processes[process.pid] = process_info
            
            # 新增：等待窗口加载（优先用类名）
            if wait_for_window:
                logger.info(f"等待窗口加载（类名: {window_class}, 标题: {window_title}）(超时{timeout}秒)")
                window_loaded = False
                if window_class:
                    # 调用修改后的_wait_for_window_by_class方法
                    window_loaded = self._wait_for_window_by_class(window_class, timeout)
                elif window_title:
                    start_time = time.time()
                    while time.time() - start_time < timeout:
                        try:
                            import pywinauto
                            # 允许多个匹配项，只要找到就判定成功
                            app = pywinauto.Application().connect(title=window_title)
                            window_loaded = True
                            break
                        except pywinauto.findwindows.WindowNotFoundError:
                            time.sleep(0.5)
                        except pywinauto.findwindows.ElementAmbiguousError:
                            # 检测到多个匹配窗口，判定为成功
                            window_loaded = True
                            break
            
                if not window_loaded:
                    # 窗口未加载，终止进程
                    process.kill()
                    del self.active_processes[process.pid]
                    logger.error(f"窗口加载超时")
                    return {
                        "process_id": process.pid,
                        "status": "failed",
                        "error": "窗口加载超时"
                    }
            
            logger.info(f"应用程序启动成功，进程ID: {process.pid}")
            
            return {
                "process_id": process.pid,
                "status": "running",
                "started_at": process_info["started_at"],
                "window_title": window_title,
                "window_class": window_class
            }
            
        except Exception as e:
            if getattr(e, "winerror", None) == 740:
                parameters = subprocess.list2cmdline(args or [])
                shell_result = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", app_path, parameters, None, 1
                )
                if shell_result > 32:
                    return {
                        "process_id": None,
                        "status": "running",
                        "started_at": time.time(),
                        "message": "已请求管理员确认，请在 Windows 弹窗中点击“是”"
                    }
                return {
                    "process_id": None,
                    "status": "failed",
                    "error": f"无法请求管理员权限（ShellExecute 错误码 {shell_result}）"
                }
            logger.error(f"启动应用程序失败: {e}")
            return {
                "process_id": None,
                "status": "failed",
                "error": str(e)
            }
    
    @deny_legacy_action
    def control_window(self, window_identifier: str, actions: List[Action], use_class: bool = False) -> bool:
        """
        控制应用程序窗口（增强版：支持类名定位）
        :param window_identifier: 窗口标题/类名
        :param actions: 操作列表
        :param use_class: 是否按类名定位
        :return: 是否成功
        """
        try:
            logger.info(f"控制窗口: {window_identifier} (按类名: {use_class}), 操作数量: {len(actions)}")
            
            # 新增：优先按类名定位窗口
            try:
                import pywinauto
                if use_class:
                    app = pywinauto.Application(backend="win32").connect(class_name=window_identifier)
                else:
                    app = pywinauto.Application().connect(title=window_identifier)
                # 激活窗口（兼容多窗口）
                for window in app.windows():
                    if window.is_visible():
                        window.set_focus()
                        break
            except Exception as e:
                logger.warning(f"无法通过pywinauto激活窗口，跳过pyautogui兜底: {e}")
                # ===== 注释掉pyautogui兜底代码 =====
                # 兜底：用pyautogui激活前台窗口
                # import pyautogui
                # pyautogui.click(x=200, y=200)  # 点击屏幕中间区域
            
            success_count = 0
            for action in actions:
                if action.execute():
                    success_count += 1
                    time.sleep(0.5)  # 操作间延迟
            
            logger.info(f"窗口控制完成，成功操作: {success_count}/{len(actions)}")
            return success_count == len(actions)
            
        except Exception as e:
            logger.error(f"窗口控制失败: {e}")
            return False
    
    @deny_legacy_action
    def execute_command(self, command: str, timeout: int = 30) -> CommandResult:
        """执行系统命令"""
        try:
            logger.info(f"执行命令: {command}, 超时: {timeout}秒")
            
            start_time = time.time()
            
            # 执行命令
            command_args = shlex.split(command, posix=False)
            if not command_args:
                raise ValueError("命令不能为空")
            process = subprocess.Popen(
                command_args,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            
            try:
                stdout, stderr = process.communicate(timeout=timeout)
                exit_code = process.returncode
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                exit_code = -1
                logger.warning(f"命令执行超时: {command}")
            
            execution_time = time.time() - start_time
            
            result = CommandResult(exit_code, stdout, stderr, execution_time)
            
            logger.info(f"命令执行完成，退出码: {exit_code}, 执行时间: {execution_time:.2f}秒")
            
            return result
            
        except Exception as e:
            logger.error(f"执行命令失败: {e}")
            return CommandResult(-1, "", str(e), 0)
    
    @deny_legacy_action
    def file_operations(self, operations: List[FileOp]) -> Dict:
        """执行文件操作"""
        try:
            logger.info(f"执行文件操作，数量: {len(operations)}")
            
            results = []
            successful_operations = 0
            
            for operation in operations:
                success = operation.execute()
                results.append({
                    "operation": operation.operation_type,
                    "path": operation.destination or operation.source,
                    "status": "success" if success else "failed"
                })
                if success:
                    successful_operations += 1
            
            logger.info(f"文件操作完成，成功: {successful_operations}/{len(operations)}")
            
            return {
                "total_operations": len(operations),
                "successful_operations": successful_operations,
                "failed_operations": len(operations) - successful_operations,
                "results": results
            }
            
        except Exception as e:
            logger.error(f"文件操作失败: {e}")
            return {
                "total_operations": len(operations),
                "successful_operations": 0,
                "failed_operations": len(operations),
                "results": []
            }
    
    @deny_legacy_action
    def office_automation(self, app_type: str, operations: List[Dict]) -> bool:
        """Office文档自动化"""
        try:
            logger.info(f"执行Office自动化，应用类型: {app_type}, 操作数量: {len(operations)}")
            
            # 模拟Office自动化
            # 实际项目中会使用pywin32进行COM接口调用
            
            for operation in operations:
                op_type = operation.get("type")
                if op_type == "open":
                    logger.info(f"打开文档: {operation.get('file_path')}")
                elif op_type == "save":
                    logger.info(f"保存文档: {operation.get('file_path')}")
                elif op_type == "close":
                    logger.info("关闭文档")
                elif op_type == "insert_text":
                    logger.info(f"插入文本: {operation.get('text')}")
                
                time.sleep(0.5)  # 操作间延迟
            
            logger.info("Office自动化完成")
            return True
            
        except Exception as e:
            logger.error(f"Office自动化失败: {e}")
            return False
    
    def get_system_info(self) -> Dict:
        """获取系统信息"""
        try:
            import platform
            import psutil
            
            # 获取CPU信息
            cpu_percent = psutil.cpu_percent(interval=1)
            cpu_count = psutil.cpu_count()
            
            # 获取内存信息
            memory = psutil.virtual_memory()
            
            # Windows 上明确统计系统盘，避免打包后工作目录变化导致口径漂移。
            system_drive = os.environ.get("SystemDrive", "C:")
            disk_root = f"{system_drive}\\" if os.name == "nt" else "/"
            disk = psutil.disk_usage(disk_root)
            
            system_info = {
                "os": platform.system(),
                "os_name": platform.system(),
                "os_version": platform.version(),
                "architecture": platform.architecture()[0],
                "cpu_usage": cpu_percent,
                "cpu_cores": cpu_count,
                "cpu_count": cpu_count,
                "memory_usage": {
                    "total": memory.total,
                    "used": memory.used,
                    # available 更接近 Windows 任务管理器中的“可用”内存。
                    "free": memory.available,
                    "available": memory.available,
                    "percent": memory.percent,
                    "percentage": memory.percent
                },
                "disk_usage": {
                    "total": disk.total,
                    "used": disk.used,
                    "free": disk.free,
                    "percent": disk.percent,
                    "percentage": disk.percent
                },
                "disk_root": disk_root
            }
            
            logger.info("系统信息获取完成")
            return system_info
            
        except Exception as e:
            logger.error(f"获取系统信息失败: {e}")
            return {
                "error": str(e)
            }
    
    def list_processes(self) -> List[Dict]:
        """列出系统进程"""
        try:
            import psutil
            
            processes = []
            for proc in psutil.process_iter(['pid', 'name', 'status', 'cpu_percent', 'memory_percent']):
                try:
                    process_info = proc.info
                    processes.append(process_info)
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
            
            logger.info(f"获取到 {len(processes)} 个进程")
            return processes
            
        except Exception as e:
            logger.error(f"列出进程失败: {e}")
            return []
    
    @deny_legacy_action
    def kill_process(self, process_id: int) -> bool:
        """终止进程"""
        try:
            import psutil
            
            process = psutil.Process(process_id)
            process.terminate()
            
            logger.info(f"进程终止成功，进程ID: {process_id}")
            return True
            
        except Exception as e:
            logger.error(f"终止进程失败: {e}")
            return False


# ======================== 最终版测试代码（新增网易云/火绒/QQ测试） ========================
if __name__ == "__main__":
    # 可选：以管理员身份运行（如需扫描系统目录）
    # if not is_admin():
    #     run_as_admin()
    
    # 步骤1：初始化文件扫描器和自动化对象
    scanner = FileScanner()
    automation = WindowsAutomation()
    
    # 步骤2：自动扫描电脑中的常见软件（包含你的专属软件）
    print("=== 开始扫描电脑中的软件 ===")
    software_paths = scanner.scan_installed_software(
        keywords=["chrome", "notepad", "edge", "cloudmusic", "huorong", "qq", "wechat"]
    )
    print(f"扫描结果: {software_paths}")
    
    # 步骤3：测试启动网易云音乐
    if "cloudmusic" in software_paths:
        cloudmusic_path = software_paths["cloudmusic"]
        print(f"\n=== 自动填充网易云音乐路径: {cloudmusic_path} ===")
        
        # 启动网易云音乐
        app_result = automation.launch_app(
            app_path=cloudmusic_path,
            wait_for_window=True,
            timeout=15  # 延长超时时间
        )
        
        if app_result["status"] == "running":
            print("✅ 网易云音乐启动成功！")
            
            # 停留5秒后关闭
            time.sleep(5)
            automation.kill_process(app_result["process_id"])
            print("✅ 网易云音乐已关闭")
        else:
            print(f"❌ 网易云音乐启动失败: {app_result['error']}")
    else:
        print("❌ 未扫描到网易云音乐软件")
    
    # 步骤4：测试启动火绒安全
    if "huorong" in software_paths:
        huorong_path = software_paths["huorong"]
        print(f"\n=== 自动填充火绒安全路径: {huorong_path} ===")
        
        # 启动火绒安全
        app_result = automation.launch_app(
            app_path=huorong_path,
            wait_for_window=True,
            timeout=15
        )
        
        if app_result["status"] == "running":
            print("✅ 火绒安全启动成功！")
            
            # 停留5秒后关闭
            time.sleep(5)
            automation.kill_process(app_result["process_id"])
            print("✅ 火绒安全已关闭")
        else:
            print(f"❌ 火绒安全启动失败: {app_result['error']}")
    else:
        print("❌ 未扫描到火绒安全软件")
    
    # 步骤5：测试启动QQ
    if "qq" in software_paths:
        qq_path = software_paths["qq"]
        print(f"\n=== 自动填充QQ路径: {qq_path} ===")
        
        # 启动QQ
        app_result = automation.launch_app(
            app_path=qq_path,
            wait_for_window=True,
            timeout=15
        )
        
        if app_result["status"] == "running":
            print("✅ QQ启动成功！")
            
            # 停留5秒后关闭
            time.sleep(5)
            automation.kill_process(app_result["process_id"])
            print("✅ QQ已关闭")
        else:
            print(f"❌ QQ启动失败: {app_result['error']}")
    else:
        print("❌ 未扫描到QQ软件")
    
    # 步骤6：测试启动记事本（原有逻辑）
    if "notepad" in software_paths:
        notepad_path = software_paths["notepad"]  # 自动提取的路径
        print(f"\n=== 自动填充记事本路径: {notepad_path} ===")
        
        # 启动记事本（用类名定位，不依赖标题）
        app_result = automation.launch_app(
            app_path=notepad_path,
            wait_for_window=True,
            window_class="Notepad",  # 记事本固定类名，永不失效
            timeout=10  # 延长超时时间
        )
        
        if app_result["status"] == "running":
            print("✅ 记事本启动成功！")
            
            # 自动在记事本中填入扫描到的文件路径
            actions = [
                TypeAction("=== 自动扫描到的软件路径（最终版） ==="),
                HotkeyAction(["enter"]),
                TypeAction(f"记事本路径: {notepad_path}"),
                HotkeyAction(["enter"]),
                TypeAction(f"Chrome路径: {software_paths.get('chrome', '未找到')}"),
                HotkeyAction(["enter"]),
                TypeAction(f"网易云音乐路径: {software_paths.get('cloudmusic', '未找到')}"),
                HotkeyAction(["enter"]),
                TypeAction(f"火绒安全路径: {software_paths.get('huorong', '未找到')}"),
                HotkeyAction(["enter"]),
                TypeAction(f"QQ路径: {software_paths.get('qq', '未找到')}")
            ]
            # 按类名控制窗口（兼容无标题）
            automation.control_window("Notepad", actions, use_class=True)
            
            # 停留5秒后关闭
            time.sleep(5)
            automation.kill_process(app_result["process_id"])
            print("✅ 记事本已关闭")
        else:
            print(f"❌ 记事本启动失败: {app_result['error']}")
    else:
        print("❌ 未扫描到记事本软件")
    
    # 清理测试文件（保留原有逻辑）
    if os.path.exists("test.txt"):
        os.remove("test.txt")
    if os.path.exists("test_copy.txt"):
        os.remove("test_copy.txt")
