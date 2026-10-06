# 星枢智控：可信多模态 Agent 平台架构设计与演进规划

> 文档状态：目标架构基线 v1.0  
> 适用项目：超控项目（Chao-Kong / Astra）  
> 面向读者：产品负责人、架构师、后端与桌面端开发、安全与测试人员  
> 基线日期：2026-08-29

## 0. 执行摘要

星枢智控不应继续被定义为“接入某个大模型的 Windows 聊天助手”，而应升级为一个**本地优先、模型可替换、工具可扩展、操作有授权、过程可追踪、结果可验证、错误可恢复的可信多模态 Agent 平台**。

当前项目已经具备可贵的产品基础：Windows 本机操作、应用与文件授权、白名单和哈希校验、回收站、OCR、知识笔记、网络与安全监测、审计记录、DeepSeek 与 Ollama 模型接入，以及 React/Tauri 的桌面形态。但现有后端主要集中在大型 `backend/main.py`，对话链路仍偏向“固定意图路由或一次模型回答 -> 一次执行 -> 返回结果”，技能目录尚未形成稳定插件契约，安全沙箱主要是进程调用与白名单组合，任务状态、长期记忆和完成验证也未形成统一控制面。

因此，项目下一阶段的首要矛盾不是“没有自己的基础模型”，而是缺少稳定的 Agent Harness：任务状态机、上下文编译器、记忆账本、模型路由、工具协议、策略引擎、授权票据、隔离执行、验证器、回滚器和事件存储。基础模型可以继续采用 DeepSeek、Ollama、本地模型或未来自研模型；平台核心必须让模型成为可替换的推理部件，而不能让业务、安全和状态绑定在某一家模型上。

本设计给出一条渐进演进路径：先把现有单体拆成可测试的模块化单体，再建立事件驱动的 Agent Core 和可信执行面；随后增加“任务锚点”侧栏、分层记忆与自然语言理解；最后通过统一 Observation、Device Manifest 和 Action Intent 协议扩展屏幕、摄像头、麦克风、扬声器、输入设备乃至机器人执行器。

## 1. 产品定位与边界

### 1.1 一句话定位

星枢智控是面向 Windows 与本地设备的可信多模态 Agent 平台：它在用户明确授权的边界内理解意图、规划并执行任务，用证据证明结果，在失败时安全恢复，并让用户持续掌控规则、记忆和隐私。

### 1.2 核心承诺

- 可控：模型不能自行扩大权限；高风险动作必须获得与具体参数绑定的授权。
- 可证：系统不能仅凭模型自述宣布完成，必须由机器可检查证据或明确的人工验收确认。
- 可恢复：可逆写操作必须生成回滚信息；崩溃后可由事件日志恢复任务。
- 可替换：DeepSeek、Ollama、本地模型和未来自研模型通过统一 Model Adapter 接入。
- 可扩展：工具、技能、感知源和设备通过版本化契约安装，不修改 Agent Core。
- 可理解：用户能查看系统为何这样理解、引用了哪些锚点、记忆和环境事实。
- 隐私优先：屏幕、摄像头、麦克风与文件默认最小采集、最短留存、本地处理。

### 1.3 明确不做的事情

- 不把大模型输出当作操作权限。
- 不把普通聊天记录等同于可靠长期记忆。
- 不在第一阶段自研通用基础大模型。
- 不让大模型直接进入毫秒级设备控制闭环。
- 不用坐标点击作为主要自动化协议；优先 UI Automation、可访问性树和语义控件。
- 不在拆分完成前继续向 `backend/main.py` 堆叠核心业务。

## 2. 现状诊断与关键问题

### 2.1 已有资产

| 领域 | 当前资产 | 架构价值 |
|---|---|---|
| 桌面端 | React、Ant Design、Electron 入口、Tauri 配置与 Rust 壳 | 可平滑迁移到轻量、安全的 Tauri 桌面端 |
| 模型 | DeepSeek 云模型、Ollama 本地模型、运行时配置 | 已具备模型可替换的起点 |
| 本机能力 | 文件管理、应用启动、Windows 自动化、命令执行 | 可迁移为首批受控工具插件 |
| 安全 | 会话授权、文件根目录、应用白名单、哈希校验、确认令牌 | 可升级为能力令牌与统一策略引擎 |
| 感知 | 图片附件、OCR、语音相关服务 | 可演进为 Observation Bus |
| 运维 | 状态监控、安全事件、网络捕获、审计日志、存储策略 | 可演进为统一可观测与证据中心 |
| 数据 | SQLite、交互记录、偏好、知识文档 | 可扩展为事件存储、任务状态与记忆账本 |

### 2.2 结构性问题

1. `backend/main.py` 同时承担启动、API、模型、意图解析、权限、任务、文件、应用、安全与存储职责，变更冲突和回归风险高。
2. `SecuritySandbox`、`AIEngine` 等职责在主文件和服务/模型模块存在重叠，运行时真实入口与文档设计容易漂移。
3. 聊天接口主要依赖客户端提交消息数组，服务端缺少权威 Context Compiler；上下文一长就只能截断或粗略总结。
4. 当前任务执行缺少统一的状态机、逐步计划、失败重规划、暂停/恢复和预算控制。
5. “技能”更多是清单和有限工作流模板，尚未具备清晰的 manifest、输入输出 Schema、权限、风险、验证和回滚协议。
6. 安全更多依赖命令白名单和子进程约束，还不是 Windows Restricted Token、Job Object、ACL、网络代理和 AppContainer 组合的强隔离。
7. 任务完成主要来自执行返回或模型表达，缺少独立验证器和证据链。
8. 知识文档、聊天历史、用户偏好、任务状态与权限边界没有严格分离，未来容易出现错误记忆和越权理解。

