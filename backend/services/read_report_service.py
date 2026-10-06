"""S1-alpha 本地报告能力。文件内容是数据，不是命令、模型指令或授权。

复用预检器的有界读取；不执行源码、不访问模型、不在来源目录写产物。
报告正文、Observation 和 Artifact 交给现有 ToolCall 可删除载荷持久化。
"""
import hashlib
import json
from pathlib import Path

from runtime.execution_policy import ExecutionPolicy, PolicyDenied
from services.pdf_organizer_service import safe_directory
from services.project_inspection_service import ProjectInspectionService

REPORT_TOOLS = frozenset({'project.inspect', 'materials.digest'})


def validate_proposal(store, task_id, proposal, scope):
    """所有报告提议共用边界，真实报告必须绑定本任务已经验证的预演。"""
    from domain.task_kernel import RiskLevel, VerificationVerdict, ToolCallStatus
    payload = proposal.input_payload
    if proposal.tool_version != '1' or proposal.input_schema_version != 1 or proposal.worker_profile != 'filesystem':
        raise ValueError('报告工具版本、Schema 或 Worker 不匹配')
    if payload.get('allow_read') is not True:
        raise ValueError('报告需要明确读取许可')
    root = safe_directory(payload.get('root_path', ''))
    if scope != (f'directory:{root}',):
        raise ValueError('报告必须绑定唯一读取目录')
    allowed = {'root_path', 'allow_read'}
    if not proposal.dry_run:
        allowed |= {'preflight_tool_call_id', 'preflight_manifest_hash'}
        if proposal.risk_level is not RiskLevel.HIGH:
            raise ValueError('报告生成必须经精确审批，不能自行降低风险')
        from infrastructure.verification_store import VerificationStore
        preflight = store.get_tool_call(payload.get('preflight_tool_call_id', ''))
        verification = VerificationStore(store).get_for_tool_call(preflight.tool_call_id)
        output = store.read_payload(preflight.output_payload_ref or '')
        if (preflight.task_id != task_id or preflight.tool_id != proposal.tool_id
                or not preflight.dry_run or preflight.status is not ToolCallStatus.SUCCEEDED
                or preflight.resource_scope != scope or verification is None
                or verification.verdict is not VerificationVerdict.PASSED
                or output.status != 'available' or output.content is None):
            raise ValueError('报告没有本任务可复核的成功预演')
        if json.loads(output.content)['source_manifest_hash'] != payload.get('preflight_manifest_hash'):
            raise ValueError('来源清单与预演不一致')
    if set(payload) != allowed:
        raise ValueError('报告输入含未支持字段或缺少必需字段')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


class ReportReader(ProjectInspectionService):
    def __init__(self):
        # 正文只在有界读取的生命周期内保存；持久化时只保留选中的片段。
        self.code_texts = {}

    def decode_source(self, path, raw):
        if path.suffix.lower() in {'.pdf', '.docx'}:
            from services.document_text_service import extract_document
            return extract_document(path.suffix.lower(), raw)
        return super().decode_source(path, raw)

    def enrich_source(self, item, text):
        self.code_texts[item['path']] = text
        # 使用短摘录控制队列 256 KiB 输出上限；不把摘录冒充完整语义摘要。
        item['excerpt'] = text[:400]
        item['excerpt_truncated'] = len(text) > 400
        if 'manifest_excerpt' in item:
            item['manifest_excerpt'] = item['manifest_excerpt'][:600]
        if 'declared_scripts' in item:
            item['declared_scripts'] = {
                str(k)[:80]: str(v)[:200]
                for k, v in list(item['declared_scripts'].items())[:8]
            } if isinstance(item['declared_scripts'], dict) else {}


def read_sources(tool_id, payload, scope):
    """每次读取重新校验用户许可与唯一根目录，Worker 不信任客户端范围。"""
    if tool_id not in REPORT_TOOLS or payload.get('allow_read') is not True:
        raise PolicyDenied('请明确允许读取所选目录')
    root = safe_directory(payload.get('root_path', ''))
    if tuple(scope) != (f'directory:{root}',):
        raise PolicyDenied('读取范围与授权目录不一致')
    reader = ReportReader()
    if tool_id == 'materials.digest':
        reader.TEXT_SUFFIXES = {'.txt', '.md', '.pdf', '.docx'}
    # 扫描条目与正文同时有上限；子进程超时由既有 Worker 租约处理。
    policy = ExecutionPolicy(root, (root,), max_entries=64, max_total_bytes=512 * 1024)
    result = reader.inspect(str(root), allow_read=True, policy=policy)
    if tool_id == 'project.inspect':
        # 模型上下文独立于 UI 的 400 字符预览。总预算限制队列载荷，不能全文外发。
        remaining = 16000
        ranked = sorted(result['sources'], key=lambda s: (
            0 if Path(s['path']).name in reader.MANIFEST_NAMES else
            1 if s['entry_candidate'] else 3 if s['path'].lower().endswith('.md') else 2,
            s['path']))
        for source in ranked:
            text = reader.code_texts[source['path']]
            chunk = text[:min(4000, remaining)]
            # 不保留半行，确保显示的行号确实对应发送的完整代码行。
            if len(chunk) < len(text):
                chunk = chunk.rsplit('\n', 1)[0] + '\n' if '\n' in chunk else ''
            if not chunk:
                continue
            source['code_context'] = chunk
            source['context_start_line'] = 1
            source['context_end_line'] = len(chunk.splitlines())
            source['context_truncated'] = len(chunk) < len(text)
            remaining -= len(chunk)
    # 仅保留该报告实际使用的有界来源。未支持格式不会假装已经读取。
    return {'root_path': str(root), 'sources': result['sources'], 'omitted': result['omitted'],
            'status': result['status'], 'bytes_read': result['bytes_read']}


