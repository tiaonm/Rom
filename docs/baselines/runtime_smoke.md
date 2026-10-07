# 后端运行基线

本页保留 **2026-08-31 的历史结果**。当前结果与复现方式见 [2026-10-07 第一阶段验收记录](phase1-2026-10-07.md)；下方路由数量、健康响应与未覆盖项不代表最新版本。

## 已验证环境

- 日期：2026-08-31
- 操作系统：Windows
- Python：3.12
- 依赖：`backend/requirements-runtime.txt`
- 启动器：Uvicorn
- 数据库：本地 SQLite

## 验证结果

真实应用成功导入并完成 FastAPI lifespan 初始化；业务契约包含 102 个 HTTP 路由，应用运行时连同 OpenAPI/文档路由共注册 106 个路由。

`GET /health` 返回 HTTP 200，响应满足：

```json
{
  "code": 200,
  "data": {
    "status": "healthy",
    "services": {
      "database": true,
      "ai_engine": true,
      "windows_automation": true,
      "security_sandbox": true
    }
  }
}
```

管理员权限不是服务健康的必要条件；非管理员启动时部分 Windows 自动化能力可能受限。

## 重复验证

在项目根目录执行：

```powershell
backend\.venv\Scripts\python.exe backend\tools\smoke_health.py
```

脚本会选择空闲本地端口、启动真实后端、检查 `/health`，并在成功或失败后关闭子进程。

关键 API 行为测试：

```powershell
$env:ASTRACORE_RUNTIME_SMOKE = "1"
backend\.venv\Scripts\python.exe -m unittest backend.tests.test_runtime_api_smoke -v
```

该测试使用临时 SQLite 数据库和临时授权目录，不启动真实应用程序。它覆盖可信本地来源的令牌初始化、未授权请求拒绝、应用白名单拒绝、聊天输入校验、文件授权和越界拒绝，以及审计信息脱敏。

## 当前未覆盖

- 安装包构建、安装和卸载。
- 浏览器/桌面界面的 UI 端到端流程。
- AI 模型服务和第三方模型 API 的真实调用。
- 需要管理员权限的 Windows 自动化操作。
- 压力、长稳和性能基线。
