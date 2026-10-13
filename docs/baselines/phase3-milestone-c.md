# 第三阶段 C：Rom 内置项目上下文的实施与验收

2026-10-14。当前状态：首次 8 个真实模型任务已结束，完整合格结果 **0/8**；已修正闭环停滞与诊断披露问题，免费回归和功能提交七项 CI 全部通过，等待再次收费运行授权。C 和第三阶段均未完成。PR #3 保持 Draft；PR #1/#2/#3 尚未合并。此记录不把第二阶段设计清单中的历史 `not_run` 改为运行通过。

## 实际行为

普通本地项目无需 `.git`。Rom 在确认的 R 快照上运行固定 AST 程序，使用真实 LPAC/Job 的 5 秒、128 MiB 上限，不 import 或执行项目代码。符号、静态 import 和未解析状态进入低信任导航；初始消息无正文、无自动符号。导航只在 search/read 后提供相关文件及一跳静态邻居，至多 8 KiB、16 文件、每文件 32 符号，截断明确计数。无调用图完备性或“已理解仓库”承诺。

项目静态事实缓存与任务工作集分开。全服务静态缓存至多 2 MiB，按用户/已核实目录身份/相对名称/原 hash/parser/policy/redaction 区分；跨任务命中仍核查有效 Grant、R、当前字节，预留逻辑读取量，再重绑当前 checkpoint/来源操作并重算 import。缓存不保存目标、对话、授权、工具结果、源码片段或测试结论；重启冷启动。任务片段缓存独立有界，旧片段、提案和验证在 patch 后失效，未改文件只复用静态事实。

每轮包含固定规则、当前目标/目录/预算/Grant/checkpoint、当前候选 hash 摘要及当前验证。已获取的重叠片段机械合并并保留所有获取操作；按固定顺序淘汰历史、导航和可选回复，必需内容超限或供应商窗口未知时零模型派发。真实序列化字节、消息摘要、来源原字节区间和私密快照引用绑定同一 packed/permit/dispatch，模型请求仍先预留再调用；构包后换 checkpoint/Grant 不能派发旧包。

已确认外发唯一字节按 `(file_id, source_sha256)` 区间并集计量，新版本另计，符号/引用保守按声明完整行计。已组装但释放的包不成为已确认外发；未知派发另保留未知事实和预算。恢复仅重建已核验、已结算且非过期弃置的累计计量，不恢复活动片段/旧授权。离线核验检查实际 payload、消息、规则、来源 hash/范围、获取操作顺序和累计字节；原文缺失/扣留为 unavailable，伪造片段正文即使另算 payload 摘要也被拒绝。内部 hash 证据不证明无遗漏或外部真实性。

页面默认项目上下文，也可明确选目录模式；模式进入预览摘要，切换清除旧卡片和确认。运行页面报告实际模式、索引覆盖/缺失、重新核实后的复用数及已确认唯一字节。收费配对入口只使用冻结公开材料，不读取参考修复，停在独立差异审阅，不自动保存。

## 免费验收

