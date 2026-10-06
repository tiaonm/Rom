"""独立重读来源并重建报告；不把 Worker 的 success 字段当成验证结论。"""
from domain.task_kernel import VerificationVerdict
from services.read_report_service import read_sources, build_output


class ReadReportVerifier:
    tool_version = '1'

    def __init__(self, tool_id):
        self.tool_id = tool_id

    def verify(self, request):
        from runtime.verifiers import VerificationDecision
        checks = {'input_schema': request.input_payload.get('allow_read') is True}
        try:
            snapshot = read_sources(self.tool_id, request.input_payload, request.resource_scope)
            expected = build_output(self.tool_id, snapshot, request.dry_run)
            checks['source_and_artifact_match'] = expected == request.output_payload
            checks['approved_snapshot_matches'] = request.dry_run or expected['source_manifest_hash'] == request.input_payload.get('preflight_manifest_hash')
        except (OSError, ValueError, PermissionError):
            checks['source_and_artifact_match'] = False
        failed = tuple(key.upper() for key, value in checks.items() if not value)
        verdict = VerificationVerdict.FAILED if failed else VerificationVerdict.PASSED
        return VerificationDecision(
            verifier_id=f'{self.tool_id}.source-verifier', verifier_version='1', criteria_version=1,
            verdict=verdict, observations=tuple(f'{k}:{v}' for k, v in checks.items()),
            failure_codes=failed, evidence_package={
                'schema_version': 1, 'task_id': request.task_id, 'tool_call_id': request.tool_call_id,
                'checks': checks, 'verdict': verdict.value, 'parameter_hash': request.parameter_hash,
                'output_payload_hash': request.output_payload_hash,
                'scope': '来源与报告完整性，不含语义正确性或程序运行验证'})
