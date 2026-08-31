from pathlib import Path
from datetime import date
from PIL import Image, ImageDraw, ImageFont
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "面向本地任务自动化与安全审计的协同设计与部署_项目技术报告.docx"
ASSET_DIR = ROOT / "docs" / "report_assets"
ASSET_DIR.mkdir(parents=True, exist_ok=True)

NAVY = "17365D"
BLUE = "2E74B5"
LIGHT_BLUE = "E8EEF5"
PALE = "F4F7FA"
GOLD = "B07A25"
GRAY = "5B6573"
INK = "172033"


def font(size, bold=False, color=INK, name="Microsoft YaHei"):
    return {"name": name, "size": Pt(size), "bold": bold, "color": RGBColor.from_string(color)}


def set_run(run, **kwargs):
    run.font.name = kwargs.get("name", "Microsoft YaHei")
    run._element.rPr.rFonts.set(qn("w:eastAsia"), kwargs.get("name", "Microsoft YaHei"))
    run.font.size = kwargs.get("size", Pt(10.5))
    run.bold = kwargs.get("bold", False)
    run.font.color.rgb = kwargs.get("color", RGBColor.from_string(INK))


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def set_cell_width(cell, width_dxa):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(width_dxa))
    tc_w.set(qn("w:type"), "dxa")


