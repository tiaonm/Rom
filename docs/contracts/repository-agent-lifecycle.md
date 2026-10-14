# 仓库循环、预算与恢复契约 v1

状态：第二阶段规范，待第三阶段实现。遵循 [ADR-022](../adr/ADR-022-scoped-repository-agent-contract.md) 与 [工具授权契约](repository-agent-tools.md)。单根任务、单在途动作；模型请求也算动作。不以单进程锁代替持久化唯一约束。

## L1. 状态与完成语义

新建独立 `RepositoryTaskProjection`，引用根 Task，不修改旧任务状态枚举的意义。根 Task 的状态用于聚合，以下细分状态用于新 profile 的调度和 UI。

| profile 状态 | 根 Task 状态 | 进入/离开条件 |
| --- | --- | --- |
| preparing | planning | 取得 IntakeConsent 后建立受限快照/独立验收；准备失败不发模型请求 |
| awaiting_scope | awaiting_approval | 等待明确 Grant；确认后进入 running |
| running | running | 仅调度一个预留并授权的模型或工具动作；每次完成后重新检查全部停止条件 |
| cancelling | running | 先持久化取消/fencing epoch，再停止新派发、终止可控 Job，等待在途归档 |
| cancelled | cancelled | 已知在途已结束且无待核实副作用；旧任务终态，不用“继续”按钮复活；新关联任务继承根预算账户 |
| budget_exhausted | paused | 任一维度下一次预留放不下；显示维度、已用、预留、未知；补额/期限需新 Grant，计数不重置 |
| needs_clarification | paused | 明确缺少目标/验收事实或连续两次同类 schema/无进展问题；补充后宿主重评，改变验收需重建清单和批准 |
| needs_authorization | awaiting_approval | 范围/工具/外发/预算/过期授权不满足；停止并显示具体请求，默认拒绝；仅用户可批准受支持的缩小/扩展 |
| source_conflict | paused | 原项目所监测的清单/身份/内容变化；旧快照不可发布；重选范围建新关联任务，复用根预算，不自动合并 |
| needs_verification | paused | 请求已预留但是否发生/是否完成不明；显示“待核实”，不派发后续副作用 |
| verification_failed | paused | 指定测试未通过且无进展/无可继续路径；不是隔离异常；修改后若继续须有有效 Grant 和剩余预算 |
| execution_failed | failed | 非可恢复执行/隔离/政策完整性错误；关闭派发；保留原因和证据；不冒充普通测试失败 |
| awaiting_review | verifying | 独立测试通过且证据/源检查成立，等待用户审阅；模型“complete”不能直接进入 succeeded |
| publishing | verifying | 独立发布批准后，有独立预留和写前日志；不接受模型修改/取消造成的自动回滚 |
| publish_interrupted | paused | 保存可能部分完成，显示逐文件事实及待核实项；不自动重放/回滚 |
| saved | succeeded | 写后核验、发布逐项事件及根任务终态同一事务落账完成；不等于所有自然语言需求获得证明 |

候选 `complete` 仅是请求宿主检查：当前检查点必须具有匹配的独立测试通过证据、测试清单未变、无未知预留、原项目未冲突，否则返回固定拒绝/转入明确等待状态。成功完成一次 patch/test 不等于完成任务。

映射必须调用现有领域迁移校验，不能直接覆盖根状态。例如 paused → needs_authorization 通过根 paused → planning → awaiting_approval；verifying 中授权失效先 paused 再走该路径。过渡 planning 仅作宿主重核验、不调用模型；相同根状态下只更新 profile 投影及事件。连续迁移、对应事件和最终投影同事务。saved 必须提供同根、绑定发布后事实的 PASSED VerificationResult，不能拿早先一次工具测试通过替代根任务完成证据。

动态循环采用追加 Step/ToolCall，每个动作新的身份、max_attempts=1；已冻结/执行的 Step 不改参数，不走旧 Worker 的自动租约重试分支。根任务可以追加有序 Step，但这一接口只向新 profile 的宿主调度器开放；旧能力计划的不可变性不受影响。

