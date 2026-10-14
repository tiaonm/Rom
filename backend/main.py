#!/usr/bin/env python3
"""
超控项目 - 后端主程序
基于FastAPI的智能助手后端服务
提供AI对话、Windows自动化、安全沙箱、系统监控等API接口
"""

import logging
import asyncio
from runtime.task_maintenance import TaskMaintenance
from runtime.worker_supervisor import WorkerSupervisor
from api.v2.pdf_organizer import create_pdf_organizer_router
from api.v2.action_dialogue import create_action_dialogue_router
from api.v2.project_inspections import create_project_inspection_router
from api.entrypoint_governance import install_entrypoint_governance
from services.action_dialogue_service import ActionDialogueService
import os
import sys
import time
import secrets
from contextlib import asynccontextmanager
from typing import Optional
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from config import settings
from api.v2.tasks import create_task_router
from api.v2.task_anchors import create_task_anchor_router
from api.v2.memory_context import create_memory_context_router
from api.v2.execution_jobs import create_execution_job_router
from api.v2.verifications import create_verification_router
from api.v2.orchestrations import create_orchestration_router
from api.v2.planner import create_planner_router
from api.v2.report_understanding import create_report_understanding_router
from api.v2.capability_candidates import create_capability_candidate_router
from api.v2.python_execution import create_python_execution_router
from api.v2.coding_tasks import create_coding_task_router
from api.v2.repository_evaluations import create_repository_evaluation_router
from api.v2.repository_projects import create_repository_project_router
from services.repository_evaluation_service import RepositoryEvaluationService
from api.v2.network_search import create_network_search_router
from services.network_search_service import NetworkSearchService
from api.v2.activity import create_activity_router
from api.v2.local.applications import create_application_router
from api.v2.local.automation import create_automation_router
from api.v2.local.chat import create_chat_router
from api.v2.local.control_panel import create_control_panel_router
from api.v2.local.files import create_file_router
from api.v2.local.interactions import create_interaction_router
from api.v2.local.software_downloads import create_software_download_router
from api.v2.local.security_monitor import create_security_monitor_router
from api.v2.local.packet_capture import create_packet_capture_router
from api.v2.local.platform import create_platform_router
from api.v2.local.storage import create_storage_router
from database.data_access import DataAccess
from services.automation_facade import WindowsAutomationService
from services.automation_execution import create_automation_execution_services
from services.application_registry import ApplicationRegistry
from services.file_policy import FileAccessPolicy
from services.intent_engine import AIEngine
from services.interaction_service import create_interaction_services
from services.chat_commands import create_chat_command_services
from services.chat_context import ChatContextService
from services.local_resources import LocalResources
from services.security_sandbox import SecurityConfig, SecuritySandbox
from services.security_status import SecurityPolicyStore, create_security_status_reader
from services.storage_service import StorageService
from integrations.model_clients import DeepSeekClient
from infrastructure.migrations import upgrade_database
from infrastructure.task_event_store import TaskEventStore
from infrastructure.execution_queue_store import ExecutionQueueStore
from infrastructure.file_operation_journal_store import FileOperationJournalStore
from infrastructure.process_launch_journal_store import ProcessLaunchJournalStore
from infrastructure.task_anchor_store import TaskAnchorStore
from infrastructure.memory_context_store import MemoryContextStore
from infrastructure.memory_candidate_store import MemoryCandidateStore
from infrastructure.verification_store import VerificationStore
from infrastructure.orchestration_store import OrchestrationStore
from runtime.local_tasks import LocalTaskRuntime
from runtime.permissions import packet_capture_sessions
from runtime.worker_identity import is_worker_endpoint, verify_worker_token
from services.task_application_service import TaskApplicationService
from services.execution_queue_service import ExecutionQueueService
from services.file_operation_journal_service import FileOperationJournalService
from services.process_launch_journal_service import ProcessLaunchJournalService
from services.task_anchor_service import TaskAnchorService
from services.memory_context_service import ContextCompilerService, MemoryLedgerService
from services.memory_candidate_service import MemoryCandidateService
from services.verification_service import VerificationService
from services.trusted_task_orchestrator import TrustedTaskOrchestrator

# ========== 关键修改1：添加路径，导入真实的Windows自动化模块 ==========
# 添加项目根目录到Python路径
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# 导入真实的Windows自动化模块（替换模拟类）
try:
    # 直接从services目录导入（因为当前在backend目录下）
    from services.windows_automation import is_admin
    # 导入psutil和pywinauto（确保已安装：pip install psutil pywinauto）
    import psutil
    import pywinauto
except ImportError as e:
    print(f"导入自动化模块失败: {e}")
    print("请安装依赖：pip install psutil pywinauto")
    sys.exit(1)