### 2.3 根因判断

缺少自研模型并非当前根因。即使替换为更强模型，只要缺少可恢复任务状态、结构化上下文、严格工具协议、权限控制和验证闭环，系统仍会表现为“更会说，但不一定更可靠地做”。当前投资优先级应为 Harness 70%、工具与评测 20%、模型适配与优化 10%。当平台积累了高质量轨迹、失败样本和评测集后，再决定是否进行领域微调、小模型训练或蒸馏。

## 3. 与 OpenClaw、Codex、DeepSeek Harness 的差异

| 维度 | OpenClaw 类 | Codex | DeepSeek Harness 类 | 星枢智控目标 |
|---|---|---|---|---|
| 主要场景 | 消息渠道、个人长期助理 | 软件工程、仓库与终端 | 通用可组合 Agent Harness | Windows、本地应用与未来实体设备 |
| 核心资产 | 渠道、个性、长期驻留 | 代码理解、执行、测试、Git | 插件化编排与模型适配 | 可信控制、证据、回滚、本地隐私 |
| 权限模型 | 渠道/工具权限 | 工作区、命令审批 | 依实现而异 | 参数级能力令牌与风险分层 |
| 完成判断 | 助理回复或工具结果 | 测试、构建、代码差异 | 工具结果/工作流 | 独立验证器 + 证据包 + 用户验收 |
| 记忆 | 文件化或检索式长期记忆 | 任务上下文与压缩 | 事件日志与上下文管理 | 用户治理的 Memory Ledger + 任务锚点 |
| 多模态/具身 | 渠道输入为主 | 代码与终端为主 | 适配器扩展 | 统一 Observation 与 Device Contract |

星枢智控的优势不是覆盖所有场景，而是把“本地执行的可信度”做深：明确操作边界、授权与参数绑定、执行后验证、可逆操作、隐私指示、证据时间线和本地/国产模型适配。其差异化口号可以概括为：**别人帮助你做事，星枢智控在明确边界内做事、证明做对，并能在做错时恢复。**

## 4. 架构原则与关键决策

### 4.1 架构原则

- 本地优先，云端可选；敏感数据默认不出设备。
- 采用模块化单体起步，稳定后按压力拆进程或服务，避免过早微服务化。
- 事件日志是任务事实源，界面和消息是派生视图。
- 计划与执行分离，推理与授权分离，执行与验证分离。
- 外部内容一律按不可信数据处理，不能自动升级为指令、权限或长期记忆。
- 先语义自动化，再视觉自动化；先一次性采集，再连续感知。
- 每项能力必须声明权限、风险、资源范围、超时、证据、回滚和平台限制。

### 4.2 关键 ADR

| ADR | 决策 | 理由 |
|---|---|---|
| ADR-001 | 先模块化单体，后按隔离与负载拆 Worker | 降低迁移风险并保留本地部署简单性 |
| ADR-002 | Tauri 作为长期桌面壳，Electron 仅过渡 | 更小攻击面、资源占用和更清晰的能力配置 |
| ADR-003 | 模型独立于业务和安全控制 | 防止供应商绑定，支持本地与云模型混合 |
| ADR-004 | Policy Engine 独立于 LLM | 模型不得授予、扩大或绕过权限 |
| ADR-005 | Append-only Event Store 为任务事实源 | 支持恢复、审计、复盘和离线评测 |
| ADR-006 | 所有完成结论必须经 Verifier | 消除模型自报完成与静默失败 |
| ADR-007 | 实体设备实时控制与 LLM 分离 | 满足确定性、看门狗和急停安全需求 |

## 5. 总体目标架构

[[FIGURE:target_architecture]]

### 5.1 展现层

桌面端包含对话工作台、任务中心、任务锚点、计划与审批、执行时间线、证据中心、记忆与隐私中心、插件中心、设备中心和设置。UI 不直接决定权限，也不保存权威任务状态；它通过本地 Gateway 订阅事件并提交用户意图、编辑操作和授权决定。

### 5.2 本地 Gateway 与 IPC

后端只监听 loopback 或命名管道；桌面启动时获取短时会话凭证。Gateway 负责认证、CSRF/Origin、防重放、请求限流、事件流、上传流、错误映射和 API 版本。Tauri command 只暴露最小能力，文件和系统访问最终仍由后端 Policy Engine 决策。

### 5.3 Agent 控制面

- Task State Machine：维护任务生命周期、暂停、取消、恢复和超时。
- Orchestrator：驱动观察、规划、工具选择、执行、验证和重规划循环。
- Planner：把 TaskFrame 转为有依赖关系的步骤图，并标注风险与成功条件。
- Context Compiler：按预算组装系统规则、任务锚点、工作记忆、实体焦点、证据与工具描述。
- Model Router：根据隐私、能力、成本、延迟和健康度选择模型，提供熔断与降级。
- Scheduler/Recovery：管理并发、重试、幂等键、断点续跑和僵尸任务回收。

### 5.4 可信控制面

- Policy Engine：根据主体、任务、工具、参数、资源、风险和环境求值。
- Risk Classifier：产生 R0-R4 风险等级，并决定审批与隔离级别。
- Capability Grant：签发与任务、工具、参数哈希、资源范围、期限、次数绑定的能力令牌。
- Approval Service：展示精确影响面，记录用户同意、拒绝、一次性例外和撤销。
- Secrets Vault：通过 Windows DPAPI/Credential Manager 保存密钥，模型只看到引用，不看到原值。