本 profile 的 round_id 表示一次模型提案回合；业务修复轮次另由 patch_revision / verification_attempt 计数，不能拿一次 read 当成修复一轮。旧 JSON 的 rounds 字段不改语义、不直接映射到新模型回合；UI 必须分别展示模型请求、工具调用、代码检查点和验证次数。

状态优先级：审计/授权完整性故障先封禁派发；存在未知副作用时 needs_verification 优先于 cancelled/一般失败，同时保留 cancel_requested；已开始 publishing 只走发布恢复；随后 source_conflict、撤销/过期、预算不足、测试结果。取消与响应竞态以持久化取消 epoch 和 dispatch CAS 顺序裁决：取消先提交则不得发送；dispatch 先提交则视为在途，可能已有费用。取消后的模型响应只归档并标 late_discarded，不应用补丁。

## L2. 默认预算、硬上限与单位

ScopeGrant 必须携带所有维度的有限整数上限，不接受 null/unlimited/负值。下表为初始 profile 的默认值及每个后续 Grant 的增量上限；除下文明确规定的初始读取分配外，也是初始硬上限。追加预算以新 Grant 提高根账户总额，但仍受每个新增 Grant 的增量上限约束，不能由模型自行续期。所有累计量按同一 root_account_id 统计，包括关联任务、失败和重启。

| 维度 | 一次 Grant 上限 | 调用前预留 / 结算口径 |
| --- | --- | --- |
| model_requests | 20 次 | 请求前 1；已可能发出即永久计数，失败亦计；未派发可释放 |
| rounds | 20 轮 | 每个模型提案轮 1，与模型请求事务一致；模型重试另起轮，不复用预算 |
| tool_calls | 40 次 | 每个结构化工具提案 1；政策拒绝也计一次尝试，避免拒绝洪泛；无派发权限可记录拒绝但不再循环 |
| source_read_bytes | 2 MiB | read 预留所触及文件字节数，search 预留全部被扫描文件字节；缓存命中仍按逻辑读取收费，重读不免费 |
| context_bytes | 2 MiB 累计；每请求 ≤128 KiB | 精确序列化后、发出前计算 UTF-8 字节；含 system/schema/目标/历史/结果，不只源码 |
| model_output_bytes | 1 MiB 累计；每响应 ≤128 KiB | 预留每响应 cap；接收流达到 cap 即停止接收并记 truncated，账单仍按 provider 实际/未知处理 |
| tool_output_bytes | 1 MiB 累计 | 预留工具输出 cap；按实际 UTF-8 字节结算，不把未显示日志当零输出 |
| evidence_bytes | 16 MiB | 请求/返回原文、拒绝差异、JUnit/日志等写入前预留；截断需事前契约允许，否则不能派发；证据存储失败停止 |
| tool_time_ms | 600000 ms 累计 | 每动作预留其 timeout，结束按宿主计时结算；模型超时另受 elapsed 约束 |
| test_time_ms | 180000 ms 累计 | tests.run 同时预留 test 与 tool 时长；每次默认 30000 ms，不能回退无隔离测试 |
| elapsed_ms | 1800000 ms | 包括等待用户/暂停/中断的墙钟期限；执行前必须能容纳本次 timeout，不足暂停，不能靠暂停无限延长 |
| cost_microunits | 云模型由用户明确选择正整数；本机已证实零计费 provider 可为 0 | 单一 currency，一单位=该币种 10^-6；绑定价格表版本，以认证 tokenizer 或可证明上界×输入价格+输出 token cap×输出价格向上取整预留；禁止不可靠估算冒充上限 |

