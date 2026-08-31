"""Declarative registry for every user-visible automation capability.

Definitions contain no executable shell code.  The workflow layer can only
compile a template into existing, validated local actions.
"""
from dataclasses import asdict, dataclass
from typing import Any, Dict, List


@dataclass(frozen=True)
class AutomationSkill:
    skill_id: str
    title: str
    description: str
    risk: str
    permissions: List[str]
    inputs: List[Dict[str, Any]]
    verification: str
    execution_mode: str


SKILLS = [
    AutomationSkill("software.scan", "扫描软件库", "扫描已安装软件和桌面快捷方式。", "read_only", [], [], "返回已验证路径和签名摘要", "service"),
    AutomationSkill("software.launch", "启动软件", "启动白名单或本次确认的软件。", "normal", ["application_launch"], [{"name": "app_name", "type": "string", "required": True}], "进程 PID 或启动结果", "workflow"),
    AutomationSkill("ui.focus_window", "聚焦应用窗口", "聚焦用户明确指定的已打开窗口。", "normal", ["gui_automation", "confirmation"], [{"name": "window", "type": "string", "required": True}], "目标窗口已聚焦", "workflow"),
    AutomationSkill("file.create_folder", "创建文件夹", "仅在本次授权根目录内创建目录。", "normal", ["file_operations"], [{"name": "name", "type": "string", "required": True}], "目录真实存在", "chat_handler"),
    AutomationSkill("file.write_text", "写入文本或代码", "创建或更新授权目录中的文本文件；覆盖须二次确认。", "high", ["file_operations"], [{"name": "path", "type": "string", "required": True}, {"name": "content", "type": "string", "required": True}], "文件哈希与字节数", "planned"),
    AutomationSkill("file.delete", "删除文件", "删除前必须逐次确认，后续可迁移到应用回收站。", "high", ["file_operations", "confirmation"], [{"name": "path", "type": "string", "required": True}], "目标不存在或已移入回收站", "chat_handler"),
    AutomationSkill("project.create", "创建项目", "生成受限工作目录内的项目骨架。", "high", ["file_operations", "confirmation"], [{"name": "template", "type": "enum", "required": True}, {"name": "name", "type": "string", "required": True}], "项目目录与清单文件存在", "chat_handler"),
    AutomationSkill("ide.open_workspace", "打开 IDE 工作区", "使用已授权 IDE 打开指定项目目录。", "normal", ["application_launch"], [{"name": "path", "type": "string", "required": True}], "IDE 进程或窗口出现", "planned"),
    AutomationSkill("web.open_url", "打开网页", "在系统默认浏览器打开已验证网址。", "normal", ["network_search"], [{"name": "url", "type": "url", "required": True}], "系统浏览器调用返回", "chat_handler"),
    AutomationSkill("web.search", "联网搜索", "通过已授权搜索模式获得可验证结果或打开本地浏览器搜索。", "normal", ["network_search"], [{"name": "query", "type": "string", "required": True}], "来源链接或浏览器启动结果", "chat_handler"),
    AutomationSkill("network.capture", "网络抓包", "在用户选择的网卡和过滤范围内抓包。", "high", ["network_capture", "confirmation"], [{"name": "interface", "type": "string", "required": True}, {"name": "duration", "type": "number", "required": True}], "抓包文件、帧数和校验摘要", "service"),
    AutomationSkill("network.analyze_capture", "分析抓包文件", "读取已保存抓包并生成协议、会话、IP 与载荷证据。", "read_only", [], [{"name": "capture_id", "type": "string", "required": True}], "分析摘要与原始帧索引", "service"),
    AutomationSkill("chat.image_ocr", "本地图片识别", "使用本机 Tesseract 提取图中文字。", "read_only", [], [{"name": "image", "type": "image", "required": True}], "识别文本和语言包信息", "service"),
    AutomationSkill("chat.image_vision", "图片视觉分析", "将原图交给已启用的视觉模型分析。", "high", ["model_vision"], [{"name": "image", "type": "image", "required": True}], "模型能力与分析结果", "service"),
]


