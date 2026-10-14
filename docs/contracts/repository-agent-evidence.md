# 事件、证据与独立验收契约 v1

状态：第二阶段规范，运行实现待第三阶段。[ADR-022](../adr/ADR-022-scoped-repository-agent-contract.md) 的统一账本要求以本文为准。

## E1. 当前事实与统一方式

基准 `ec06c12` 有两条记录路径：`TaskEventStore` 的数据库事件信封使用 `previous_hash` / `envelope_hash`；`CodingWorkspace.save` 的 JSON 事件使用 `previous_sha256` / `sha256`。二者不能因都有哈希就视作一条链。`TaskEventStore.verify_chain` 当前检查前序哈希和信封，尚未显式断言序号从 1 连续、非空及与投影头一致。编程记录原地保存整个 JSON，也不等价于数据库 append-only 约束。

第三阶段为新 profile 只创建一个根 Task，全部 Grant、预留、动作、结果、验证和发布事件均进入 TaskEventStore。新增 root account / Grant / operation / repository projection 等表通过 Alembic 迁移；投影与事件 CAS 同事务。大载荷由现有可删除 payload 模型管理，文件产物仅保存内容引用。旧 CodingWorkspace JSON 是 legacy source，新 profile 不向它做第二套授权/预算写入；activity/history 读取新投影。

旧数据保留旧 schema，不重算哈希、不修改历史、不编造缺失字段。旧任务只按旧策略查看/继续；若用户切入新 profile，创建关联根任务和新 Intake/Grant，事件注明 `legacy_import`、源文件摘要与已知缺口；旧已用预算未知则不能猜成零后自动续作，用户明确建立新计费基准并显示旧累计未知。无新授权不能自动迁入新循环。

遗留 audit_logs 仅标为普通日志，不展示链校验徽标；活动页区分“有链记录未校验 / 声明范围完整性校验通过 / 仅普通日志 / 证据缺失或校验失败”。原生 `test_report_trust=guest-reported-not-semantic-proof` 语义继续保留，新增测试作者来源不能把它升级为语义证明。

## E2. 事件信封与版本

复用已有 `TaskEvent.schema_version`：历史继续为 1；新 `agent.*` 事件为 2。不新增用途重复的 event_schema_version。TaskEvent 的身份/序号/前序/载荷字段不改名；新语义放入版本化 payload。仅升级本文文档不改变运行时 schema。

schema 2 公共 payload：`root_task_id, operation_id?, round_id?, grant_id/version?, resource_manifest_sha256?, checkpoint_id?, request_id?, parameter_hash?, reservation_id?, evidence_refs[], policy_version, reason_code?, source_kind`。问号字段按事件类型适用；不适用必须 null 并有明确类型规则，不能造虚假 ID。事件 occurred_at 是宿主记录时间，实际观察时间另在载荷 observed_at；模型时间只属不受信数据。

新 payload/manifest/规范参数使用 UTF-8 JSON、按字段名排序、紧凑分隔符、保留 Unicode；拒绝重复键、非有限数值，计数/预算用整数，时间用 UTC 整数毫秒。哈希为原规范字节 SHA-256。信封沿用现有 `_event_hash` 字段集与 UTC datetime 的 ISO 格式；不改变旧序列化来追求统一。校验向量：`{"schema_version":2,"sequence":1,"task_id":"fixture-task"}` 的 UTF-8 SHA-256 为 `55e9e80f2c2e3cff0b79e469085aba3a9ecfe5429c33383b9b72b5aaa9bdaadb`。此短向量仅校验编码约定，不是完整事件。

