from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "星枢智控_可信多模态Agent平台_架构设计与演进规划.md"
OUTPUT = ROOT / "星枢智控_可信多模态Agent平台_架构设计与演进规划.docx"
ASSETS = ROOT / "target_architecture_assets"

NAVY = "0B2545"
BLUE = "2E74B5"
DARK_BLUE = "1F4D78"
MUTED = "667085"
LIGHT = "F2F4F7"
BLUE_GRAY = "E8EEF5"
CALLOUT = "F4F6F9"
WHITE = "FFFFFF"
BORDER = "CCD5E0"
ACCENT = "2F80ED"
GOLD = "B7791F"
GREEN = "217A5B"
RED = "9B1C1C"


def rgb(hex_color: str) -> RGBColor:
    return RGBColor.from_string(hex_color)


def pc(hex_color: str) -> str:
    return hex_color if hex_color.startswith("#") else f"#{hex_color}"


def set_run_font(run, name="Microsoft YaHei", size=None, color=None, bold=None, italic=None):
    run.font.name = name
    run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:ascii"), name)
    run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:hAnsi"), name)
    run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), name)
    if size is not None:
        run.font.size = Pt(size)
    if color is not None:
        run.font.color.rgb = rgb(color)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(cell, top=80, start=120, bottom=80, end=120):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for edge, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{edge}"))
        if node is None:
            node = OxmlElement(f"w:{edge}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def set_row_cant_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    tr_pr.append(cant_split)


def new_restart_numbering(doc):
    numbering = doc.part.numbering_part.element
    style_num_id = int(doc.styles["List Number"]._element.pPr.numPr.numId.val)
    abstract_id = None
    for node in numbering.findall(qn("w:num")):
        if int(node.get(qn("w:numId"))) == style_num_id:
            abstract_id = int(node.find(qn("w:abstractNumId")).get(qn("w:val")))
            break
    if abstract_id is None:
        raise RuntimeError("List Number abstract numbering definition not found")
    existing = [int(node.get(qn("w:numId"))) for node in numbering.findall(qn("w:num"))]
    num_id = max(existing, default=0) + 1
    num = OxmlElement("w:num")
    num.set(qn("w:numId"), str(num_id))
    abstract = OxmlElement("w:abstractNumId")
    abstract.set(qn("w:val"), str(abstract_id))
    num.append(abstract)
    override = OxmlElement("w:lvlOverride")
    override.set(qn("w:ilvl"), "0")
    start = OxmlElement("w:startOverride")
    start.set(qn("w:val"), "1")
    override.append(start)
    num.append(override)
    numbering.append(num)
    return num_id


def apply_numbering(paragraph, num_id):
    p_pr = paragraph._p.get_or_add_pPr()
    num_pr = p_pr.get_or_add_numPr()
    ilvl = num_pr.get_or_add_ilvl()
    ilvl.val = 0
    num = num_pr.get_or_add_numId()
    num.val = num_id


def set_table_geometry(table, widths_dxa, indent=120):
    total = sum(widths_dxa)
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    tbl_pr = table._tbl.tblPr
    tbl_w = tbl_pr.first_child_found_in("w:tblW")
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(total))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_ind = tbl_pr.first_child_found_in("w:tblInd")
    if tbl_ind is None:
        tbl_ind = OxmlElement("w:tblInd")
        tbl_pr.append(tbl_ind)
    tbl_ind.set(qn("w:w"), str(indent))
    tbl_ind.set(qn("w:type"), "dxa")
    layout = tbl_pr.first_child_found_in("w:tblLayout")
    if layout is None:
        layout = OxmlElement("w:tblLayout")
        tbl_pr.append(layout)
    layout.set(qn("w:type"), "fixed")
    grid = table._tbl.tblGrid
    for child in list(grid):
        grid.remove(child)
    for width in widths_dxa:
        grid_col = OxmlElement("w:gridCol")
        grid_col.set(qn("w:w"), str(width))
        grid.append(grid_col)
    for row in table.rows:
        set_row_cant_split(row)
        for index, cell in enumerate(row.cells):
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_w = tc_pr.first_child_found_in("w:tcW")
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                tc_pr.append(tc_w)
            tc_w.set(qn("w:w"), str(widths_dxa[index]))
            tc_w.set(qn("w:type"), "dxa")
            set_cell_margins(cell)


