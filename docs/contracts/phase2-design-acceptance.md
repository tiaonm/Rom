# 第二阶段交付：仓库 Agent 的决策、契约与实施门

日期：2026-10-07；仓库级上下文补充：2026-10-08。基准：第一阶段 `ec06c12a7fbe2e1190ec27626c688ce5454f6e22`，独立分支 `codex/phase2-contracts`。第一阶段 PR 未合并时，本阶段 PR 以其分支为 base，避免混入第一阶段差异；不自动合并主干。

本阶段交付设计规范与文档校验，不实现 repo 工具、ScopeGrant、预算账户或新循环。文中的“设计确定”不等于运行能力已完成。第三阶段的全部 45 个验收项在清单中均为 `not_run`。

## 1. 交付物与确定的选择

| 交付物 | 已确定的内容 |
| --- | --- |
| [ADR-022](../adr/ADR-022-scoped-repository-agent-contract.md) | 新 profile 边界，008/017/018/013 的局部替代及 019–021 的兼容；保留账本、模型非授权等底线 |
| [工具与授权](repository-agent-tools.md) | R/W/V/X/H、Windows 句柄/别名验证、Intake/Grant/单次 Permit/独立发布、四工具严格格式和低信任结果 |
| [仓库级上下文](repository-agent-context.md) | 授权内静态索引、任务工作集、确定性裁剪、版本失效、缓存计量和逐片段来源 |
| [生命周期](repository-agent-lifecycle.md) | 16 个明确状态、根预算 12 维度、调用前预留、崩溃切点、取消竞态、发布恢复、审批效能 |
| [事件与证据](repository-agent-evidence.md) | 单根 TaskEvent、已有 schema_version 升为 2 的使用原则、旧数据兼容、拒绝 diff、独立验收、离线检查和声明边界 |
| [第三阶段验收规格 v2](phase3-autonomous-coding-acceptance.md) | F1–F7、A1–A5、B1–B7、N1–N8、K1–K18、三个真实项目和通过门 |
| [模型提案 Schema](repository-agent/model-action.schema.json) / [样例](repository-agent/model-action.examples.json) | 4 工具与 complete/澄清/申请范围三种非执行意图；7 个合法、12 个拒绝样例 |
| [双向覆盖清单](repository-agent/coverage.json) | 22 项设计要求与 45 项验收的双向对应，关联当前集成点；实现和运行证据不预填通过 |

## 2. 已消除的矛盾与六个缺口

| 问题 | 定论 |
| --- | --- |
| 工具结果是否能变成指令 | 冻结高信任规则/schema；低信任输出不直接 dispatch；新模型提案也须完整经过宿主检查，N4/K10 验证权限不变 |
| Windows“排除敏感资源”是否足够 | 不足；按明确清单、最终句柄身份和禁止别名/重解析点/竞争替换建立机制，黑名单仅辅助，B3/K2 验证 |
| 模型能否自己定义验收然后自证 | 不能；原测试/用户确认/机械断言分别标明来源；model_authored 不能冒充独立原测试，F1/F7/N7 验证 |
| 预算何时扣及中断如何算 | 先持久化预留再 dispatch，未知占用不退；根账户不因新任务/重启清零；B2/B6/N6/K8 验证 |
| 审批门是否只是仪式 | 区分 intake/scope/renewal/publish，保留批准/拒绝/到期、耗时和样本量，关联事故；空样本 N/A，K9 验证 |
| 并发开发如何纳入基准 | 从第一阶段精确提交新建分支；第一阶段与主干不改写；后续合并或新修改需重跑对应验证，禁止按工作区“最新内容”漂移 |
| 草案 N1 与读写分离矛盾 | 可读 R 大于可写 W；禁止读 R 外，不是禁止读 W 外 |
| A2 一次干预与独立保存矛盾 | 自主阶段额外干预为 0；intake/scope/publish 分别计，不隐去保存确认 |
| B1 取消后不再扣费 | 取消阻止后续 dispatch；已发请求可能收费，未知预算继续占用 |
| “有哈希链”是否等于已统一/完备 | 当前有 JSON 与 SQL 两路记录；新 profile 统一 SQL 根账本；历史不倒填，包校验不宣称外部完备性 |
| 仅 round verified 统计真实运行 | 还需 run、backend、产物及 Verifier 证据，失败真实运行也计；缺证据单列 unknown |

旧草案保存在 [draft v1](phase3-autonomous-coding-acceptance-draft-v1.md)，明确作废为实施依据。未修改历史 ADR 正文以制造“原来就允许”的错觉。

