# 里程碑 1：行为基线

这里保存从当前后端源码确定性生成的契约快照，用于在后续重构中发现意外变化。

- `api_routes.json`：HTTP 方法、路径、处理函数及所属模块。
- `database_schema.json`：SQLAlchemy 表、字段类型及字段选项。
- `runtime_smoke.md`：真实后端启动和健康检查的已验证基线。
- `build_performance.md`：当前可确认的运行数据，以及尚待专用构建环境补齐的指标。

检查基线是否仍与源码一致：

```powershell
python backend/tools/generate_contract_baselines.py --check
```

只有在确认接口或数据库变更符合设计后，才更新快照：

```powershell
python backend/tools/generate_contract_baselines.py
```

快照不是数据库迁移机制。进入任务内核开发前仍需引入正式的 Alembic 迁移流程。

安装最小运行依赖后，可执行真实启动冒烟测试：

```powershell
backend\.venv\Scripts\python.exe backend\tools\smoke_health.py
```