def set_paragraph_border_bottom(paragraph, color=ACCENT, size=14, space=8):
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = p_pr.find(qn("w:pBdr"))
    if p_bdr is None:
        p_bdr = OxmlElement("w:pBdr")
        p_pr.append(p_bdr)
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), str(space))
    bottom.set(qn("w:color"), color)
    p_bdr.append(bottom)


def set_cell_border(cell, color=BORDER, size=6):
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "start", "bottom", "end", "insideH", "insideV"):
        tag = borders.find(qn(f"w:{edge}"))
        if tag is None:
            tag = OxmlElement(f"w:{edge}")
            borders.append(tag)
        tag.set(qn("w:val"), "single")
        tag.set(qn("w:sz"), str(size))
        tag.set(qn("w:color"), color)


def page_number_field(paragraph):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("第 ")
    set_run_font(run, size=9, color=MUTED)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.extend([fld_begin, instr, fld_end])
    tail = paragraph.add_run(" 页")
    set_run_font(tail, size=9, color=MUTED)


def apply_styles(doc):
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.right_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)

    normal = doc.styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(11)
    normal.font.color.rgb = rgb("20242A")
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.10

    title = doc.styles["Title"]
    title.font.name = "Microsoft YaHei"
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    title.font.size = Pt(28)
    title.font.bold = True
    title.font.color.rgb = rgb(NAVY)
    title.paragraph_format.space_after = Pt(8)

    subtitle = doc.styles["Subtitle"]
    subtitle.font.name = "Microsoft YaHei"
    subtitle._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    subtitle.font.size = Pt(14)
    subtitle.font.color.rgb = rgb(MUTED)
    subtitle.paragraph_format.space_after = Pt(16)

    heading_tokens = {
        "Heading 1": (16, BLUE, 16, 8),
        "Heading 2": (13, BLUE, 12, 6),
        "Heading 3": (12, DARK_BLUE, 8, 4),
    }
    for name, (size, color, before, after) in heading_tokens.items():
        style = doc.styles[name]
        style.font.name = "Microsoft YaHei"
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = rgb(color)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    for list_name in ("List Bullet", "List Number"):
        style = doc.styles[list_name]
        style.font.name = "Microsoft YaHei"
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(11)
        style.paragraph_format.left_indent = Inches(0.5)
        style.paragraph_format.first_line_indent = Inches(-0.25)
        style.paragraph_format.space_after = Pt(8)
        style.paragraph_format.line_spacing = 1.167


def setup_header_footer(doc):
    section = doc.sections[0]
    header = section.header
    p = header.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run("星枢智控 | 可信多模态 Agent 平台")
    set_run_font(r, size=8.5, color=MUTED, bold=True)
    footer = section.footer
    page_number_field(footer.paragraphs[0])


