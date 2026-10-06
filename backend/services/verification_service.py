"""独立 Verifier 的应用服务。

调用方只能请求“开始验证”，不能提交 verdict、observations 或 evidence。
验证输入完全来自服务端保存的 ToolCall 与 Worker 输出载荷。
"""

from __future__ import annotations

import hashlib
import json

from domain.task_kernel import ToolCallStatus, VerificationResult, new_uuid7, utc_now
from infrastructure.task_event_store import TaskEventStore, TaskStoreError
from infrastructure.verification_store import VerificationCommit, VerificationStore
from infrastructure.file_operation_journal_store import FileOperationJournalStore
from infrastructure.process_launch_journal_store import ProcessLaunchJournalStore
from runtime.verifiers import (
    VerificationRequest,
    VerifierRegistry,
    canonical_payload,
    payload_hash,
)


class VerificationService:
    """装配可信载荷、运行确定性规则并原子提交结果。"""

    def __init__(
        self,
        task_store: TaskEventStore,
        verification_store: VerificationStore,
        file_journal_store: FileOperationJournalStore | None = None,
        process_journal_store: ProcessLaunchJournalStore | None = None,
        registry: VerifierRegistry | None = None,
    ) -> None:
        self.task_store = task_store
        self.store = verification_store
        self.registry = registry or VerifierRegistry()
        self.file_journal_store = file_journal_store
        self.process_journal_store = process_journal_store

    def verify_tool_call(
        self, tool_call_id: str, *, correlation_id: str, finalize_task: bool = True
    ) -> VerificationCommit:
        """验证已完成工具调用；重复请求返回首次不可变结果。"""

        existing = self.store.get_for_tool_call(tool_call_id)
        if existing is not None:
            # persist 会在同一逻辑入口恢复关联投影与原事件，保持接口幂等。
            evidence = self.task_store.read_payload(existing.evidence_refs[0])
            return self.store.persist(
                existing, evidence.content or b"", correlation_id=correlation_id,
                finalize_task=finalize_task,
            )

        tool = self.task_store.get_tool_call(tool_call_id)
        if tool.status is not ToolCallStatus.SUCCEEDED or not tool.output_payload_ref:
            raise ValueError("ToolCall 尚未完成，不能验证")
        input_record = self.task_store.read_payload(tool.input_payload_ref)
        output_record = self.task_store.read_payload(tool.output_payload_ref)
        if input_record.status != "available" or input_record.content is None:
            raise TaskStoreError("工具输入载荷不可用于验证")
        if output_record.status != "available" or output_record.content is None:
            raise TaskStoreError("Worker 输出载荷不可用于验证")
        if hashlib.sha256(input_record.content).hexdigest() != tool.parameter_hash:
            raise TaskStoreError("工具输入哈希不匹配")
        if hashlib.sha256(output_record.content).hexdigest() != output_record.payload_hash:
            raise TaskStoreError("Worker 输出哈希不匹配")
        try:
            input_payload = json.loads(input_record.content.decode("utf-8"))
            output_payload = json.loads(output_record.content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TaskStoreError("验证载荷不是有效 JSON") from exc
        if not isinstance(input_payload, dict) or not isinstance(output_payload, dict):
            raise TaskStoreError("验证载荷必须是 JSON 对象")

        journal = ()
        process_journal = None
        if tool.tool_id == "file.organize" and self.file_journal_store is not None:
            journal = tuple(
                {
                    "ordinal": item.ordinal,
                    "source_path_hash": item.source_path_hash,
                    "destination_path_hash": item.destination_path_hash,
                    "source_size": item.source_size,
                    "source_mtime_ns": item.source_mtime_ns,
                    "created_parent_count": item.created_parent_count,
                    "status": item.status,
                    "error_code": item.error_code,
                }
                for item in self.file_journal_store.list_for_tool_call(tool.tool_call_id)
            )
        if tool.tool_id == "application.launch" and self.process_journal_store is not None:
            item = self.process_journal_store.get_for_tool_call(tool.tool_call_id)
            if item is not None:
                # Verifier 只接收非敏感的持久化进程身份，不接触 Worker 租约。
                process_journal = {
                    "application_id": item.application_id,
                    "executable_path_hash": item.executable_path_hash,
                    "executable_sha256": item.executable_sha256,
                    "arguments_hash": item.arguments_hash,
                    "status": item.status,
                    "pid": item.pid,
                    "process_create_time": item.process_create_time,
                    "error_code": item.error_code,
                }
        decision = self.registry.verify(
            VerificationRequest(
                task_id=tool.task_id,
                step_id=tool.step_id,
                tool_call_id=tool.tool_call_id,
                tool_id=tool.tool_id,
                tool_version=tool.tool_version,
                dry_run=tool.dry_run,
                parameter_hash=tool.parameter_hash,
                input_payload=input_payload,
                output_payload=output_payload,
                output_payload_hash=output_record.payload_hash,
                resource_scope=tool.resource_scope,
                operation_journal=journal,
                process_launch_journal=process_journal,
            )
        )
        evidence_bytes = canonical_payload(decision.evidence_package)
        evidence_ref = f"payload:{new_uuid7()}"
        result = VerificationResult(
            verification_id=new_uuid7(),
            task_id=tool.task_id,
            step_id=tool.step_id,
            tool_call_id=tool.tool_call_id,
            verifier_id=decision.verifier_id,
            verifier_version=decision.verifier_version,
            criteria_version=decision.criteria_version,
            verdict=decision.verdict,
            checked_at=utc_now(),
            observations=decision.observations,
            evidence_refs=(evidence_ref,),
            failure_codes=decision.failure_codes,
            payload_hash=payload_hash(evidence_bytes),
        )
        return self.store.persist(
            result, evidence_bytes, correlation_id=correlation_id,
            finalize_task=finalize_task,
        )

    def get_for_tool_call(self, tool_call_id: str) -> VerificationResult | None:
        return self.store.get_for_tool_call(tool_call_id)