# ========== 修复：提前定义SecurityConfig和SecuritySandbox类 ==========
# 会话级权限只存在内存中：刷新浏览器或重启后端后会自动失效。
# 这样即使网页长期打开，也不会把磁盘、联网或应用启动权限永久交给前端。
# 会话权限和确认状态集中在 runtime.permissions，并继续保持仅驻留内存。
# 每次后端启动生成的本地控制令牌。它不写入数据库、日志或磁盘；重启后即失效。
# 令牌用于阻止其他网页借浏览器调用本机的“写入/执行”接口。它不是 Windows
# 账户凭据，也不应被当作管理员授权使用。
LOCAL_CONTROL_TOKEN = secrets.token_urlsafe(48)
# 由服务端签发的会话标识，用于替代前端自行拼出的 session_id。它同样仅
# 存在于当前后端进程，重启后所有目录、联网和应用启动授权都会自然失效。
LOCAL_CONTROL_SESSION_ID = secrets.token_urlsafe(24)
# Worker 根密钥只存在于控制面；独立进程接收绑定 ID/profile 的派生令牌。
WORKER_ROOT_SECRET = os.environ.get("ASTRACORE_WORKER_ROOT_SECRET") or secrets.token_urlsafe(48)
LOCAL_FRONTEND_ORIGINS = {
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:32685",
    "http://127.0.0.1:32685",
    "http://tauri.localhost",
    "https://tauri.localhost",
}


def _is_loopback_request(request: Request) -> bool:
    """Return whether the TCP peer is the local computer, including IPv6 loopback."""
    client_host = (request.client.host if request.client else "").split("%", 1)[0]
    return client_host in {"127.0.0.1", "::1", "localhost"}


def _is_allowed_frontend_origin(request: Request) -> bool:
    """Only the bundled/dev local UI may bootstrap an in-memory control token."""
    return (request.headers.get("origin") or "").rstrip("/").lower() in LOCAL_FRONTEND_ORIGINS


local_task_runtime = LocalTaskRuntime(
    security_status_provider=lambda days: security_status_reader(days),
    windows_automation_provider=lambda: windows_automation,
    security_sandbox_provider=lambda: security_sandbox,
)

local_resources = LocalResources(settings, Path(__file__).resolve().parent)
local_data_directory = local_resources.data_directory
network_search_service = NetworkSearchService(lambda: local_data_directory() / 'network-searches')
captures_directory = local_resources.captures_directory
chat_uploads_directory = local_resources.chat_uploads_directory
local_tessdata_directory = local_resources.tessdata_directory
configure_local_tesseract = local_resources.configure_tesseract
prepare_chat_image_for_ocr = local_resources.prepare_chat_image_for_ocr
load_local_chat_vision_images = local_resources.load_chat_vision_images
find_tshark = local_resources.find_tshark
find_colasoft_capsa = local_resources.find_colasoft_capsa


application_preferences_path = local_data_directory() / "application_preferences.json"
file_policy = FileAccessPolicy()
_is_within = file_policy.is_within
is_protected_system_path = file_policy.is_protected_system_path
get_authorized_file_target = file_policy.authorized_target
# 网络监控仅保留上一轮网卡计数器，用于计算速率；15 分钟未访问会自动过期，
# 不保存报文、通信内容或长期流量历史。
# 最多保留 30 个 30 秒采样点（约 15 分钟），用于仅在内存中的流量趋势展示。
# Keys are retained briefly only to avoid repeated audit entries while a
# connection remains active. A timestamp map can be pruned unlike an unbounded
# set of every remote address ever seen.


# 第一版仅提供经过人工确认的官方来源；不接受前端传入任意下载 URL。
OFFICIAL_SOFTWARE_CATALOG = {
    "vscode": {
        "name": "Visual Studio Code（Windows 用户安装包）",
        "publisher": "Microsoft",
        "url": "https://update.code.visualstudio.com/latest/win32-x64-user/stable",
        "filename": "VSCodeUserSetup.exe",
    },
}


