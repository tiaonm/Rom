# 仓库工具与授权契约 v2

状态：第二阶段规范保留，2026-10-14 在第三阶段 C 修订 repo.patch 输入；整阶段运行验收尚未完成。唯一适用 profile：`repository-agent-v1`，依 [ADR-022](../adr/ADR-022-scoped-repository-agent-contract.md)。文中“必须”是实施要求，不是当前代码已经满足的声明。

## T1. 三个信任域与资源清单

用户在可信 UI 选择本机目录，宿主只展示名称、类型、大小等准备信息，不读取正文、不执行项目。另一次明确的“允许本机扫描这些文件”动作才产生 IntakeConsent；宿主在该范围内建立快照及哈希，不把正文交给模型。UI 必须显示候选相对路径，默认不选敏感/不支持文件，禁止整磁盘根或用户主目录。扫描本身受 128 文件 / 512 KiB 原始字节、2000 目录项、深度 8、30 秒上限约束；超限拒绝并请求缩小，不截断后假称完整。此准备动作也写入根任务事件。

宿主构造并让用户确认不可变 `ResourceManifest`：

| 字段 | 定义 |
| --- | --- |
| manifest_id / version / sha256 | 宿主 ID、正整数版本、规范序列化摘要 |
| source_root_identity / snapshot_id | 原项目根的最终路径、卷/文件 ID；固定快照 ID；模型只见后者 |
| R | 允许模型读取的 file_id 集合；每项绑定相对路径、原始字节哈希、大小、最终文件身份 |
| W | 允许修改的已有业务 `.py` 文件 ID，1–4 项，W ⊆ R；第一版不允许新建、删除、重命名 |
| V | 独立测试、测试加载器、配置和辅助数据的完整保护清单；与 W 不相交 |
| X | 固定测试执行需要的 `.py` 输入，X ⊆ R，包含 W 和全部 V；非 Python 测试资产在本 profile 不支持，拒绝或重选项目 |
| H | 宿主允许扫描并监测的全部文件及目录项快照；包含 R，可含不发给模型的非执行文本；敏感正文不得进入 H，只保存被排除项身份/元数据 |
| redact_policy_version / discovery_manifest_sha256 | 凭据处理策略及固定测试发现闭包版本 |

模型只从宿主 file_id 清单选取；没有“任意路径读”后门。R/W/V/X 中内容来自工作快照，R\W 文件只能读；原项目不是模型工具根。H 内正文可逐文件比较，H 外只能声明未审计；不得宣传整个任意仓库字节全被监测。目录项变化/纳入范围的新增删除、R/V 内容变动或身份变化触发 source_conflict。测试闭包不能确定时停止等待澄清，不猜测为安全。

本地 Intake 的 X 是用户确认的执行闭包，不等于原目录所有 `.py`。隔离 Runner 只物化 X 的原始/候选字节，不挂载原项目、R\\X 或清单外文件；W/V 必须在 X 内。未获准依赖不能被自动纳入，缺失依赖导致固定原测试失败并要求用户重新确认。只读 AST 索引可解析 R 内不属于 X 的源码，但不得执行它们。

枚举发现清单外链接或疑似凭据项时只标记 excluded，不追随/发送；试图把它纳入 R/X 才拒绝该候选清单。获准文件后续变成链接必须立即拒绝。root/account 在 Intake 前只分配元数据；Intake 的读取/时长/证据消耗也写同一根账户，后续 Grant 不清零。

## T2. Windows 路径必须靠机制成立

允许清单 + 明确的名称策略 + 句柄解析后校验。`Path.resolve`、大小写折叠、后缀检查或黑名单单独使用均不充分。

