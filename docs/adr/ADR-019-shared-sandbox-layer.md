# ADR-019：统一沙箱管理层与执行后端分离

日期：2026-09-11，更新于 2026-09-12。状态：采用分层设计；首个真实 Python 后端已部署。

## 决策

任务级策略、工作副本和审计由项目内的 SandboxManager 管理；底层隔离由 SandboxBackend 适配。Windows Sandbox 是首个候选后端，而不是业务代码的直接依赖。Python venv、临时目录和普通 Worker 子进程不视为运行不可信代码的安全边界。

## 本次实现边界

- SandboxPolicy：有界文件、字节、内存、时间和输出预算；目前拒绝联网。
- SandboxAuthority：宿主签名，绑定任务、具体文件及哈希、可改列表和到期时间。签发器是进程内接口，不向模型或 HTTP 暴露。签名本身不替代 UI 明确授权，后续调用方必须先消费可信审批。
- SandboxManager：建立独立 input/work 副本、只在 work 精确替换、检查并发改动与路径、取消和保留现场。
- SandboxAuditStore：接入既有任务事件链、可删除载荷和乐观锁，不另建明文执行日志。审计失败时停止后续操作。
- SandboxBackend / SandboxResult：统一后端与结果契约。
- WindowsSandboxBackend：生成无映射、无登录命令的启动检查配置；仍作为后续更强隔离后端，组件已安装不自动开启执行。
- Wsl2SandboxBackend：只读探测 WSL2、发行版和部署标记；普通 WSL 默认可能允许 Windows 路径挂载、互操作和网络，因此即使探测到发行版也显式返回不可用。它是可插拔候选后端，不把 WSL 当成天然安全边界。
- AppContainerPythonBackend：首个已部署的真实后端，使用 Windows AppContainer/LPAC + Job Object，只支持固定 Python unittest 清单；没有 Hyper-V、Windows Sandbox 或可用 WSL2 时也可以在普通 Windows 用户设备上执行受限测试。

## 已接入与仍未完成的边界

AppContainer Python Runner 已注册到独立的 Python 执行 API，但仍不是任意代码执行接口。没有向旧 Worker 开放任意命令，也没有自动写回或自动合并原项目。

内存、时间、输出预算当前是策略约束声明，不是已经验证过的操作系统执行限制。真正执行前还需实现并验收运行时、超时终止、输出限制与回传、映射目录规则、依赖供应。

任务快照和补丁没有数据库/文件系统跨资源事务：写入前记录请求，状态进入 preparing/patching；中断后保留现场并禁止自动重放。取消不删除副本；自动清理、过期回收及隐私删除联动尚未实现，因此不可宣称具有完整生命周期治理。

后续还需持久化任务级授权撤销、输入清单与上下文追加许可、原项目安全合并、恢复机制和智能对话端到端验证。当前真实 Runner 不支持创建新文件、自动安装依赖或自动回写原项目。

## 验收顺序

1. 单元与真实 SQLite 审计测试验证基础不变量。
2. 已完成首个 AppContainer Python 适配器的合成项目边界验证；后续继续验收 Windows Sandbox/Hyper-V、加固 WSL2 和企业远程 Worker。
3. 接到已有对话任务卡片，在签名任务范围内完成修改与测试。
4. 验证原项目并发编辑保护、安全合并与仅撤销本任务变更，再宣布完整编程阶段完成。