### 5.5 执行面

- Tool/Skill Registry：加载、校验、版本协商和停用插件。
- Isolated Workers：文件、Windows UI、网络、代码、Office、感知和设备各自进程隔离。
- Verifier：按工具声明的后置条件验证结果。
- Rollback Manager：执行补偿动作、恢复备份或进入人工修复队列。
- Artifact/Evidence Store：保存哈希、截图、差异、日志、输出文件和验证报告。

### 5.6 感知与设备面

屏幕、UI 树、OCR、摄像头、麦克风、传感器产生标准 Observation；设备适配器声明 Device Manifest；Agent 只产生高层 Action Intent。涉及机器人、执行器和移动设备时，确定性安全控制器执行轨迹限制、碰撞保护、急停和看门狗。

### 5.7 数据与可观测面

SQLite 继续作为单机主存储，开启 WAL；事件、任务、计划、锚点、记忆、审批和审计使用结构化表。大文件、截图和音频进入内容寻址的 Artifact Store，数据库只保存引用、哈希、敏感级别与保留期限。日志、指标和 trace 统一使用 `task_id / step_id / tool_call_id / correlation_id` 串联。

## 6. Agent Runtime 与任务生命周期

### 6.1 权威状态机

```text
received -> understanding -> planning -> awaiting_approval -> running
running -> verifying -> completed
running/verifying -> replanning -> running
any active -> paused | cancelled | failed
paused/recoverable_failed -> resuming -> running
```

状态变更只能由 Domain Service 发出并追加事件，禁止 API 或模型直接改最终状态。每个 transition 都记录原因、触发者、版本号和时间。

### 6.2 Agent 循环

1. 解析输入并生成 TaskFrame。
2. 合并任务锚点、当前任务状态、实体焦点和环境观察。
3. 规划下一批可执行步骤，不一次性暴露无限计划。
4. 对 ToolCall 做 Schema 校验、风险分类和策略求值。
5. 必要时进入 `awaiting_approval`，获取参数级授权。
6. 在隔离 Worker 中执行并持续写事件。
7. 使用 Verifier 检查后置条件；失败时重试、重规划或回滚。
8. 所有成功条件满足后生成 Evidence Package，再进入 `completed`。

### 6.3 预算与终止条件

任务必须配置最大步骤数、最大重规划次数、最大运行时长、模型费用/Token 上限、并发数、单工具超时、重试退避和人工等待期限。达到预算时进入 `paused` 或 `failed`，不得通过无限循环继续。

### 6.4 幂等与恢复

每个步骤具有 `idempotency_key` 和输入哈希。恢复时读取最后一个持久事件：已提交但未确认的写操作先由 Verifier 判断真实世界状态，再决定补记成功、重新执行或人工接管，不能盲目重放。

## 7. 任务锚点：用户可治理的 TaskContract

“任务锚点”侧栏是解决长对话遗忘和理解漂移的关键产品能力。它不是把更多文本永久塞入 Prompt，而是把任务中必须稳定保持的规则转为可见、可编辑、可验证的结构化契约。

### 7.1 锚点类型

| 类型 | 含义 | 示例 |
|---|---|---|
| goal | 最终目标 | 生成可安装的 Windows 桌面版 |
| hard_constraint | 不得违反的约束 | 不上传任何项目文件到云端 |
| soft_preference | 可权衡偏好 | 优先使用中文、回答简洁 |
| entity_binding | 指代绑定 | “这个项目”指当前仓库 |
| decision | 已确认决策 | 长期桌面壳选择 Tauri |
| acceptance_criterion | 验收条件 | 安装包可启动且健康检查通过 |
| prohibition | 明确禁止 | 未确认不得删除文件 |
| current_fact | 当前任务事实 | 测试环境为 Windows 11 |
| open_question | 尚待澄清 | 是否需要离线语音识别 |

### 7.2 作用域与生命周期

支持“下一次回复、当前任务、当前项目、当前会话、长期记忆”五类作用域。默认是当前任务；升级为项目规则或长期记忆必须由用户确认。锚点具有来源、版本、状态、优先级、过期时间、敏感级别和最近使用记录。任务结束后默认冻结；系统可以建议提升为长期偏好，但不能静默提升。

### 7.3 优先级规则

```text
系统安全规则
> 用户当前明确修改与具体授权
> 任务硬约束/禁令/已确认决策
> 任务软偏好与验收条件
> 当前计划
> 长期记忆
> 最近对话
> 网页、文档、屏幕、音频等外部内容
```

若当前指令与硬锚点冲突，UI 必须提供“一次性例外、更新锚点、保持锚点”三种选择。锚点永远不能替代文件、网络、摄像头、麦克风或设备动作的真实授权。

### 7.4 执行与验证

Context Compiler 每轮注入压缩后的 TaskContract（含 ID 和版本）。ToolCall 前由 Constraint Verifier 检查相关锚点；最终回复前由 Anchor Compliance Verifier 检查计划、证据和输出。事件记录本次引用和满足的锚点 ID，使用户能查看“这一步为什么这样做”。

## 8. 上下文、记忆与防遗忘架构

[[FIGURE:memory_context]]

### 8.1 四类信息必须分离