| 事件族 | 必需关系 / 事实 |
| --- | --- |
| agent.intake / snapshot | 用户动作、允许扫描范围与限额、资源身份、快照摘要、测试清单引用 |
| agent.grant.issued / revoked | Grant 完整载荷摘要、用户动作、版本、root account；撤销原因 |
| agent.approval.presented / decided / expired | approval_id、类型、显示卡摘要、时间、用户决定；无模型代填 |
| agent.operation.reserved / dispatched / settled / released / unknown | operation_id、request_id、Grant、预留各维度、计费依据和计量来源；每次状态迁移合法且一次 |
| agent.context.indexed / invalidated / packed | 索引/包摘要、策略/解析器版本、checkpoint/manifest、来源区间载荷引用、计量/淘汰原因；model dispatch 引用匹配 packed 事件，详见 [上下文契约](repository-agent-context.md) |
| agent.model.result | round_id、provider/model/config hash、消息/原文引用、实际或未知 usage、late_discarded；不把其 summary 当证据 |
| agent.tool.proposed / rejected / result | ToolCall、宿主工具版本、输入哈希、来源 round、范围、permit/nonce 摘要、结果或拒绝规则 |
| agent.patch.rejected / applied | 父/新 checkpoint、每条 edit 的基准/提案摘要与差异引用、applied=false/true；拒绝不建立部分新版本 |
| agent.verification | run_id、执行 backend identity、pre/post canary、进程事实、原测试基线、发现测试 ID 集、结果、清理事实、Verifier 版本 |
| agent.state / recovered | 前/后状态、触发操作、取消 epoch、独立恢复事实及原未知事件引用 |
| agent.publish.requested / file / completed / interrupted | ReviewApproval、差异/备份/源快照引用、每文件写前后事实、未知项与最终核验 |
| agent.payload.deleted | 被删除引用、原摘要、删除原因/时间；不删除账本元数据和计量 |

模型 request、工具 call、Runner run 三种 ID 不混用；一个 model.result 最多生成一个提案，tool.result 的 causation 指向对应调用，verification 指向 run 与检查点。相同请求键返回原引用，不追加伪造的第二次执行事件。附件应可删除且独立限额；append-only 元数据不包含源码、密钥、完整绝对路径或原始拒绝内容。

## E3. 拒绝差异与隐私

模型输出接收前已预留 ≤128 KiB 原文及差异证据空间。对有效 JSON 的整个 edits 列表逐条保存规范 diff：允许读取的文件保存旧/提案差异；超出 R 的目标不得为了制作 diff 读取原文，记录 `before_unavailable: scope_denied` 和完整提案新增内容。重复/非法字段保留原始候选引用并记录 schema 错误；不能只有“失败”二字。整批拒绝，applied=false。

原文和精确 diff 作为私密、可删除载荷，访问需控制会话和用户明确查看；默认模型反馈/活动页只给遮盖版、规则 ID 和任务内路径摘要。云外发不包含私密未遮盖拒绝载荷。若内容过大超出已宣布接收上限，在达到上限前终止流，记录 retained_prefix/truncated、实际已接收字节；这种情况称“超限未完整接收”，不能声称保存了未接收的完整补丁。有效、限额内的被拒绝补丁必须逐条完整保存。

证据写失败=停止，不得先产生副作用再省掉记录。删除后保留 tombstone 与原 hash，验证报告标 content_unavailable；“缺失且无删除事件”必须报告错误，不能同样解释为隐私删除。

## E4. 验收来源与执行事实

AcceptanceManifest 在模型工作前固定：`criteria_id, author_kind, source_ref, user_confirmation_id?, baseline_hashes, protected_dependency_ids, discovery_profile, expected_test_ids, result_interpretation`。

- author_kind 仅 `project_original / user_confirmed / host_derived / model_authored`。
- 原有项目测试来自基准提交及用户批准的测试清单，作者独立于被验收模型；更改测试需求需用户重新确认新基准，旧结果失效。
- host_derived 仅允许机械检查（入口能启动、声明输出存在、结构/哈希匹配），不能机械宣称业务语义正确。
- 模型可建议验收条件和补充测试，但只有用户明确确认后条件才成为 user_confirmed；其自行编写的测试仍标 model_authored，不能借确认动作伪装 project_original。
- V 保护测试代码、测试加载配置、被测试发现引用的辅助文件；标准 unittest 第一版使用冻结的文件/测试 ID 清单，拒绝自定义 load_tests、非静态可判定的发现钩子或未知外部依赖。`conftest.py` 不是 unittest 发现机制，夹具 F7 使用明确的 unittest 辅助模块。