def add_cover(doc):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(24)
    p.paragraph_format.space_after = Pt(8)
    r = p.add_run("目标架构基线 · v1.0")
    set_run_font(r, size=10, color=ACCENT, bold=True)

    p = doc.add_paragraph(style="Title")
    p.add_run("星枢智控")
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(8)
    r = p.add_run("可信多模态 Agent 平台架构设计与演进规划")
    set_run_font(r, size=20, color=DARK_BLUE, bold=True)

    p = doc.add_paragraph(style="Subtitle")
    p.add_run("从 Windows 本地智能助手演进为可控、可证、可恢复的 Agent Runtime")

    rows = [
        ("项目", "超控项目（Chao-Kong / Astra）"),
        ("文档性质", "产品与技术目标架构 / 迁移实施基线"),
        ("面向读者", "产品、架构、开发、安全、测试与项目管理团队"),
        ("基线日期", "2026-08-29"),
        ("状态", "建议评审后作为 v2 架构主文档"),
    ]
    for label, value in rows:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)
        r = p.add_run(f"{label}：")
        set_run_font(r, size=10.5, color=NAVY, bold=True)
        r = p.add_run(value)
        set_run_font(r, size=10.5, color="303640")

    rule = doc.add_paragraph()
    rule.paragraph_format.space_before = Pt(14)
    rule.paragraph_format.space_after = Pt(16)
    set_paragraph_border_bottom(rule)

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(20)
    p.paragraph_format.space_after = Pt(8)
    r = p.add_run("核心判断")
    set_run_font(r, size=11, color=GOLD, bold=True)
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.25)
    p.paragraph_format.right_indent = Inches(0.25)
    p.paragraph_format.space_after = Pt(10)
    p.paragraph_format.line_spacing = 1.25
    r = p.add_run("当前瓶颈不是没有自己的大模型，而是缺少稳定的任务、上下文、记忆、权限、工具、验证与恢复控制面。模型应当可替换，可信执行闭环才是平台护城河。")
    set_run_font(r, size=12, color=NAVY, bold=True)

    doc.add_page_break()


def add_toc(doc, headings):
    p = doc.add_paragraph("目录", style="Heading 1")
    p.paragraph_format.space_before = Pt(0)
    for level, text in headings:
        if level > 2:
            continue
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Inches(0.0 if level == 1 else 0.25)
        p.paragraph_format.space_after = Pt(3)
        r = p.add_run(text)
        set_run_font(r, size=10.5 if level == 1 else 9.5, color=NAVY if level == 1 else MUTED, bold=(level == 1))
    doc.add_page_break()


def font(size, bold=False):
    path = r"C:\Windows\Fonts\msyh.ttc"
    return ImageFont.truetype(path, size=size, index=0)


def rounded_box(draw, box, title, lines, fill, outline, title_color=NAVY):
    draw.rounded_rectangle(box, radius=18, fill=pc(fill), outline=pc(outline), width=3)
    x1, y1, x2, y2 = box
    draw.text((x1 + 22, y1 + 16), title, font=font(32, True), fill=pc(title_color))
    y = y1 + 62
    for line in lines:
        draw.text((x1 + 24, y), line, font=font(23), fill=pc("27364A"))
        y += 34


def architecture_figure(path):
    im = Image.new("RGB", (1600, 980), pc("F7F9FC"))
    d = ImageDraw.Draw(im)
    d.text((55, 30), "星枢智控目标架构：推理与可信执行分离", font=font(42, True), fill=pc(NAVY))
    layers = [
        ("体验层", ["对话工作台 · 任务中心 · 任务锚点", "审批 · 证据 · 记忆/隐私 · 插件/设备"], "E8F1FB", "7AB3E3"),
        ("Agent 控制面", ["Task State Machine · Orchestrator · Planner", "Context Compiler · Model Router · Scheduler/Recovery"], "EAF7F2", "6EB798"),
        ("可信控制面", ["Policy Engine · Risk Classifier · Capability Grant", "Approval Service · Secrets Vault · Injection Defense"], "FFF4DE", "D6A84B"),
        ("执行与感知面", ["Tool Registry · Isolated Workers · Verifier · Rollback", "Observation Bus · Device Registry · Safety Gateway"], "F2ECFA", "9A75C4"),
        ("数据与可观测面", ["Event Store · Memory Ledger · Artifact/Evidence", "Audit · Trace · Metrics · Retention"], "EEF1F5", "8895A7"),
    ]
    y = 105
    for title, lines, fill, outline in layers:
        rounded_box(d, (75, y, 1525, y + 142), title, lines, fill, outline)
        if y < 720:
            d.polygon([(795, y + 150), (805, y + 166), (815, y + 150)], fill=pc(outline))
        y += 168
    im.save(path, quality=95)