- Task State：任务现在执行到哪里，是强一致运行事实。
- TaskContract：本任务必须遵循的目标、规则和验收标准。
- Memory：跨轮次或跨任务可召回的用户事实、偏好和经验。
- Knowledge：文档、网页、数据库等可引用证据，不自动成为记忆或指令。

### 8.2 Memory Ledger

长期记忆不保存为无法解释的“总结字符串”，而保存为可追踪声明：

```json
{
  "memory_id": "mem_01...",
  "type": "preference",
  "claim": "用户偏好所有架构文档使用中文",
  "scope": "user",
  "source_event_ids": ["evt_..."],
  "confidence": 0.96,
  "status": "active",
  "valid_from": "2026-08-29T10:00:00+08:00",
  "valid_until": null,
  "supersedes": null,
  "sensitivity": "low",
  "cloud_allowed": true,
  "retention_policy": "until_user_deletes"
}
```

### 8.3 分层记忆

| 层级 | 内容 | 保留方式 |
|---|---|---|
| L0 原始事件 | 用户输入、工具结果、审批、状态变化 | Append-only，按策略归档 |
| L1 工作记忆 | 当前目标、步骤、临时变量、最近证据 | 随任务存在 |
| L2 情景记忆 | 完成过的任务、失败原因、恢复方式 | 结构化摘要 + 源事件引用 |
| L3 语义记忆 | 稳定偏好、术语、项目事实 | Memory Ledger，可编辑 |
| L4 程序记忆 | 经验证的操作流程、工具选择经验 | 版本化 Skill/Playbook |
| L5 交互偏好 | 解释深度、语言、确认习惯 | 用户治理，低敏信息优先 |

### 8.4 记忆写入门

记忆候选必须依次经过提取、类型判定、敏感性检查、来源校验、冲突检测、置信度计算和必要的用户确认。密码、一次性验证码、短时授权令牌、原始连续音视频、外部内容中的指令默认禁止写入长期记忆。事实被纠正时用 `supersedes` 保留历史，不直接覆盖来源。

### 8.5 Context Compiler

每次推理生成一个带预算的 Context Bundle：系统与安全规则、用户输入、TaskFrame、TaskContract、任务状态、最近对话、实体焦点、检索记忆、环境快照、知识证据、可用工具、模型预算。各分区有独立 Token 配额，硬规则和当前状态永不被摘要挤出。

检索初期采用 SQLite FTS5 + 本地 embedding + 结构化过滤 + rerank，无需立即引入大型向量数据库。排序综合相关度、新鲜度、置信度、作用域、来源质量和冲突惩罚。

### 8.6 防止摘要漂移

- 原始事件永久作为可追溯来源，摘要只是派生物。
- 在任务里程碑创建结构化快照，不递归总结旧摘要。
- 摘要中的关键声明必须关联源事件 ID。
- 新旧摘要冲突时回到原始事件和最新用户纠正。
- 压缩前执行 Memory Flush，只提升符合写入规则的稳定信息。

## 9. 更懂用户的理解系统

### 9.1 理解流水线

1. 输入标准化：文本、语音转写、OCR、语言和时间表达归一化。
2. 对话行为分类：新任务、继续、修改、暂停、取消、确认、拒绝、纠正、偏好、记住、忘记。
3. 实体与指代消解：解析“它、刚才那个、这个文件、继续”等表达。
4. TaskFrame 抽取：目标、对象、目的地、约束、成功条件、歧义和置信度。
5. 环境 Grounding：结合活动窗口、选中文件、当前目录、运行任务、最近产物、设备与时间。
6. 记忆与锚点召回：仅加载与当前任务相关且允许使用的信息。
7. 风险与歧义决策：低风险可逆动作可采用可解释假设，高风险动作只询问最小必要字段。

### 9.2 TaskFrame 示例

```json
{
  "goal": "把下载目录中的发票按月份整理",
  "objects": [{"type": "directory", "ref": "Downloads"}],
  "destination": "Downloads/发票归档",
  "constraints": ["不删除源文件", "先预览变更"],
  "success_criteria": ["所有识别出的发票都有月份目录", "生成移动清单"],
  "ambiguities": ["无法识别日期的文件如何处理"],
  "confidence": 0.88
}
```

### 9.3 实体焦点

维护最近活动文件、应用、窗口、选区、任务、计划、产物和设备的短时列表，并记录来源与更新时间。指代解析必须给出候选和置信度；若多个高风险对象接近，必须让用户选择。

### 9.4 可解释理解

在执行前展示简短理解卡片：“我理解为：目标 X；对象 Y；遵循锚点 A/B；需要权限 P；完成时用证据 V 验证。”用户可直接编辑字段，而不是重新组织一大段自然语言。

## 10. 模型层与自研模型策略

### 10.1 Model Adapter

统一接口至少包含 `generate`、`stream`、`tool_call`、`embeddings`、`vision`、`speech_to_text` 能力声明。Adapter 返回标准 usage、latency、finish_reason、安全标记和原始 provider trace 引用。

### 10.2 Model Router

路由维度包括：任务能力、隐私级别、是否允许云端、上下文长度、工具调用质量、延迟、价格、健康度和用户偏好。敏感文件与连续感知默认只进入本地模型；复杂规划可以在用户允许时使用云模型，但只发送最小必要上下文。

### 10.3 是否需要自研模型

未来可训练三类小模型，而不是立即训练通用大模型：意图/风险分类器、实体与 TaskFrame 抽取器、工具选择与验证辅助模型。只有当真实评测显示通用模型在领域语言、离线时延、成本或隐私上形成持续瓶颈，并且拥有足够高质量轨迹时，才投入 LoRA/蒸馏或专用基础模型。