# Create the log directory before opening the file handler. Test and worker
# processes may opt into a private directory so they never compete for the
# desktop server's fixed log file on Windows.
log_directory = Path(os.environ.get("ASTRACORE_LOG_DIR", "logs")).expanduser()
log_directory.mkdir(parents=True, exist_ok=True)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(log_directory / 'app.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# 全局服务实例
data_access: Optional[DataAccess] = None
ai_engine: Optional[AIEngine] = None
windows_automation: Optional[WindowsAutomationService] = None
security_sandbox: Optional[SecuritySandbox] = None
deepseek_client: Optional[DeepSeekClient] = None
task_store: Optional[TaskEventStore] = None
task_application_service: Optional[TaskApplicationService] = None
execution_queue_service: Optional[ExecutionQueueService] = None
file_operation_journal_service: Optional[FileOperationJournalService] = None
process_launch_journal_service: Optional[ProcessLaunchJournalService] = None
task_anchor_service: Optional[TaskAnchorService] = None
memory_ledger_service: Optional[MemoryLedgerService] = None
context_compiler_service: Optional[ContextCompilerService] = None
memory_candidate_service: Optional[MemoryCandidateService] = None
verification_service: Optional[VerificationService] = None
trusted_task_orchestrator: Optional[TrustedTaskOrchestrator] = None

storage_service = StorageService(
    settings=settings,
    data_access_provider=lambda: data_access,
    security_sandbox_provider=lambda: security_sandbox,
    packet_capture_sessions_provider=lambda: packet_capture_sessions,
    local_data_directory_provider=local_data_directory,
    captures_directory_provider=captures_directory,
    application_preferences_path=application_preferences_path,
    logger=logger,
)
application_registry = ApplicationRegistry(
    preferences_path=application_preferences_path,
    windows_automation_provider=lambda: windows_automation,
    logger=logger,
)
load_application_preferences = application_registry.load_preferences
save_application_preferences = application_registry.save_preferences
get_saved_application_index = application_registry.get_index
calculate_file_sha256 = application_registry.calculate_sha256
get_persistently_allowed_application = application_registry.get_allowed
is_persistently_allowed_application = application_registry.is_allowed
resolve_persistently_allowed_application = application_registry.resolve_allowed
security_policy_store = SecurityPolicyStore(
    data_access_provider=lambda: data_access,
    logger=logger,
)
read_powershell_json = security_policy_store.read_powershell_json
upsert_local_security_events = security_policy_store.upsert_events
get_security_alert_policy = security_policy_store.get_alert_policy
validate_security_alert_policy = security_policy_store.validate_alert_policy
parse_windows_timestamp = security_policy_store.parse_windows_timestamp


chat_command_services = create_chat_command_services(
    data_access_provider=lambda: data_access,
    file_policy=file_policy,
    logger=logger,
)
record_file_automation = chat_command_services.record_file_automation
create_authorized_directory = chat_command_services.create_authorized_directory
create_authorized_react_login_project = chat_command_services.create_authorized_react_login_project
request_authorized_deletion = chat_command_services.request_authorized_deletion
run_authorized_web_search = chat_command_services.run_authorized_web_search
open_authorized_website = chat_command_services.open_authorized_website


# 工具函数：生成当前时间戳
def get_current_timestamp() -> str:
    """生成ISO格式的当前时间戳"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


security_status_reader = create_security_status_reader(
    data_access_provider=lambda: data_access,
    security_sandbox_provider=lambda: security_sandbox,
    get_security_alert_policy=get_security_alert_policy,
    read_powershell_json=read_powershell_json,
    parse_windows_timestamp=parse_windows_timestamp,
    upsert_local_security_events=upsert_local_security_events,
    timestamp_provider=get_current_timestamp,
)


interaction_services = create_interaction_services(
    data_access_provider=lambda: data_access,
    windows_automation_provider=lambda: windows_automation,
    get_saved_application_index=get_saved_application_index,
    psutil=psutil,
    logger=logger,
)
record_chat_automation = interaction_services.record_chat_automation
request_gui_automation = interaction_services.request_gui_automation
request_netease_music_search = interaction_services.request_netease_music_search
search_netease_music = interaction_services.search_netease_music
play_netease_candidate = interaction_services.play_netease_candidate
record_music_automation = interaction_services.record_music_automation
execute_confirmed_gui_action = interaction_services.execute_confirmed_gui_action


automation_execution_services = create_automation_execution_services(
    windows_automation_provider=lambda: windows_automation,
    security_sandbox_provider=lambda: security_sandbox,
    file_policy=file_policy,
    resolve_persistently_allowed_application=resolve_persistently_allowed_application,
    execute_confirmed_gui_action=execute_confirmed_gui_action,
)
validate_automation_plan = automation_execution_services.validate_automation_plan
execute_planned_action = automation_execution_services.execute_planned_action
execute_confirmed_plan = automation_execution_services.execute_confirmed_plan


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    maintenance = None
    maintenance_task = None
    supervisor = None
    supervisor_task = None
    # 启动时初始化服务
    logger.info("正在初始化超控后端服务...")
    
    try:
        # 检查管理员权限
        if not is_admin():
            logger.warning("当前非管理员权限，部分自动化功能可能受限")
            # 可选：自动提权
            # run_as_admin()
        
        # 先执行版本化迁移，再创建旧数据访问层和新的任务事件存储。
        # 迁移失败时服务拒绝启动，避免应用在未知 Schema 上继续写入。
        global data_access, task_store, task_application_service, execution_queue_service, verification_service, file_operation_journal_service, process_launch_journal_service, task_anchor_service, memory_ledger_service, context_compiler_service, memory_candidate_service, trusted_task_orchestrator
        upgrade_database(settings.database_url)
        task_store = TaskEventStore(settings.database_url)
        # Freeze only persisted accounts at process startup, before new intakes.
        # A later first read must not fence a project created in this process.
        repository_runtime_service._initialize()
        task_application_service = TaskApplicationService(task_store, application_registry)
        execution_queue_store = ExecutionQueueStore(task_store)
        execution_queue_service = ExecutionQueueService(execution_queue_store)
        file_operation_journal_store = FileOperationJournalStore(execution_queue_store)
        file_operation_journal_service = FileOperationJournalService(file_operation_journal_store)
        process_launch_journal_store = ProcessLaunchJournalStore(execution_queue_store)
        process_launch_journal_service = ProcessLaunchJournalService(process_launch_journal_store)
        task_anchor_service = TaskAnchorService(TaskAnchorStore(task_store))
        memory_context_store = MemoryContextStore(task_store)
        expired_memories = memory_context_store.expire_memories()
        if expired_memories:
            logger.info("启动时已擦除 %s 条到期记忆及其派生上下文", expired_memories)
        expired_contexts = memory_context_store.expire_contexts()
        if expired_contexts:
            logger.info("启动时已擦除 %s 个到期 Context Package 正文", expired_contexts)
        memory_ledger_service = MemoryLedgerService(memory_context_store)
        memory_candidate_store = MemoryCandidateStore(task_store)
        reconciled_candidates = memory_candidate_store.reconcile_acceptances()
        if reconciled_candidates:
            logger.warning("启动时已对账修复 %s 条候选接受记录", reconciled_candidates)
        expired_candidates = memory_candidate_store.expire()
        if expired_candidates:
            logger.info("启动时已擦除 %s 个到期记忆候选正文", expired_candidates)
        memory_candidate_service = MemoryCandidateService(memory_candidate_store, memory_ledger_service)
        context_compiler_service = ContextCompilerService(
            task_store, task_anchor_service, memory_context_store
        )
        # Verifier 与 Worker 使用不同代码路径；前端只能触发验证，不能提交 verdict。
        verification_service = VerificationService(
            task_store,
            VerificationStore(task_store),
            file_operation_journal_store,
            process_launch_journal_store,
        )
        # 编排器只组合既有应用服务，不直接持有或执行 Worker 适配器。
        trusted_task_orchestrator = TrustedTaskOrchestrator(
            OrchestrationStore(task_store), task_application_service,
            execution_queue_service, verification_service, task_anchor_service,
        )
        recovered_jobs = execution_queue_service.recover_expired()
        if recovered_jobs:
            logger.warning("启动时恢复了 %s 个过期 Worker 租约", len(recovered_jobs))
        logger.info("任务内核数据库迁移与事件存储初始化完成")

        # 初始化旧版数据库连接；V1 表暂时仍由 DataAccess 负责。
        data_access = DataAccess(settings.database_url)
        logger.info("数据库连接初始化完成")
        cleanup_result = storage_service.apply_retention()
        logger.info("已应用本地数据保留策略: %s", cleanup_result)
        
        # 初始化安全沙箱（提前初始化，解决依赖问题）
        global security_sandbox
        security_config = SecurityConfig({
            "sandbox_enabled": settings.security_config.sandbox_enabled,
            "allowed_commands": settings.security_config.allowed_commands,
            "max_file_upload_size": settings.security_config.max_file_upload_size,
            "allowed_file_extensions": settings.security_config.allowed_file_extensions,
            "audit_enabled": True
        })
        security_sandbox = SecuritySandbox(
            security_config,
            audit_sink=lambda payload: data_access.save_audit_log(payload) if data_access else None,
            application_allow_provider=is_persistently_allowed_application,
        )
        logger.info("安全沙箱初始化完成")
        
        # 初始化Windows自动化服务（替换模拟实现）
        global windows_automation
        windows_automation = WindowsAutomationService(security_sandbox)
        logger.info("Windows自动化服务初始化完成")
        
        # 初始化AI引擎（最后初始化，确保依赖都已加载）
        global ai_engine
        # 修复配置访问方式
        ai_config = {
            "max_tokens": settings.ai_config.max_tokens,
            "temperature": settings.ai_config.temperature,
            "top_p": settings.ai_config.top_p,
            "device": settings.ai_config.device
        }
        
        # 添加日志验证配置访问
        logger.info(f"AI配置 - max_tokens: {ai_config['max_tokens']}")
        logger.info(f"AI配置 - temperature: {ai_config['temperature']}")
        logger.info(f"AI配置 - top_p: {ai_config['top_p']}")
        logger.info(f"AI配置 - device: {ai_config['device']}")
        logger.info(f"模型路径: {settings.default_model_path}")
        
        ai_engine = AIEngine(
            settings.default_model_path,
            ai_config,
            application_index_provider=get_saved_application_index,
            application_preferences_provider=load_application_preferences,
        )
        ai_engine.load_model()
        ai_engine.set_automation_service(windows_automation)  # 此时windows_automation已初始化
        logger.info("AI引擎初始化完成（已注入自动化服务）")

        global deepseek_client
        if settings.deepseek.api_key:
            deepseek_client = DeepSeekClient(
                api_key=settings.deepseek.api_key,
                base_url=settings.deepseek.base_url,
                model=settings.deepseek.model,
                timeout_seconds=settings.deepseek.timeout_seconds,
            )
            logger.info("DeepSeek 客户端初始化完成，模型: %s", settings.deepseek.model)
        else:
            logger.warning("未配置 DEEPSEEK__API_KEY，普通对话将使用本地兜底回复")
        
        logger.info("超控后端服务启动完成")
        # 生命周期只负责装配，周期维护逻辑保持在独立模块。
        # 开发版默认托管 V2 Worker；回归测试可显式关闭，旧 V1 不受影响。
        automatic = os.environ.get("ASTRACORE_AUTO_WORKERS", "1") == "1"
        supervisor = WorkerSupervisor(WORKER_ROOT_SECRET,
            os.environ.get("ASTRACORE_WORKER_API_URL", f"http://127.0.0.1:{settings.port}"),
            enabled=automatic)
        maintenance = TaskMaintenance(task_application_service, execution_queue_service,
            orchestrator=trusted_task_orchestrator if supervisor.enabled else None)
        app.state.worker_supervisor = supervisor
        app.state.task_maintenance = maintenance
        supervisor_task = asyncio.create_task(supervisor.run())
        maintenance_task = asyncio.create_task(maintenance.run())
        yield
        
    except Exception as e:
        logger.error(f"服务初始化失败: {e}", exc_info=True)
        raise
    
    finally:
        # 先停止派发与 Worker，再关闭数据库；剩余租约下次启动按日志恢复。
        if supervisor is not None:
            supervisor.stop()
        if maintenance is not None:
            maintenance.stop()
        if supervisor_task is not None:
            await supervisor_task
        if maintenance_task is not None:
            await maintenance_task
        # 关闭时清理资源
        logger.info("正在关闭超控后端服务...")
        if data_access:
            data_access.close()
        if task_store:
            task_store.close()
        logger.info("超控后端服务已关闭")


# 创建FastAPI应用
app = FastAPI(
    title="超控智能助手API",
    description="本地化智能助手后端服务",
    version="1.0.0",
    lifespan=lifespan
)

# 修复CORS配置：允许前端3000端口访问
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        # 安装版 Electron 通过本机 32685 端口托管构建产物。
        "http://localhost:32685",
        "http://127.0.0.1:32685",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ],  # 开发服务器与 Tauri WebView2 桌面容器
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 保存可增长的路由列表；随后注册的路由同样覆盖。鉴权和审计中间件位于闸门外层，
# 因此政策拒绝也会留下审计记录，且不能由未认证客户端直接探测控制面。
install_entrypoint_governance(app)


@app.middleware("http")
async def require_local_control_token(request: Request, call_next):
    """Keep the local API loopback-only and authorize mutations plus sensitive reads.

    Downloads which contain persisted user data are fetched by the renderer and
    saved as blobs, so they no longer need to carry a secret in a URL.
    """
    path = request.url.path
    is_v2_call = path.startswith("/api/v2/")
    is_api_call = is_v2_call
    request_method = request.method.upper()
    is_state_change = request_method not in {"GET", "HEAD", "OPTIONS"}
    is_read_request = request_method in {"GET", "HEAD"}
    is_bootstrap = path == "/api/v2/auth/bootstrap"
    worker_endpoint = is_worker_endpoint(request_method, path)
    sensitive_read_paths = {
        "/api/v2/chat/history",
        "/api/v2/chat/conversations",
        "/api/v2/security/audit_logs",
        "/api/v2/security/audit_logs/export",
        "/api/v2/storage/backup",
    }
    is_sensitive_read = is_read_request and (
        is_api_call
        or path in sensitive_read_paths
        or path.startswith("/api/v2/security/packet_capture/")
    )
    if is_api_call and not _is_loopback_request(request):
        return JSONResponse(status_code=403, content={"code": 403, "message": "API 仅允许本机访问", "data": None})
    if worker_endpoint:
        worker_id = request.headers.get("X-Worker-ID", "")
        worker_profile = request.headers.get("X-Worker-Profile", "")
        worker_token = request.headers.get("X-Worker-Token", "")
        if not verify_worker_token(
            WORKER_ROOT_SECRET, worker_id, worker_profile, worker_token
        ):
            return JSONResponse(
                status_code=401,
                content={"code": 401, "message": "Worker 身份或隔离域无效", "data": None},
                headers={"Cache-Control": "no-store"},
            )
        request.state.worker_id = worker_id
        request.state.worker_profile = worker_profile
    elif is_api_call and (is_state_change or is_sensitive_read) and not is_bootstrap:
        supplied_token = request.headers.get("X-Local-Control-Token", "")
        supplied_session = request.headers.get("X-Local-Control-Session", "")
        # Browser multipart uploads can lose custom headers during a renderer
        # restart. These two endpoints have no execution privilege: they only
        # accept bounded image bytes into the local chat cache. Keep the same
        # loopback + trusted-renderer boundary while retaining token checks for
        # every other mutation endpoint.
        is_local_chat_image_upload = path in {"/api/v2/chat/ocr", "/api/v2/chat/attachments"}
        is_trusted_image_upload = (
            is_local_chat_image_upload
            and _is_loopback_request(request)
            and _is_allowed_frontend_origin(request)
            and int(request.headers.get("content-length", "0") or 0) <= 9 * 1024 * 1024
        )
        if not (
            secrets.compare_digest(supplied_token, LOCAL_CONTROL_TOKEN)
            and secrets.compare_digest(supplied_session, LOCAL_CONTROL_SESSION_ID)
        ) and not is_trusted_image_upload:
            return JSONResponse(
                status_code=401,
                content={"code": 401, "message": "本地控制会话无效，请刷新界面后重试", "data": None},
                headers={"Cache-Control": "no-store"},
            )
    return await call_next(request)


def describe_program_operation(method: str, path: str) -> tuple[str, str]:
    """Create an audit label without retaining request content or query parameters."""
    if path.startswith("/api/v2/tasks"):
        return "task_kernel", f"可信任务操作：{method} {path.rsplit('/', 1)[-1]}"
    if path.startswith("/api/v2/file_operations/"):
        return "file_manager", f"文件管理：{method} {path.rsplit('/', 1)[-1]}"
    if path.startswith("/api/v2/permissions/"):
        return "permission", f"权限操作：{method}"
    if path.startswith("/api/v2/system/scan_software"):
        return "system", "扫描已安装软件"
    if path.startswith("/api/v2/automation/"):
        return "automation", f"自动化控制：{method} {path.rsplit('/', 1)[-1]}"
    if path.startswith("/api/v2/applications/"):
        return "application", f"应用程序操作：{method}"
    if path == "/api/v2/chat/completions":
        return "chat", "提交智能对话指令（内容未记录）"
    return "api", f"程序操作：{method} {path}"


def describe_request_client(request: Request) -> str:
    """Classify the local caller without persisting browser identifiers."""
    origin = (request.headers.get("origin") or "").lower()
    user_agent = (request.headers.get("user-agent") or "").lower()
    if "tauri" in origin or "tauri" in user_agent:
        return "tauri_desktop"
    if origin:
        return "local_web"
    return "local_service"


@app.middleware("http")
async def audit_program_requests(request: Request, call_next):
    """Audit meaningful mutations, not high-frequency read-only polling."""
    from starlette.concurrency import run_in_threadpool
    path = request.url.path
    excluded_paths = {"/health", "/api/v2/security/real_status", "/docs", "/openapi.json"}
    # Dashboard polling and list reads happen frequently. Recording each GET
    # makes the audit table grow faster than a user can investigate it.
    if request.method in {"GET", "HEAD", "OPTIONS"} or path in excluded_paths or path.startswith("/static/"):
        return await call_next(request)
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
        success = response.status_code < 400
        # Idle worker polling is a read despite using POST. Persisting a row on
        # every empty poll creates competing SQLite writers even with no work.
        # Actual leases, failures and denials retain their durable audit path.
        if (path == "/api/v2/execution-jobs/lease" and request.method == "POST"
                and response.status_code == 200
                and getattr(request.state, "empty_execution_lease", False) is True):
            return response
        if security_sandbox:
            category, action = describe_program_operation(request.method, path)
            await run_in_threadpool(security_sandbox.audit_operation,
                f"{category}_request",
                success,
                action,
                {
                    "request_method": request.method,
                    "request_path": path,
                    "status_code": response.status_code,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    "client_type": describe_request_client(request),
                },
            )
        return response
    except Exception as exc:
        if security_sandbox:
            category, action = describe_program_operation(request.method, path)
            await run_in_threadpool(security_sandbox.audit_operation,
                f"{category}_request",
                False,
                action,
                {
                    "request_method": request.method,
                    "request_path": path,
                    "status_code": 500,
                    "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
                    "client_type": describe_request_client(request),
                    "error_type": type(exc).__name__,
                },
            )
        raise


# 全局异常处理
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"全局异常: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "code": 500,
            "message": "服务器内部错误，请查看本机日志获取详细信息",
            "data": None,
            "timestamp": get_current_timestamp()  # 动态时间戳
        }
    )


# 基础健康检查接口
chat_context_service = ChatContextService(
    data_access_provider=lambda: data_access,
    settings=settings,
)
build_chat_execution_report = chat_context_service.build_execution_report
build_model_unavailable_response = chat_context_service.build_model_unavailable_response
get_runtime_ai_settings = chat_context_service.get_runtime_ai_settings
build_local_knowledge_context = chat_context_service.build_local_knowledge_context


app.include_router(create_storage_router(storage_service))

# V2 任务接口与 V1 兼容 API 隔离；服务实例在 lifespan 中完成初始化。
app.include_router(
    create_task_router(service_provider=lambda: task_application_service)
)
app.include_router(
    create_task_anchor_router(service_provider=lambda: task_anchor_service)
)
app.include_router(
    create_memory_context_router(
        ledger_provider=lambda: memory_ledger_service,
        compiler_provider=lambda: context_compiler_service,
        candidate_provider=lambda: memory_candidate_service,
    )
)
app.include_router(
    create_execution_job_router(
        service_provider=lambda: execution_queue_service,
        journal_service_provider=lambda: file_operation_journal_service,
        process_journal_service_provider=lambda: process_launch_journal_service,
    )
)
app.include_router(
    create_verification_router(service_provider=lambda: verification_service)
)
app.include_router(
    create_orchestration_router(service_provider=lambda: trusted_task_orchestrator,
        runtime_provider=lambda: {
            **(app.state.worker_supervisor.status() if hasattr(app.state, "worker_supervisor") else {"enabled": False}),
            **(app.state.task_maintenance.status() if hasattr(app.state, "task_maintenance") else {}),
        })
)
app.include_router(create_planner_router(
    service_provider=lambda: task_application_service,
    settings_provider=get_runtime_ai_settings,
))
app.include_router(create_report_understanding_router(
    service_provider=lambda: trusted_task_orchestrator, settings_provider=get_runtime_ai_settings))
app.include_router(create_python_execution_router(
    service_provider=lambda: trusted_task_orchestrator,
    workspace_provider=lambda: local_data_directory() / "python-executions"))
app.include_router(create_coding_task_router(
    workspace_provider=lambda: local_data_directory() / "coding-tasks",
    settings_provider=get_runtime_ai_settings))
repository_runtime_service = RepositoryEvaluationService(
    store_provider=lambda: task_store,
    workspace_provider=lambda: local_data_directory() / 'repository-evaluations',
    settings_provider=get_runtime_ai_settings)
app.include_router(create_repository_evaluation_router(
    store_provider=lambda: task_store,
    workspace_provider=lambda: local_data_directory() / 'repository-evaluations',
    settings_provider=get_runtime_ai_settings, runtime_service=repository_runtime_service))
app.include_router(create_repository_project_router(
    store_provider=lambda: task_store,
    runtime_service=repository_runtime_service,
    internal_roots_provider=lambda: [str(local_data_directory()), str(Path(__file__).parent / 'config'),
                                    str(Path(__file__).parent / '.env')]))
app.include_router(create_network_search_router(network_search_service))
app.include_router(create_activity_router(task_store_provider=lambda: task_store,
    registry_provider=lambda: application_registry,
    coding_root_provider=lambda: local_data_directory() / 'coding-tasks',
    network_provider=lambda: network_search_service,
    data_provider=lambda: data_access))
app.include_router(create_capability_candidate_router(
    service_provider=lambda: trusted_task_orchestrator, settings_provider=get_runtime_ai_settings))
app.include_router(create_pdf_organizer_router(
    service_provider=lambda: trusted_task_orchestrator, secret=WORKER_ROOT_SECRET))
action_dialogue = ActionDialogueService(lambda: trusted_task_orchestrator, application_registry, WORKER_ROOT_SECRET)
app.include_router(create_action_dialogue_router(service=action_dialogue, settings_provider=get_runtime_ai_settings,
    history_provider=lambda: data_access))


app.include_router(
    create_platform_router(
        local_control_token=LOCAL_CONTROL_TOKEN,
        local_control_session_id=LOCAL_CONTROL_SESSION_ID,
        is_loopback_request=_is_loopback_request,
        is_allowed_frontend_origin=_is_allowed_frontend_origin,
        data_access_provider=lambda: data_access,
        ai_engine_provider=lambda: ai_engine,
        windows_automation_provider=lambda: windows_automation,
        security_sandbox_provider=lambda: security_sandbox,
        is_admin=is_admin,
        timestamp_provider=get_current_timestamp,
        psutil=psutil,
        pywinauto=pywinauto,
        logger=logger,
    )
)




app.include_router(
    create_interaction_router(
        security_sandbox_provider=lambda: security_sandbox,
        execute_confirmed_gui_action=execute_confirmed_gui_action,
        record_file_automation=record_file_automation,
        search_netease_music=search_netease_music,
        play_netease_candidate=play_netease_candidate,
        record_music_automation=record_music_automation,
        logger=logger,
    )
)




app.include_router(
    create_chat_router(
        data_access_provider=lambda: data_access,
        ai_engine_provider=lambda: ai_engine,
        deepseek_client_provider=lambda: deepseek_client,
        security_sandbox_provider=lambda: security_sandbox,
        chat_uploads_directory=chat_uploads_directory,
        configure_local_tesseract=configure_local_tesseract,
        prepare_chat_image_for_ocr=prepare_chat_image_for_ocr,
        get_runtime_ai_settings=get_runtime_ai_settings,
        build_local_knowledge_context=build_local_knowledge_context,
        load_local_chat_vision_images=load_local_chat_vision_images,
        create_authorized_directory=create_authorized_directory,
        create_authorized_react_login_project=create_authorized_react_login_project,
        open_authorized_website=open_authorized_website,
        request_authorized_deletion=request_authorized_deletion,
        request_gui_automation=request_gui_automation,
        request_netease_music_search=request_netease_music_search,
        run_authorized_web_search=run_authorized_web_search,
        record_chat_automation=record_chat_automation,
        build_chat_execution_report=build_chat_execution_report,
        build_model_unavailable_response=build_model_unavailable_response,
        timestamp_provider=get_current_timestamp,
        logger=logger,
        context_compiler_provider=lambda: context_compiler_service,
        action_dialogue_provider=lambda: action_dialogue,
    )
)




app.include_router(
    create_automation_router(
        data_access_provider=lambda: data_access,
        windows_automation_provider=lambda: windows_automation,
        security_sandbox_provider=lambda: security_sandbox,
        validate_automation_plan=validate_automation_plan,
        execute_confirmed_plan=execute_confirmed_plan,
        timestamp_provider=get_current_timestamp,
        logger=logger,
    )
)




app.include_router(
    create_packet_capture_router(
        local_task_runtime=local_task_runtime,
        security_sandbox_provider=lambda: security_sandbox,
        captures_directory=captures_directory,
        find_tshark=find_tshark,
        find_colasoft_capsa=find_colasoft_capsa,
        psutil=psutil,
    )
)




app.include_router(
    create_security_monitor_router(
        local_task_runtime=local_task_runtime,
        data_access_provider=lambda: data_access,
        security_sandbox_provider=lambda: security_sandbox,
        real_security_status_reader=security_status_reader,
        get_security_alert_policy=get_security_alert_policy,
        validate_security_alert_policy=validate_security_alert_policy,
        upsert_local_security_events=upsert_local_security_events,
        timestamp_provider=get_current_timestamp,
        psutil=psutil,
        logger=logger,
    )
)




app.include_router(
    create_software_download_router(
        catalog=OFFICIAL_SOFTWARE_CATALOG,
        security_sandbox_provider=lambda: security_sandbox,
        record_file_automation=record_file_automation,
    )
)




app.include_router(
    create_application_router(
        local_task_runtime=local_task_runtime,
        windows_automation_provider=lambda: windows_automation,
        security_sandbox_provider=lambda: security_sandbox,
        get_saved_application_index=get_saved_application_index,
        load_application_preferences=load_application_preferences,
        save_application_preferences=save_application_preferences,
        get_persistently_allowed_application=get_persistently_allowed_application,
        calculate_file_sha256=calculate_file_sha256,
        record_chat_automation=record_chat_automation,
        timestamp_provider=get_current_timestamp,
        logger=logger,
    )
)




app.include_router(
    create_file_router(
        network_permission_status=network_search_service.status,
        local_task_runtime=local_task_runtime,
        security_sandbox_provider=lambda: security_sandbox,
        file_policy=file_policy,
        record_file_automation=record_file_automation,
    )
)




app.include_router(
    create_control_panel_router(
        settings=settings,
        data_access_provider=lambda: data_access,
        security_sandbox_provider=lambda: security_sandbox,
        deepseek_client_provider=lambda: deepseek_client,
        runtime_ai_settings_provider=get_runtime_ai_settings,
        timestamp_provider=get_current_timestamp,
        logger=logger,
    )
)


# 注册完成后安装统一入口治理；本模块不承载具体放行规则。
app.include_router(create_project_inspection_router())
# ========== 核心新增：自动化任务相关接口 ==========
# 挂载静态文件
if os.path.exists("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")


if __name__ == "__main__":
    # 开发时可热重载；PyInstaller 冻结版必须关闭热重载，
    # 否则 Uvicorn 会重复派生子进程，桌面端无法等到健康检查成功。
    is_frozen = bool(getattr(sys, "frozen", False))
    uvicorn.run(
        app if is_frozen else "main:app",
        host=settings.host,
        port=settings.port,
        reload=bool(settings.debug) and not is_frozen,
        log_level="info"
    )
