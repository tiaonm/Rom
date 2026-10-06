"""固定的只读报告适配器；不接收任意命令或任意写入路径。"""
from runtime.execution_policy import PolicyDenied
from services.read_report_service import build_output, read_sources, canonical


class ReadReportAdapter:
    tool_version = '1'

    def __init__(self, tool_id):
        self.tool_id = tool_id

    def execute(self, request):
        from runtime.tool_adapters import ToolExecutionResult
        try:
            if request.input_schema_version != 1:
                raise PolicyDenied('不支持的报告输入版本')
            snapshot = read_sources(self.tool_id, request.input_payload, request.resource_scope)
            output = build_output(self.tool_id, snapshot, request.dry_run)
            if not request.dry_run and output['source_manifest_hash'] != request.input_payload.get('preflight_manifest_hash'):
                return ToolExecutionResult(False, {'reason': '来源与已审批预演不同，请创建新任务'}, 'NO_RETRY_SOURCE_CHANGED')
            # 输出含来源和报告两个文本视图，按实际 UTF-8 字节检查而非字符数估计。
            if len(canonical(output)) > 256 * 1024:
                return ToolExecutionResult(False, {'reason': '报告超过载荷预算，请缩小资料范围'}, 'NO_RETRY_OUTPUT_LIMIT')
            return ToolExecutionResult(True, output)
        except PolicyDenied as exc:
            return ToolExecutionResult(False, {'reason': str(exc)}, 'POLICY_DENIED')
        except (OSError, ValueError) as exc:
            return ToolExecutionResult(False, {'reason': type(exc).__name__}, 'NO_RETRY_READ_FAILED')