def memory_figure(path):
    im = Image.new("RGB", (1600, 720), pc("F8FAFC"))
    d = ImageDraw.Draw(im)
    d.text((55, 30), "Context Compiler：从事实到最小必要上下文", font=font(42, True), fill=pc(NAVY))
    items = [
        ("事件事实源", "原始对话、工具、审批\n状态变化、证据", "E8F1FB", "6A9DD1"),
        ("结构化治理", "Task State + TaskContract\nMemory Ledger + Knowledge", "EAF7F2", "5FA98B"),
        ("检索与冲突", "作用域过滤、FTS/向量\n新鲜度、置信度、来源", "FFF4DE", "C99839"),
        ("上下文编译", "安全规则、目标、实体焦点\n环境观察、工具、Token 预算", "F2ECFA", "8C6AB0"),
        ("模型推理", "可追溯输入包\n输出 TaskFrame / ToolCall", "EEF1F5", "7D8A9A"),
    ]
    x = 55
    for i, (title, body, fill, outline) in enumerate(items):
        box = (x, 170, x + 270, 515)
        d.rounded_rectangle(box, radius=18, fill=pc(fill), outline=pc(outline), width=3)
        d.text((x + 20, 195), title, font=font(30, True), fill=pc(NAVY))
        y = 260
        for line in body.split("\n"):
            d.text((x + 18, y), line, font=font(22), fill=pc("2B3D52"))
            y += 48
        if i < len(items) - 1:
            d.line((x + 275, 343, x + 300, 343), fill=pc(ACCENT), width=5)
            d.polygon([(x + 300, 333), (x + 318, 343), (x + 300, 353)], fill=pc(ACCENT))
        x += 305
    d.text((55, 600), "关键约束：原始事件不丢失；摘要可回溯；锚点不授予权限；外部内容默认不可信。", font=font(26, True), fill=pc(RED))
    im.save(path, quality=95)


def roadmap_figure(path):
    im = Image.new("RGB", (1600, 570), pc("F8FAFC"))
    d = ImageDraw.Draw(im)
    d.text((55, 28), "演进路线：先建立可信闭环，再扩展感知与具身", font=font(42, True), fill=pc(NAVY))
    phases = [
        ("0-1", "基线治理\n模块化单体", "DCEBFA"),
        ("2-3", "事件存储\nAgent Core", "DFF2E9"),
        ("4-6", "插件协议\n安全·验证·回滚", "FFF0CF"),
        ("7", "记忆账本\n任务锚点治理", "EEE5F7"),
        ("8-9", "多模态感知\n设备安全接口", "E7EAEE"),
    ]
    x = 65
    for idx, (num, label, fill) in enumerate(phases):
        d.rounded_rectangle((x, 170, x + 270, 420), radius=20, fill=pc(fill), outline=pc("8CA0B5"), width=3)
        d.text((x + 22, 192), f"阶段 {num}", font=font(31, True), fill=pc(ACCENT))
        y = 260
        for line in label.split("\n"):
            d.text((x + 25, y), line, font=font(27, True), fill=pc(NAVY))
            y += 52
        if idx < 4:
            d.line((x + 275, 295, x + 310, 295), fill=pc(ACCENT), width=6)
            d.polygon([(x + 310, 283), (x + 330, 295), (x + 310, 307)], fill=pc(ACCENT))
        x += 310
    d.text((65, 480), "每一阶段都有退出条件；未通过安全与评测门，不扩大工具、感知或物理执行范围。", font=font(27, True), fill=pc(RED))
    im.save(path, quality=95)