真实执行成立需运行清单/实际 backend、run_id、输入哈希、原测试和发现 ID 匹配、Runner/Verifier 结果、清理事实齐全。进程退出 0 或 `round.status=verified` 单独都不足。判定分别输出 `executed_real, verifier_passed, independent_tests_passed, user_accepted, published`，不得合并成一个 success。

JUnit/stdout 来自受测运行域，本身仍是不受信产物；宿主校验清单/数量/关联，不把测试打印的“成功”当作 OS 隔离事实。Python 业务代码与测试同解释器执行，独立测试来源不意味着能证明任意恶意业务代码无法干扰测试语义；第三阶段仅声明指定基线的观测结果，人工业务验收和后续变异/更强独立 oracle 仍有必要，不能宣称语义正确性完备。

历史统计分别列出：请求次数、已证实启动次数、具有原生执行证据的运行次数、隔离验证通过次数、测试通过次数、模拟次数、证据不足次数；按 run_id 去重，不用可选 operation 标签或仅“verified”轮次统计实际执行。失败但真实执行过的 run 仍计实际运行，不能仅统计成功。

## E5. 离线证据与准确承诺

EvidenceBundle 包含 manifest（schema、根任务、scope、序列起止、数量、首尾 hash、所有载荷/产物引用及摘要、tombstone）、事件信封、允许导出的载荷、Grant/预算/状态摘要、原始独立测试清单、全部相关 run 证据和发布记录。默认私密源码不导出，明确标 withheld；用户可单独授权完整导出。内部签名票据密钥永不导出。

离线校验必须：

1. 对声明从 1 开始的完整任务包检查非空、无重复、序号连续、previous_hash 首尾相接、逐信封哈希重算，并与投影/导出头计数核对。子区间包声明其缺失前后文。
2. 校验全部引用存在或有明确 withheld/deleted 原因，重算可用载荷/文件摘要；同一 operation/Grant/run 的关联和必需阶段完整，无孤儿 completed 或重复结算。
3. 重算账本累计/预留和 Grant 版本，核对授权发生在 dispatch 前、拒绝无副作用、发布需要独立批准，模型 authored 测试不计独立通过。
4. 输出逐项 valid/invalid/unavailable 与失败序号；没有产物的“通过”声明无效。原始字节保留 CRLF/LF/BOM，不能规范化后假称字节一致。

离线包能发现**包声明范围内**的断链、缺项、关系错误和产物不匹配。攻击者若控制宿主并重写整包、尾部及 manifest，单靠本地 hash 不能证明没遗漏或来源可信；必须明确 `completeness=not_attested, external_authenticity=not_attested`。第三方签名/外部锚定另立交付，不假设现有内部 HMAC 可供公众验证，也不为此废弃内部 HMAC。

## E6. 原第一阶段待核实项的处理

第一阶段记录证明测试矩阵与具体 LPAC/UI 场景通过，没有提供用户全部历史任务的取证报告。第二阶段不补造历史结论：

- 事件链：上述双存储与序号验证缺口已由代码确认；第三阶段要对新任务逐事件校验并加入断链/缺序/空链/尾截断反例。未经用户指定的数据集，不声明历史全库链完整。
- 隔离运行次数：改用 E4 的多指标定义；对旧数据缺 run/证据者标 unknown，不因字段存在而认定执行过。
- 测试口径：以 [第一阶段记录](../baselines/phase1-2026-10-07.md) 和最终 CI 为依据，不再引用 256/88 的旧数字。

这三项作为第三阶段报告的来源边界保留；未验收的历史完备性不构成本阶段能自动承诺的新能力。
