# S0.5 HTTP 入口治理清单

由 backend/tools/audit_entrypoints.py 从源码生成；检查日期 2026-09-09。

- system：2
- read-only：33
- denied：46
- control-plane：21
- trusted-v2：61

控制面写入只操作应用自有数据或登记信任，不能直接执行任务。V2 保留各领域现有审批/验证；中央能力闸门只发布已审核能力。此表不将所有 V2 路由都宣称为完整 Agent Runner。

|方法|路径|处理|源码|
|---|---|---|---|
|GET|/|system|backend/api/v1/platform.py|
|GET|/api/v1/ai/status|read-only|backend/api/v1/control_panel.py|
|POST|/api/v1/applications/kill|denied|backend/api/v1/applications.py|
|POST|/api/v1/applications/launch|denied|backend/api/v1/applications.py|
|GET|/api/v1/auth/bootstrap|read-only|backend/api/v1/platform.py|
|POST|/api/v1/automation/execute|denied|backend/api/v1/automation.py|
|GET|/api/v1/automation/history|read-only|backend/api/v1/automation.py|
|POST|/api/v1/automation/pause/{task_id}|control-plane|backend/api/v1/automation.py|
|POST|/api/v1/automation/plans/confirm|denied|backend/api/v1/automation.py|
|POST|/api/v1/automation/plans/prepare|denied|backend/api/v1/automation.py|
|POST|/api/v1/automation/resume/{task_id}|denied|backend/api/v1/automation.py|
|POST|/api/v1/automation/retry/{task_id}|denied|backend/api/v1/automation.py|
|POST|/api/v1/automation/runner|denied|backend/api/v1/automation.py|
|GET|/api/v1/automation/running|read-only|backend/api/v1/automation.py|
|GET|/api/v1/automation/skills|read-only|backend/api/v1/automation.py|
|GET|/api/v1/automation/status/{task_id}|read-only|backend/api/v1/automation.py|
|POST|/api/v1/automation/stop/{task_id}|control-plane|backend/api/v1/automation.py|
|GET|/api/v1/automation/tasks|read-only|backend/api/v1/automation.py|
|POST|/api/v1/automation/tasks|denied|backend/api/v1/automation.py|
|DELETE|/api/v1/automation/tasks/{task_id}|denied|backend/api/v1/automation.py|
|GET|/api/v1/automation/tasks/{task_id}|read-only|backend/api/v1/automation.py|
|PUT|/api/v1/automation/tasks/{task_id}|denied|backend/api/v1/automation.py|
|GET|/api/v1/automation/today_count|read-only|backend/api/v1/automation.py|
|POST|/api/v1/automation/workflows/prepare|denied|backend/api/v1/automation.py|
|GET|/api/v1/automation/workflows/templates|read-only|backend/api/v1/automation.py|
|POST|/api/v1/chat/attachments|control-plane|backend/api/v1/chat.py|
|POST|/api/v1/chat/completions|control-plane|backend/api/v1/chat.py|
|GET|/api/v1/chat/conversations|read-only|backend/api/v1/chat.py|
|GET|/api/v1/chat/history|read-only|backend/api/v1/chat.py|
|POST|/api/v1/chat/ocr|denied|backend/api/v1/chat.py|
|GET|/api/v1/chat/ocr/status|denied|backend/api/v1/chat.py|
|POST|/api/v1/commands/execute|denied|backend/api/v1/platform.py|
|POST|/api/v1/file_operations/copy|denied|backend/api/v1/files.py|
|POST|/api/v1/file_operations/create_directory|denied|backend/api/v1/files.py|
|POST|/api/v1/file_operations/delete|denied|backend/api/v1/files.py|
|POST|/api/v1/file_operations/delete_confirm|denied|backend/api/v1/files.py|
|GET|/api/v1/file_operations/download|read-only|backend/api/v1/files.py|
|GET|/api/v1/file_operations/drives|read-only|backend/api/v1/files.py|
|GET|/api/v1/file_operations/list|read-only|backend/api/v1/files.py|
|POST|/api/v1/file_operations/move|denied|backend/api/v1/files.py|
|GET|/api/v1/file_operations/preview|read-only|backend/api/v1/files.py|
|GET|/api/v1/file_operations/recycle_bin|read-only|backend/api/v1/files.py|
|POST|/api/v1/file_operations/recycle_bin/restore|denied|backend/api/v1/files.py|
|POST|/api/v1/file_operations/rename|denied|backend/api/v1/files.py|
|POST|/api/v1/file_operations/upload|denied|backend/api/v1/files.py|
|GET|/api/v1/knowledge/documents|read-only|backend/api/v1/control_panel.py|
|POST|/api/v1/knowledge/documents|control-plane|backend/api/v1/control_panel.py|
|DELETE|/api/v1/knowledge/documents/{document_id}|control-plane|backend/api/v1/control_panel.py|
|POST|/api/v1/music/netease/play|denied|backend/api/v1/interactions.py|
|POST|/api/v1/music/netease/search/confirm|denied|backend/api/v1/interactions.py|
|POST|/api/v1/permissions/applications/allow_once|denied|backend/api/v1/applications.py|
|POST|/api/v1/permissions/file_operations/grant|control-plane|backend/api/v1/files.py|
|POST|/api/v1/permissions/gui/allow_once|denied|backend/api/v1/interactions.py|
|POST|/api/v1/permissions/network_search/grant|denied|backend/api/v1/files.py|
|GET|/api/v1/permissions/session_status|read-only|backend/api/v1/files.py|
|POST|/api/v1/runtime/application_launches|denied|backend/api/v1/applications.py|
|GET|/api/v1/runtime/tasks/{task_id}|read-only|backend/api/v1/applications.py|
|GET|/api/v1/security/alert_policy|read-only|backend/api/v1/security_monitor.py|
|PUT|/api/v1/security/alert_policy|control-plane|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/application_whitelist|read-only|backend/api/v1/applications.py|
|POST|/api/v1/security/application_whitelist/confirm|control-plane|backend/api/v1/applications.py|
|POST|/api/v1/security/application_whitelist/prepare|control-plane|backend/api/v1/applications.py|
|DELETE|/api/v1/security/audit_logs|control-plane|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/audit_logs/export|read-only|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/events|read-only|backend/api/v1/security_monitor.py|
|DELETE|/api/v1/security/events/processed|control-plane|backend/api/v1/security_monitor.py|
|PATCH|/api/v1/security/events/{event_id}|control-plane|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/network_monitor|denied|backend/api/v1/security_monitor.py|
|POST|/api/v1/security/packet_capture/colasoft/launch|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/history|denied|backend/api/v1/packet_capture.py|
|DELETE|/api/v1/security/packet_capture/history/{filename}|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/interfaces|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/providers|denied|backend/api/v1/packet_capture.py|
|POST|/api/v1/security/packet_capture/start|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/{capture_id}|denied|backend/api/v1/packet_capture.py|
|POST|/api/v1/security/packet_capture/{capture_id}/cancel|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/{capture_id}/packet/{packet_number}/raw|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/packet_capture/{capture_id}/report|denied|backend/api/v1/packet_capture.py|
|GET|/api/v1/security/real_status|denied|backend/api/v1/security_monitor.py|
|POST|/api/v1/security/status_checks|denied|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/status_checks/{task_id}|read-only|backend/api/v1/security_monitor.py|
|GET|/api/v1/security/status_snapshot|read-only|backend/api/v1/security_monitor.py|
|GET|/api/v1/settings|read-only|backend/api/v1/control_panel.py|
|POST|/api/v1/settings|control-plane|backend/api/v1/control_panel.py|
|GET|/api/v1/software_downloads/catalog|read-only|backend/api/v1/software_downloads.py|
|POST|/api/v1/software_downloads/confirm|denied|backend/api/v1/software_downloads.py|
|POST|/api/v1/software_downloads/prepare|denied|backend/api/v1/software_downloads.py|
|GET|/api/v1/storage/backup|denied|backend/api/v1/storage.py|
|POST|/api/v1/storage/cleanup|denied|backend/api/v1/storage.py|
|PUT|/api/v1/storage/policy|control-plane|backend/api/v1/storage.py|
|GET|/api/v1/storage/summary|read-only|backend/api/v1/storage.py|
|GET|/api/v1/system/applications|read-only|backend/api/v1/applications.py|
|POST|/api/v1/system/applications/manual|control-plane|backend/api/v1/applications.py|
|DELETE|/api/v1/system/applications/manual/{app_name}|control-plane|backend/api/v1/applications.py|
|POST|/api/v1/system/applications/preferences|control-plane|backend/api/v1/applications.py|
|POST|/api/v1/system/applications/verify|control-plane|backend/api/v1/applications.py|
|GET|/api/v1/system/scan_software|read-only|backend/api/v1/applications.py|
|POST|/api/v1/system/software_scans|control-plane|backend/api/v1/applications.py|
|GET|/api/v1/system/status|read-only|backend/api/v1/platform.py|
|GET|/api/v1/user/preferences|read-only|backend/api/v1/control_panel.py|
|PUT|/api/v1/user/preferences|control-plane|backend/api/v1/control_panel.py|
|POST|/api/v2/action-dialogue/confirm|trusted-v2|backend/api/v2/action_dialogue.py|
|POST|/api/v2/action-dialogue/turn|trusted-v2|backend/api/v2/action_dialogue.py|
|GET|/api/v2/approvals/{approval_id}|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/approvals/{approval_id}/approve|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/approvals/{approval_id}/deny|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/approvals/{approval_id}/expire|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/approvals/{approval_id}/revoke|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/execution-jobs/lease|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/recover-expired|trusted-v2|backend/api/v2/execution_jobs.py|
|GET|/api/v2/execution-jobs/{job_id}|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/{job_id}/complete|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/{job_id}/fail|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/{job_id}/heartbeat|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/{job_id}/operations/sync|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/execution-jobs/{job_id}/process/sync|trusted-v2|backend/api/v2/execution_jobs.py|
|GET|/api/v2/file-organizer/directories|trusted-v2|backend/api/v2/pdf_organizer.py|
|POST|/api/v2/orchestrations|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/project-inspections|trusted-v2|backend/api/v2/project_inspections.py|
|GET|/api/v2/tasks|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks|trusted-v2|backend/api/v2/tasks.py|
|GET|/api/v2/tasks/{task_id}|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/acceptance|trusted-v2|backend/api/v2/orchestrations.py|
|GET|/api/v2/tasks/{task_id}/anchor|trusted-v2|backend/api/v2/task_anchors.py|
|POST|/api/v2/tasks/{task_id}/anchor|trusted-v2|backend/api/v2/task_anchors.py|
|GET|/api/v2/tasks/{task_id}/anchor/history|trusted-v2|backend/api/v2/task_anchors.py|
|GET|/api/v2/tasks/{task_id}/approvals|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/cancel|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/context/compile|trusted-v2|backend/api/v2/memory_context.py|
|GET|/api/v2/tasks/{task_id}/contexts|trusted-v2|backend/api/v2/memory_context.py|
|DELETE|/api/v2/tasks/{task_id}/contexts/{context_id}|trusted-v2|backend/api/v2/memory_context.py|
|GET|/api/v2/tasks/{task_id}/events|trusted-v2|backend/api/v2/tasks.py|
|GET|/api/v2/tasks/{task_id}/evidence|trusted-v2|backend/api/v2/orchestrations.py|
|GET|/api/v2/tasks/{task_id}/execution-jobs|trusted-v2|backend/api/v2/execution_jobs.py|
|POST|/api/v2/tasks/{task_id}/file-recovery|trusted-v2|backend/api/v2/pdf_organizer.py|
|GET|/api/v2/tasks/{task_id}/memories|trusted-v2|backend/api/v2/memory_context.py|
|POST|/api/v2/tasks/{task_id}/memories|trusted-v2|backend/api/v2/memory_context.py|
|DELETE|/api/v2/tasks/{task_id}/memories/{memory_id}|trusted-v2|backend/api/v2/memory_context.py|
|GET|/api/v2/tasks/{task_id}/memory-candidates|trusted-v2|backend/api/v2/memory_context.py|
|POST|/api/v2/tasks/{task_id}/memory-candidates|trusted-v2|backend/api/v2/memory_context.py|
|POST|/api/v2/tasks/{task_id}/memory-candidates/{candidate_id}/review|trusted-v2|backend/api/v2/memory_context.py|
|GET|/api/v2/tasks/{task_id}/orchestration|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/tasks/{task_id}/orchestration|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/tasks/{task_id}/orchestration/advance|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/tasks/{task_id}/orchestration/approve|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/tasks/{task_id}/orchestration/deny|trusted-v2|backend/api/v2/orchestrations.py|
|POST|/api/v2/tasks/{task_id}/pause|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/pdf-confirm|trusted-v2|backend/api/v2/pdf_organizer.py|
|POST|/api/v2/tasks/{task_id}/pdf-preview|trusted-v2|backend/api/v2/pdf_organizer.py|
|POST|/api/v2/tasks/{task_id}/plan|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/plan-candidate|trusted-v2|backend/api/v2/planner.py|
|POST|/api/v2/tasks/{task_id}/resume|trusted-v2|backend/api/v2/tasks.py|
|GET|/api/v2/tasks/{task_id}/steps|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/steps/{step_id}/cancel|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/steps/{step_id}/ready|trusted-v2|backend/api/v2/tasks.py|
|GET|/api/v2/tasks/{task_id}/tool-calls|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tasks/{task_id}/tool-calls|trusted-v2|backend/api/v2/tasks.py|
|GET|/api/v2/tool-calls/{tool_call_id}|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tool-calls/{tool_call_id}/authorize|trusted-v2|backend/api/v2/tasks.py|
|POST|/api/v2/tool-calls/{tool_call_id}/enqueue|trusted-v2|backend/api/v2/execution_jobs.py|
|GET|/api/v2/tool-calls/{tool_call_id}/verification|trusted-v2|backend/api/v2/verifications.py|
|POST|/api/v2/tool-calls/{tool_call_id}/verify|trusted-v2|backend/api/v2/verifications.py|
|GET|/health|system|backend/api/v1/platform.py|