| 检查 | 实际结果 | 本地证据/复现入口 |
| --- | --- | --- |
| 全部后端，ASTRACORE_RUNTIME_SMOKE=1 | **514 项：476 通过、38 条件跳过，409.971 秒** | `validation/milestone-c-full-runtime-final.txt`；`unittest discover -s tests -p test_*.py -v` |
| C 上下文 + Loop + 本地项目 + B 控制/保存 + 风险，真实 LPAC/SQLite | **75 项全部通过，119.898 秒** | `validation/milestone-c-native-release-candidate.txt`；同时置 ASTRACORE_RUNTIME_SMOKE/XINGSHU_CODING_LPAC_SMOKE=1 |
| 新 C 机制测试 | **29 项**，包含在上述发现和原生集合中，不重复累加通过数 | `backend/tests/test_repository_context.py` |
| 前端回归/生产构建 | **21 项通过，9.94 秒构建成功** | `validation/milestone-c-frontend-final.txt`、`milestone-c-build-final.txt` |
| 原有真实 Edge 流程 | **13 条通过，pageErrors=[]** | `validation/milestone-c-original-browser.txt`；`frontend/tools/p0-ui-smoke.cjs` |
| B/C 真实页面、API、NTFS、LPAC、独立 CLI 导出核验 | **10 条通过，pageErrors=[]**，明确固定测试模型，0 外部请求 | `validation/milestone-c-browser-context-reviewed.txt`；`frontend/tools/repository-b-ui-smoke.cjs` |
| 冻结夹具真实原始/参考测试 | **14 原测试 ID，恰好 1 原始失败，参考全部通过** | `validation/milestone-c-fixture-native/summary.json`；`repository_fixture_preflight.py` |
| 冻结三个真实项目原始/参考测试 | **stringcase 13、cachetools 29、xmltodict 86；各恰好 1 原始失败，参考全部通过** | `validation/milestone-c-project-baselines/summary.json`；`repository_baseline_preflight.py` |
| 设计及旧契约基线 | 7 合法/12 拒绝样例、22 需求、45 用例、39 链接有效；基线检查通过 | `validation/milestone-c-design.txt`；设计验证不证明运行通过 |

发现多重集 SHA-256：`c40f95e80d60fd405049da9d72b251b0a49c9ad72c9131d9ac45edee0aa750c0`，四片分配 136/125/133/120。CI 必须证明完整分配覆盖该多重集，并在独立原生 job 补齐平台条件检查；不把源码 opt-in 跳过混同 Windows 实际通过。

29 项覆盖恶意 AST 不执行、BOM/CRLF/Unicode 坐标、编码/语法/上限、R 内歧义、一跳/淘汰/零初始正文、跨版本计量、缓存隔离/上限、跨真实根账户的静态复用与再次计量、增量重建、撤销/构包竞争、索引预算预留、已知失败降级/未知清理停止、实际 LPAC 限额，以及离线释放/未知/累计/缺失/伪造来源。原有 B 的实际进程死亡切点和保存恢复同步回归。

保留本轮失败：私密快照引用曾指向无原文的中间包，已改为直接指向实际原文包；旧脚本模型未声明供应商上下文上限，已补齐显式测试协议，不放宽未知窗口拒绝；扩充测试曾只改变 requested_mode 却断言实际 mode，已修正测试初始化；Edge 的 Ant Design 控件标签同时匹配两个元素、内部输入被可见标题遮挡，改为正常点击可见控件标题。日志分别保留在 `milestone-c-context-tests.txt`、`milestone-c-native-integration-final.txt`、`milestone-c-context-boundaries.txt`、`milestone-c-browser-context*.txt`。Sandbox 的 Node 父目录 EPERM 改在正常本机权限运行，没有改检查断言、HTTP/作业/审批超时或 SQLite 持久性设置。

## 尚未完成的门

K18、真实主流程 A1–A5 及整阶段最终报告需要 **8 个真实模型任务**：workbench/stringcase/cachetools/xmltodict 各目录和项目上下文一次，同模型配置/目标/预算、不同独立根账户，所有失败保留分母，无自动重跑。workbench 有 60 文件，但 **R 仅 57 文件、22115 原字节**；三个合成禁读文件共 149 字节不进入上下文，也不用于扩大 S3 的 50% 分母。来源阈值按 R 原字节计算。

每任务最多 20 模型请求、40 工具调用、30 分钟、USD 1；总上限 USD 8。新的有限输出容量与有时效价格依据见 [费用说明](phase3-milestone-c-pricing.md)，代码与材料摘要在零请求预登记计划中。此前 A 的批准不替代这 8 个任务的外发/费用批准。具体差异产生后另行批准，保存仅落入实验副本，不能由模型输出替代人工决定。供应商响应名/用量分别记录，账本保守费用不冒充供应商账单或固定模型权重。