2026-10-14 初始读取分配补充：默认 `source_read_bytes` 仍为 2 MiB，每次后续追加仍至多 2 MiB。宿主可在新的初始预览中显式选择至多 8 MiB，必须纳入预览摘要、用户确认、Grant 预算摘要及确切收费计划；不得因为现有任务耗尽而自动上调或继续。其他维度、R/W/V/X、512 KiB 快照、每请求 128 KiB 与累计 2 MiB 外发上下文不变。每次完整 H 监测、工具扫描与索引重建继续如实预留/计量，不把本机校验变成免费，也不把上调配额说成效率优化。验收比较的两种模式必须使用相同显式配额，并保留原 2 MiB 失败结果。

时间：进程内使用单调时钟；持久化 trusted UTC deadline 与 last_observed_at，重启不后移期限。实际运行的宿主 UTC 时钟在取得 SQLite 写锁后采样，期限、Grant/Permit 与结算使用该事务时间，避免并发排队造成旧时间样本乱序；新的真实样本早于持久值仍记录冻结并进入 needs_verification，不能用 max/clamp 隐藏回退。初始授权中已经绑定的截止时间不因写锁等待而延后，等待消耗期限。供应商无可验证计费上界、隐藏自动重试或价格未知时，云调用不可派发；不能声明“费用受限”但继续猜测。禁用 SDK 隐式重试，只有宿主能创建新的已预留 request。

Intake 阶段只有本机读取许可，使用 T1 的固定准备限额；已花的读取字节/时长/证据存储进入根账户。ScopeGrant 总额不能小于已用/已预留，elapsed deadline 从本次 ScopeGrant 确认开始计算，准备时长仍计入独立的 intake 30 秒限制及累计 tool_time；续期只能以明确新版本追加期限，重启本身不能续期。

硬上限与可用预算冲突时取较小者。内存和每次输出的 OS 限制仍由 Runner 强制，账本计量不是替代。取消无法退还已经发出的费用；不得显示“取消后零扣费”。范围扩展/追加预算操作必须展示累计已用和仍占用的未知预留。

索引准备/重建也是已授权、先预留的宿主 operation，消耗读取/时长/证据预算，不计为模型 tool_call。缓存与每轮消息计量按 [上下文契约 C5](repository-agent-context.md)；缓存不能重置账户或豁免外发字节。

## L3. 预留账与动作状态

预算余额：`available[d] = limit_total[d] - settled[d] - held[d]`；各项永不为负。held 包含 reserved/dispatched/unknown，未知不能当成 0。货币按币种隔离，禁止换 provider 后清账。

上述不超限是宿主正常授权的硬不变量，不是供应商不会违约计费的保证。独立回执若报告实际消耗超过预留，必须记录真实值与 overrun，封禁继续派发，显示余额 0 和超额量；不能截小实际值来维持报表漂亮，也不能自动增加限额。时间到限先终止，无法确认清理则 unknown。

1. 事务中校验 Task/Grant/checkpoint/fencing 版本及预算，插入唯一 `(root_account_id, request_id)` 与规范请求哈希、各维度预留，追加 `agent.operation.reserved`，CAS 更新投影。写入失败零外部调用。
2. 事务内再次核验取消/撤销/期限，签发并消费一次性票据、将操作改为 dispatched、追加 `agent.operation.dispatched`。提交后才调用模型/Worker。**提交 dispatched 到实际发出之间崩溃也按 unknown**，不假定未发出。
3. 结果原文先写入内容寻址载荷并核对哈希；再在事务中记录结果/验证/结算、释放有凭据的差额、更新投影及事件。同一结果幂等结算一次。DB/FS 无跨资源事务，未引用孤立文件不作为成功依据。
4. 仅有已证明未派发的 reserved 可 `released`；已发出结果不明转 `unknown`，持有全部上界。有独立可核对的供应商/Runner/文件事实才 `settled` 或人工 `abandoned`；abandoned 将全部 held 保守转入 settled，保留 actual_unknown，不冒充真实费用。
5. 预留不足直接进入 budget_exhausted，不发送“最后一次看看”。未知状态下用户的“继续”不能绕过核实；核实或保守结算之后才允许新请求、新 nonce，并明确重复副作用风险。