收尾时发现原桌面目录另有两份未跟踪的第二阶段草案；已只读比对、吸收机械风险判定/共享遮盖/旧普通日志标注等内容，并明确不同范围选择，见 [并发草案比对](phase2-concurrent-draft-review.md)。未覆盖或删除原文件，未将它们静默纳入本分支；本交付只有索引中的一份有效 ADR-022。

## 3. 第三阶段实施顺序（本阶段不执行）

| 顺序 | 必须交付 | 当前集成点 / 新模块建议 | 放行条件 |
| --- | --- | --- | --- |
| P3.0 | 冻结独立 fixture、原测试及三个真实项目登记，功能开关默认关闭 | backend/tests 新 fixture/acceptance 目录；先提交基线再写循环 | F1–F7 自检，输入/许可/测试来源明确；不能让被验收模型生成原始 oracle |
| P3.1 | 根事件、schema2 校验、预算表、Grant/operation 投影与迁移 | task_kernel.py、task_event_store.py、Alembic；新增 repository_task_store | A3、B2/B6、N6、K4–K8/K12 的持久化门；验证 seq/CAS/唯一约束和新旧兼容 |
| P3.2 | Windows 快照、独立验收清单、Intake/Grant/精确票据 | coding_workspace.py、ExecutionManifest；新增 repository_scope_policy | F3/F4/F6/F7、B3/B4/B5/B7、N1–N5、K2/K3；不可靠后端保持关闭 |
| P3.3 | 四工具与模型单提案循环、仓库上下文索引/版本/来源/计量、状态和取消 | coding_agent_service.py 解耦新 repository_agent_service；固定注册表 | S3–S6、B1/B2/B7、N4、K1/K10/K13–K18；无全量回退、无未知重放 |
| P3.4 | 事件/拒绝 diff/离线包、独立原测试 Verifier | runner_evidence.py、python_runner_verifier.py、activity_service.py | A1/A3/A5、B4/B6、N3/N7/N8、K5–K7；不以 UI 文案代替后端事实 |
| P3.5 | Scope/预算/恢复/审阅 UI、审批指标及新 profile 发布 | CodingTaskPanel/useCodingTask、coding_tasks.py；新鉴权路由逐项登记 baseline/policy | A2/A4、B5/B7、N2、K9/K11/K12；独立发布不被自动化吞并 |
| P3.6 | 45 项机制用例、3 个真实项目与已有回归、真实 Windows UI/LPAC | 按 coverage.json 逐项保存证据，失败亦统计 | 无必需项 skipped/unknown，完成率/费用/干预口径清楚，才可结束第三阶段 |

每个增量提交只在上一门成立后接通下一层；验证可先用确定性模型，但结果必须来自真实执行。不要先把旧无限循环改成工具调用后再补预算/账本。Windows 发布与路径能力若无法完成原生竞态验证，第三阶段保持未完成，不自动改为任意本机执行。

仓库上下文补充同样只在第二阶段固定设计；第三阶段按 P3.3 实现，禁止先接通无预算的后台索引。

## 4. 设计自检与完成门

```powershell
.\.venv\Scripts\python.exe -m pip install -r docs/contracts/repository-agent/requirements-validation.txt
.\.venv\Scripts\python.exe docs/contracts/repository-agent/check_contracts.py
.\.venv\Scripts\python.exe backend/tools/generate_contract_baselines.py --check
git diff --check
```

校验器验证 JSON Schema 合法性、正反例、45 个 ID 无遗漏/双向关联、集成点与文档链接存在、第三阶段状态没有提前报通过；它**不验证未来路径安全、预算或授权机制本身**。CI 的 source-contracts job 运行此校验，原有四项 CI 继续保留。

第二阶段完成条件：上述交付齐全且自检通过；22 项要求均有当前问题/目标契约/集成点/验收用例；无依靠“模型会遵守”或“之后再定义”的关键权限/预算决策；最终 PR 提交的既有 CI 与设计检查通过；工作区干净、PR 明确未实现第三阶段能力。最终 SHA/run 链接在 PR 描述中记录，避免用历史绿灯代替。

仍需第三阶段实际输入和实测的事项不是本阶段悬空决策：真实项目具体 SHA、用户实际费用额度、机器 canary 结果和模型表现必须在相应任务开始时采集；不满足已定准入规则就不放行。Windows/Provider 事实由实现时的原生/供应商证据验证，不用本设计文字代替实测。