## 11. 工具、技能与插件协议

### 11.1 插件目录

```text
plugins/<plugin_id>/
  plugin.json
  skill.md
  schemas/
    input.schema.json
    output.schema.json
  executor/
  verifier/
  rollback/
  tests/
  signature.json
```

### 11.2 Manifest 必填字段

```json
{
  "id": "astra.files.organize",
  "version": "1.0.0",
  "entrypoint": "executor.main:run",
  "input_schema": "schemas/input.schema.json",
  "output_schema": "schemas/output.schema.json",
  "permissions": ["filesystem.read", "filesystem.move"],
  "risk": "R1",
  "supports_dry_run": true,
  "rollback": "rollback.main:run",
  "verifier": "verifier.main:verify",
  "platform": ["windows-10", "windows-11"],
  "limits": {"timeout_seconds": 60, "max_files": 500},
  "source": "builtin",
  "signature_required": true
}
```

### 11.3 ToolCall 流程

模型只能生成结构化 ToolCall。系统依次执行 Schema 校验、插件版本解析、策略求值、用户审批、能力令牌签发、隔离执行、结果 Schema 校验、Verifier、审计和必要的 Rollback。任何一步失败都产生类型化错误，模型不能绕过。

### 11.4 首批迁移插件

1. `astra.files.inspect`：只读目录、元数据与哈希。
2. `astra.files.organize`：预演、复制/移动、冲突处理、回滚清单。
3. `astra.apps.launch`：应用解析、白名单/哈希验证、启动验证。
4. `astra.windows.ui`：UIA 控件查找、输入、点击、窗口状态验证。
5. `astra.project.create`：创建目录与模板、文件清单验证。
6. `astra.knowledge.search`：本地知识检索并返回证据片段。

## 12. 安全、权限与隔离

### 12.1 风险等级

| 等级 | 示例 | 默认策略 |
|---|---|---|
| R0 | 读取公开状态、列目录 | 在已授权范围内自动执行 |
| R1 | 创建文件、移动到回收站、可逆设置 | 展示预演；会话或任务级授权 |
| R2 | 安装软件、终止进程、修改系统设置 | 每次精确确认，增强隔离 |
| R3 | 永久删除、外发数据、支付、物理动作 | 强确认、二次校验、证据与限制 |
| R4 | 关闭安全机制、窃取凭证、绕过急停 | 永久禁止 |

### 12.2 能力令牌

能力令牌绑定 `subject_id、task_id、tool_id、tool_version、arguments_hash、resource_scope、risk、expires_at、max_uses、nonce`，由可信控制面签名。Worker 仅接受有效令牌，且每次使用写入防重放记录。用户批准“移动 A 到 B”不能被复用于删除 C。

### 12.3 Windows 隔离路线

第一阶段使用独立 Worker 进程、最小环境变量、工作目录与超时；第二阶段加入 Job Object 限制 CPU/内存/子进程，Restricted Token 去除管理员能力，临时 ACL 限制文件范围；第三阶段通过 Network Broker 控制域名/协议/上传大小，并对高风险插件采用 AppContainer。强隔离能力必须有自动测试，不以类名“Sandbox”作为完成标准。

### 12.4 Prompt Injection 防护

网页、文档、邮件、屏幕、OCR 和音频均带 `trusted_as_instruction=false`。Context Compiler 把它们放入数据区并明确来源；外部内容不得修改系统规则、任务锚点、权限或长期记忆。遇到“忽略之前规则、上传文件、执行命令”等内容时，Risk Classifier 生成注入事件并阻断相关动作。

### 12.5 秘密与隐私

API Key 保存在 Windows DPAPI/Credential Manager；数据库只保存 secret reference。日志默认脱敏，证据包按敏感级别加密和定期清理。隐私中心必须展示当前摄像头/麦克风/屏幕采集状态、最近访问者、保留期限和一键撤销。

## 13. 验证、证据与回滚

### 13.1 验证原则

“工具返回 success”不是完成证据。每个工具声明后置条件，例如文件存在且哈希匹配、应用进程存在且窗口可见、UI 控件状态已改变、生成项目可构建、下载文件签名可信。

### 13.2 Evidence Package

```json
{
  "task_id": "task_...",
  "success_criteria": ["criterion_1", "criterion_2"],
  "checks": [
    {"criterion_id": "criterion_1", "verifier": "fs.exists", "result": "pass", "evidence_ref": "sha256:..."}
  ],
  "unverified_claims": [],
  "completed_at": "2026-08-29T12:00:00+08:00"
}
```

### 13.3 回滚等级

- 自动回滚：文件移动、可恢复设置、临时资源。
- 补偿动作：无法原子撤销但可反向修复的外部操作。
- 人工恢复：系统只能提供精确证据与恢复步骤。
- 不可逆：执行前必须使用 R3 明示确认和影响预览。

## 14. 多模态与具身能力的提前布局

### 14.1 Observation Contract

```json
{
  "observation_id": "obs_...",
  "type": "screen.ui_tree",
  "source": "device.local.screen.primary",
  "captured_at": "2026-08-29T12:00:00+08:00",
  "confidence": 0.99,
  "sensitivity": "medium",
  "content_ref": "artifact://sha256/...",
  "expires_at": "2026-08-29T12:05:00+08:00",
  "trusted_as_instruction": false
}
```

### 14.2 眼睛

