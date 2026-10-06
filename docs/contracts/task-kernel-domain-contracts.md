# 最小任务内核领域契约 v1

本文定义实现前必须稳定的六个领域对象。它是语言无关契约，不等同于 ORM 表设计或 HTTP DTO。

## 共同规则

- ID 使用 UUIDv7；时间使用 UTC RFC 3339；版本从 1 单调递增。
- 所有写命令携带 `expected_version` 和 `idempotency_key`。
- `TaskEvent` 是事实源，其他对象是可重建投影；不得直接修改投影来伪造历史。
- 外部副作用前先写执行意图事件，执行时使用幂等键，完成后写结果事件；崩溃留下的不确定状态必须先核验再恢复，不能假设数据库与外部世界存在原子事务。
- 用户内容和路径使用可删除载荷引用，事件信封不保存敏感正文。
- 模型输出只允许成为 proposal，不允许成为 Approval 或 VerificationResult。

## Task

必需字段：`task_id`、`status`、`goal_payload_ref`、`contract_version`、`current_step_id`、`version`、`created_at`、`updated_at`、`deadline_at`、`failure_reason`。

状态：`created`、`planning`、`awaiting_approval`、`running`、`paused`、`verifying`、`succeeded`、`failed`、`cancelled`、`timed_out`。

不变量：只有 Verifier 的通过结果可令任务进入 `succeeded`；取消、失败、成功和超时为终态；后端恢复时从事件重建，运行中但无有效 Worker 租约的任务回到可恢复状态。

## Step

必需字段：`step_id`、`task_id`、`ordinal`、`kind`、`status`、`dependency_ids`、`input_refs`、`acceptance_criteria`、`attempt`、`max_attempts`、`timeout_seconds`、`version`。

状态：`pending`、`ready`、`awaiting_approval`、`running`、`verifying`、`succeeded`、`failed`、`skipped`、`cancelled`。

不变量：依赖未成功不得进入 `ready`；同一步同一时刻最多一个有效执行租约；重试增加 `attempt`，不得覆盖旧 ToolCall 和证据。

## TaskEvent

必需字段：`event_id`、`task_id`、`sequence`、`event_type`、`occurred_at`、`actor_type`、`actor_id`、`correlation_id`、`causation_id`、`previous_hash`、`payload_hash`、`payload_ref`、`schema_version`。

不变量：`(task_id, sequence)` 唯一；已提交信封不可更新和删除；隐私删除只改变独立载荷登记并追加墓碑事件；未知事件版本必须隔离，不能静默忽略后继续执行。

## ToolCall

必需字段：`tool_call_id`、`task_id`、`task_version`、`step_id`、`tool_id`、`tool_version`、`input_schema_version`、`input_payload_ref`、`parameter_hash`、`resource_scope`、`risk_level`、`dry_run`、`approval_id`、`idempotency_key`、`timeout_seconds`、`worker_profile`、`status`、`version`、`started_at`、`finished_at`、`output_payload_ref`、`error_code`。

状态：`proposed`、`awaiting_approval`、`authorized`、`running`、`succeeded`、`failed`、`timed_out`、`cancelled`。

不变量：执行参数必须与 `parameter_hash` 完全一致；中高风险调用没有有效 Approval 不得进入 `authorized`；Worker 仅取得 `resource_scope` 所需能力；超时不等于副作用不存在，必须进入恢复或核验。

## Approval

必需字段：`approval_id`、`task_id`、`task_version`、`step_id`、`tool_call_id`、`tool_version`、`parameter_hash`、`resource_scope_hash`、`risk_level`、`decision`、`issued_by`、`issued_at`、`expires_at`、`nonce`、`version`、`consumed_at`、`revoked_at`、`reason`。

决策：`pending`、`approved_once`、`denied`、`expired`、`revoked`、`consumed`。

不变量：由服务端授权组件创建；一次性票据最多消费一次；参数、资源范围、工具版本或任务版本变化即失效；模型、任务锚点和工具返回不得成为 `issued_by`。

## VerificationResult

必需字段：`verification_id`、`task_id`、`step_id`、`tool_call_id`、`verifier_id`、`verifier_version`、`criteria_version`、`verdict`、`checked_at`、`observations`、`evidence_refs`、`failure_codes`、`payload_hash`。

结论：`passed`、`failed`、`inconclusive`。

不变量：Verifier 不信任 ToolCall 的成功布尔值；至少使用一个独立事实源；证据缺失只能是 `inconclusive` 或 `failed`；最终成功结论必须引用通过结果。

## 最小状态链

```text
Task created
  → planning
  → Step ready
  → ToolCall proposed
  → awaiting_approval（需要时）
  → authorized
  → running
  → verifying
  → succeeded | failed | paused
```

取消和超时可从任何非终态进入；已经产生副作用时必须先记录恢复需求，再进入终态。

## 第一版持久化边界

任务事件、当前投影、授权票据、工具调用和验证结果使用独立表；敏感载荷与 Evidence 分开存储。第一版只支持应用启动和文件整理，不允许为未来插件、记忆或多 Agent 在核心表中加入无约束 JSON 执行入口。
