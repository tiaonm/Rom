# 星枢智控 · 独立 V2 Agent 平台

面向 Windows 的本地前后端项目：React/Vite、FastAPI、SQLite。业务接口由本项目自行提供，不依赖旧项目服务，不将 V2 请求转发给 V1。

当前基准、复现命令、测试跳过原因和遗留问题见 [第一阶段验收记录（2026-10-07）](docs/baselines/phase1-2026-10-07.md)。历史测试数量不代表当前提交的验证结果。

[第二阶段设计交付](docs/contracts/phase2-design-acceptance.md) 已固定后续仓库 Agent 的工具、授权、预算和证据契约；[ADR-022](docs/adr/ADR-022-scoped-repository-agent-contract.md) 仅确定新 profile 的设计，不表示第三阶段能力已经实现或开放。

## 当前能力与边界

- 对话、图片附件、历史会话删除、对话锚点及受控上下文。
- 网页/Python 编程副本、固定范围确认、受限预览或隔离测试、有限修复、差异审阅和单独确认保存。
- 任务草案、精确审批、Worker 执行、验证与结果验收；取消、恢复和审计。
- 软件资产登记、白名单管理与受控启动；文件授权浏览、预览、下载。
- 公开新闻搜索：独立 V2 联网授权、关键词确认、固定搜索源、到期/撤销和真实工具记录。
- 资源中心/自动化记录聚合、系统运行状态、安全事件与操作审计。

**有界 Agent，不是任意代码执行器。** 网页 iframe 不是操作系统沙箱；Python 采用已配置并通过预检的原生 LPAC/Job Object Runner。任务测试通过不等于用户已经验收。网络搜索授权不会给编程 Runner 开放联网。

文件页写操作、全量备份/清理、可视化编排、专门 OCR、系统防护采集及抓包仍有独立 V2 迁移缺口，不能将暂时禁用视作迁移完成。详见 [P0 接口审计与验收进度](docs/contracts/p0-independent-v2-progress.md)。

## 启动

使用 Python 3.12 与 Node.js 22.12+（CI 使用 Node 22）。本机 Node 20.19.6 的网页测试和构建已通过，但锁定的 Electron 依赖要求 Node 22.12+，新环境按后者准备。

首次安装（项目根目录；以下仅准备网页开发，不下载 Electron 二进制）：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-runtime.txt
cd frontend
npm.cmd ci --ignore-scripts --no-audit --no-fund
cd ..
```

后端（从项目根目录）：

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 32684
```

前端（另开终端）：

```powershell
cd frontend
npm.cmd run dev
```

开发脚本已包含打开浏览器的参数，无需再次追加 `--open`。若提示 3000 已占用，请先确认已有前端是否仍在运行，不要重复启动。生产预览使用 `npm.cmd start`（会先构建）。

## 接口与安全

- 健康检查：`GET /health`。
- 前端从 `GET /api/v2/auth/bootstrap` 获取内存控制会话；敏感接口需本机令牌和会话头，不应把令牌写入 URL 或本地存储。
- 对话：`POST /api/v2/chat/completions`。
- 受控任务：`/api/v2/action-dialogue/*`、`/api/v2/tasks/*`。
- 编程：`/api/v2/coding/*`。
- 活动聚合：`GET /api/v2/activity`。
- 公开搜索权限：`/api/v2/permissions/network_search` 及 `/grant`、`/revoke`。
- 公开搜索：`POST /api/v2/network/search`。
- 完整接口以 [路由基线](docs/baselines/api_routes.json) 与 [显式路由策略](backend/api/v2/route_policy.py) 为准。

V1 URL 已退役；这不意味着原有产品能力应该删除。能力迁移必须补齐独立服务、确认和验证。模型输出不是授权，平台不开放通用任意命令接口，也不应开放到 `0.0.0.0`。

## 开发与验证

```powershell
cd frontend
npm.cmd test
npm.cmd run build
cd ../backend
../.venv/Scripts/python.exe tools/generate_contract_baselines.py --check
```

真实 HTTP、Worker、LPAC 与浏览器回归的完整步骤见 [第一阶段验收记录](docs/baselines/phase1-2026-10-07.md)。独立 V2 迁移缺口见 [P0 进度](docs/contracts/p0-independent-v2-progress.md)。页面回归使用固定模型和搜索响应，不能据此保证外部服务可用。

## 许可证

沿用项目既有 CC0 1.0 Universal 许可证。

