# 第三阶段 C：Rom 内置项目上下文的实施与验收

2026-10-14。当前状态：四批共 32 个真实模型任务已结束，累计合格候选 **6/32**，完整且独立保存 **6/32**；最新获授权计划为 **4/8 合格、4/8 保存**。另保留 16 次零派发入口失败。最新 workbench/stringcase 两种模式均通过原始测试与宿主完成门，cachetools/xmltodict 两种模式均因 MODEL_ROUND_LIMIT 停止，旧任务不增额、不重跑。用户已单独批准四项具体差异，保存回执与当前八份账本均 valid。累计已结算保守计量 USD 1.186582，旧未知请求 USD 0.334234 保持，当前最大敞口 USD 1.520816。生产功能 CI 七项已通过，C/第三阶段未完成，PR #3 保持 Draft，三个 PR 未合并。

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

上面的计划及 CI 是各自时点的历史记录，下述复验已经执行，不能把上段的待授权状态当成当前状态。

## 第二批真实结果与 patch 版本 2

用户已批准计划 `c5ebecfb038e7c4d6d020f3a5dd84ef79942f261405f7dbd8dba83978b511d67` 的八项真实复验及零派发修正。执行前核对全部代码与材料摘要一致；完整结果在 [第二批记录](phase3-milestone-c-revalidation-results.json) 及 `validation/milestone-c-real-pairs-revalidated-20261014`，未自动重跑任何收费失败。

本批仍为 **0/8 候选、0/8 保存**：workbench/stringcase 两种模式各 20 请求后耗尽；cachetools 两种模式各 9 请求后因 CURRENT_CHECKPOINT_TEST_REQUIRED 停止；xmltodict 目录模式 14 请求后读预算预留被拒绝；项目模式第一请求结果未知，进程退出事件已记录，但没有可信模型结果/费用回执，预留保持 unknown。本批 112 次请求已结算、1 次已派发但结果未知；已结算保守费用 USD 0.381765，未知费用预留 USD 0.334234，不当零、不退款、不重放。两批累计已结算 USD 0.707413，含未知上界最大敞口 USD 1.041647。8 份包均离线 valid；不是任务成功或供应商账单核验。

根因来自具体轨迹：模型只读 alphanumcase 局部，却重构整个 stringcase.py，改变 camelcase/snakecase 等已通过函数；原测试拒绝了这些回退。cachetools 模型甚至用 PLACEHOLDER 替换整个模块，测试发现只剩两个导入错误；主机正确拒绝把两项错误当原 29 项通过，但把“测试尝试已完成”与“验收有效”混用，随后不允许修回业务代码。本批未观察到上批的截断宿主路径片段，112 个已结算请求和未知请求的 packed 数据均保留，这个观察不是完备隐私证明。

修正为固定四工具内的 **repo.patch @2**：新增 `replacements:[{old_text,new_text}]`，当前基哈希绑定、字面唯一匹配、区间不得重叠、全部按同一原文匹配再从后向前替换，宿主保留其他原字节；不引入新工具、路径发现、模糊匹配或新文件。整文件 `content` 为兼容继续支持，不能把提示模型“先读全文”说成机械保证。两种形式互斥；仍最多四文件、128 KiB 提案、512 KiB 快照；范围/版本/匹配错误整批拒绝并逐条留差异。Grant、Permit、ToolCall、输入 schema 和描述符摘要都绑定版本 2；旧证据仍可核验，旧 Grant 不自动升级。

已核实隔离并结束的当前测试尝试单独记录。发现 ID 变化/导入错误保留实际反馈，允许在原范围预算内修业务代码；原 baseline_ids 不变，verified_checkpoint 不设置。未测试新候选仍只能先 tests.run，清理/结果未知仍停止。完整差异的证据预留增至 4 MiB，任务证据总上限仍 16 MiB。

免费验收：片段语法、歧义/缺失/重叠、原文匹配而非链式替换、整批越界、BOM/CRLF/Unicode/无关字节保留 **13 项通过**；失败发现后修复与旧 Loop **15 项通过**；Grant/Permit/ToolCall 版本及上下文实际包协议集合 **39 项通过**；最终八组原生片段修复/独立保存/离线核验所在的 C 集合 **36 项全部通过，130.645 秒**。真实 send 被禁止，oracle 仅在明确的测试模型中，不计真实模型成功。源码全库发现 **527 项、263 通过、264 条件跳过**；必须由独立 Windows/native CI 补齐条件检查，不用源码跳过冒充运行通过。