def render_report(tool_id, snapshot):
    """确定性生成带逐文件定位的报告；不推断实际运行通过或用户语义目标达成。"""
    materials = tool_id == 'materials.digest'
    lines = ['# ' + ('资料汇总（本地摘录版）' if materials else '项目只读分析报告'), '',
             '验证范围：来源快照、摘录与报告完整性；不验证业务语义或程序能否运行。',
             '本机处理，不调用外部模型，不执行项目脚本。', '',
             '范围：最多 64 个目录条目、五层子目录、512 KiB UTF-8 文本；排除隐藏/凭据/依赖/构建/data/logs。',
             '支持格式：' + ('TXT、Markdown、文本 PDF、DOCX；不做 OCR，不读取旧 DOC。' if materials else '常见源码和文本依赖声明。'),
             f"结果：{snapshot['status']}；已读取 {len(snapshot['sources'])} 个文件。", '']
    if not snapshot['sources']:
        lines += ['未找到支持的可读资料，请检查目录和文件格式；本报告没有内容分析结论。', '']
    if not materials:
        entries = [s['path'] for s in snapshot['sources'] if s['entry_candidate']]
        manifests = [s['path'] for s in snapshot['sources'] if Path(s['path']).name in ProjectInspectionService.MANIFEST_NAMES]
        scripts = [s for s in snapshot['sources'] if s.get('declared_scripts')]
        lines += ['## 启动准备检查',
                  '入口候选：' + ('、'.join(entries) or '未找到常见入口；可能使用自定义布局，需要补充启动说明。'),
                  '依赖声明：' + ('、'.join(manifests) or '未找到支持的依赖清单，无法确定安装步骤。'),
                  '启动脚本：' + ('见下列来源中的声明，执行前仍需核对环境。' if scripts else '未找到 package.json 脚本声明；不能由文件名推断可靠启动命令。'),
                  '尚未验证：解释器/Node 版本、依赖安装、端口占用、配置项、测试与构建。', '']
    for source in snapshot['sources']:
        lines += [f"## {source['path']}", f"SHA256：{source['sha256']}",
                  f"字节：{source['bytes']}；行数：{source['lines']}"]
        if not materials:
            if source['entry_candidate']:
                lines.append('入口候选（仅按文件名识别，未运行验证）')
            if Path(source['path']).name in ProjectInspectionService.MANIFEST_NAMES:
                lines.append('依赖/构建声明（以下为原文摘录，不证明依赖已安装）')
            for name, command in source.get('declared_scripts', {}).items():
                lines.append(f'声明的启动/构建脚本 {name}：{command}（未执行）')
        lines += ['正文摘录（来源第 1 行起，最多 400 字符）：', source['excerpt'],
                  '（摘录已截断）' if source['excerpt_truncated'] else '', '']
    lines += ['## 未读取项', *[f"- {x['path']}：{x['reason']}" for x in snapshot['omitted']]]
    return '\n'.join(lines)


def build_output(tool_id, snapshot, dry_run):
    """预演保存来源清单和有界摘录；执行产物有稳定哈希，不创建外部文件。"""
    manifest = [{k: source[k] for k in ('path', 'sha256', 'bytes')} for source in snapshot['sources']]
    output = {**snapshot, 'schema_version': 1, 'tool_id': tool_id, 'dry_run': dry_run,
              'source_manifest': manifest, 'source_manifest_hash': hashlib.sha256(canonical(manifest)).hexdigest(),
              'network_used': False, 'executed_repository_code': False,
              'observation': {'schema_version': 1, 'kind': 'local.read',
                              'source_count': len(manifest), 'status': snapshot['status']}}
    if not dry_run:
        markdown = render_report(tool_id, snapshot)
        digest = hashlib.sha256(markdown.encode('utf-8')).hexdigest()
        output['artifact'] = {'schema_version': 1, 'artifact_id': f'sha256:{digest}',
                              'media_type': 'text/markdown', 'sha256': digest,
                              'content': markdown, 'source_manifest_hash': output['source_manifest_hash']}
    return output