## 非 HTTP 入口

|入口|处理|
|---|---|
|聊天普通回答|保留；删除旧操作服务调用链，执行类意图给出未执行说明|
|旧 IntentEngine.manage_dialog|只保留系统状态及软件扫描；其他动作不调用执行分支|
|WindowsAutomationService 与 WindowsAutomation|应用、命令、GUI、Office、进程终止的旧服务入口统一拒绝|
|FileOp 与 Click/Type/Hotkey Action|直接调用 execute 也拒绝|
|旧 LocalTaskRuntime 启动与文件后台任务|入口和实际执行函数均拒绝；软件扫描保留|
|旧计划 execute_confirmed_plan 与 execute_planned_action|均拒绝；GUI/音乐确认执行函数同样拒绝|
|V2 Worker 分派|中央能力闸门；保留已批准的文件整理和无参数交互应用，拒绝解释器与项目命令|
|Worker supervisor 与 task maintenance|宿主基础设施，仅运行打包内 Worker、租约回收与保留策略；不是模型可选工具|
|软件扫描与缓存|保留静态注册表/快捷方式/目录索引，缓存写入应用自有目录；不启动被扫描应用|
|存储维护|自有数据保留策略继续生效；旧导出备份/手工清理接口等待治理|
|桌面 Electron/Tauri 与浏览器 UI|HTTP 请求统一经过中央闸门；未对原生壳做操作系统隔离认证|

新增入口不得以 HTTP 方法只读推断无副作用；GET 派生外部进程的抓包与诊断入口已关闭。部署后须重启后端，清除旧进程内后台任务。