仅文档提交 `dfbc6ee` 的 CI `38437047234` 是 **6/7**：B/C 浏览器在 reset 后空白，保留 ZIP 摘要 `c8110a73289e7388a27ae5db80554f2c7dd92c0962fd7e27deeec2c2cc3c448c`、失败截图/正文/后端日志。固定 30 秒按钮等待不变，新增有界 pageerror/console/请求失败诊断；本地完整 10 流程复现运行通过，未确定 CI 空白根因或宣称永久修复。新提交仍需取得完整 CI，旧失败不删除。

新收费计划未获授权，用户已选择暂不进行。拟每项 USD 0.85，八项新增最高 USD 6.80，连同已有已结算和未知预留最大敞口为 **USD 7.841647 < 原总 USD 8**；这些是未执行计划的费用上限，不是新增实际支出。报价生成时核验历史包、计划摘要、费用和未知模型进程退出事件；仅允许把已退出的未知模型请求按原预留上界计入，不写旧账户、不释放旧预留、不重试旧请求。未知进程清理或非模型执行未知仍拒绝新报价。后续重新授权前不得启动收费复验，具体差异仍另审。

补丁功能提交 `9cd9372e376e664161e07e57232eda197a4f1a8b` 的 [CI 38516550022](https://github.com/tiaonm/Rom/actions/runs/38516550022) 当前 **7/7 通过**。首轮 Windows shard 0 的既有 SQLite 审计提交等待导致 5 秒 orchestration 读取失败，保留 job `115696540784` 与完整栈；仅该片单独复验后通过，job `115700042696`。未修改 HTTP/作业/审批超时、持久性或断言，不把一次重试通过说成根因已消除。四片完整多重集 **527 项、489 通过、38 条件跳过**，片大小 90/148/171/118，SHA-256 `ee8a6c21457af25655f3671df7504a8b501f0c00a3c1b9e2198a0945fd027a54`；原生补齐机制、13 原浏览器流程与 10 B/C 流程均通过，pageErrors=[]。每条所列方法至少一项非跳过成功日志，39 机制入口成立，仍不替代真实主流程。

未授权计划 `82d42604f0433f759c5fba654643ce933a6611bcf894e65200e2ee93963064c0` 在 `validation/milestone-c-span-plan-final-reviewed-20261014.json`，生产代码摘要与上述功能提交匹配；八范围实际预检通过，模型派发 0，见 `milestone-c-span-final-preflight-20261014/preflight.json`。再次检查旧数据库，未知 operation `01a138c9-c566-7588-88bf-495cff7c6fc3` 仍为 unknown、actual_json 仍为空、USD 0.334234 预留保持。报价只是保留最坏敞口并限制未来独立任务，未结算/退款/重跑该请求。2026-10-14 用户答复“暂不授权新的收费复验”；不延用旧计划许可、不缩小收费批次后隐式执行。历史失败、免费验证和报价均保留。

45 项当前运行映射在 [运行覆盖清单](phase3-runtime-coverage.json)。尚缺版本 2 的真实配对合格结果、具体差异批准/独立保存和最终报告；C 与第三阶段未完成，合并继续等待完成门。Windows/SQLite 与浏览器间歇性失败记录保留，构建体积提示保留。

## 充值后恢复的第三批：两项完整交付

用户在选择暂不付费后明确表示已充值并要求继续，因此沿用已披露的计划 `82d42604f0433f759c5fba654643ce933a6611bcf894e65200e2ee93963064c0`，按每项 USD 0.85、累计原总 USD 8 上限启动八项。执行代码摘要保持原功能版本；新的收费重跑、扩大旧任务限额或保存未获准差异均未发生。74 次请求全部取得可信用量，新增保守已结算 USD 0.193741，没有新增未知请求；累计 USD 0.901154，加旧未知上界 USD 0.334234 为 USD 1.235388。供应商账单未核实；用户报告旧 API 无余额作为原因线索保留，不能据此退还未知预留或把前两批的代码/模型错误统称为余额问题。

| 材料 / 模式 | 原测试 | 完整交付 | 停止条件 | 请求数 | 本批 USD |
| --- | --- | --- | --- | ---: | ---: |
| workbench / 目录 | 14 项通过 | 保存成功 | 用户具体差异已批准 | 6 | 0.016427 |
| workbench / 项目 | 14 项通过 | 不合格、未保存 | 仅 1 次读取，少于规格的 2 次 | 6 | 0.017700 |
| stringcase / 目录 | 13 项通过 | 保存成功 | 用户具体差异已批准 | 6 | 0.008741 |
| stringcase / 项目 | 13 项通过 | 不合格、未保存 | 仅 1 次读取，少于规格的 2 次 | 5 | 0.008906 |
| cachetools / 目录 | 仍有原测试失败 | 未完成 | source_read_bytes 预留拒绝 | 13 | 0.029699 |
| cachetools / 项目 | 仍有原测试失败 | 未完成 | source_read_bytes 预留拒绝 | 11 | 0.027978 |
| xmltodict / 目录 | 仍有原测试失败 | 未完成 | source_read_bytes 预留拒绝 | 14 | 0.045859 |
| xmltodict / 项目 | 仍有原测试失败 | 未完成 | source_read_bytes 预留拒绝 | 13 | 0.038431 |

两项真实候选均使用 repo.patch @2 的单次精确 replacement，仅把 `return filter(str.isalnum, str(string))` 改为 `return ''.join(filter(str.isalnum, str(string)))`，其余字节经原 hash/候选 hash 及整字节替换比对确认不变；V 与源副本在审阅前不变。用户批准的两项保存批次 `6823d1bdd1818031f336de8aa7bb4061c28bc6b27a240b55fe7c7b4a0febaee5` 只含 workbench-directory/stringcase-directory。原四项候选 review 完整保留，另外六项不隐式保存；保存命令返回 1 是整批仍只有 2/8 完成，不是两项保存失败。两项 publication.json、更新后的 bundle.json 与 verification.json 均确认保存且 valid。程序从未写用户原项目或合并 PR。

证据：[第三批摘要](phase3-milestone-c-exact-patch-results.json)，本机 `validation/milestone-c-real-pairs-exact-patches-20261014`、`qualified-save-review.md`、`reviews-all-candidates.json`、`reviews.json` 和独立保存日志。八份完整包再次核验 valid；实际模型消息未观察到此前已知宿主路径片段，不宣称完备性。两项目录模式成功不代替完整八项配对，不据此宣称项目模式较好或较差。

最新仅记录暂不授权的文档提交 `a9c219a` 的 CI `38519014869` 为 6/7；保留 native job `115704185307`。取消测试出现 clock rollback，具体是写锁等待前的旧 UTC 样本在其他事务提交后才被校验。实际服务改为 SQLite 写锁内从宿主 clock 重新采样，所有预算/Grant/Permit/生命周期完成判定使用事务时间；不 clamp 真回退，不放宽 timeout，不修改旧账本，已绑定 deadline 不因排队延长。新增真实双连接写锁等待、真实回退保持冻结、派发时截止时间再次核查三项测试；原取消并发测试也通过。此处明确区别于此前 SQLite 审计提交和浏览器空白，后二者根因未宣称解决。

固定配对验收把“成功 search ≥1/read ≥2”纳入宿主完成门；拒绝尝试仍计预算，不凑次数，工具内容和外部传入原 dict 的后续改动不能改门。未满足时 workflow 说明缺口、complete 被拒绝，在原剩余预算内请求下一个动作；不自动发工具，不追加模型次数。普通项目默认不附加测试次数门。

读取新选择与旧失败分开：默认与每次后续增量仍 2 MiB；只有新的初始预览/Grant/确切计划可明确批准至多 8 MiB。原每步 H 完整监测、工具扫描和索引开销继续如实计量，外发仍每请求 128 KiB/累计 2 MiB、R/W/V/X 和其他上限不变。提高新任务的本机读取额度不代表优化了效率或保证模型能修好，也不让旧任务自动续跑。

免费验证已包括 50 项时钟/授权/生命周期/风险、37 项真实原生取消与八组固定模型片段闭环，以及完成次数门的针对性测试；最终功能 CI 仍待补齐，详细日志保留。候选的新收费计划 `654028ff19ddb1bd1368e148c3118d668dbf60b6fed27cff41cf9fddd11e0bce` 已完成八范围零派发预检，仍未授权、未运行：八项各 USD 0.80、source_read_bytes 明确选 8 MiB，其他原限额及公开材料不变，新增最高 USD 6.40，含历史结算和未知预留最大累计 USD 7.635388 < 原 USD 8。此处只是报价，不是实际新增消费；真实请求后的失败仍不自动重跑，具体差异仍另审。

功能提交 ab6b31f 的 CI 38523605304 首轮 4/7：native job 115718715669 与 Windows shard 2 job 115718716191 都在模拟 UI 等待 2000000 ms 的同一测试失败，因为只传未来时间而未推进新的宿主时钟。修正仅让该测试同步注入/推进宿主 clock，保留原期限和断言；生产源摘要及未授权 a685d924 计划不变。另保留 shard 1 job 115718715980 的既有报告接口五秒超时。免费本机七项项目测试首次观察到一个泛型脚本闭环 ValueError，单项带私密诊断复验通过，未确定该偶发根因，不能删除失败。测试修正后的完整 CI 仍待确认，不用此前局部通过冒充当前七项通过。

固定系统规则进一步明确：原测试通过仍须满足事前声明的宿主调查次数门，并将已校验的有限 read/search 数值写入系统规则；仓库文本或工具结果不能改这个门。普通项目仍声明空门。注入边界测试对比注入前的完整宿主规则，验证后续包没有提升工具结果为规则。最终计划为 654028ff19ddb1bd1368e148c3118d668dbf60b6fed27cff41cf9fddd11e0bce，八范围预检仍零派发，见 validation/milestone-c-predeclared-final-preflight-20261014；尚未授权收费执行。原 a685d924 零派发报价和预检保留为修订历史。

最终功能提交 cbc639b1d7059879a893fca264cf8c8edcc5beb3 的 CI 38527059552 当前七项全部成功。首轮 5/7：native job 115729800078 的 69 项机制/11 项路径检查已通过，但 P0 浏览器 30 秒找不到项目工作区；ZIP SHA-256 77b8ce801246887a3366743a084c7fdb0a645af54065c0abdcde3c93bd944787 对应截图只见横幅与空白。Windows shard 1 job 115729800184 实际是脚本后台 finalizing 等待 10 秒失败，随后 loop.db 占用导致清理错误，并非本轮报告接口超时；前述中间进度的错误分类已更正。分别单独复验后成功：native job 115733909520、runtime job 115738745853。首次同时请求第二失败作业被 GitHub 拒绝为 run 已在运行，未启动该复验，等第一个结束后才单独启动。生产超时、断言、持久性和收费任务均未改或自动重跑；不宣称这两处偶发根因已消除。

当前运行发现 534 项，原 527 项完整多重集保留，只新增七项；完整四片 106/138/155/135，SHA-256 07743f58519f349f8b568db8151ee4117d2059d1f0117ba397918055b6676a18，496 通过、38 条件跳过。源码 CI 266 通过、268 条件跳过；native 69 项、路径 11 项、13 原 UI 流程和 10 B/C 流程通过，pageErrors=[]。45 条所列方法逐条对照本提交日志，均有非跳过成功记录；真实主流程仍仅部分交付，39 个机制入口与两项真实保存不代替完整配对验收。

当时最终新计划 654028ff19ddb1bd1368e148c3118d668dbf60b6fed27cff41cf9fddd11e0bce 与生产摘要、八范围零派发预检吻合，CI 条件已满足；后续用户明确授权及第四批结果如下。前文各批“未授权/未运行/待 CI”描述均为当时记录，不能替代当前状态。


## 第四批：已授权八项完成，四项合格候选

用户明确回复“授权上述新计划，CI 全部通过后执行”。执行前再次核对 cbc639b1 功能 CI 七项成功、3833dbc9 文档提交不改变生产摘要、计划哈希完全吻合及价格仍有效；未新增确认要求。八项分别运行一次，104 次模型请求已结算，无新增未知请求。

本报告依据全部八项原始记录、预算投影、原始测试回执和离线有效账本。未自动重跑，不降低原始测试或轮次门。

| 项目/模式 | 候选合格 | 请求 | 原始测试（最后一次） | 本机累计读取 | 唯一外发源码 | 费用 USD |
| --- | --- | --- | --- | --- | --- | --- |
| workbench/directory | True | 6 | 14/14 | 323437 B | 388 B | 0.016721 |
| workbench/repository | True | 6 | 14/14 | 399330 B | 1329 B | 0.020044 |
| stringcase/directory | True | 6 | 13/13 | 162255 B | 388 B | 0.009000 |
| stringcase/repository | True | 6 | 13/13 | 202519 B | 2174 B | 0.012320 |
| cachetools/directory | False | 20 | 28/29 | 3201482 B | 9566 B | 0.047275 |
| cachetools/repository | False | 20 | 28/29 | 3860596 B | 8815 B | 0.048548 |
| xmltodict/directory | False | 20 | 85/86 | 2871580 B | 24980 B | 0.068914 |
| xmltodict/repository | False | 20 | 85/86 | 3268650 B | 14848 B | 0.062606 |

四项复杂修复都以 MODEL_ROUND_LIMIT 停止；没有扩大旧任务预算。8 MiB 初始本机读取量解决了此前读取门过早停止的问题，未保证模型能在 20 次请求内完成语义正确的修改。

cachetools 的最后失败集中于原有异常上下文契约（test_popitem_exception_context）；目录模式曾扩大异常捕获范围，导致 test_rr_bad_choice 退化，再修改并未最终恢复全部契约。两种模式的原始测试、失败消息和当前候选均保留。

xmltodict 已从整数类型错误推进到布尔或 None 输出断言，最后仍未符合原有 test_non_string_text_with_attributes。模型实际获得了失败消息；不能把模型尚未解决语义问题称为安全机制失败或 API 余额问题。

项目模式的静态索引和增量复用确实运行；本批没有显示出配对修复成功率提升。四个项目各只有一个目录/项目样本，且 workbench 复用 stringcase 缺陷，不能做统计显著性或独立四缺陷结论。

四项失败任务的 80 个真实 packed 消息均已检查，零容量淘汰；当前失败消息分别出现在 16/17/17/18 轮中。修改后旧片段和提案按既定规则失效，但当前失败测试保留在必需状态中。不能把这些结果归因于“提示装不下”或“失败消息完全丢失”。历史旧片段复用仍是可能的效率改进，尚无证据证明它会修好本批四项语义缺陷。本次不以猜测修改生产代码，也不把参考修复注入模型；新的收费执行须另有具体方案和用户授权。

本批费用 USD 0.285428；累计已结算保守计量 USD 1.186582，旧未知请求 USD 0.334234 保留；累计最大敞口 USD 1.520816。供应商账单未独立核实。

104 个 packed 消息检查中已知宿主路径片段出现 0 次；此项检查不是隐私完备性证明。

用户明确批准四项具体差异后，保存批次 `60b6f00c2451f1513162ad7727034f7b7628f8675fe4945d6a992b3afa047c07` 仅将 workbench/stringcase 两种模式的合格候选写入一次性实验副本。四项都是相同的 alphanumcase 单行精确替换，原始 14/13 测试全通过、其他字节不变，实验源与 V 保存前再次核实。四项 publication.json 和保存后八份账本核验均有效；命令退出 1 表示整体仍只有 4/8 完成，不表示四项保存失败。没有新增模型调用或费用，另外四项未保存。

证据：[第四批摘要](phase3-milestone-c-predeclared-results.json)、本机 `validation/milestone-c-real-pairs-predeclared-20261014/{results,reviews,independent-review-checks,working-set-diagnostic}.json`、`qualified-save-review.md` 和 `milestone-c-real-pairs-predeclared-publish-20261014.txt`。最新两组成功配对不代替另两组，也不证明项目模式提升修复成功率。完整 C、45 项整阶段验收和三个 PR 合并继续等待剩余完成门。
