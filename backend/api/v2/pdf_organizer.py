"""PDF 用户流程入口；预览为只读，确认后复用原编排、精确审批和验证链。"""
import asyncio
import hashlib
import json

import psutil
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from api.v2.tasks import _raise_task_error
from infrastructure.orchestration_store import OrchestrationNotFoundError
from infrastructure.task_kernel_schema import orchestration_specs
from services.pdf_organizer_service import PdfOrganizerService, file_fingerprint, safe_directory


class PdfPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    root_path: str = Field(min_length=1, max_length=1024)
    date_source: str | None = None
    missing_policy: str = "skip"
    conflict_policy: str = "skip"


class PdfConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(min_length=20, max_length=160_000)


class FileRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


def local_owner():
    # 与可信编排入口相同的单机所有者；请求已经过全局会话鉴权。
    return "local-ui:owner:" + hashlib.sha256(psutil.Process().username().casefold().encode()).hexdigest()[:32]


def create_pdf_organizer_router(*, service_provider, secret):
    router = APIRouter(tags=["pdf-organizer-v2"])
    planner = PdfOrganizerService(secret)

    def require():
        service = service_provider()
        if service is None:
            raise HTTPException(503, "任务服务尚未初始化")
        return service

    def binding(service, task_id):
        anchor = service.anchors.current(task_id) if service.anchors else None
        return [anchor.version, anchor.payload_hash] if anchor else None

    @router.get("/api/v2/file-organizer/directories")
    async def directories(path: str | None = None):
        try:
            data = await asyncio.to_thread(planner.directories, path)
        except (OSError, ValueError):
            raise HTTPException(400, "该目录不可读取或不在支持范围，请选择本机普通文件夹")
        return {"data": data}

    @router.post("/api/v2/tasks/{task_id}/pdf-preview")
    async def preview(task_id: str, request: PdfPreviewRequest):
        service = require()
        try:
            task = service.tasks.get_task(task_id)
            if task.version != request.expected_version or task.status.value != "created":
                raise ValueError("任务已变化或已经开始，请选择尚未执行的任务")
            anchor = binding(service, task_id)
            data = await asyncio.to_thread(planner.preview, task_id, task.version,
                request.model_dump(), anchor_binding=anchor)
            if service.tasks.get_task(task_id).version != task.version or binding(service, task_id) != anchor:
                raise ValueError("生成预览时任务要求已变化，请重新预览")
        except OSError:
            raise HTTPException(400, "读取文件失败，请确认目录权限和文件状态")
        except Exception as exc:
            _raise_task_error(exc)
        return {"data": data}

    @router.post("/api/v2/tasks/{task_id}/pdf-confirm")
    async def confirm(task_id: str, request: PdfConfirmRequest,
                      idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128)):
        service = require()
        try:
            proposal = planner.verify(request.ticket)
            if proposal["task_id"] != task_id or proposal["anchor_binding"] != binding(service, task_id):
                raise ValueError("预览不属于当前任务或任务要求已变化，请重新预览")
            try:
                spec = service.store.get_for_task(task_id)
            except OrchestrationNotFoundError:
                spec = None
            # 首次确认重新检查真实文件；同一幂等请求回放交给原规格校验，不能因已移动而新建计划。
            if spec is None:
                await asyncio.to_thread(planner.recheck, proposal)
            data = await asyncio.to_thread(service.start_for_task, task_id,
                expected_version=proposal["task_version"], template_id="file.organize",
                intent=proposal["intent"], organizer_metadata=proposal["organizer_metadata"],
                max_runtime_seconds=600, idempotency_key=idempotency_key,
                correlation_id=idempotency_key[:64], actor_id=local_owner())
        except OSError:
            raise HTTPException(409, "源文件或目录已变化，请重新预览")
        except Exception as exc:
            _raise_task_error(exc)
        return {"data": data}

    @router.post("/api/v2/tasks/{task_id}/file-recovery")
    async def recovery(task_id: str, request: FileRecoveryRequest,
                       idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128)):
        """用户请求恢复时新建有独立审批的反向任务，不复用原来的授权票据。"""
        service = require()
        def prepare():
            snapshot = service.snapshot(task_id)
            if snapshot["task_version"] != request.expected_version or snapshot["phase"] != "completed" or snapshot["template_id"] != "file.organize":
                raise ValueError("只有完整成功且版本未变的文件任务可创建恢复方案；部分失败请查看明细人工处理")
            key = "restore-" + hashlib.sha256((task_id + idempotency_key).encode()).hexdigest()[:40]
            with service.store.engine.connect() as connection:
                replay = connection.execute(select(orchestration_specs.c.task_id).where(
                    orchestration_specs.c.idempotency_key == key,
                    orchestration_specs.c.created_by == local_owner())).first()
            if replay:
                return service.snapshot(replay[0])
            tools = service.tasks.list_tool_calls(task_id)
            tool = next((item for item in reversed(tools) if not item.dry_run and item.status.value == "succeeded"), None)
            if tool is None:
                raise ValueError("缺少成功执行记录，不能自动恢复")
            record = service.tasks.store.read_payload(tool.output_payload_ref)
            if record.status != "available" or record.content is None or hashlib.sha256(record.content).hexdigest() != record.payload_hash:
                raise ValueError("恢复证据已删除或不可用，不能自动恢复")
            output = json.loads(record.content)
            manifest = output.get("rollback_manifest")
            if not manifest or not output.get("rollback_available"):
                raise ValueError("当前任务没有可用的恢复清单")
            expected_moves = [{"source": item["destination"], "destination": item["source"]} for item in reversed(snapshot["intent"]["moves"])]
            if (manifest.get("root_path") != snapshot["intent"]["root_path"] or
                    [{"source": item.get("source"), "destination": item.get("destination")} for item in manifest.get("actions", [])] != expected_moves):
                raise ValueError("恢复证据与原任务范围不一致，不能自动恢复")
            root = safe_directory(manifest["root_path"])
            original = snapshot["intent"].get("organizer_metadata", {})
            originals = {item["source"]: item for item in original.get("sources", [])}
            moves, rows, sources = [], [], []
            for action in manifest["actions"]:
                source, target = action["source"], action["destination"]
                safe_directory(str((root / source).parent))
                if (root / target).exists() or (root / target).is_symlink():
                    raise ValueError("原位置已有新文件，恢复不会覆盖它；请先人工核对")
                stamp = file_fingerprint(root / source)
                proof = originals.get(target)
                if proof is None or stamp != {key: proof[key] for key in ("size", "mtime_ns", "sha256")}:
                    raise ValueError("整理后的文件已变化或缺少内容证据，请人工处理，不能自动恢复")
                moves.append({"source": source, "destination": target})
                rows.append({"source": source, "destination": target, "status": "planned", "reason": "恢复到原位置，仍需审批"})
                sources.append({"source": source, **stamp})
            metadata = {"kind": "file-recovery-v1", "parent_task_id": task_id, "rows": rows, "sources": sources,
                        "description": "仅恢复原任务确认的文件，不覆盖新文件；保留空的年月文件夹"}
            created = service.tasks.create_task(goal=f"恢复文件整理任务 {task_id} 的文件位置", idempotency_key=key,
                correlation_id=key, actor_id=local_owner())
            return service.start_for_task(created.task.task_id, expected_version=created.task.version,
                template_id="file.organize", intent={"root_path": str(root), "moves": moves},
                organizer_metadata=metadata, max_runtime_seconds=600, idempotency_key=key,
                correlation_id=key, actor_id=local_owner())
        try:
            data = await asyncio.to_thread(prepare)
        except OSError:
            raise HTTPException(409, "恢复所需文件已变化或无法访问，请人工核对")
        except Exception as exc:
            _raise_task_error(exc)
        return {"data": data}

    return router