def set_table_geometry(table, widths):
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    tbl_pr = table._tbl.tblPr
    tbl_w = tbl_pr.first_child_found_in("w:tblW")
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(sum(widths)))
    tbl_w.set(qn("w:type"), "dxa")
    for row in table.rows:
        for cell, width in zip(row.cells, widths):
            set_cell_width(cell, width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            tc_pr = cell._tc.get_or_add_tcPr()
            margins = tc_pr.first_child_found_in("w:tcMar")
            if margins is None:
                margins = OxmlElement("w:tcMar")
                tc_pr.append(margins)
            for side in ("top", "start", "bottom", "end"):
                el = margins.find(qn(f"w:{side}"))
                if el is None:
                    el = OxmlElement(f"w:{side}")
                    margins.append(el)
                el.set(qn("w:w"), "100" if side in ("top", "bottom") else "120")
                el.set(qn("w:type"), "dxa")


def add_table(doc, headers, rows, widths):
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    set_table_geometry(table, widths)
    for i, header in enumerate(headers):
        cell = table.rows[0].cells[i]
        set_cell_shading(cell, LIGHT_BLUE)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(header)
        set_run(r, **font(9.5, True, NAVY))
    for row in rows:
        cells = table.add_row().cells
        for i, value in enumerate(row):
            p = cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            r = p.add_run(str(value))
            set_run(r, **font(9.2))
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return table


def add_para(doc, text="", style=None, bold_prefix=None):
    p = doc.add_paragraph(style=style)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.line_spacing = 1.2
    if bold_prefix and text.startswith(bold_prefix):
        r = p.add_run(bold_prefix)
        set_run(r, **font(10.5, True, NAVY))
        r = p.add_run(text[len(bold_prefix):])
        set_run(r, **font(10.5))
    else:
        r = p.add_run(text)
        set_run(r, **font(10.5))
    return p


def add_bullet(doc, text, level=0):
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.left_indent = Inches(0.25 + 0.2 * level)
    p.paragraph_format.first_line_indent = Inches(-0.18)
    p.paragraph_format.space_after = Pt(3)
    r = p.add_run(text)
    set_run(r, **font(10.2))
    return p


def add_heading(doc, text, level=1):
    p = doc.add_paragraph()
    p.style = f"Heading {level}"
    p.paragraph_format.space_before = Pt(14 if level == 1 else 9)
    p.paragraph_format.space_after = Pt(6)
    r = p.add_run(text)
    size = 16 if level == 1 else 13 if level == 2 else 11.5
    color = BLUE if level < 3 else NAVY
    set_run(r, **font(size, True, color))
    return p


def add_code_listing(doc, title, file_path, purpose, code):
    """Render a compact, review-friendly code excerpt without secrets or local paths."""
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(title)
    set_run(r, **font(10.5, True, NAVY))
    meta = doc.add_paragraph()
    meta.paragraph_format.space_after = Pt(4)
    r = meta.add_run(f"文件：{file_path}\n用途：{purpose}")
    set_run(r, **font(8.8, False, GRAY))
    table = doc.add_table(rows=1, cols=1)
    table.autofit = False
    set_table_geometry(table, [9360])
    cell = table.cell(0, 0)
    set_cell_shading(cell, "F3F6F9")
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.0
    r = p.add_run(code.strip())
    set_run(r, **font(7.7, False, "20354D", "Consolas"))
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def draw_box(draw, xy, title, body, fill, title_color="#FFFFFF"):
    x1, y1, x2, y2 = xy
    draw.rounded_rectangle(xy, radius=18, fill=fill, outline="#6FA6D8", width=2)
    f_title = get_font(22, True)
    f_body = get_font(15)
    draw.text((x1 + 18, y1 + 14), title, font=f_title, fill=title_color)
    y = y1 + 50
    for line in body:
        draw.text((x1 + 18, y), line, font=f_body, fill="#E8F4FF")
        y += 22


def get_font(size, bold=False):
    paths = [
        r"C:\\Windows\\Fonts\\msyhbd.ttc" if bold else r"C:\\Windows\\Fonts\\msyh.ttc",
        r"C:\\Windows\\Fonts\\simhei.ttf",
    ]
    for path in paths:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def arrow(draw, start, end):
    draw.line([start, end], fill="#70C7FF", width=5)
    x, y = end
    draw.polygon([(x, y), (x - 14, y - 8), (x - 14, y + 8)], fill="#70C7FF")


def make_architecture_diagram():
    path = ASSET_DIR / "architecture.png"
    img = Image.new("RGB", (1500, 820), "#081829")
    d = ImageDraw.Draw(img)
    title = get_font(34, True)
    d.text((45, 30), "星枢智控：本地协同架构", font=title, fill="#DDF4FF")
    draw_box(d, (55, 125, 410, 350), "用户与界面层", ["React 18 / Ant Design", "智能工作台、资源中心", "安全监控、系统设置"], "#143B62")
    draw_box(d, (565, 125, 940, 350), "本地 API 服务", ["FastAPI + Uvicorn", "权限、任务、审计、OCR", "127.0.0.1:32684"], "#1C4A6E")
    draw_box(d, (1095, 125, 1450, 350), "执行与分析层", ["Windows 自动化", "TShark / Npcap", "Tesseract / AI 提供者"], "#1B5671")
    draw_box(d, (290, 500, 690, 735), "本地数据层", ["SQLite + SQLAlchemy", "会话、审计、任务、偏好", "附件、抓包、运行缓存"], "#253E5B")
    draw_box(d, (830, 500, 1225, 735), "桌面交付层", ["Tauri 2 + WebView2", "FastAPI Sidecar", "NSIS 中文安装包"], "#244D5E")
    arrow(d, (410, 235), (565, 235))
    arrow(d, (940, 235), (1095, 235))
    arrow(d, (755, 350), (490, 500))
    arrow(d, (755, 350), (1025, 500))
    img.save(path)
    return path


def make_flow_diagram():
    path = ASSET_DIR / "automation_flow.png"
    img = Image.new("RGB", (1500, 460), "#0A1725")
    d = ImageDraw.Draw(img)
    d.text((45, 22), "受控自动化工作流", font=get_font(31, True), fill="#DDF4FF")
    boxes = [
        (45, 125, 260, 330, "自然语言指令", ["聊天输入 / 图片", "会话权限"]),
        (330, 125, 555, 330, "意图与技能", ["命令解析", "技能模板匹配"]),
        (625, 125, 860, 330, "审批与计划", ["白名单检查", "高风险二次确认"]),
        (930, 125, 1165, 330, "本地执行", ["文件 / 应用 / GUI", "可暂停、重试、取消"]),
        (1235, 125, 1460, 330, "证据与审计", ["结果、耗时、错误", "任务历史、事件日志"]),
    ]
    for x1, y1, x2, y2, title, body in boxes:
        draw_box(d, (x1, y1, x2, y2), title, body, "#143A5B")
    for i in range(4):
        arrow(d, (boxes[i][2], 226), (boxes[i + 1][0], 226))
    img.save(path)
    return path


def set_page_number(paragraph):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("第 ")
    set_run(run, **font(8.5, False, GRAY))
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    paragraph._p.append(fld)
    run = paragraph.add_run(" 页")
    set_run(run, **font(8.5, False, GRAY))


def configure_document(doc):
    section = doc.sections[0]
    section.top_margin = Inches(0.8)
    section.bottom_margin = Inches(0.75)
    section.left_margin = Inches(0.85)
    section.right_margin = Inches(0.85)
    section.header_distance = Inches(0.3)
    section.footer_distance = Inches(0.3)
    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(10.5)
    for name in ["Heading 1", "Heading 2", "Heading 3"]:
        styles[name].font.name = "Microsoft YaHei"
        styles[name]._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    header = section.header.paragraphs[0]
    header.text = "星枢智控 | 项目技术报告"
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for run in header.runs:
        set_run(run, **font(8.5, False, GRAY))
    set_page_number(section.footer.paragraphs[0])


def build_report():
    architecture = make_architecture_diagram()
    workflow = make_flow_diagram()
    doc = Document()
    configure_document(doc)

    # Cover
    for _ in range(5):
        doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("项目技术报告")
    set_run(r, **font(16, True, GOLD))
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(16)
    r = p.add_run("面向本地任务自动化与安全审计的协同设计与部署")
    set_run(r, **font(25, True, NAVY))
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("星枢智控（AstraCore Local Control Platform）")
    set_run(r, **font(14, False, GRAY))
    for _ in range(6):
        doc.add_paragraph()
    meta = add_table(doc, ["项目属性", "说明"], [
        ("报告版本", "1.0.2（基于当前代码与部署配置梳理）"),
        ("技术定位", "本地任务自动化、智能对话、网络安全审计与桌面化交付平台"),
        ("部署模式", "Windows 本机运行；React 前端 + FastAPI 后端 + SQLite 数据库 + Tauri 桌面容器"),
        ("生成日期", str(date.today())),
    ], [2400, 6960])
    doc.add_page_break()

    add_heading(doc, "目录", 1)
    for item in [
        "1. 项目概述与建设目标", "2. 总体架构与协同关系", "3. 前端技术栈与界面模块", "4. 后端技术栈与服务模块", "5. 数据库与本地数据治理", "6. 智能对话、OCR 与 AI 适配", "7. 自动化技能、工作流与权限控制", "8. 安全监控、网络分析与抓包", "9. 桌面端封装与交付部署", "10. 依赖、插件与开发工具清单", "11. 关键调用链与代码结构", "12. 当前成果、边界与后续建议",
    ]:
        add_bullet(doc, item)
    doc.add_page_break()

    add_heading(doc, "1. 项目概述与建设目标", 1)
    add_para(doc, "星枢智控是面向 Windows 本机环境的智能控制平台。它将自然语言对话、软件与文件操作、自动化任务、网络流量分析、安全审计和本地桌面部署整合在同一套系统中。平台的核心原则是“本地优先、最小授权、可追溯执行”：高风险操作先形成计划或等待确认，再调用受控能力，并将结果写入自动化历史与审计记录。")
    add_heading(doc, "1.1 建设目标", 2)
    for text in [
        "提供统一的智能工作台：在一个页面内完成对话、任务规划、授权和结果查看。",
        "将本地文件、软件启动、Windows GUI 自动化等能力包装为技能与工作流，而非让模型直接拥有系统级权限。",
        "对网络状态、外联连接、抓包文件、原始帧和安全事件提供可解释、可导出、可审计的分析界面。",
        "支持 DeepSeek 云端模型与 Ollama 本地模型的可切换接入；附件和 OCR 默认优先保留在本机。",
        "采用 Tauri 桌面容器和 FastAPI sidecar，面向无 Python 开发环境的普通 Windows 用户交付。",
    ]:
        add_bullet(doc, text)

    add_heading(doc, "2. 总体架构与协同关系", 1)
    add_para(doc, "系统采用前后端分离与本地服务协同模式。前端负责交互呈现和用户确认；后端负责规则判断、权限校验、数据库持久化、自动化执行和第三方工具调用；桌面容器负责将前端构建产物和后端 sidecar 一并交付。")
    doc.add_picture(str(architecture), width=Inches(6.75))
    cap = doc.add_paragraph("图 1  系统总体架构与本地协同关系")
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for r in cap.runs: set_run(r, **font(9, False, GRAY))
    add_heading(doc, "2.1 分层职责", 2)
    add_table(doc, ["层级", "主要组件", "职责与协作"], [
        ("展示层", "React、Ant Design、Framer Motion", "呈现智能工作台、资源中心、安全监控、设置和任务视图；通过 Axios 调用本地 API。"),
        ("API 与编排层", "FastAPI、Pydantic Settings、Uvicorn", "提供 REST 接口、跨域控制、会话令牌、权限状态、任务计划、审计中间件和异常处理。"),
        ("能力层", "Windows 自动化、技能服务、安全沙箱、网络分析、OCR", "执行受控操作，读取真实系统状态，生成任务结果和证据。"),
        ("数据层", "SQLite、SQLAlchemy", "保存交互、偏好、模型配置、审计、知识文档、自动化任务和安全事件。"),
        ("交付层", "Tauri 2、WebView2、NSIS、PyInstaller", "将 React 静态资源、Rust 桌面壳和 FastAPI sidecar 打包为 Windows 安装程序。"),
    ], [1450, 2550, 5360])

    add_heading(doc, "3. 前端技术栈与界面模块", 1)
    add_para(doc, "前端位于 frontend 目录，采用 React 18 单页应用模式。CRACO 用于覆盖 Create React App 的默认构建配置；Ant Design 提供表格、弹窗、表单、分页和提示组件；Axios 将 API 访问集中处理；Framer Motion 用于动态界面效果。")
    add_heading(doc, "3.1 前端核心依赖", 2)
    add_table(doc, ["依赖/工具", "版本", "主要用途"], [
        ("react / react-dom", "18.2", "组件化 UI 与浏览器渲染。"),
        ("antd / @ant-design/icons", "5.12 / 5.2", "管理台控件、表格、抽屉、弹窗、图标与反馈组件。"),
        ("axios", "1.6", "访问 FastAPI 的 REST 接口，承载授权、任务、文件、监控等请求。"),
        ("react-router-dom", "6.20", "功能页面切换与路由组织。"),
        ("mobx / mobx-react-lite", "6.12 / 4.0", "响应式状态管理支持。"),
        ("react-markdown / react-syntax-highlighter", "9.0 / 15.5", "渲染模型回复、代码片段与语法高亮。"),
        ("react-hotkeys-hook", "4.4", "输入框快捷键，例如 Enter 发送、Shift+Enter 换行。"),
        ("framer-motion", "10.16", "页面切换与组件动效。"),
        ("@craco/craco", "7.1", "扩展 React Scripts 的本地开发与构建能力。"),
    ], [2300, 1250, 5810])
    add_heading(doc, "3.2 主要界面组件", 2)
    add_table(doc, ["组件文件", "核心功能", "对接后端能力"], [
        ("ChatInterface.js", "智能对话、历史会话、图片附件、OCR、授权与自动化入口。", "chat、permissions、automation、OCR 接口。"),
        ("ResourceCenter.js", "资源入口及软件、文件、存储能力的聚合导航。", "applications、file_operations、storage。"),
        ("SoftwareLibrary.js", "软件扫描、别名、白名单、手动添加与启动。", "system/applications、application_whitelist。"),
        ("FileManager.js", "C/D 盘与允许目录浏览、上传、创建、复制、移动、回收站。", "file_operations、storage。"),
        ("SecurityMonitor.js", "安全状态、事件、审计、异常外联、处理与策略。", "security/status、events、audit_logs。"),
        ("PacketAnalysis.js", "抓包控制、抓包历史、协议/会话/IP 分析、原始帧详情。", "security/packet_capture、network_monitor。"),
        ("AutomationDashboard.js", "任务历史、成功率、耗时、重试和任务详情。", "automation/tasks、runner、retry。"),
        ("SettingsPanel.js", "AI 提供者、模型、路径、授权与系统设置。", "settings、user/preferences、ai/status。"),
    ], [2450, 3850, 3060])

    add_heading(doc, "4. 后端技术栈与服务模块", 1)
    add_para(doc, "后端以 backend/main.py 为核心入口，采用 FastAPI 暴露本地 REST API。主进程集中处理 CORS、会话引导令牌、请求审计、异常捕获、依赖可用性检查及路由注册。服务类按自动化、安全沙箱、Windows 自动化、学习与语音处理进行拆分。")
    add_heading(doc, "4.1 后端运行依赖", 2)
    add_table(doc, ["类别", "库/技术", "作用"], [
        ("Web 服务", "FastAPI 0.104.1、Uvicorn 0.24、websockets、python-multipart", "REST API、ASGI 服务、WebSocket 支持和文件上传。"),
        ("配置", "pydantic-settings、python-dotenv", "从 .env 或系统环境读取数据库、模型、路径与安全配置。"),
        ("数据库", "SQLAlchemy 2.0、Alembic、SQLite", "ORM、数据访问层和本机关系数据持久化。"),
        ("Windows 自动化", "pywin32、pywinauto、psutil", "进程启动、窗口等待、受控 GUI 操作和系统状态读取。"),
        ("图像与 OCR", "Pillow、OpenCV、pytesseract、Tesseract OCR", "图片预处理、附件缩略与本地多语言文本识别。"),
        ("AI/机器学习", "torch、transformers、accelerate、sentence-transformers、PEFT、TRL、bitsandbytes", "为本地模型、向量检索/学习扩展预留运行环境。"),
        ("语音/文本", "Vosk、jieba", "离线语音识别与中文分词能力的基础依赖。"),
        ("网络", "requests、TShark、Npcap", "模型请求、在线搜索适配、抓包调用与离线报文解析。"),
    ], [1600, 3320, 4440])
    add_heading(doc, "4.2 后端服务文件", 2)
    add_table(doc, ["文件", "职责"], [
        ("services/windows_automation.py", "封装应用启动、窗口等待、管理员提升、受控 GUI 操作与结果反馈。"),
        ("services/automation_skills.py", "定义技能、技能元数据、前置条件、计划步骤与工作流模板。"),
        ("services/security_sandbox.py", "隔离执行边界、风险上下文、证据记录和沙箱相关策略。"),
        ("services/self_learning.py", "沉淀任务结果、偏好和知识文档，为后续本地学习/检索扩展提供接口。"),
        ("services/speech_processing.py", "语音模块的处理基础，服务于未来唤醒词与离线语音指令。"),
        ("database/data_access.py", "SQLAlchemy 模型、CRUD、审计归档、任务/事件/知识文档的数据访问。"),
        ("config.py", "统一配置对象、SQLite 路径、DeepSeek 与运行时选项。"),
    ], [3200, 6160])

    add_heading(doc, "5. 数据库与本地数据治理", 1)
    add_para(doc, "系统当前默认使用 SQLite，本地数据库文件位于运行数据目录。SQLAlchemy 将表结构封装在 data_access.py 中，降低 API 层与 SQL 语句直接耦合。数据库不用于保存模型密钥明文展示；敏感配置通过环境变量或本地配置管理。")
    add_table(doc, ["实体", "记录内容", "与功能的关系"], [
        ("Interaction", "会话、用户消息、助手回复、附件/OCR 摘要", "跨会话历史、聊天审计与上下文恢复。"),
        ("UserPreferences", "用户界面、路径、模型和运行偏好", "设置中心的真实配置持久化。"),
        ("ModelInfo", "模型提供者、模型名、可用状态等", "DeepSeek/Ollama 切换与运行状态。"),
        ("AuditLog", "API 调用、授权、操作结果、错误、技术详情", "安全审计、详情弹窗、导出与清理。"),
        ("TrainingData", "学习或后续优化用样本", "本地自主学习/评估的预留数据来源。"),
        ("SystemSetting", "系统级设置项", "后端运行和功能策略配置。"),
        ("KnowledgeDocument", "本地知识文档与元数据", "未来本地检索增强知识库。"),
        ("AutomationTaskRecord / AutomationHistoryRecord", "任务定义、执行步骤、耗时、状态、失败原因", "工作流可视化、暂停、重试、历史追溯。"),
        ("SecurityEventRecord", "异常外联、安全发现、处置状态、证据摘要", "安全事件处置与持久化去重。"),
    ], [2750, 3380, 3230])
    add_para(doc, "缓存治理策略：抓包原始文件、图片附件、网络速率趋势和审计日志必须设置保留周期与清理入口；系统已提供存储摘要、备份、清理与 SQLite VACUUM 接口。建议将高频采样数据与长期审计数据分层存储，避免前端一次性加载全量历史记录。", bold_prefix="缓存治理策略：")

    add_heading(doc, "6. 智能对话、OCR 与 AI 适配", 1)
    add_heading(doc, "6.1 双模型提供者设计", 2)
    add_para(doc, "对话模块将“普通问答”和“本地动作”区分处理。普通对话可调用 DeepSeek 的 OpenAI 兼容 API；需要隐私保护或离线运行时，可切换至 Ollama 本地服务。后端会明确标记模型回答与已执行动作的边界，避免把模型文本误表示为真实系统结果。")
    add_table(doc, ["模式", "技术实现", "数据边界"], [
        ("DeepSeek 云端", "后端 DeepSeekClient 通过 HTTP 调用兼容聊天接口。", "提示词会发送到配置的云端 API；不应自动上传本地附件。"),
        ("Ollama 本地", "OllamaClient 调用本机服务，并检查已安装模型。", "提示词与支持视觉的图片模型可在本机处理。"),
        ("本地 OCR", "附件先保存到本地运行目录，点击“图片识别”后调用 pytesseract/Tesseract。", "识别文字回写当前会话；默认不上传原图。"),
        ("图片直传", "如果用户直接粘贴图片且所选模型支持视觉，可由模型处理。", "需在界面提示当前模型是否具备图像输入能力。"),
    ], [1700, 4000, 3660])
    add_heading(doc, "6.2 OCR 与附件链路", 2)
    for text in [
        "前端支持附件选择、拖入与 Ctrl+V 粘贴图片，并自动聚焦输入框以支持连续对话。",
        "后端 /api/v1/chat/attachments 接收图片，生成受限本地附件记录；/api/v1/chat/ocr 调用本机 Tesseract。",
        "Tesseract 路径会检查常见 Windows 安装位置，并针对非 ASCII tessdata 路径做兼容处理。",
        "会话与消息通过数据库关联，实现跨会话历史、会话列表与新建会话。",
    ]:
        add_bullet(doc, text)

    add_heading(doc, "7. 自动化技能、工作流与权限控制", 1)
    doc.add_picture(str(workflow), width=Inches(6.75))
    cap = doc.add_paragraph("图 2  受控自动化工作流")
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for r in cap.runs: set_run(r, **font(9, False, GRAY))
    add_heading(doc, "7.1 关键控制原则", 2)
    for text in [
        "会话级授权：文件操作、联网搜索、应用启动、GUI 操作均需要明确授权；刷新或关闭页面后可重新授权。",
        "软件白名单：扫描发现的软件并不自动拥有启动权限；用户可确认加入白名单、设置别名或手动添加已存在的 EXE 路径。",
        "计划先行：复杂任务先经 /automation/plans/prepare 或 /workflows/prepare 形成可查看步骤，再由用户确认执行。",
        "高风险防护：删除、移动、下载、管理员提升、GUI 控制和外网请求采用确认或受限范围策略。",
        "可追溯：自动化任务写入任务记录与执行历史；API、授权、失败原因和技术详情进入审计日志。",
    ]:
        add_bullet(doc, text)
    add_heading(doc, "7.2 已实现的自动化能力", 2)
    add_table(doc, ["能力", "主要接口/服务", "保护措施"], [
        ("应用扫描与启动", "system/scan_software、applications/launch、windows_automation", "路径验证、白名单、一次授权、管理员提升提示。"),
        ("文件管理", "file_operations/list/create/delete/copy/move/rename", "可访问路径限制、删除确认、回收站恢复。"),
        ("网页与软件下载", "network_search、software_downloads", "联网授权、官方源目录、下载前确认。"),
        ("Windows GUI 操作", "permissions/gui/allow_once、pywinauto", "受控范围、窗口等待、超时与操作审计。"),
        ("自动化任务", "automation/tasks、runner、retry", "任务状态、重试、取消、步骤历史和失败原因。"),
    ], [2100, 4070, 3190])

    add_heading(doc, "8. 安全监控、网络分析与抓包", 1)
    add_para(doc, "安全能力分为实时系统状态、外联连接分析、主动抓包和审计证据四类。网络监控读取本机连接和进程信息，抓包模块通过 TShark 调用 Npcap 网卡，结果保存为本地 pcapng 文件并离线解析。为避免过度采集，界面强调只分析用户拥有或已授权网络的包元数据和抓包文件。")
    add_table(doc, ["能力", "实现与数据", "可呈现信息"], [
        ("系统监控", "psutil、Windows 系统接口", "CPU、内存、磁盘、服务健康、进程信息。"),
        ("外联分析", "psutil 网络连接 + 后端规则", "进程、PID、本地/远端地址、端口、协议、状态、范围与风险提示。"),
        ("抓包", "TShark 命令行 + Npcap", "网卡列表、BPF 过滤、采集时长、抓包任务、pcapng 文件。"),
        ("离线报文分析", "TShark fields / verbose / hex 输出", "源/目的 IP 与端口、帧长度、协议分层、会话、端口、域名、原始帧与十六进制。"),
        ("中文解释", "协议映射与 verbose 文本本地化", "以太网、IP、TCP/UDP、TLS、DNS、HTTP/SSDP 等字段的中文辅助说明。"),
        ("事件与审计", "SecurityEventRecord + AuditLog", "检测时间、来源、规则、证据摘要、处置状态、导出 CSV、按范围清理。"),
    ], [1750, 4200, 3410])
    add_para(doc, "注意：加密协议（如 HTTPS/TLS）通常只能看到元数据、握手和端点信息，不能在未持有合法解密条件的情况下读取内容。原始帧是否可查看取决于抓包文件是否已保留、选择的帧号是否存在以及 TShark 是否成功解析。", bold_prefix="注意：")

    add_heading(doc, "9. 桌面端封装与交付部署", 1)
    add_para(doc, "当前稳定交付路线为 Tauri 2。Tauri 采用 Windows WebView2 承载 React 构建产物，并通过 tauri-plugin-shell 启动 FastAPI sidecar。与 Electron 相比，该路线更适合当前电脑的显卡/渲染兼容环境，同时可避免桌面主进程弹出终端。")
    add_table(doc, ["环节", "实现"], [
        ("前端构建", "npm run build 通过 CRACO/React Scripts 生成 build 静态资源。"),
        ("后端 sidecar", "scripts/build-tauri-sidecar.ps1 使用 PyInstaller --onefile --noconsole 生成 astracore-backend。"),
        ("桌面壳", "Rust + Tauri 2；src-tauri/src/main.rs 在 setup 阶段启动 sidecar，并在窗口关闭时结束子进程。"),
        ("安全边界", "Tauri capabilities 与 shell 插件配置限制桌面壳可调用的系统能力；真正的业务授权仍在 FastAPI 后端执行。"),
        ("安装包", "tauri build 生成 NSIS 安装程序，配置为简体中文、当前用户安装模式和桌面入口。"),
        ("运行诊断", "Tauri 在 LOCALAPPDATA/AstraCoreControl/tauri-startup.log 留下简要启动痕迹；FastAPI 提供 /health 健康检查。"),
    ], [2500, 6860])
    add_heading(doc, "9.1 开发与交付命令", 2)
    add_table(doc, ["用途", "命令"], [
        ("启动后端（开发）", "backend\\.venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 32684"),
        ("启动前端（开发）", "cd frontend；npm start"),
        ("Tauri 开发", "cd frontend；npm run tauri:dev"),
        ("构建 Tauri 安装包", "cd frontend；npm run tauri:build"),
        ("健康检查", "GET http://127.0.0.1:32684/health"),
    ], [2600, 6760])

    add_heading(doc, "10. 依赖、插件与开发工具清单", 1)
    add_table(doc, ["类别", "组件", "说明"], [
        ("语言", "JavaScript、Python、Rust、SQL、PowerShell", "分别承担 UI、API/自动化、Tauri 容器、数据持久化与构建脚本。"),
        ("前端库", "React、Ant Design、Axios、MobX、React Router、Framer Motion", "构成管理台界面、状态、路由、网络请求和交互动效。"),
        ("后端库", "FastAPI、Uvicorn、SQLAlchemy、Pydantic Settings", "构成类型化 API、运行服务、ORM 和配置系统。"),
        ("本地系统库", "pywin32、pywinauto、psutil", "连接 Windows 进程、窗口和资源信息。"),
        ("AI/OCR", "DeepSeek API、Ollama、Tesseract、pytesseract、Pillow/OpenCV", "支持云端/本地对话、图片附件与离线文字识别。"),
        ("网络分析", "Wireshark TShark、Npcap、Colasoft（可选）", "负责网卡发现、抓包、pcapng 解析与外部分析工具联动。"),
        ("桌面封装", "Tauri 2、tauri-plugin-shell、PyInstaller、NSIS", "生成不依赖开发环境的 Windows 安装应用。"),
        ("工程质量", "Git/GitHub、Husky、lint-staged、ESLint、Prettier", "版本管理、提交前检查和代码格式化。"),
    ], [1800, 3500, 4060])

    add_heading(doc, "11. 关键调用链与代码结构", 1)
    add_heading(doc, "11.1 智能对话与自动化调用链", 2)
    add_para(doc, "ChatInterface 收集文本、附件和当前会话状态，经 Axios 调用 /api/v1/chat/completions。后端根据意图判断普通对话或本地自动化：普通对话转至 DeepSeekClient 或 OllamaClient；本地动作转至技能与自动化服务。后者会先检查会话授权、白名单和风险规则，再生成任务计划/执行记录，最后将真实执行结果回传前端并写入 AuditLog。")
    add_heading(doc, "11.2 安全审计调用链", 2)
    add_para(doc, "所有 API 请求经过审计中间件。安全模块在读取系统状态、网络连接或抓包分析结果后，将关键事件写入 SecurityEventRecord 和 AuditLog。前端安全监控页按时间范围请求事件、支持处置状态更新、详情查看、CSV 导出与按范围清理。")
    add_heading(doc, "11.3 核心目录地图", 2)
    add_table(doc, ["目录/文件", "内容"], [
        ("backend/main.py", "FastAPI 入口、主要 API 路由、AI 客户端、OCR、抓包解析、权限与业务编排。"),
        ("backend/services/", "自动化技能、安全沙箱、Windows 自动化、学习、语音等服务。"),
        ("backend/database/data_access.py", "SQLite/SQLAlchemy 数据模型和数据访问方法。"),
        ("frontend/src/components/", "工作台、资源中心、安全、抓包、文件、软件、设置等 React 页面。"),
        ("frontend/src-tauri/", "Rust Tauri 主程序、权限能力、sidecar 与 NSIS 打包配置。"),
        ("frontend/scripts/build-tauri-sidecar.ps1", "将当前 Python 后端生成无控制台单文件 sidecar。"),
        ("frontend/package.json", "前端依赖、开发命令、Electron 兼容构建脚本与 Tauri 构建脚本。"),
    ], [3450, 5910])

    add_heading(doc, "12. 当前成果、边界与后续建议", 1)
    add_heading(doc, "12.1 已形成的能力", 2)
    for text in [
        "形成了“对话—授权—计划—执行—审计”的本地自动化闭环，而不仅是静态 UI。",
        "实现软件扫描、白名单、别名、启动、文件管理、回收站恢复和系统资源查看。",
        "实现跨会话历史、图片附件、离线 OCR、DeepSeek/Ollama 适配和模型状态检查。",
        "实现安全事件、网络连接、TShark 抓包任务、pcapng 历史、原始帧和中文辅助解释。",
        "实现 SQLite 持久化、审计导出、存储治理接口以及 Tauri Windows 桌面化部署。",
    ]:
        add_bullet(doc, text)
    add_heading(doc, "12.2 当前边界", 2)
    for text in [
        "自动化能力仍应坚持白名单和最小授权；模型不能绕过后端权限直接执行系统操作。",
        "GUI 自动化受窗口焦点、分辨率、软件版本和管理员权限影响，需要明确超时、重试和人工确认。",
        "抓包分析依赖 Wireshark/TShark 与 Npcap；加密流量不能合法地直接还原明文内容。",
        "本地 AI 和向量知识库依赖模型下载、硬件资源和后续检索管线，目前以可替换接口和数据实体为基础。",
        "桌面安装包因后端包含 OCR、网络和 AI 依赖而体积较大，后续应通过运行时依赖裁剪、可选组件安装降低体积。",
    ]:
        add_bullet(doc, text)
    add_heading(doc, "12.3 建议的下一阶段", 2)
    add_table(doc, ["优先级", "建议", "预期收益"], [
        ("P0", "固定 Tauri 作为唯一正式桌面交付路线，移除或冻结 Electron 发布通道。", "消除双封装路线造成的安装包混淆和显卡兼容问题。"),
        ("P0", "为抓包与安全事件引入分页、索引、保留期、聚合任务和后台队列。", "降低缓存膨胀和前端卡顿，提升长时间运行稳定性。"),
        ("P1", "建立本地向量知识库：文档分块、嵌入、检索、引用来源和用户可控清理。", "让对话基于本地资料回答，减少虚假或无依据的回答。"),
        ("P1", "完善工作流 DSL：步骤依赖、输入输出、暂停/恢复、审批点和可视化编排。", "将单条指令扩展为可靠可复用的工作流。"),
        ("P1", "落地离线语音模块：唤醒词、Vosk ASR、语音指令确认和静默授权边界。", "增强无障碍与桌面助手体验，同时保持隐私控制。"),
        ("P2", "拆分可选 AI/抓包组件，制作基础版与安全分析扩展包。", "降低安装体积，改善跨电脑部署。"),
    ], [900, 5050, 3410])
    add_para(doc, "结语：本项目已由多功能原型发展为具备本地执行、权限治理、审计留痕、网络分析和桌面交付能力的协同平台。后续工作应优先提升任务编排可靠性、知识库可解释性和长期运行时的数据治理，而不是简单增加无边界的系统控制权限。")

    # The following appendix deliberately uses implementation excerpts only.
    # Credentials, user names, absolute local paths and proprietary payloads are omitted.
    add_heading(doc, "附录 A. 核心功能代码节选与协同说明", 1)
    add_para(doc, "本附录选取当前项目中最能体现系统设计的核心实现片段。代码以实际工程结构为依据，出于报告可读性和安全性仅保留关键逻辑；密钥、用户目录、令牌、完整抓包载荷及与个人环境相关的配置均未写入本文档。每个清单之后均说明其调用关系。")

    add_heading(doc, "A.1 受控应用启动：任务队列、去重与审计", 2)
    add_code_listing(doc, "代码清单 A-1 受控软件启动任务（节选）", "backend/main.py", "把已经通过本地软件索引验证的应用路径转化为可追踪任务；不接受任意 shell 文本。", r'''
async def run_application_launch(self, app_name, app_path):
    # app_path must have been validated by the local software index.
    dedupe_key = f"application_launch:{app_path.casefold()}"
    active_id = self.active_keys.get(dedupe_key)
    if active_id and self.tasks.get(active_id, {}).get("status") in {"queued", "running"}:
        return {"task": self.get_task(active_id), "deduplicated": True}

    task_id = secrets.token_urlsafe(12)
    self.tasks[task_id] = {
        "task_id": task_id, "type": "application_launch",
        "status": "queued", "app_name": app_name, "app_path": app_path,
        "created_at": time.time(), "result": None, "error": None,
    }
    self.active_keys[dedupe_key] = task_id
    asyncio.create_task(self._execute_application_launch(
        task_id, dedupe_key, app_name, app_path
    ))
    return {"task": self.get_task(task_id), "deduplicated": False}''')
    add_para(doc, "协同关系：软件库完成扫描、签名/路径验证和白名单确认；智能工作台或自动化面板只提交已验证的应用标识。后台任务调度器负责去重和状态转换，Windows 自动化服务启动进程，最后由安全沙箱写入启动结果与审计记录。")

    add_code_listing(doc, "代码清单 A-2 启动执行与失败留痕（节选）", "backend/main.py", "在线程中调用 Windows 自动化，并将结果压缩为可安全返回前端的字段。", r'''
async def _execute_application_launch(self, task_id, dedupe_key, app_name, app_path):
    task = self.tasks[task_id]
    task.update({"status": "running", "started_at": time.time()})
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(windows_automation.launch_app, app_path, []),
            timeout=30,
        )
        if result.get("status") != "running":
            raise RuntimeError(result.get("error", "application did not start"))
        task.update({"status": "completed", "finished_at": time.time(),
                     "result": {"process_id": result.get("process_id"), "app_path": app_path}})
        security_sandbox.audit_operation("application_launch", True,
            "application launched through controlled task", {"application_name": app_name})
    except Exception as exc:
        task.update({"status": "failed", "finished_at": time.time(),
                     "error": str(exc)[:300]})
        security_sandbox.audit_operation("application_launch", False,
            "controlled launch failed", {"application_name": app_name})
    finally:
        self.active_keys.pop(dedupe_key, None)''')

    add_heading(doc, "A.2 技能注册表：将自然语言能力限制为可验证动作", 2)
    add_code_listing(doc, "代码清单 A-3 自动化技能声明（节选）", "backend/services/automation_skills.py", "技能元数据只描述能力、输入、权限和验证方式，不包含可执行 shell 脚本。", r'''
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
    AutomationSkill("software.launch", "启动软件", "启动白名单或本次确认的软件",
        "normal", ["application_launch"],
        [{"name": "app_name", "type": "string", "required": True}],
        "process PID or launch result", "workflow"),
    AutomationSkill("file.delete", "删除文件", "删除前必须逐次确认",
        "high", ["file_operations", "confirmation"],
        [{"name": "path", "type": "string", "required": True}],
        "target removed or moved to recycle area", "chat_handler"),
]''')
    add_para(doc, "协同关系：对话层将用户输入解释为技能候选；工作流服务基于技能定义生成可查看的计划；权限服务按 risk 与 permissions 检查当前会话；只有通过确认的步骤才能进入执行器。该结构避免让大模型直接输出并运行任意命令。")

    add_heading(doc, "A.3 审计数据持久化：把事实与模型文本分离", 2)
    add_code_listing(doc, "代码清单 A-4 审计日志写入（节选）", "backend/database/data_access.py", "通过 SQLAlchemy 会话保存操作事实；失败不会影响主业务响应。", r'''
def save_audit_log(self, audit_data: Dict) -> bool:
    try:
        with self.create_session() as session:
            audit_log = AuditLog(
                event_type=audit_data.get("event_type"),
                event_category=audit_data.get("event_category"),
                user_id=audit_data.get("user_id", "default"),
                action=audit_data.get("action"),
                result=audit_data.get("result"),
                risk_level=audit_data.get("risk_level", 1),
                details=audit_data.get("details"),
            )
            session.add(audit_log)
            return True
    except Exception as exc:
        logger.error("save audit log failed: %s", exc)
        return False''')
    add_para(doc, "协同关系：API 中间件、自动化服务、安全策略和抓包分析均调用统一的数据访问层。审计记录保存事件类型、结果、风险级别及技术详情；前端安全监控页面再按时间范围读取、展示、导出或清理。模型回答属于交互记录，不能替代实际执行结果。")

    add_heading(doc, "附录 B. 前端交互、OCR 与桌面端核心代码", 1)
    add_heading(doc, "B.1 聊天界面：会话、附件与权限交互", 2)
    add_code_listing(doc, "代码清单 B-1 聊天组件状态入口（结构节选）", "frontend/src/components/ChatInterface.js", "集中维护消息、会话、输入、附件和授权状态，向后端 REST API 发起受控请求。", r'''
const ChatInterface = ({ isConnected }) => {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState([]);
  const [sessionId, setSessionId] = useState(null);
  const inputRef = useRef(null);

  const appendMessage = (message) =>
    setMessages((previous) => [...previous, message]);

  const focusComposer = () => requestAnimationFrame(() => inputRef.current?.focus());
  // submit handlers upload attachments or request local OCR only after
  // the session bootstrap token and current permissions are available.
};''')
    add_para(doc, "协同关系：ChatInterface 不直接获得操作系统权限。它先通过会话引导获得短期会话状态，再调用聊天、附件、OCR、权限或任务计划接口。图片 Ctrl+V 可作为附件保存在本地；只有用户点击“图片识别”时才触发本地 Tesseract OCR。")

    add_code_listing(doc, "代码清单 B-2 OCR 调用链（伪代码化节选）", "backend/main.py", "先校验会话和附件归属，再执行本地 OCR；不会将原图默认上传给云模型。", r'''
@app.post("/api/v1/chat/ocr")
async def recognize_attachment(request: OCRRequest, session=Depends(require_session)):
    attachment = get_owned_attachment(session.id, request.attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="attachment not found")
    image_path = resolve_local_attachment(attachment)
    text = await asyncio.to_thread(run_tesseract, image_path, request.languages)
    save_interaction(session.id, role="user", content=text, source="local_ocr")
    write_audit(event_type="ocr", result="success", details={"attachment_id": attachment.id})
    return {"text": text, "source": "local_tesseract"}''')

    add_heading(doc, "B.2 Tauri 桌面端：启动 sidecar 而非弹出控制台", 2)
    add_code_listing(doc, "代码清单 B-3 Tauri 启动与退出清理（节选）", "frontend/src-tauri/src/main.rs", "正式版使用 Windows GUI 子系统，并在桌面窗口生命周期内管理 FastAPI sidecar。", r'''
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .manage(BackendSidecar(Mutex::new(None)))
        .setup(|app| {
            log_startup("Tauri window initialized; starting local backend sidecar.");
            match app.shell().sidecar("astracore-backend")
                    .and_then(|command| command.spawn()) {
                Ok(sidecar) => *app.state::<BackendSidecar>()
                    .0.lock().expect("backend state poisoned") = Some(sidecar.1),
                Err(error) => log_startup(&format!("sidecar failed: {error}")),
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("failed to run desktop app");
}''')
    add_para(doc, "协同关系：React 构建结果由 WebView2 显示；Tauri 通过 shell 插件启动 PyInstaller 构建的 FastAPI sidecar；前端仍只访问 localhost API。sidecar 无法启动时桌面壳不应静默退出，而由连接状态与启动日志提供诊断依据。")

    add_heading(doc, "B.3 打包脚本：后端可随安装包交付", 2)
    add_code_listing(doc, "代码清单 B-4 后端 sidecar 构建命令（说明性节选）", "frontend/scripts/build-tauri-sidecar.ps1", "将 Python 后端打成无控制台单文件，并复制至 Tauri externalBin 目录。", r'''
$python = "..\\backend\\.venv\\Scripts\\python.exe"
$entry = "..\\backend\\main.py"
$output = "..\\frontend\\src-tauri\\binaries"

& $python -m PyInstaller --noconfirm --clean --onefile --noconsole `
  --name astracore-backend $entry
Copy-Item "dist\\astracore-backend.exe" $output -Force
# `tauri build` then packages the React build and this external binary together.''')
    add_para(doc, "报告使用说明：本附录可作为论文“系统实现”章节的代码证据，也适合作为项目答辩演示时的实现依据。完整源代码仍应以 Git 仓库当前提交为准，报告中的代码清单不宜单独复制后用于生产环境。")

    doc.save(OUT)
    print(OUT)


if __name__ == "__main__":
    build_report()