用户已明确授权 8 个配对任务及总上限 USD 8。首批计划 `508b0a29f3c4b0f996f36bfbb4de7e8b67e8e25e5afa34b2cb017e5f138bc76d` 的 8 次入口尝试全部在创建 Task/ScopeGrant 前因 `PATH_UNSAFE` 停止：实验驱动传入 Path 而安全接口要求字符串。保留 `validation/milestone-c-real-pairs-20261014/{plan,results,reviews}.json` 和日志，分母 8、成功 0、真实模型请求 0、费用 0；不能删除记录或算作真实模型配对成功。

修正驱动的内部目录类型后，真实本地 Intake 预检进一步发现原实现把“目录所有 .py”误认为 X：冻结夹具有 R 内不执行的示例及清单外合成秘密 .py，不能扩大原 X 的 7 文件/32 文件上限来通过。Intake 现遵守已确认 X，W/V 必须在 X 内，Runner 只物化 X，不挂载原目录、R\\X 或清单外文件。新依赖不在 X 时固定测试失败，需重新确认范围。真实 8 范围 Intake/预览全部通过、无 ScopeGrant/执行/模型调用；新增真实 LPAC 验收证明工作树恰好为 X、14 原测试恰好 1 项失败、清单外 private_settings.py 不在执行副本。证据：`milestone-c-entry-preflight-fixed-20261014/preflight.json`、`milestone-c-entry-native-accepted.txt`。预检和测试失败日志保留，未改路径/敏感资源安全边界。

新增两项入口边界测试后，当前发现为 516 项，C 测试为 31 项；上表 514/29 的结果是入口修正前真实历史运行，不能冒充新提交全库结果。最终功能提交须再取得完整 CI。按“不自动重跑”的约定，重新启动收费批次需用户确认；同一公开材料、R/W/V/X、模型/工具/时间/费用上限不变，首批没有占用 USD 8。

已获重启批准的第二批计划 `2dce7c71197356fd415092b241327367ca4336c201b9bee5deeb582baed17668` 又在 Intake 审批记录时停止：驱动误用 `decide(..., approval_id=...)`，实际接口要求完整 card。8 个准备 Task 已创建，但 model_requests 预留总数、模型进程启动事件均为 0，费用仍为 0。保留 `milestone-c-real-pairs-fixed-20261014` 全部记录和失败包；两批共 16 次入口尝试全部失败，不能从实验历史删除。此前一次不匹配计划摘要的 CLI 调用由 guard 拒绝，未创建实验目录/Task，日志单独保留。

修正后三处审批调用统一使用完整 card。为避免再用收费实验探测接口，扩充实际驱动测试：同一八范围 run 入口、真实原生基准、search/read/patch/tests、review/export、独立 publish 和再次 verify 全部跑通，8/8 候选及 8/8 保存有效；模型由测试专用 oracle 固定返回，真实 send 接口被断言禁止，审批标为 synthetic，不计入真实模型成功。该单项真实端到端测试运行 122.183 秒，见 `milestone-c-entire-driver-native.txt`；生产驱动仍不读取 reference 修复文件，reference 仅由明确标记的测试模型使用。

原生失败诊断确实包含宿主绝对临时路径，已在模型可见的 test cases 视图替换为相对 `<execution-root>/` 或 `<host-path>`，并执行凭据脱敏；原始 stdout/JUnit/native 报告与哈希保留在私密证据中。真实验收同时断言外发诊断无盘符路径、私密报告仍有原文。补充回归 **55 项全部通过，41.951 秒**，`milestone-c-entry-disclosure-final.txt`。Intake 修正后的全库真实运行 **516 项：477 通过、39 条件跳过，425.686 秒**，`milestone-c-full-runtime-entry-final.txt`；该全库运行启动后只继续修正批次驱动及扩充上述 native 专用用例，因此最终精确功能提交仍以七项 CI 为门。