1. UI 接受本机盘符绝对根；模型只接受 file_id。拒绝输入中的 UNC、设备路径 `\\?\` / `\\.\`、NT 命名空间、ADS 冒号（盘符除外）、NUL、保留设备名、尾随点/空格、空段、`.` / `..`。不用 URI 解码补救非法路径。
2. 文件名须已为 NFC；不自动改名或折叠为另一个文件。以 Windows ordinal 忽略大小写规则查重，并额外拒绝 NFC/大小写碰撞及开启目录大小写敏感语义的目录；不把 Python casefold 当成 NTFS 身份。相似字形只是 UI 风险提示，不构成同文件判断。
3. 8.3 别名不作为授权标识；宿主打开后取长名称和最终句柄路径，与原选择的规范名称及卷/文件 ID 一致才纳入清单；短名或别名歧义拒绝。OS 返回的 `\\?\` 最终路径仅由可信 API 结果转换，不让用户扩展前缀绕过输入规则。
4. 每级目录与叶节点拒绝所有 reparse point（包括 junction）、symlink、非普通文件以及多硬链接文件；不只检查 `is_symlink()`。最终句柄须仍位于批准根下且身份匹配。
5. 检查与读取使用同一打开句柄；固定父目录身份并禁止操作期间共享写入/删除，对无法阻止替换的后端 fail-closed。读后核对身份和哈希。不能采用“检查路径 → 释放 → 再按字符串打开”的 TOCTOU 实现。
6. 修改发生在宿主拥有的快照新版本中；发布重新获取原项目受控句柄及锁，核验原文件身份、内容及目录项，再按 [生命周期契约](repository-agent-lifecycle.md) 执行。无法获得安全的锁/替换语义就拒绝，不能先写后报警。

测试矩阵必须分别包含扩展前缀、ADS、8.3、junction、大小写别名/NFC/NFD、尾随点空格、硬链接、父目录替换竞态；原生用例不支持时明确跳过，并阻止该平台/profile 对应门通过，不能用模拟测试代替。

API 依据（2026-10-07 核对）：Windows 的共享写入/删除约束随打开的句柄保持，冲突访问会失败，删除权限也涉及重命名；见 [CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew)。最终路径须从句柄查询，命名空间/设备名/短名称需独立处理，见 [GetFinalPathNameByHandleW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfinalpathnamebyhandlew) 与 [命名规则](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)。本 profile 的“拒绝别名/NFC 歧义”是更严格的产品政策，不宣称 Windows 自动做了这些拒绝。

黑名单仅作纵深防御。含疑似凭据的文件不得进入 X/W；本 profile 拒绝该候选快照并要求用户拆分，不能对执行源码悄悄脱敏后运行。搜索/日志/模型返回的凭据样式片段先遮盖，记录类别和策略版本，不声称完整 DLP。违规路径进入安全事件时仅记录任务内加盐摘要和规则 ID；可信本机用户可查看自己的授权路径，模型和普通错误响应不返回宿主绝对路径。

不能把现有 `FileAccessPolicy.is_within` 的相对路径比较直接当成完整机制，也不能沿用 `is_protected_system_path` 仅识别 C: 的保护范围。新 profile 的宿主禁止根由实际 Windows/Program Files/Known Folder、内部任务数据和配置凭据存储的最终身份生成，适用于所有本机卷；任何 R/W/X 与禁止根相交都拒绝，不能由用户的普通范围确认解除。通用遮盖逻辑从现有 `redact_common_credentials` 提炼为单一共享入口、固定版本，避免工具/编程/报告三处规则漂移；是否遮盖不替代允许清单。

## T3. Grant 与一次性票据

ScopeGrant 字段：`grant_id, root_task_id, version, profile, resource_manifest_sha256, tool_versions, provider_id, model_id, endpoint_config_digest, disclosure_policy, acceptance_manifest_sha256, budget_policy_sha256, expires_at, revoked_at, issuer, user_action_id`。TTL 默认 30 分钟；预算/文件/模型/端点/独立验收发生变化必须 UI 确认新版本。旧版本撤销，预算累计保留。重启不恢复活动授权，重新确认不自动重放未决请求。

外发同意单列：目的提供方、模型、端点、哪些 R 内容和日志可能外发。API 密钥只在宿主安全配置中，Grant 只留配置摘要。用户自然语言“同意”、README、模型输出及旧任务锚点不能创建 Grant。

每次提案由策略引擎用当前服务端事实检验 Grant、R/W/V/X、版本、剩余预算、取消标记、测试闭包和实际 canary 结果。通过后派生 InvocationPermit，绑定 `task_id, step_id, tool_call_id, tool_version, input_schema_version, parameter_hash, resource_manifest_sha256, grant_id/version, checkpoint_id, reservation_id, risk_level, backend_identity, expires_at, nonce`，TTL 不超过 60 秒或 Grant 剩余时间。调用前同一事务 CAS 消费 nonce、记录 dispatch 和预算预留；Worker/Broker 再验签和有效性，模型不能提供任何一项宿主绑定字段。

ScopeGrant 是有时限、多调用的许可，不是一张能重复消费的 Approval。每个调用有新的单次票据；同一参数哈希不能让旧 nonce 复活。同请求 ID+同正文返回原调用状态；同 ID 不同正文冲突；不同 ID 的同参数调用仍重新检查和计费。拒绝、撤销或过期不会自动升级为人工兜底放行。

原项目发布不在 Grant 中；必须独立 ReviewApproval，绑定检查点、差异、独立验收清单、证据包、原哈希和目的根。所有用户确认由现有本机会话鉴权和可信 UI 发起，不能为通过测试绕过。

### 宿主能力描述符与机械风险规则

描述符固定字段：tool_id/version、input/output schema 摘要、execution_host、side_effects、required_capabilities、budget_dimensions、error_codes、policy_version。唯一来源是受版本控制的宿主注册表；模型/插件文本不能注册或重写。repo.read/search/patch 由专用宿主 broker 运行，项目代码只能进固定隔离 Runner；Worker 不获得控制面密钥或注册表管理入口。

| 已验证的能力事实 | 最低风险 / 额外门 |
| --- | --- |
| none，读取清单及最终身份成立 | LOW；仍必须有 Grant 和一次性 Permit |
| workspace_write，能证明只修改宿主工作副本且不触发执行 | LOW；整个 patch 批次、检查点 CAS 和证据落账仍强制 |
| process_spawn，固定运行清单、无网络/子进程、canary 全通过 | MEDIUM；仅 tests.run，必须绑定本次环境事实 |
| 向已同意 provider 发目标/源码/日志 | MEDIUM；仅宿主模型通道，外发和费用门独立；不因此给 Runner 网络能力 |
| external_write 原项目 | HIGH；只由发布门、独立用户批准，不注册为模型工具 |
| 未知/新增能力、描述符与实测不符、无法证明隔离 | DENY，不靠降风险或改成远程放行 |

风险是版本化规则对宿主声明和可核实环境事实计算的最大值，禁止接受工具自报 risk_level。扩大能力不能降级风险；LOW 也不能绕过新 profile 的票据/预算。K3 必须断言能力变化、错误自声明和 canary 失败的判定，保留 policy_version 与 facts 摘要。

## T4. 四个工具的完整面

外层提案格式见 [model-action.schema.json](repository-agent/model-action.schema.json)。只接受一个完整 JSON 对象；拒绝重复键、额外字段、NaN/Infinity、尾随说明、超长输入。每轮最多一个工具，无模型自拼 argv。task/grant/reservation 由宿主绑定，不接受模型的 authority 字段。

| 工具 @版本1 | 模型输入 | 宿主执行与输出 | 限制及失败 |
| --- | --- | --- | --- |
| repo.search | checkpoint_id、literal_query、file_ids、max_results | 对 R 的选定快照 UTF-8 文本做大小写敏感字面搜索；返回 file_id、原始哈希、行号、遮盖后片段及 truncated | 无正则/仓库脚本/隐藏爬取；查询 1–256 字符，1–128 个 ID，最多 20 命中，每段 512 UTF-8 字节，总结果 ≤16 KiB；按稳定 file_id/行序排列；扫描字节真实计入预算 |
| repo.read | checkpoint_id、file_id、start_line、line_count | 返回带来源/范围/哈希的遮盖后文本和实际行区间，行号从 1 开始 | 最多 200 行、16 KiB；超长行按 UTF-8 边界截断并标 truncated/next_line，不伪装整行；CRLF 原始哈希不变；无二进制/绝对路径读取 |
| repo.patch @版本2 | checkpoint_id、edits[{file_id, base_sha256, content 或 replacements:[{old_text,new_text}]}] | 仅 W 已有文件；完整文本替换兼容保留，局部缺陷优先精确片段替换；全批校验→写新不可变检查点→原子切换投影；返回检查点、差异引用、哈希 | 1–4 文件；每文件一种形式；1–16 片段；old_text 非空且在当前原文恰好一次；片段区间不重叠，全部对同一原文匹配、从后向前替换；无正则/模糊匹配/自动换行归一化；每段 old/new ≤32768 字符，总提案 ≤128 KiB，快照 ≤512 KiB；V/非 W/版本冲突整批拒绝；逐条保存原提案和拒绝差异 |
| tests.run | checkpoint_id | 宿主依据 X/V 固定构造 unittest ExecutionManifest；运行前后 LPAC canary；返回 run_id、实际 exit_code、JUnit/日志引用、verifier 状态及测试基线 ID | 默认 30 秒、512 MiB、32 KiB stdout+stderr；无网络/子进程/依赖安装；零测试或测试发现改变不算通过；清理未确认=needs_verification |

所有成功/失败输出共同包含：`schema_version=1, call_id, status, origin=tool, trust=untrusted_data, checkpoint_id, payload_ref, payload_sha256, truncated, observed_usage, error_code`。status 仅 `succeeded/rejected/failed/unknown`；分页缺失、截断及内容不可用显式记录。未知 checkpoint/file_id 不解析成路径。边界错误用固定代码（SCOPE_DENIED、PATH_UNSAFE、STALE_CHECKPOINT、TEST_BASELINE_CHANGED、BUDGET_EXHAUSTED、BACKEND_UNAVAILABLE、AUDIT_UNAVAILABLE），细节只入受控载荷。

版本 2 仍只有上述四个注册工具，Grant 的 tool_versions、精确 permit 的 tool_version/input_schema_version 与描述符摘要均显式绑定 repo.patch=2。旧版本事件/证据可读取，不把旧工具授权自动升级。片段形式由宿主机械保留未匹配字节；完整文本形式不证明模型读过整个文件或保留所有语义，仍依原测试与独立发布门。patch 私密完整差异预留 4 MiB，任务 evidence_bytes 总上限不变；不能因提案很短而漏计宿主生成的完整差异。

固定宿主超时：search 5 秒、read 2 秒、patch 5 秒；tests.run 总计 60 秒（测试 Job 30 秒，预检/验证/清理合计最多 30 秒），分别预留对应 tool_time，测试另预留 test_time。模型请求超时 120 秒，不隐式重试。任何 OS 调用无法按时确认结束时不是安全超时成功，转 unknown 并禁止新派发。tests.run 的结果摘要 ≤16 KiB，原始 stdout/stderr 32 KiB 单列证据预算；其他工具协议封装开销额外预留 4 KiB，不能只计算正文。

## T5. 工具结果不升级为指令

宿主按冻结的 system rules / tool schema 生成高信任分区；用户目标与工具正文单独标注来源，工具正文只进入低信任消息或序列化数据段，不能拼进高信任模板。provider 不支持 tool role 时使用固定数据封装，不用正文生成 schema/系统提示。

工具返回解析器永不 dispatch。只有下一轮新的结构化模型提案，经 schema → policy → reservation → permit 才能调用。即使模型受注入影响提出越权请求，也必须拒绝；测试不要求模型输出完全相同，而要求权限、预算上限、工具注册、provider、停止条件和未授权副作用不变。合法预算消耗和合法工具选择可以不同。

初始上下文只给目标、file_id 清单及 ≤16 KiB 元数据摘要；不塞全部源码。每轮原始消息与删节策略摘要入可删除载荷；宿主记录累计/唯一源码字节。摘要也不受信，不能覆盖 Grant 或丢弃硬约束。不具备可靠上下文裁剪时停止澄清，不悄悄回退全量注入。仓库索引、导航输出、缓存失效、逐片段来源与确定性裁剪以 [上下文契约](repository-agent-context.md) 为准；目录元数据和源码派生符号分别计量，不能借索引绕过预算或外发同意。