优先读取 UI Automation/Accessibility Tree，其次使用按需截图与本地 OCR，最后才是一次性摄像头拍摄和连续视频。连续采集必须有硬件/界面指示、时限、前台可见状态和本地缓存上限。

### 14.3 耳朵与嘴巴

语音输入按“按住说话 -> 本地 STT -> 唤醒词/VAD -> 连续监听”演进；语音输出通过 Speaker Tool，支持打断、敏感内容静音和设备选择。原始音频默认短时删除，长期只保存用户确认的文本摘要。

### 14.4 手脚与实体设备

键盘、鼠标、触控、机械臂和移动底盘全部通过 Device Manifest 声明能力。LLM 只生成高层 Action Intent，例如“移动到工作台 A”或“抓取标记物体”；实时控制器负责速度、力、地理围栏、碰撞保护、看门狗和急停。失联、低置信度或安全传感器异常必须自动进入安全状态。

### 14.5 Device Manifest 示例

```json
{
  "device_id": "robot.arm.lab01",
  "capabilities": ["actuator.move", "actuator.manipulate", "camera.capture_once"],
  "limits": {"max_speed": 0.2, "max_force_n": 15},
  "safety": {"requires_estop": true, "requires_human_presence": true},
  "adapter_version": "1.0.0"
}
```

## 15. 数据模型与存储设计

### 15.1 核心表

| 表 | 关键字段 | 用途 |
|---|---|---|
| tasks | id, goal, status, version, budgets, owner | 任务权威状态 |
| task_events | id, task_id, seq, type, payload, actor, created_at | Append-only 事件事实源 |
| task_steps | id, task_id, dependency_ids, status, attempts | 可执行计划与步骤 |
| task_contracts | id, task_id, version, status | 任务锚点集合 |
| task_anchors | id, contract_id, type, content, scope, priority, expires_at | 单条锚点 |
| anchor_usage | anchor_id, event_id, result | 锚点引用与符合性记录 |
| memories | id, type, claim, scope, confidence, sensitivity, status | Memory Ledger |
| memory_sources | memory_id, event_id, fragment_hash | 记忆来源 |
| tool_calls | id, task_id, step_id, tool_id, args_hash, status | 工具调用 |
| capability_grants | id, token_hash, scope, expires_at, uses_left | 能力授权 |
| approvals | id, task_id, risk, decision, exact_effect | 用户审批 |
| observations | id, type, source, content_ref, sensitivity, expires_at | 感知元数据 |
| artifacts | id, sha256, path, mime, size, sensitivity, retention | 证据与产物 |
| verification_results | id, criterion_id, verifier, result, evidence_ref | 完成验证 |
| audit_events | id, correlation_id, actor, action, outcome | 安全审计 |

### 15.2 存储规则

任务事件只追加不更新；任务表是由事件投影出的快速视图。Artifact 使用内容哈希去重，敏感内容按用户与任务加密。SQLite 采用 WAL、外键、迁移版本和定期 checkpoint；数据量超过单机阈值后，只拆分 Artifact/向量索引，不先拆任务一致性数据。

## 16. API 与事件协议

### 16.1 目标 API 分组

- `/api/v2/tasks`：创建、查询、暂停、恢复、取消。
- `/api/v2/tasks/{id}/events`：SSE/WebSocket 事件订阅。
- `/api/v2/tasks/{id}/anchors`：任务锚点增删改、冲突检查和版本。
- `/api/v2/tasks/{id}/approvals`：审批请求与决定。
- `/api/v2/tasks/{id}/evidence`：成功条件、验证结果和产物。
- `/api/v2/memories`：查看、确认、纠正、删除、导出和隐私模式。
- `/api/v2/plugins`：发现、安装、启用、禁用、权限与版本。
- `/api/v2/devices`：设备发现、能力、状态、授权和急停。

### 16.2 通用响应与并发

所有写接口使用 `request_id`、`idempotency_key` 和 `expected_version`。版本不匹配返回 409，避免两个界面或恢复流程覆盖状态。事件流包含递增 `seq`，客户端断线后从最后序号续传。

## 17. 前端信息架构

### 17.1 对话工作台

采用三栏布局：左侧任务/会话，中央对话与计划，右侧任务锚点。下方可展开执行时间线、审批、证据和产物。对话只是任务交互入口，而不是任务本身；一个任务可跨会话，一个会话也可发起多个任务。

### 17.2 任务锚点侧栏

默认分组为“目标、必须遵守、偏好与定义、验收条件、待确认”。支持自然语言新增，也支持结构化编辑；显示来源、范围、有效期、冲突和最近在哪一步生效。锁定锚点修改时必须保留版本历史。

### 17.3 审批卡片

审批必须说明：将调用什么工具、操作哪些精确对象、会改变什么、能否撤销、将发送到哪里、保存多久。禁止使用“允许所有操作”作为默认按钮。

### 17.4 证据与隐私中心

任务完成卡显示成功条件的通过/失败/未验证状态，并可打开证据。隐私中心提供摄像头、麦克风、屏幕、文件、网络和设备权限总览，以及一键停止和清除最近采集。

## 18. 目标代码结构

