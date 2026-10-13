"""最小任务内核第一阶段的 SQLAlchemy Core 表结构。

这里是 Alembic 自动比对使用的结构声明；实际数据库升级由 migrations
目录中的版本脚本完成，不在应用导入时直接调用 ``create_all``。
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)


# 固定约束命名，保证不同开发机生成的迁移名称一致、便于审查。
metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)


# 可删除载荷层：保存用户内容，事件表只引用载荷及其哈希。
task_payloads = Table(
    "task_payloads",
    metadata,
    Column("payload_ref", String(64), primary_key=True),
    Column("task_id", String(64), nullable=False, index=True),
    Column("content", LargeBinary, nullable=True),
    Column("payload_hash", String(64), nullable=False),
    Column("status", String(16), nullable=False, server_default="available"),
    Column("sensitivity", String(24), nullable=False, server_default="private"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("status IN ('available', 'deleted', 'expired')", name="payload_status"),
)


# 当前状态投影：面向高频查询，不代替 task_events 的事实历史。
tasks = Table(
    "tasks",
    metadata,
    Column("task_id", String(64), primary_key=True),
    Column("goal_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("status", String(32), nullable=False),
    Column("contract_version", Integer, nullable=False),
    Column("current_step_id", String(64), nullable=True),
    Column("version", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("deadline_at", DateTime(timezone=True), nullable=True),
    Column("failure_reason", Text, nullable=True),
    Column("last_event_sequence", Integer, nullable=False, server_default="0"),
    Column("last_event_hash", String(64), nullable=True),
    CheckConstraint("version >= 1", name="task_version_positive"),
    CheckConstraint("last_event_sequence >= 0", name="task_event_sequence_nonnegative"),
)


# 不可变事件信封：sequence 保证任务内顺序，previous_hash 构成哈希链。
task_events = Table(
    "task_events",
    metadata,
    Column("event_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("sequence", Integer, nullable=False),
    Column("event_type", String(96), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("actor_type", String(32), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("correlation_id", String(64), nullable=False, index=True),
    Column("causation_id", String(64), nullable=True),
    Column("previous_hash", String(64), nullable=True),
    Column("payload_hash", String(64), nullable=True),
    Column("payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=True),
    Column("schema_version", Integer, nullable=False),
    Column("envelope_hash", String(64), nullable=False),
    UniqueConstraint("task_id", "sequence", name="uq_task_events_task_sequence"),
    CheckConstraint("sequence >= 1", name="event_sequence_positive"),
    CheckConstraint("schema_version >= 1", name="event_schema_version_positive"),
)


# 幂等结果同时绑定作用域、键和请求哈希，防止同键执行不同命令。
idempotency_records = Table(
    "idempotency_records",
    metadata,
    Column("scope", String(96), primary_key=True),
    Column("idempotency_key", String(128), primary_key=True),
    Column("request_hash", String(64), nullable=False),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False),
    Column("result_event_id", String(64), ForeignKey("task_events.event_id", ondelete="RESTRICT"), nullable=False),
    Column("result_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


# Step 当前状态投影：验收条件和依赖使用确定性 JSON 保存，事件历史仍进入 task_events。
steps = Table(
    "steps",
    metadata,
    Column("step_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("ordinal", Integer, nullable=False),
    Column("kind", String(96), nullable=False),
    Column("acceptance_criteria_json", Text, nullable=False),
    Column("dependency_ids_json", Text, nullable=False),
    Column("input_refs_json", Text, nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("timeout_seconds", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    UniqueConstraint("task_id", "ordinal", name="uq_steps_task_ordinal"),
    CheckConstraint("ordinal >= 0", name="step_ordinal_nonnegative"),
    CheckConstraint("attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts", name="step_attempt_budget"),
    CheckConstraint("timeout_seconds >= 1", name="step_timeout_positive"),
    CheckConstraint("version >= 1", name="step_version_positive"),
)


# ToolCall 当前状态投影：输入正文进入可删除载荷层，这里只保存引用和可信哈希。
tool_calls = Table(
    "tool_calls",
    metadata,
    Column("tool_call_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("step_id", String(64), ForeignKey("steps.step_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("tool_id", String(96), nullable=False),
    Column("tool_version", String(32), nullable=False),
    Column("input_schema_version", Integer, nullable=False),
    Column("input_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("parameter_hash", String(64), nullable=False),
    Column("resource_scope_json", Text, nullable=False),
    Column("risk_level", String(16), nullable=False),
    Column("dry_run", Integer, nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("timeout_seconds", Integer, nullable=False),
    Column("worker_profile", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("task_version", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("approval_id", String(64), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("output_payload_ref", String(64), nullable=True),
    Column("error_code", String(96), nullable=True),
    UniqueConstraint("task_id", "idempotency_key", name="uq_tool_calls_task_idempotency"),
    CheckConstraint("input_schema_version >= 1", name="tool_call_schema_version_positive"),
    CheckConstraint("timeout_seconds >= 1", name="tool_call_timeout_positive"),
    CheckConstraint("task_version >= 1 AND version >= 1", name="tool_call_versions_positive"),
    CheckConstraint("dry_run IN (0, 1)", name="tool_call_dry_run_boolean"),
)


# Approval 是一次性、精确绑定的授权票据；不保存原始输入，只保存不可逆摘要。
approvals = Table(
    "approvals",
    metadata,
    Column("approval_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("step_id", String(64), ForeignKey("steps.step_id", ondelete="RESTRICT"), nullable=False),
    Column("tool_call_id", String(64), ForeignKey("tool_calls.tool_call_id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("tool_version", String(32), nullable=False),
    Column("task_version", Integer, nullable=False),
    Column("parameter_hash", String(64), nullable=False),
    Column("resource_scope_hash", String(64), nullable=False),
    Column("risk_level", String(16), nullable=False),
    Column("decision", String(32), nullable=False),
    Column("issued_by", String(128), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("nonce", String(128), nullable=False, unique=True),
    Column("version", Integer, nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("reason", Text, nullable=True),
    CheckConstraint("task_version >= 1 AND version >= 1", name="approval_versions_positive"),
    CheckConstraint("expires_at > issued_at", name="approval_expiry_after_issue"),
)


# Worker 持久化队列：租约令牌只保存哈希，进程崩溃后可根据过期时间恢复。
execution_jobs = Table(
    "execution_jobs",
    metadata,
    Column("job_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("step_id", String(64), ForeignKey("steps.step_id", ondelete="RESTRICT"), nullable=False),
    Column("tool_call_id", String(64), ForeignKey("tool_calls.tool_call_id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("worker_profile", String(64), nullable=False, index=True),
    Column("status", String(24), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("leased_at", DateTime(timezone=True), nullable=True),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("lease_token_hash", String(64), nullable=True),
    Column("worker_id", String(128), nullable=True),
    Column("last_error_code", String(96), nullable=True),
    Column("version", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("attempt >= 0 AND max_attempts >= 1 AND attempt <= max_attempts", name="execution_job_attempt_budget"),
    CheckConstraint("version >= 1", name="execution_job_version_positive"),
)


# 独立验证结果只保存判定元数据和证据引用；证据正文继续使用可删除载荷层。
verification_results = Table(
    "verification_results",
    metadata,
    Column("verification_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("step_id", String(64), ForeignKey("steps.step_id", ondelete="RESTRICT"), nullable=False),
    Column("tool_call_id", String(64), ForeignKey("tool_calls.tool_call_id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("verifier_id", String(96), nullable=False),
    Column("verifier_version", String(32), nullable=False),
    Column("criteria_version", Integer, nullable=False),
    Column("verdict", String(24), nullable=False),
    Column("checked_at", DateTime(timezone=True), nullable=False),
    Column("observations_json", Text, nullable=False),
    Column("evidence_refs_json", Text, nullable=False),
    Column("failure_codes_json", Text, nullable=False),
    Column("payload_hash", String(64), nullable=False),
    CheckConstraint("criteria_version >= 1", name="verification_criteria_version_positive"),
    CheckConstraint("verdict IN ('passed', 'failed', 'inconclusive')", name="verification_verdict"),
)


# 任务级验收结果与单个工具验证分离：只有这里通过后，Task 才能成为 SUCCEEDED。
# 详细条件正文放在可删除载荷层，表中只保留绑定版本、摘要和完整性哈希。
task_acceptance_results = Table(
    "task_acceptance_results",
    metadata,
    Column("acceptance_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("anchor_version", Integer, nullable=True),
    Column("anchor_hash", String(64), nullable=True),
    Column("policy_version", String(32), nullable=False),
    Column("status", String(24), nullable=False),
    Column("result_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("result_hash", String(64), nullable=False),
    Column("confirmed_by", String(128), nullable=False),
    Column("confirmation_source", String(24), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    CheckConstraint("status IN ('passed', 'failed', 'inconclusive')", name="task_acceptance_status"),
    CheckConstraint("confirmation_source IN ('machine', 'human')", name="task_acceptance_source"),
)


# 文件操作当前日志：路径只存哈希，逐步事实同时写入 append-only task_events。
file_operation_journal = Table(
    "file_operation_journal",
    metadata,
    Column("operation_id", String(64), primary_key=True),
    Column("job_id", String(64), ForeignKey("execution_jobs.job_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("tool_call_id", String(64), ForeignKey("tool_calls.tool_call_id", ondelete="RESTRICT"), nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("source_path_hash", String(64), nullable=False),
    Column("destination_path_hash", String(64), nullable=False),
    Column("source_size", Integer, nullable=False),
    Column("source_mtime_ns", String(32), nullable=False),
    Column("created_parent_count", Integer, nullable=False, server_default="0"),
    Column("status", String(24), nullable=False),
    Column("error_code", String(96), nullable=True),
    Column("prepared_at", DateTime(timezone=True), nullable=False),
    Column("moved_at", DateTime(timezone=True), nullable=True),
    Column("rolled_back_at", DateTime(timezone=True), nullable=True),
    Column("version", Integer, nullable=False),
    UniqueConstraint("job_id", "ordinal", name="uq_file_operation_journal_job_ordinal"),
    CheckConstraint("ordinal >= 0", name="file_operation_ordinal_nonnegative"),
    CheckConstraint("source_size >= 0", name="file_operation_source_size_nonnegative"),
    CheckConstraint("created_parent_count >= 0", name="file_operation_created_parent_nonnegative"),
    CheckConstraint("version >= 1", name="file_operation_version_positive"),
    CheckConstraint("status IN ('prepared', 'moved', 'rolled_back', 'rollback_failed', 'needs_attention')", name="file_operation_status"),
)


# 进程启动日志只保存可执行文件与参数的哈希以及 PID 身份，不复制可删除的完整路径载荷。
# prepared 记录启动前快照，started 记录系统实际返回的进程身份，供崩溃恢复和 Verifier 对账。
process_launch_journal = Table(
    "process_launch_journal",
    metadata,
    Column("launch_id", String(64), primary_key=True),
    Column("job_id", String(64), ForeignKey("execution_jobs.job_id", ondelete="RESTRICT"), nullable=False, unique=True, index=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("tool_call_id", String(64), ForeignKey("tool_calls.tool_call_id", ondelete="RESTRICT"), nullable=False, unique=True),
    Column("application_id", String(96), nullable=False),
    Column("executable_path_hash", String(64), nullable=False),
    Column("executable_sha256", String(64), nullable=False),
    Column("arguments_hash", String(64), nullable=False),
    Column("baseline_pids_json", Text, nullable=False),
    Column("status", String(24), nullable=False),
    Column("pid", Integer, nullable=True),
    Column("process_create_time", String(32), nullable=True),
    Column("error_code", String(96), nullable=True),
    Column("prepared_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("version", Integer, nullable=False),
    CheckConstraint("pid IS NULL OR pid > 0", name="process_launch_pid_positive"),
    CheckConstraint("version >= 1", name="process_launch_version_positive"),
    CheckConstraint("status IN ('prepared', 'started', 'start_failed', 'needs_attention')", name="process_launch_status"),
)


# 任务锚点版本表只保存引用与哈希；TaskFrame/TaskContract 正文进入可删除载荷层。
# 每次修订都新增一行，禁止原地覆盖，从而保留用户纠正与理解演进历史。
task_anchors = Table(
    "task_anchors",
    metadata,
    Column("anchor_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("version", Integer, nullable=False),
    Column("frame_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("contract_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("task_id", "version", name="uq_task_anchors_task_version"),
    UniqueConstraint("task_id", "idempotency_key", name="uq_task_anchors_task_idempotency"),
    CheckConstraint("version >= 1", name="task_anchor_version_positive"),
)


# 最小 Memory Ledger 仅接收任务作用域记忆。正文放入可删除载荷层，账本只保留
# 来源、置信度、敏感等级和生命周期元数据，避免把“向量命中”误当成可信事实。
memory_entries = Table(
    "memory_entries",
    metadata,
    Column("memory_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("kind", String(32), nullable=False),
    # 主题键用于确定性冲突检测，例如 output.language；它不是模型生成的权限范围。
    Column("subject_key", String(96), nullable=True, index=True),
    Column("content_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("source_type", String(32), nullable=False),
    Column("source_ref", String(256), nullable=True),
    Column("confidence_millis", Integer, nullable=False),
    Column("sensitivity", String(24), nullable=False),
    Column("status", String(24), nullable=False),
    Column("supersedes_memory_id", String(64), ForeignKey("memory_entries.memory_id", ondelete="RESTRICT"), nullable=True),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    Column("version", Integer, nullable=False),
    Column("deletion_idempotency_key", String(128), nullable=True),
    Column("deletion_request_hash", String(64), nullable=True),
    UniqueConstraint("task_id", "idempotency_key", name="uq_memory_entries_task_idempotency"),
    CheckConstraint("kind IN ('fact', 'preference', 'decision', 'constraint', 'summary')", name="memory_entry_kind"),
    CheckConstraint("confidence_millis >= 0 AND confidence_millis <= 1000", name="memory_entry_confidence"),
    CheckConstraint("sensitivity IN ('public', 'internal', 'private', 'restricted')", name="memory_entry_sensitivity"),
    CheckConstraint("status IN ('available', 'superseded', 'deleted')", name="memory_entry_status"),
    CheckConstraint("version >= 1", name="memory_entry_version_positive"),
)


# 模型回答只能先进入候选区。候选正文仍位于 task_payloads，拒绝或过期后物理擦除；
# 审查元数据与哈希作为墓碑保留，证明系统没有把模型输出静默写进记忆。
memory_candidates = Table(
    "memory_candidates",
    metadata,
    Column("candidate_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("subject_key", String(96), nullable=False, index=True),
    Column("kind", String(32), nullable=False),
    Column("content_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("source_type", String(32), nullable=False),
    Column("source_ref", String(256), nullable=True),
    Column("confidence_millis", Integer, nullable=False),
    Column("sensitivity", String(24), nullable=False),
    Column("status", String(24), nullable=False),
    Column("conflict_memory_ids_json", Text, nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("proposed_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("reviewed_by", String(128), nullable=True),
    Column("reviewed_at", DateTime(timezone=True), nullable=True),
    Column("decision", String(32), nullable=True),
    Column("decision_reason", String(512), nullable=True),
    Column("accepted_memory_id", String(64), ForeignKey("memory_entries.memory_id", ondelete="RESTRICT"), nullable=True),
    Column("version", Integer, nullable=False),
    Column("review_idempotency_key", String(128), nullable=True),
    Column("review_request_hash", String(64), nullable=True),
    UniqueConstraint("task_id", "idempotency_key", name="uq_memory_candidates_task_idempotency"),
    CheckConstraint("kind IN ('fact', 'preference', 'decision', 'constraint', 'summary')", name="memory_candidate_kind"),
    CheckConstraint("confidence_millis >= 0 AND confidence_millis <= 1000", name="memory_candidate_confidence"),
    CheckConstraint("sensitivity IN ('public', 'internal', 'private', 'restricted')", name="memory_candidate_sensitivity"),
    CheckConstraint("status IN ('pending', 'accepted', 'rejected', 'expired')", name="memory_candidate_status"),
    CheckConstraint("version >= 1", name="memory_candidate_version_positive"),
    CheckConstraint("expires_at > created_at", name="memory_candidate_expiry"),
)


# 可信编排规格只保存“有限 Planner 已确认的模板和预算”。用户输入正文继续放在
# 可删除载荷层；编排器重启后可据此恢复推进，而不用依赖进程内状态或模型记忆。
orchestration_specs = Table(
    "orchestration_specs",
    metadata,
    Column("orchestration_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, unique=True, index=True),
    Column("template_id", String(96), nullable=False),
    Column("intent_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("intent_hash", String(64), nullable=False),
    # 编排规格同时绑定用户当时确认的任务锚点与服务端规则。
    # 无锚点的兼容任务保留 NULL，但仍必须绑定固定工具规则哈希。
    Column("anchor_version", Integer, nullable=True),
    Column("anchor_hash", String(64), nullable=True),
    Column("policy_version", String(32), nullable=True),
    Column("rules_hash", String(64), nullable=True),
    Column("max_steps", Integer, nullable=False),
    Column("max_replans", Integer, nullable=False),
    Column("max_runtime_seconds", Integer, nullable=False),
    Column("idempotency_key", String(128), nullable=False, unique=True),
    Column("request_hash", String(64), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("deadline_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("max_steps >= 1 AND max_steps <= 8", name="orchestration_max_steps"),
    CheckConstraint("max_replans >= 0 AND max_replans <= 2", name="orchestration_max_replans"),
    CheckConstraint("max_runtime_seconds >= 30 AND max_runtime_seconds <= 3600", name="orchestration_runtime_budget"),
    CheckConstraint("deadline_at > created_at", name="orchestration_deadline_after_create"),
)


# 编译结果本身也可能包含用户正文，因此完整上下文仍写入可删除载荷；这里保存
# 可审计的来源版本、预算和哈希，支持精确重放与隐私级联擦除。
context_packages = Table(
    "context_packages",
    metadata,
    Column("context_id", String(64), primary_key=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("task_version", Integer, nullable=False),
    Column("anchor_version", Integer, nullable=True),
    Column("compiler_version", String(32), nullable=False),
    Column("purpose", String(64), nullable=False),
    Column("max_chars", Integer, nullable=False),
    Column("actual_chars", Integer, nullable=False),
    Column("memory_ids_json", Text, nullable=False),
    Column("source_manifest_json", Text, nullable=False),
    Column("content_payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("deleted_at", DateTime(timezone=True), nullable=True),
    Column("status", String(24), nullable=False),
    Column("deletion_idempotency_key", String(128), nullable=True),
    Column("deletion_request_hash", String(64), nullable=True),
    UniqueConstraint("task_id", "idempotency_key", name="uq_context_packages_task_idempotency"),
    CheckConstraint("task_version >= 1", name="context_package_task_version_positive"),
    CheckConstraint("anchor_version IS NULL OR anchor_version >= 1", name="context_package_anchor_version_positive"),
    CheckConstraint("max_chars >= 512 AND actual_chars >= 0 AND actual_chars <= max_chars", name="context_package_size"),
    CheckConstraint("status IN ('available', 'deleted', 'expired')", name="context_package_status"),
    CheckConstraint("expires_at > created_at", name="context_package_expiry"),
)


# Repository budget projections; authority remains the root task event chain.
repository_budget_accounts = Table(
    "repository_budget_accounts", metadata,
    Column("root_task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), primary_key=True),
    Column("limits_json", Text, nullable=False),
    Column("currency", String(16), nullable=False),
    Column("created_request_hash", String(64), nullable=False),
    Column("started_at_ms", Integer, nullable=False),
    Column("deadline_ms", Integer, nullable=False),
    Column("last_observed_ms", Integer, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("blocked_reason", String(64), nullable=True),
    CheckConstraint("version >= 1 AND epoch >= 1", name="repository_budget_versions"),
    CheckConstraint("deadline_ms > started_at_ms", name="repository_budget_deadline"),
)

repository_budget_operations = Table(
    "repository_budget_operations", metadata,
    Column("root_task_id", String(64), ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), primary_key=True),
    Column("request_id", String(128), primary_key=True),
    Column("request_hash", String(64), nullable=False),
    Column("binding_json", Text, nullable=False),
    Column("reserved_json", Text, nullable=False),
    Column("actual_json", Text, nullable=True),
    Column("state", String(24), nullable=False),
    Column("timeout_ms", Integer, nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("resolution_hash", String(64), nullable=True),
    Column("actual_unknown", Integer, nullable=False, server_default="0"),
    CheckConstraint("state IN ('reserved', 'dispatched', 'unknown', 'released', 'settled', 'abandoned')", name="repository_budget_operation_state"),
    CheckConstraint("timeout_ms > 0 AND epoch >= 1", name="repository_budget_operation_bounds"),
    CheckConstraint("actual_unknown IN (0, 1)", name="repository_budget_actual_unknown"),
)
Index("uq_repository_budget_active", repository_budget_operations.c.root_task_id,
      unique=True, sqlite_where=repository_budget_operations.c.state.in_(("reserved", "dispatched", "unknown")))


repository_scope_grants = Table(
    "repository_scope_grants", metadata,
    Column("grant_id", String(64), primary_key=True),
    Column("root_task_id", String(64), ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), nullable=False),
    Column("version", Integer, nullable=False),
    Column("body_json", Text, nullable=False),
    Column("body_hash", String(64), nullable=False),
    Column("user_action_id", String(128), nullable=False),
    Column("issued_at_ms", Integer, nullable=False),
    Column("expires_at_ms", Integer, nullable=False),
    Column("revoked_at_ms", Integer, nullable=True),
    Column("epoch", Integer, nullable=False),
    UniqueConstraint("root_task_id", "version", name="uq_repository_scope_grants_version"),
    UniqueConstraint("root_task_id", "user_action_id", name="uq_repository_scope_grants_action"),
    CheckConstraint("version >= 1 AND epoch >= 1", name="repository_scope_grant_versions"),
    CheckConstraint("expires_at_ms > issued_at_ms", name="repository_scope_grant_expiry"),
)

repository_invocation_permits = Table(
    "repository_invocation_permits", metadata,
    Column("nonce", String(64), primary_key=True),
    Column("root_task_id", String(64), ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), nullable=False),
    Column("grant_id", String(64), ForeignKey("repository_scope_grants.grant_id", ondelete="RESTRICT"), nullable=False),
    Column("request_id", String(128), nullable=False),
    Column("body_json", Text, nullable=False),
    Column("body_hash", String(64), nullable=False),
    Column("issued_at_ms", Integer, nullable=False),
    Column("expires_at_ms", Integer, nullable=False),
    Column("consumed_at_ms", Integer, nullable=True),
    UniqueConstraint("root_task_id", "request_id", name="uq_repository_invocation_permits_request"),
    CheckConstraint("expires_at_ms > issued_at_ms", name="repository_invocation_permit_expiry"),
)


# Host control commands survive HTTP replay/restart; source/receipt bodies remain
# deletable payloads. These rows never confer authority on a model or Worker.
repository_control_commands = Table(
    "repository_control_commands", metadata,
    Column("root_task_id", String(64), ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), primary_key=True),
    Column("user_action_id", String(128), primary_key=True),
    Column("kind", String(32), nullable=False),
    Column("request_hash", String(64), nullable=False),
    Column("payload_ref", String(64), ForeignKey("task_payloads.payload_ref", ondelete="RESTRICT"), nullable=False),
    Column("result_json", Text, nullable=False),
    Column("observed_at_ms", Integer, nullable=False),
)

repository_task_links = Table(
    "repository_task_links", metadata,
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), primary_key=True),
    Column("root_task_id", String(64), ForeignKey("repository_budget_accounts.root_task_id", ondelete="RESTRICT"), nullable=False),
    Column("user_action_id", String(128), nullable=False),
    Column("created_at_ms", Integer, nullable=False),
    UniqueConstraint("root_task_id", "user_action_id", name="uq_repository_task_link_action"),
)

repository_task_projections = Table(
    'repository_task_projections', metadata,
    Column('task_id', String(64), ForeignKey('tasks.task_id', ondelete='RESTRICT'), primary_key=True),
    Column('root_account_id', String(64), ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), nullable=False),
    Column('state', String(32), nullable=False),
    Column('version', Integer, nullable=False),
    Column('checkpoint_id', String(64), nullable=False),
    Column('cancel_requested', Integer, nullable=False, server_default='0'),
    Column('reason_code', String(96), nullable=True),
    Column('updated_at_ms', Integer, nullable=False),
    CheckConstraint('version >= 1', name='repository_projection_version'),
    CheckConstraint('cancel_requested IN (0, 1)', name='repository_projection_cancel'),
)

repository_actions = Table(
    'repository_actions', metadata,
    Column('root_task_id', String(64), ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), primary_key=True),
    Column('request_id', String(128), primary_key=True),
    Column('step_id', String(64), ForeignKey('steps.step_id', ondelete='RESTRICT'), nullable=False, unique=True),
    Column('tool_call_id', String(64), ForeignKey('tool_calls.tool_call_id', ondelete='RESTRICT'), nullable=True, unique=True),
    Column('kind', String(32), nullable=False),
    Column('executor_claimed_at_ms', Integer, nullable=True),
)

repository_intakes = Table(
    'repository_intakes', metadata,
    Column('root_task_id', String(64), ForeignKey('repository_budget_accounts.root_task_id', ondelete='RESTRICT'), primary_key=True),
    Column('payload_ref', String(64), ForeignKey('task_payloads.payload_ref', ondelete='RESTRICT'), nullable=False),
    Column('manifest_sha256', String(64), nullable=False),
    Column('acceptance_sha256', String(64), nullable=False),
    Column('completed_at_ms', Integer, nullable=False),
)


# 每次被编译进模型上下文都单独登记，回答“哪条记忆在何时被什么任务使用”。
memory_usage = Table(
    "memory_usage",
    metadata,
    Column("usage_id", String(64), primary_key=True),
    Column("memory_id", String(64), ForeignKey("memory_entries.memory_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("task_id", String(64), ForeignKey("tasks.task_id", ondelete="RESTRICT"), nullable=False, index=True),
    Column("context_id", String(64), ForeignKey("context_packages.context_id", ondelete="RESTRICT"), nullable=False),
    Column("purpose", String(64), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=False),
)