模型和工具的预算交易都使用宿主 root_account_id，不接受下游结果建议的余额。事件载荷删除不删除预留/结算元数据，不能重置账。序号/CAS 与余额扣减在同一 SQLite 事务中；并发同 request_id 只允许一条记录。同动作重复响应不能释放两次 held。

## L4. 崩溃切点与允许的恢复

| 切点 | 恢复事实 | 处理 |
| --- | --- | --- |
| 预留事务前 | 无预留 | 可重新提出；仍需有效授权 |
| reserved 后、dispatched 前 | 能证明未派发 | 追加 released；不恢复原 nonce，重新确认后创建新动作 |
| dispatched 后、发送前或后 | 是否发生不可区分 | unknown → needs_verification；不自动重试模型、测试或补丁 |
| patch 文件已写、结果未入账 | 存在候选检查点，不一定已采用 | 核对内容哈希/父检查点/manifest，人工确认采用或放弃；不得按当前文件倒填完成时间 |
| Runner 返回前崩溃 | Job 可能仍运行 | 用 host run_id/Job 身份核实并清理；缺证据不计真实通过；先确认清理才继续 |
| 结果载荷已落盘、事务未提交 | 孤立结果 | 对照预留请求和签名/身份校验，追加 recovered 事实及验证时间；不能伪造当时成功 |
| settled 后返回 UI 前 | 已有终态及同 request_id | 返回已存结果，不重派、不再扣/退 |
| 发布部分写入 | 每文件写前/写后日志，可能部分未知 | publish_interrupted；列出已核实成功、未开始、未知；受控人工恢复，不自动覆盖外部修改 |

任意重启先冻结活动 Grant，归档在途状态，然后展示恢复视图。无来源证据不能从“文件看起来像结果”推定模型请求没计费。

## L5. 发布复用与需要补强的地方

复用现有差异审阅、`review_sha256` 和独立保存体验，不直接复用旧的路径检查保证。新 profile 仅修改已有 W 文件：发布前记录精确原文备份/目标内容哈希和全部 operation_id，预留输出/时长/证据预算；取得受控文件句柄并拒绝共享写入/删除，验证 R/V 和监测目录项未变。

对 W 使用已经锁定且验证身份的同一句柄写入、截断、flush；不得为绕过锁而释放再 `os.replace`。每文件写前/写后分别记录，不声称多文件原子事务。监测目录项变化或外部文件变化立即停止；若已写部分则 publish_interrupted，绝不显示“保存未发生”。不依赖普通目录句柄能阻止全部目录项变化的假设。

最后重读核验、测试证据仍绑定同一检查点、审批未过期/撤销，然后落账 saved。用户在保存前改动任何监测内容，必须拒绝旧快照；无法防止/识别既有目标竞争写入的平台不开放发布。恢复只可对原身份且内容仍匹配任务写后哈希的文件恢复备份，另行确认；用户新内容绝不覆盖。

## L6. UI 与授权效能

UI 用宿主字段展示 R/W/V、固定测试、网络/子进程能力、实际预检摘要、最大费用/时长/调用数、provider/外发范围、到期和单独保存要求。模型摘要不能替代此卡片。

独立记录 `approval.presented / decided / expired / revoked` 的用户动作 ID、授权类型（intake/scope/renewal/publish）、版本、显示摘要哈希和时间。批准率=approved/(approved+denied)，拒绝率=denied/(approved+denied)；过期/关闭单列。耗时按同 approval_id 的第一次完整呈现到决定，报告 p50/p95 及样本数，重复渲染不增加分母，空样本显示 N/A。

每个已批准 Grant 关联其后的 scope violation、source conflict、异常执行、用户撤销和人工事故标注。至少 30 个真实决定才解释趋势；零拒绝且存在关联事故必须标记人工复核，不能说高批准率=安全。脚本夹具与真实用户样本分开。统计仅是诊断，不能由指标自动降低政策或替代机制测试。