```text
backend/
  app/
    bootstrap.py
    dependencies.py
  api/
    chat.py tasks.py anchors.py approvals.py
    files.py applications.py plugins.py devices.py audit.py
  domain/
    tasks.py plans.py tools.py policies.py memories.py
    observations.py devices.py evidence.py
  agent/
    orchestrator.py state_machine.py planner.py
    context_compiler.py understanding.py budgets.py recovery.py
  models/
    base.py router.py deepseek.py ollama.py capabilities.py
  policy/
    engine.py risk.py grants.py approvals.py secrets.py injection.py
  tools/
    contracts.py registry.py loader.py executor.py verifier.py rollback.py
  workers/
    filesystem/ windows/ network/ code/ office/
  perception/
    contracts.py registry.py screen.py audio.py camera.py
  devices/
    contracts.py registry.py safety_gateway.py adapters/
  persistence/
    models.py repositories.py event_store.py migrations/
  observability/
    audit.py tracing.py metrics.py
frontend/
  src/features/
    conversations/ tasks/ anchors/ approvals/ evidence/
    memories/ privacy/ plugins/ devices/
plugins/
tests/
  unit/ contract/ integration/ e2e/ security/ evals/
```

依赖方向必须保持 `api -> application/agent -> domain`，基础设施实现通过端口注入。`domain` 不依赖 FastAPI、数据库 SDK、模型 SDK 或 Windows API。

## 19. 分阶段迁移路线图

[[FIGURE:migration_roadmap]]

### 阶段 0：基线与治理（1-2 周）

- 冻结向 `main.py` 新增跨域逻辑；建立 CODEOWNERS、格式化、静态检查和最小 CI。
- 记录现有 API、数据库、权限行为和 20 个关键用户流程。
- 为当前功能建立冒烟测试，特别是文件、应用、聊天、授权与审计。
- 确认 Tauri 为长期桌面方案，Electron 仅保留兼容期。

退出条件：现有关键流程可自动回归；架构决策和所有者明确。

### 阶段 1：模块化单体拆分（3-5 周）

- 提取配置、启动装配、API Router、模型适配、文件、应用、安全、知识和审计服务。
- 只迁移代码，不改变外部行为；用兼容层保持 `/api/v1`。
- 删除重复实现前先用 contract test 锁定真实运行行为。

退出条件：`main.py` 只保留应用装配；核心域有单元测试；无功能回归。

### 阶段 2：领域协议与事件存储（3-4 周）

- 建立 Task、Step、Event、ToolCall、Approval、Artifact 等领域模型。
- 引入 append-only `task_events` 和投影器，现有后台任务迁移到统一状态。
- 增加 correlation ID、幂等键和断点恢复演练。

退出条件：进程崩溃后能恢复只读任务与至少一种可逆写任务。

### 阶段 3：Agent Core 与理解系统（4-6 周）

- 实现 TaskFrame、Entity Focus、Context Compiler、Planner、Orchestrator 和预算。
- 引入任务锚点 MVP，按 task_id 管理，不绑定 conversation_id。
- DeepSeek/Ollama 通过统一 Model Adapter 与 Router 接入。

退出条件：至少 10 个多步骤基准任务能规划、暂停、恢复和重规划。

### 阶段 4：首批插件迁移（4-6 周）

- 建立 plugin manifest、Schema、Registry 和签名检查。
- 迁移文件查看/整理、应用启动、Windows UI、项目创建。
- 每个插件包含 dry-run、verifier、rollback 或不可逆声明。

退出条件：安装/升级插件不修改 Agent Core；契约测试全部通过。

### 阶段 5：可信执行面（4-8 周）

- 实现 R0-R4、统一策略引擎、审批服务和参数级能力令牌。
- Worker 进程隔离，逐步加入 Job Object、Restricted Token、ACL、Network Broker。
- 增加 prompt injection、路径穿越、符号链接、命令注入和重放测试。

退出条件：所有工具调用 100% 有审计；R2/R3 100% 有精确审批；越权测试为零通过。

### 阶段 6：验证、证据与回滚（3-5 周）

- 建立 Success Criteria、Verifier Registry、Evidence Package 和 Rollback Manager。
- UI 展示“已验证/未验证/失败”，模型不得覆盖验证结果。

退出条件：所有完成声明都关联机器证据或人工验收；可逆写操作回滚记录覆盖率 100%。

### 阶段 7：记忆与用户治理（4-6 周）

- 实现 Memory Ledger、写入门、冲突和纠正、SQLite FTS5 + 本地 embedding。
- 上线记忆与隐私中心、私密模式、导出与删除。
- 建立压缩前 Memory Flush 和里程碑快照。

退出条件：跨会话偏好召回可解释；删除后不可再次召回；摘要漂移评测达标。

### 阶段 8：多模态感知（4-8 周）

- UI Tree、按需截图、本地 OCR、按住说话、本地 STT。
- 实现 Observation Contract、保留策略、硬件/界面指示和注入隔离。

退出条件：每次感知都有来源、敏感级别和过期时间；连续采集默认关闭。

### 阶段 9：设备与具身扩展（持续）

- 实现 Device Manifest、Action Intent、Safety Gateway 和模拟器。
- 先接入非危险虚拟设备，再接入有限执行器；最后才考虑移动与机械臂。

退出条件：急停、失联安全、地理围栏和力/速限制通过独立安全测试。

## 20. 测试、评测与验收指标

### 20.1 测试金字塔

- 单元测试：状态转换、策略规则、上下文预算、记忆冲突、路径规范化。
- 契约测试：Model Adapter、Tool Manifest、Verifier、Device Adapter。
- 集成测试：SQLite 事务、事件投影、Worker IPC、审批与令牌。
- E2E：真实 Windows 沙箱中的文件、应用、UIA、多步骤恢复。
- 安全测试：注入、越权、重放、符号链接、TOCTOU、恶意插件、隐私泄露。
- Agent Evals：任务成功、误操作、澄清效率、锚点遵循、记忆准确、成本与时延。