def create_figures():
    ASSETS.mkdir(exist_ok=True)
    paths = {
        "target_architecture": ASSETS / "target_architecture.png",
        "memory_context": ASSETS / "memory_context.png",
        "migration_roadmap": ASSETS / "migration_roadmap.png",
    }
    architecture_figure(paths["target_architecture"])
    memory_figure(paths["memory_context"])
    roadmap_figure(paths["migration_roadmap"])
    return paths


def clean_inline(text):
    return text.replace("**", "").replace("`", "")


def add_rich_paragraph(doc, text, style=None):
    p = doc.add_paragraph(style=style)
    parts = re.split(r"(\*\*.*?\*\*|`.*?`)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            r = p.add_run(part[2:-2])
            set_run_font(r, bold=True, color=NAVY)
        elif part.startswith("`") and part.endswith("`"):
            r = p.add_run(part[1:-1])
            set_run_font(r, name="Consolas", size=9.5, color=DARK_BLUE)
        else:
            r = p.add_run(part)
            set_run_font(r)
    return p


def add_callout(doc, text):
    table = doc.add_table(rows=1, cols=1)
    set_table_geometry(table, [9360])
    cell = table.cell(0, 0)
    set_cell_shading(cell, CALLOUT)
    set_cell_border(cell, color="D9E1EA", size=5)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(clean_inline(text))
    set_run_font(r, size=10.5, color=NAVY, bold=True)
    after = doc.add_paragraph()
    after.paragraph_format.space_after = Pt(2)


def add_code_block(doc, lines):
    table = doc.add_table(rows=1, cols=1)
    set_table_geometry(table, [9360])
    cell = table.cell(0, 0)
    set_cell_shading(cell, "F6F8FA")
    set_cell_border(cell, color="D0D7DE", size=5)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.0
    r = p.add_run("\n".join(lines))
    set_run_font(r, name="Consolas", size=8.5, color="24292F")
    doc.add_paragraph().paragraph_format.space_after = Pt(2)


def table_widths(headers):
    n = len(headers)
    joined = " ".join(headers)
    if n == 2:
        return [2700, 6660]
    if n == 3:
        return [1700, 3100, 4560]
    if n == 4:
        return [1100, 2300, 2960, 3000]
    if n == 5:
        return [1050, 1800, 2050, 2050, 2410]
    return [9360 // n] * (n - 1) + [9360 - (9360 // n) * (n - 1)]


def add_markdown_table(doc, rows):
    headers = [clean_inline(x.strip()) for x in rows[0]]
    body = rows[2:]
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    widths = table_widths(headers)
    for j, header in enumerate(headers):
        cell = table.rows[0].cells[j]
        set_cell_shading(cell, LIGHT)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(header)
        set_run_font(r, size=9, color=NAVY, bold=True)
    set_repeat_table_header(table.rows[0])
    for source_row in body:
        row = table.add_row()
        for j, value in enumerate(source_row):
            cell = row.cells[j]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT if len(clean_inline(value)) > 10 else WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.05
            r = p.add_run(clean_inline(value.strip()).replace("<br>", "\n"))
            set_run_font(r, size=8.5, color="303640")
    set_table_geometry(table, widths)
    for row in table.rows:
        for cell in row.cells:
            set_cell_border(cell)
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(2)


def parse_headings(lines):
    result = []
    for line in lines:
        match = re.match(r"^(#{2,3})\s+(.+)$", line)
        if match:
            result.append((len(match.group(1)) - 1, clean_inline(match.group(2))))
    return result


def add_figure(doc, path, caption):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    r = p.add_run()
    shape = r.add_picture(str(path), width=Inches(6.35))
    # Keep the architecture figures meaningful for screen readers without
    # changing their visible layout in Word.
    shape._inline.docPr.set("title", caption)
    shape._inline.docPr.set("descr", caption)
    c = doc.add_paragraph()
    c.alignment = WD_ALIGN_PARAGRAPH.CENTER
    c.paragraph_format.space_before = Pt(4)
    c.paragraph_format.space_after = Pt(8)
    r = c.add_run(caption)
    set_run_font(r, size=9, color=MUTED, italic=True)


def build():
    text = SOURCE.read_text(encoding="utf-8")
    lines = text.splitlines()
    figures = create_figures()
    doc = Document()
    apply_styles(doc)
    setup_header_footer(doc)
    add_cover(doc)
    add_toc(doc, parse_headings(lines))

    page_break_sections = {
        "0. 执行摘要", "3. 与 OpenClaw、Codex、DeepSeek Harness 的差异",
        "5. 总体目标架构",
        "10. 模型层与自研模型策略", "12. 安全、权限与隔离",
        "14. 多模态与具身能力的提前布局", "17. 前端信息架构",
        "19. 分阶段迁移路线图", "附录 A：首批架构文档清单",
    }
    captions = {
        "target_architecture": "图 1  目标总体架构：Agent 控制面与可信执行面分离",
        "memory_context": "图 2  上下文编译与记忆治理链路",
        "migration_roadmap": "图 3  分阶段演进路线与安全扩张顺序",
    }

    i = 0
    in_code = False
    code_lines = []
    first_h2 = True
    current_num_id = None
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("# ") or line.startswith("> 文档状态") or line.startswith("> 适用项目") or line.startswith("> 面向读者") or line.startswith("> 基线日期"):
            i += 1
            continue
        if line.startswith("```"):
            current_num_id = None
            if in_code:
                add_code_block(doc, code_lines)
                code_lines = []
                in_code = False
            else:
                in_code = True
            i += 1
            continue
        if in_code:
            code_lines.append(line)
            i += 1
            continue
        fig = re.match(r"^\[\[FIGURE:(.+)\]\]$", line)
        if fig:
            current_num_id = None
            key = fig.group(1)
            add_figure(doc, figures[key], captions[key])
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1]):
            current_num_id = None
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([x.strip() for x in lines[i].strip().strip("|").split("|")])
                i += 1
            add_markdown_table(doc, rows)
            continue
        heading = re.match(r"^(#{2,4})\s+(.+)$", line)
        if heading:
            current_num_id = None
            level = len(heading.group(1)) - 1
            text_value = clean_inline(heading.group(2))
            if level == 1 and text_value in page_break_sections and not first_h2:
                doc.add_page_break()
            first_h2 = False
            doc.add_paragraph(text_value, style=f"Heading {level}")
            i += 1
            continue
        if line.startswith("> "):
            current_num_id = None
            add_callout(doc, line[2:])
            i += 1
            continue
        if re.match(r"^\d+\.\s+", line):
            text_value = re.sub(r"^\d+\.\s+", "", line)
            if current_num_id is None:
                current_num_id = new_restart_numbering(doc)
            p = add_rich_paragraph(doc, text_value, style="List Number")
            apply_numbering(p, current_num_id)
            p.paragraph_format.left_indent = Inches(0.5)
            p.paragraph_format.first_line_indent = Inches(-0.25)
            i += 1
            continue
        if line.startswith("- "):
            current_num_id = None
            p = add_rich_paragraph(doc, line[2:], style="List Bullet")
            p.paragraph_format.left_indent = Inches(0.5)
            p.paragraph_format.first_line_indent = Inches(-0.25)
            i += 1
            continue
        if line == "---":
            current_num_id = None
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(8)
            set_paragraph_border_bottom(p, color="D7DEE8", size=6, space=2)
            i += 1
            continue
        if not line.strip():
            i += 1
            continue
        current_num_id = None
        add_rich_paragraph(doc, line)
        i += 1

    doc.core_properties.title = "星枢智控：可信多模态 Agent 平台架构设计与演进规划"
    doc.core_properties.subject = "超控项目目标架构、任务锚点、记忆、安全、多模态和迁移路线"
    doc.core_properties.author = "星枢智控项目组"
    doc.core_properties.keywords = "Agent, Windows, 本地优先, 任务锚点, 记忆, 安全, 多模态"
    doc.save(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    build()