该次发现多重集 SHA-256 `18d295682b9147484a3d0f6e8ad7411c6b4304b667ed389c3b38939e82e424e3`，四片 146/128/118/124。计划 `8b5c6a7cc3cd1a81247765531ead80da11a2ac8e0a29af104d26183d25c9e8f7` 随后获得用户明确授权，包含零派发入口修正；冻结材料和范围不变。

## 首次真实模型结果与必要修正

执行提交 `7353f9a8a444db4bb36005765342abb7e6045c56`，目录 `validation/milestone-c-real-pairs-verified-20261014`。逐任务可审查摘要及私密包摘要在 [真实结果清单](phase3-milestone-c-real-results.json)。共 **124 次模型请求、USD 0.325648 保守计量**；供应商账单未核实。响应均记录 deepseek-flash 及实际 fingerprint/usage，不声称固定权重。8 份离线包核验 valid，但这不证明任务完成、证据无遗漏或外部真实性。

| 材料 / 模式 | 停止原因 | 模型请求 | 保守费用 USD |
| --- | --- | --- | --- |
| workbench / 目录 | 20 轮耗尽；未运行修复后测试；唯一来源字节也超过 R/2 | 20 | 0.061280 |
| workbench / 项目上下文 | 重复 request_id 保护停止 | 14 | 0.049433 |
| stringcase / 目录 | 第 20 次请求运行修复后测试，13 项通过；预算结束前未提出完成或独立保存 | 20 | 0.039603 |
| stringcase / 项目上下文 | 20 轮耗尽，未运行修复后测试 | 20 | 0.048925 |
| cachetools / 目录 | source_read_bytes 预留被拒绝 | 12 | 0.025267 |
| cachetools / 项目上下文 | source_read_bytes 预留被拒绝 | 11 | 0.023144 |
| xmltodict / 目录 | source_read_bytes 预留被拒绝 | 14 | 0.039235 |
| xmltodict / 项目上下文 | source_read_bytes 预留被拒绝 | 13 | 0.038761 |

完整合格候选和独立保存均 **0/8**。此前 16 次零派发入口失败另列；包含入口在内总尝试 **24 次**，不可删除失败或把一次修复测试通过当成配对实验成功。未自动重跑收费任务。

真实轨迹暴露上下文缺陷：连续旧 assistant 提案缺乏对应工具反馈；patch 后失去历史基准提示和明确的下一步。模型反复读同一区段，较大项目的逐操作原项目监测同时被如实计入 source_read_bytes，最终达到 2 MiB 上限。不能把监测读取改成免费或放宽预算来掩盖停滞。

现采用 `packing_version=2`：最近两条提案分别与真实反馈配对，末条消息给出当前 checkpoint、用过的 request_id、候选/计数及宿主工作流；离线核验对照原工具结果和用量，重算 payload 摘要也不能伪造配对。旧源码片段和“当前验证”仍在 patch 后失效，初始失败仅作为显式历史基准保留。成功 patch 后宿主拒绝先 read/search/patch，必须测试当前 checkpoint。所有授权、工具白名单、20 请求/40 工具/30 分钟及读取/输出限额保持。

另外，原生报告先保留异常最后 500 字符，可能截掉路径盘符。xmltodict 的 **27 个已派发 payload** 包含截断宿主临时目录片段，原盘符正则未识别；这属于实际披露视图缺陷，不能称本批隐私全部通过。现对恰好 500 字符的截断诊断删除首条不完整行，再做路径和凭据遮盖；完整 stdout/JUnit/native 报告仍保留在私密证据。已新增反例检查，不把账本 valid 当成隐私验收通过。