WORKFLOW_TEMPLATES = [
    {"template_id": "create_authorized_folder", "title": "创建授权文件夹", "description": "只在本次已授权的文件目录内创建一个新文件夹；不会覆盖已有内容。", "skill_ids": ["file.create_folder"], "steps": [{"skill_id": "file.create_folder", "label": "创建文件夹"}]},
    {"template_id": "launch_application", "title": "启动软件", "description": "检查并启动一个已允许的软件。", "skill_ids": ["software.launch"], "steps": [{"skill_id": "software.launch", "label": "启动软件"}]},
    {"template_id": "guided_gui_action", "title": "受控界面操作", "description": "启动软件后聚焦指定窗口；不自动输入密码或验证码。", "skill_ids": ["software.launch", "ui.focus_window"], "steps": [{"skill_id": "software.launch", "label": "启动软件"}, {"skill_id": "ui.focus_window", "label": "聚焦目标窗口"}]},
    {"template_id": "react_login_project", "title": "创建 React 登录页", "description": "创建项目骨架，并在可用时打开 VS Code。", "skill_ids": ["project.create", "ide.open_workspace"], "steps": [{"skill_id": "project.create", "label": "创建项目"}, {"skill_id": "ide.open_workspace", "label": "打开工作区"}]},
]


# 用户在对话中使用的是自然语言名称，而底层启动器和白名单使用稳定的
# 软件标识。统一在工作流编译阶段转换，避免“网易云”这类别名通过确认后
# 才在第一步因白名单名称不一致而失败。
APPLICATION_ALIASES = {
    "记事本": "notepad",
    "notepad.exe": "notepad",
    "计算器": "calc",
    "画图": "paint",
    "浏览器": "chrome",
    "谷歌浏览器": "chrome",
    "google chrome": "chrome",
    "微软浏览器": "edge",
    "edge": "edge",
    "微信": "wechat",
    "weixin": "wechat",
    "腾讯qq": "qq",
    "网易云": "cloudmusic",
    "网易云音乐": "cloudmusic",
    "netease cloud music": "cloudmusic",
    "cloud music": "cloudmusic",
    "火绒": "huorong",
    "word": "word",
    "excel": "excel",
    "ppt": "ppt",
}


def normalize_application_name(value: Any) -> str:
    """Return the registered local application key for common display names."""
    requested = str(value or "").strip()
    return APPLICATION_ALIASES.get(requested.casefold(), requested)


def list_skills() -> List[Dict[str, Any]]:
    return [asdict(skill) for skill in SKILLS]


def list_workflow_templates() -> List[Dict[str, Any]]:
    return WORKFLOW_TEMPLATES


def compile_supported_workflow(template_id: str, inputs: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Compile only templates backed by the existing validated action runner."""
    if template_id == "create_authorized_folder":
        name = str(inputs.get("folder_name", "")).strip()
        parent_path = str(inputs.get("parent_path", "")).strip()
        if not name:
            raise ValueError("请提供要创建的文件夹名称")
        return [{"type": "create_folder", "name": name, "parent_path": parent_path}]
    if template_id == "launch_application":
        app_name = normalize_application_name(inputs.get("app_name"))
        if not app_name:
            raise ValueError("请提供软件名称")
        return [{"type": "launch_app", "app_name": app_name}]
    if template_id == "guided_gui_action":
        app_name = normalize_application_name(inputs.get("app_name"))
        window = str(inputs.get("window", "")).strip()
        if not app_name or not window:
            raise ValueError("请提供软件名称和目标窗口名称")
        return [{"type": "launch_app", "app_name": app_name}, {"type": "wait", "seconds": 1}, {"type": "gui_focus", "window": window}]
    raise ValueError("该工作流模板目前需要通过聊天确认执行，尚未开放直接编排")
