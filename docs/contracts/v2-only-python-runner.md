# V2-only 与真实 Python Runner 验收（2026-09-13）

## 发布行为

- 本地公开业务 API 只保留 `/api/v2`；`/`、`/health` 是基础健康检查。
- V1 旧 URL 一律返回 410 / API_VERSION_RETIRED，不转发请求、不执行旧操作。
- 56 个基础/管理路由（其中 2 个健康检查）移入 `api/v2/local`。聊天、资源读取、软件登记、白名单、设置、审计和安全事件仍受本地会话鉴权。
- 46 个已被 S0.5 策略禁止的旧路由处理器从源码移除，明细见 `v2-retired-routes.json`。包括旧任意命令入口、旧直接文件写入、旧自动化 runner、未发布抓包/外部进程操作。迁移未放宽既有权限。
- 91 个可信任务路由继续使用 Task / Approval / Worker / Verifier。新增能力须写入 `api/v2/route_policy.py`；仅改为 V2 URL 不会获得调用权限。
- 旧命令服务的直接调用拒绝仍保留，防止内部绕过。仅保留 V2 HTTP 不表示所有底层服务均已重写，也不表示所有暂未发布能力都已开放。
- 安全快照缺失时显示“尚未检测”，不显示伪造的 0 分或防护关闭。已保存事件与审计通过快照接口的独立 records 字段读取，不依赖外部采集，也不轮询已禁用的旧采集动作。

## Python 执行

使用 Windows LPAC + Job Object + 固定只读 Python 运行时；不要求启动 Hyper-V 或安装 WSL。
只支持纯 Python 标准库、固定 unittest 发现；禁止网络、安装依赖、子进程、GUI 和测试期间文件写入。

`candidate` 的准确含义是资产完整性检查通过、可以尝试执行，每次导入项目代码前仍需隔离预检。
它不是“只允许模拟”，也不是跳过每轮隔离检查的生产证明。前端显示“可执行；每次启动前验证隔离”。

每轮证据包含固定执行清单、原项目和副本哈希核对、退出码、原生清理状态、受限 stdout/stderr、逐项 unittest 结果与 JUnit XML。
宿主写入 evidence.json 和制品哈希；下载前重新核对。测试报告属于 guest 自报，不作为业务语义或隔离性的独立证明。
测试通过后仍需用户审阅差异并确认保存。无报告、超时、取消、输出超限和清理不明均不能成为成功。

## 当前机器实际验收

- 原生 7 项边界测试通过：运算、普通/native 宿主读取拒绝、工作区写入拒绝、网络拒绝、子进程拒绝、环境秘密不继承。
- 新增 5 项真实执行验收通过：成功/JUnit、测试失败、超时、取消、输出超限；均检查原项目哈希、进程退出和配置清理。
- 16 项编程任务测试通过，含实际 LPAC 两轮失败修复与独立确认保存。模型回复使用确定的合成补丁，未调用付费模型。
- V2 实际 HTTP 检查覆盖旧 URL 退役、OpenAPI、鉴权和资源/安全/聊天/设置查询。
- 前端生产构建及 4 项前端测试通过；构建仍有现存大分包提示。

本机验收不能代替不同 Windows 版本、干净机器、签名安装包及非开发环境的发布验收。

## 复验命令（项目根目录 PowerShell）

```powershell
$env:XINGSHU_CODING_LPAC_SMOKE='1'
& .\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_runner_acceptance.py
& .\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_coding_agent.py
$env:ASTRACORE_RUNTIME_SMOKE='1'
& .\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_v2_surface.py
```

测试使用临时数据库/合成源码，不删除用户任务、记忆或项目文件。API 版本变化不迁移或清空业务数据库。