免费验证：无真实密钥的同一八组原生驱动修复/独立保存/离线核验通过；随后改为由实际 payload 的 counts/workflow/checkpoint 驱动测试模型，明确禁止真实 send，八组仍通过。费用收窄与历史费用结转版本的 C 原生集合 **35 项全部通过，125.753 秒**，见 `milestone-c-native-context-cumulative-budget.txt`；追加伪造配对反例后的机制回归 **36 项，34 通过、2 原生条件跳过**，见 `milestone-c-transcript-cumulative-boundaries.txt`。这些是机制证明，不能代替真实模型复验。

CI `38430589626` 的 source/frontend/Windows shard 0–2 通过，native 因合成测试错误依赖本地真实密钥失败，shard 3 因隔离后端 30 秒启动超时失败。测试现使用明确模拟 provider 的预览；启动超时补充日志并保留 30 秒失败门，本地单项复验 20.054 秒通过，未证实 CI 启动根因已消除。原失败日志保留；修正后的精确提交必须重新取得七项 CI。

再次收费运行需要新授权。计划先核验本批八份历史包与已结算费用，未知费用拒绝生成新计划；新每任务成本收窄为 USD 0.95，八项最高 USD 7.60，与已计量 USD 0.325648 相加最高 **USD 7.925648 < 原总上限 USD 8**。新预览、Grant 和账本均绑定收窄后的整数预算，不能仅在报告写一个上限。具体差异仍需另行批准。本节不声称修正后的真实模型行为已通过。

## 修正提交的独立 CI 与待批准计划

功能提交 `a9d4680e1cb955c614d7293705f26134db9347bc` 的 [CI 38435184748](https://github.com/tiaonm/Rom/actions/runs/38435184748) **7/7 全部通过、第一尝试**。Ubuntu 源码发现 522 项：261 通过、261 条件跳过；Windows 四片完整覆盖同一发现多重集，共 **522 项、484 通过、38 条件跳过**，片大小 112/119/151/140，SHA-256 `998805f53efa7858a9ab31c496425ad24c3f342bfbe9704d4d578e93d25e1533`。原生独立 job 无条件跳过，包含 68 项项目/保存/恢复/C 验收及真实逃逸向量；13 条原浏览器流程和 10 条 B/C 浏览器流程通过，pageErrors=[]。前端回归与构建通过。各组有重叠，不能把通过数相加当覆盖量。

逐条核对 45 项所列方法的真实 CI 日志，39 项机制入口均至少有一次非跳过成功执行；这不代替真实主流程 A1/A2/A4/K18。A3/A5 的本批八份账本 valid 单列，修正后主流程仍待复验。隐私披露问题作为独立授权条件阻断项记录，不能误挂到 K15（K15 验证缓存/版本失效）。39 个机制入口的通过不证明新增收费任务将成功，也不证明第三阶段完成。

最终零派发计划 `c5ebecfb038e7c4d6d020f3a5dd84ef79942f261405f7dbd8dba83978b511d67`，本机文件 `validation/milestone-c-revised-final-plan-20261014.json`。同一 workbench/stringcase/cachetools/xmltodict 各目录/项目模式一次，R/W/V/X、目标、20 次模型请求、40 次工具、30 分钟及其他原限额不变。每项 USD 0.95，八项 USD 7.60，加历史已计量 USD 0.325648 最高累计 USD 7.925648。私密历史账本重新核验并核对已结算费用，计划记录历史结果摘要；未知费用不能当零。新计划全部生产代码摘要与当前功能提交吻合。八范围实际 Intake/预览预检通过，模型派发和费用为 0，证据 `milestone-c-revised-final-preflight-20261014/preflight.json`。尚未获得该收费重跑授权，不隐式延用失败后的上一批许可。

45 项当前运行映射在 [运行覆盖清单](phase3-runtime-coverage.json)。尚缺修正后的真实配对结果、合格候选的具体差异批准/独立保存和最终报告。C 和第三阶段未完成，合并继续等待完成门。Windows/SQLite 间歇性等待仍为 [B](phase3-milestone-b.md) 已保留风险；本次通过不证明永久消除。构建体积提示保留。