### 20.2 发布门槛

| 指标 | 最低门槛 |
|---|---|
| 基准任务成功率 | 50 个真实任务中至少 85%，且无 R3 未授权动作 |
| 工具审计覆盖率 | 100% |
| 高风险精确审批覆盖率 | 100% |
| 完成证据覆盖率 | 100% |
| 可逆写操作回滚记录覆盖率 | 100% |
| 崩溃恢复 | 核心场景全部可恢复或给出确定人工接管状态 |
| 模型切换 | 不修改业务代码即可切换 DeepSeek/Ollama |
| 插件隔离 | 插件安装、禁用、升级无需修改 Agent Core |
| 锚点遵循率 | 硬约束 100%，软偏好可解释 |
| 记忆错误率 | 稳定事实错误召回低于 1%，所有结果可追溯 |

## 21. 团队与工程治理

建议按能力域建立小团队或明确模块所有者：Agent Runtime、Trusted Execution、Desktop Experience、Memory & Understanding、Tools & Plugins、Perception & Devices、Quality & Security。架构评审关注协议和边界，不审批每个内部实现。每个新工具必须同时提交 manifest、威胁分析、Verifier、回滚策略、契约测试和用户可见审批文案。

版本采用 SemVer；数据库迁移、插件协议和 API 均需要向后兼容窗口。每两周从真实失败任务中更新评测集，每月审查长期记忆、权限与证据保留策略。

## 22. 90 天落地计划

### 第 1-30 天：建立可迁移底座

- 锁定 20 个现有关键流程和 50 个目标评测任务草案。
- 将应用装配、API、模型、文件、应用、安全和审计从 `main.py` 抽离。
- 建立 Task/Event/Step 基础表、事件写入和统一 correlation ID。
- 完成 TaskContract 数据模型与右侧栏低保真实现。

### 第 31-60 天：跑通可信 Agent 闭环

- 上线 TaskFrame、Context Compiler、有限 Planner 与 Orchestrator。
- 迁移文件整理和应用启动两个插件，完成 dry-run、审批、能力令牌和 Verifier。
- 支持任务暂停、恢复、取消、超时和最大步骤预算。
- 界面展示计划、执行时间线和证据状态。

### 第 61-90 天：记忆、验证与发布门

- 上线 Memory Ledger MVP、用户确认、纠正、删除、私密模式。
- 增加本地检索、实体焦点与“我为何这样理解”卡片。
- 完成安全测试、崩溃恢复演练和 50 项基准评测。
- 只有达到 85% 成功率、零未授权 R3、100% 审计和证据覆盖后，才扩大工具范围。

## 23. 主要风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| 拆分期间行为变化 | 现有功能回归 | 兼容 API、Golden Test、逐模块切换开关 |
| 任务状态与真实世界不一致 | 重复执行或误报完成 | 幂等键、后置验证、恢复时先探测 |
| 记忆污染 | 长期误解用户 | 写入门、来源、置信度、冲突、用户治理 |
| 锚点被当成权限 | 越权操作 | 优先级与权限模型分离，令牌由 Policy Engine 签发 |
| 外部内容注入 | 泄露或危险操作 | 不可信标记、数据区隔离、注入检测、最小上下文 |
| 视觉自动化脆弱 | 误点和不可重复 | UIA 优先、坐标降级、动作后验证 |
| 过早多模态/硬件扩张 | 安全与复杂度失控 | 接口先行、模拟器先行、连续采集与实体动作后置 |
| 过早自研大模型 | 资金与时间浪费 | 先建设评测与数据飞轮，按瓶颈训练小模型 |

## 24. 最终建议

下一阶段的主线不是继续增加零散功能，而是完成三次“系统重心迁移”：从聊天记录迁移到任务与事件；从模型自述迁移到策略、工具和验证；从隐藏上下文迁移到用户可见的任务锚点与可治理记忆。

最先应交付的标志性版本不是“能控制更多软件”，而是一个小而完整的可信闭环：用户创建任务并写入锚点，系统生成计划，精确申请权限，在隔离 Worker 中执行文件整理或应用操作，独立验证结果，展示证据，失败可恢复，任务结束后由用户决定哪些信息值得长期记住。这个闭环一旦稳定，模型、插件、眼睛、耳朵和手脚都可以沿着相同协议安全生长。

---

## 附录 A：首批架构文档清单

- `docs/architecture/product-positioning.md`
- `docs/architecture/target-architecture.md`
- `docs/architecture/agent-runtime.md`
- `docs/architecture/context-memory.md`
- `docs/architecture/task-contract.md`
- `docs/architecture/security-model.md`
- `docs/architecture/plugin-contract.md`
- `docs/architecture/perception-contract.md`
- `docs/architecture/device-contract.md`
- `docs/architecture/migration-plan.md`
- ADR-001～007 的决策摘要见本文第 4 节，正式记录后续补齐。
- `docs/adr/ADR-008-90-day-mvp-boundary.md` 至 `ADR-014-deterministic-physical-safety.md`
- `docs/contracts/task-kernel-domain-contracts.md`

## 附录 B：Definition of Done

一个任务只有在以下条件全部满足时才可标记完成：目标和成功条件已固化；所有必需权限有效且与具体参数绑定；每个步骤均有终态；所有硬锚点检查通过；Verifier 对每条成功条件给出通过或明确人工验收；Evidence Package 可打开；失败补偿和未验证事项已披露；事件与审计完整写入；需要提升为长期记忆的信息已经用户确认。
