"""隔离 Worker 使用的结构化工具适配器协议。

适配器只能接收服务端签发的执行信封。当前注册 application.launch 与
file.organize 的 dry-run 实现；真实副作用请求都会明确失败，不回退旧 V1 路径。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import psutil
from runtime.execution_policy import require_capability, require_application_dispatch, application_environment, PolicyDenied


# 连续运行的 Worker 保留活跃子进程句柄并在后续调用时清理已退出项，既避免
# subprocess 资源警告，也不改变应用独立运行的生命周期。
_LAUNCHED_PROCESS_HANDLES: dict[int, subprocess.Popen] = {}


class FileOperationJournal(Protocol):
    """真实文件适配器唯一允许使用的持久化逐步日志接口。"""

    def list(self) -> list[dict[str, Any]]: ...

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def transition(self, ordinal: int, target: str, error_code: str | None = None) -> dict[str, Any]: ...


class ProcessLaunchJournal(Protocol):
    """真实应用启动适配器使用的持久化进程身份日志。"""

    def get(self) -> dict[str, Any] | None: ...

    def prepare(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def transition(
        self,
        target: str,
        *,
        pid: int | None = None,
        process_create_time: str | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class ToolExecutionRequest:
    job_id: str
    tool_call_id: str
    tool_id: str
    tool_version: str
    input_schema_version: int
    input_payload: dict[str, Any]
    resource_scope: tuple[str, ...]
    dry_run: bool
    timeout_seconds: int
    journal: FileOperationJournal | None = None
    process_journal: ProcessLaunchJournal | None = None


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    succeeded: bool
    output_payload: dict[str, Any]
    error_code: str | None = None


class ToolAdapter(Protocol):
    tool_id: str
    tool_version: str

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        """执行结构化请求；实现不得修改请求对象。"""


class ApplicationLaunchDryRunAdapter:
    """应用启动适配器：预演校验清单，真实模式只启动清单绑定的可执行文件。"""

    tool_id = "application.launch"
    tool_version = "1"

    @staticmethod
    def _canonical_hash(value: Any) -> str:
        content = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        return hashlib.sha256(content).hexdigest()

    @staticmethod
    def _path_hash(path: Path) -> str:
        return hashlib.sha256(str(path).casefold().encode("utf-8")).hexdigest()

    @staticmethod
    def _file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _manifest_matches_disk(cls, manifest: dict[str, Any]) -> tuple[bool, Path | None]:
        try:
            path = Path(str(manifest["executable_path"])).resolve(strict=True)
            stat = path.stat()
            valid = (
                path.is_file()
                and stat.st_size == int(manifest["file_size"])
                and stat.st_mtime_ns == int(manifest["file_mtime_ns"])
                and cls._file_sha256(path) == manifest["executable_sha256"]
            )
            return valid, path
        except (KeyError, OSError, TypeError, ValueError):
            return False, None

    @staticmethod
    def _matching_processes(path: Path, arguments: list[str]) -> list[tuple[int, str]]:
        """扫描完全匹配的进程，用于 prepared 后崩溃时收养唯一的新进程。"""

        expected = [str(path), *arguments]
        matches: list[tuple[int, str]] = []
        for process in psutil.process_iter(("pid", "exe", "cmdline", "create_time")):
            try:
                executable = Path(str(process.info.get("exe") or "")).resolve(strict=False)
                command = process.info.get("cmdline") or []
                if executable == path and command == expected:
                    matches.append((int(process.info["pid"]), str(process.info["create_time"])))
            except (OSError, psutil.Error, TypeError, ValueError):
                continue
        return matches

    @staticmethod
    def _process_identity_matches(pid: int, path: Path, create_time: str) -> bool:
        try:
            process = psutil.Process(pid)
            return (
                Path(process.exe()).resolve(strict=False) == path
                and abs(process.create_time() - float(create_time)) < 0.01
                and process.is_running()
            )
        except (OSError, psutil.Error, TypeError, ValueError):
            return False

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        application_id = str(request.input_payload.get("application_id", "")).strip()
        arguments = request.input_payload.get("arguments", [])
        if not application_id or not isinstance(arguments, list):
            return ToolExecutionResult(
                False,
                {"executed": False, "reason": "invalid application launch input"},
                "INVALID_TOOL_INPUT",
            )
        if len(arguments) > 32 or any(not isinstance(value, str) or len(value) > 512 for value in arguments):
            return ToolExecutionResult(
                False,
                {"executed": False, "reason": "application arguments exceed limits"},
                "INVALID_TOOL_INPUT",
            )
        expected_scope = f"application:{application_id}"
        if expected_scope not in request.resource_scope:
            return ToolExecutionResult(
                False,
                {"executed": False, "reason": "application is outside authorized scope"},
                "RESOURCE_SCOPE_MISMATCH",
            )
        manifest = request.input_payload.get("launch_manifest")
        manifest_hash = request.input_payload.get("launch_manifest_hash")
        # 旧的纯单元测试输入仍可预演；生产任务服务始终注入白名单生成的清单。
        if manifest is None and request.dry_run:
            return ToolExecutionResult(
                True,
                {
                    "adapter_id": "application.launch.dry_run",
                    "adapter_version": "1",
                    "executed": False,
                    "dry_run": True,
                    "would_launch": application_id,
                    "arguments": arguments,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        if not isinstance(manifest, dict) or manifest_hash != self._canonical_hash(manifest):
            return ToolExecutionResult(False, {"executed": False}, "LAUNCH_MANIFEST_MISMATCH")
        if (
            manifest.get("application_id") != application_id
            or manifest.get("arguments") != arguments
            or manifest.get("tool_id") != self.tool_id
            or manifest.get("tool_version") != self.tool_version
        ):
            return ToolExecutionResult(False, {"executed": False}, "LAUNCH_MANIFEST_MISMATCH")
        fingerprint_valid, executable = self._manifest_matches_disk(manifest)
        if not fingerprint_valid or executable is None:
            return ToolExecutionResult(False, {"executed": False}, "EXECUTABLE_FINGERPRINT_CHANGED")
        if not request.dry_run:
            return self._execute_real(
                request, application_id, arguments, manifest, manifest_hash, executable
            )
        return ToolExecutionResult(
            True,
            {
                "adapter_id": "application.launch.dry_run",
                "adapter_version": "1",
                "executed": False,
                "dry_run": True,
                "would_launch": application_id,
                "arguments": arguments,
                "launch_manifest": manifest,
                "launch_manifest_hash": manifest_hash,
                "executable_path_hash": self._path_hash(executable),
                "executable_sha256": manifest["executable_sha256"],
                "fingerprint_verified": True,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    def _execute_real(
        self,
        request: ToolExecutionRequest,
        application_id: str,
        arguments: list[str],
        manifest: dict[str, Any],
        manifest_hash: str,
        executable: Path,
    ) -> ToolExecutionResult:
        """按持久化边界启动进程；重试时只收养唯一且精确匹配的新进程。"""

        journal = request.process_journal
        for tracked_pid, tracked in tuple(_LAUNCHED_PROCESS_HANDLES.items()):
            if tracked.poll() is not None:
                _LAUNCHED_PROCESS_HANDLES.pop(tracked_pid, None)
        if journal is None:
            return ToolExecutionResult(False, {"executed": False}, "PROCESS_JOURNAL_REQUIRED")
        expected_path_hash = self._path_hash(executable)
        arguments_hash = self._canonical_hash(arguments)
        record = journal.get()
        if record is not None and (
            record.get("application_id") != application_id
            or record.get("executable_path_hash") != expected_path_hash
            or record.get("executable_sha256") != manifest["executable_sha256"]
            or record.get("arguments_hash") != arguments_hash
        ):
            return ToolExecutionResult(False, {"executed": False}, "PROCESS_JOURNAL_MISMATCH")

        if record is not None and record.get("status") == "started":
            pid = int(record["pid"])
            create_time = str(record["process_create_time"])
            if not self._process_identity_matches(pid, executable, create_time):
                journal.transition("needs_attention", error_code="STARTED_PROCESS_IDENTITY_LOST")
                return ToolExecutionResult(False, {"executed": True}, "NEEDS_ATTENTION_PROCESS_IDENTITY")
            return self._success(application_id, arguments, manifest, manifest_hash, pid, create_time, True)
        if record is not None and record.get("status") in {"start_failed", "needs_attention"}:
            return ToolExecutionResult(False, {"executed": False}, "NO_RETRY_PROCESS_LAUNCH_CLOSED")

        if record is None:
            baseline = tuple(pid for pid, _ in self._matching_processes(executable, arguments))
            record = journal.prepare(
                {
                    "application_id": application_id,
                    "executable_path_hash": expected_path_hash,
                    "executable_sha256": manifest["executable_sha256"],
                    "arguments_hash": arguments_hash,
                    "baseline_pids": list(baseline),
                }
            )

        # 如果 Worker 在 Popen 后、记 started 前崩溃，只收养启动前快照之外的唯一匹配进程。
        baseline = {int(value) for value in record.get("baseline_pids", [])}
        candidates = [item for item in self._matching_processes(executable, arguments) if item[0] not in baseline]
        if len(candidates) > 1:
            journal.transition("needs_attention", error_code="AMBIGUOUS_PROCESS_RECOVERY")
            return ToolExecutionResult(False, {"executed": True}, "NEEDS_ATTENTION_AMBIGUOUS_PROCESS")
        if len(candidates) == 1:
            pid, create_time = candidates[0]
            journal.transition("started", pid=pid, process_create_time=create_time)
            return self._success(application_id, arguments, manifest, manifest_hash, pid, create_time, True)

        try:
            process = subprocess.Popen(
                [str(executable), *arguments],
                cwd=str(executable.parent),
                env=application_environment(),
                shell=False,
                close_fds=True,
                # 应用不得继承 Worker 的 HTTP/测试管道，否则 Worker 退出会被子进程阻塞。
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _LAUNCHED_PROCESS_HANDLES[process.pid] = process
            ps_process = psutil.Process(process.pid)
            create_time = str(ps_process.create_time())
            journal.transition("started", pid=process.pid, process_create_time=create_time)
            # 启动后短暂观察，及时捕获参数错误、文件损坏等立即退出情形。
            deadline = time.monotonic() + min(float(request.timeout_seconds), 1.0)
            while time.monotonic() < deadline:
                if not self._process_identity_matches(process.pid, executable, create_time):
                    journal.transition("needs_attention", error_code="PROCESS_EXITED_DURING_STARTUP")
                    # 回收已经退出的受控子进程句柄，避免僵尸进程或 ResourceWarning。
                    try:
                        process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        pass
                    _LAUNCHED_PROCESS_HANDLES.pop(process.pid, None)
                    return ToolExecutionResult(False, {"executed": True}, "PROCESS_STARTUP_FAILED")
                time.sleep(0.05)
            return self._success(
                application_id, arguments, manifest, manifest_hash,
                process.pid, create_time, False,
            )
        except (OSError, psutil.Error, ValueError):
            journal.transition("start_failed", error_code="PROCESS_CREATE_FAILED")
            return ToolExecutionResult(False, {"executed": False}, "PROCESS_CREATE_FAILED")

    def _success(
        self, application_id: str, arguments: list[str], manifest: dict[str, Any],
        manifest_hash: str, pid: int, create_time: str, recovered: bool,
    ) -> ToolExecutionResult:
        return ToolExecutionResult(
            True,
            {
                "adapter_id": "application.launch",
                "adapter_version": "1",
                "executed": True,
                "dry_run": False,
                "application_id": application_id,
                "arguments": arguments,
                "launch_manifest_hash": manifest_hash,
                "executable_path_hash": self._path_hash(Path(manifest["executable_path"]).resolve(strict=False)),
                "executable_sha256": manifest["executable_sha256"],
                "pid": pid,
                "process_create_time": create_time,
                "startup_verified": True,
                "recovered": recovered,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            },
        )


class FileOrganizeDryRunAdapter:
    """文件整理预演：只读取文件状态并生成计划，不移动或创建任何文件。"""

    tool_id = "file.organize"
    tool_version = "1"

    @staticmethod
    def _resolve_inside(root: Path, relative: str) -> Path:
        """解析相对路径并阻止绝对路径、父目录穿越和符号链接逃逸。"""

        candidate_input = Path(relative)
        if candidate_input.is_absolute() or not relative.strip() or len(relative) > 1024:
            raise ValueError("invalid relative path")
        candidate = (root / candidate_input).resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError("path escapes authorized root") from exc
        return candidate

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        if not request.dry_run and request.journal is None:
            return ToolExecutionResult(False, {"executed": False}, "JOURNAL_REQUIRED")
        root_value = request.input_payload.get("root_path")
        moves = request.input_payload.get("moves")
        if not isinstance(root_value, str) or not isinstance(moves, list) or not 1 <= len(moves) <= 100:
            return ToolExecutionResult(False, {"executed": False}, "INVALID_TOOL_INPUT")
        root_input = Path(root_value).expanduser()
        if not root_input.is_absolute():
            return ToolExecutionResult(False, {"executed": False}, "INVALID_TOOL_INPUT")
        root = root_input.resolve(strict=False)
        if not root.is_dir():
            return ToolExecutionResult(False, {"executed": False}, "ROOT_NOT_FOUND")
        expected_scope = f"directory:{root}"
        if tuple(request.resource_scope) != (expected_scope,):
            return ToolExecutionResult(False, {"executed": False}, "RESOURCE_SCOPE_MISMATCH")
        organizer = request.input_payload.get("organizer_metadata")
        if organizer is not None:
            # 绑定用户看到的 PDF 内容快照；在 Worker 中复核，防止预览后源文件被替换。
            from services.pdf_organizer_service import file_fingerprint, safe_directory
            try:
                safe_directory(str(root))
                sources = organizer["sources"]
                if len(sources) != len(moves):
                    raise ValueError("snapshot length mismatch")
                for source, move in zip(sources, moves):
                    if source["source"] != move["source"]:
                        raise ValueError("snapshot path mismatch")
                    path = self._resolve_inside(root, move["source"])
                    # 租约恢复遇到已移动项时交回现有操作日志判断，不能重做副作用。
                    if not path.exists() and not request.dry_run:
                        path = self._resolve_inside(root, move["destination"])
                    if file_fingerprint(path) != {key: source[key] for key in ("size", "mtime_ns", "sha256")}:
                        raise ValueError("snapshot changed")
            except (OSError, ValueError, KeyError, TypeError):
                return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_STATE_CHANGED")
        if not request.dry_run:
            approved_manifest = request.input_payload.get("operation_manifest")
            approved_rollback = request.input_payload.get("rollback_manifest")
            if not isinstance(approved_manifest, dict) or not isinstance(approved_rollback, dict):
                return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_MANIFEST_REQUIRED")
            manifest_hash = hashlib.sha256(
                json.dumps(approved_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
            ).hexdigest()
            rollback_hash = hashlib.sha256(
                json.dumps(approved_rollback, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
            ).hexdigest()
            if (
                approved_manifest.get("root_path") != str(root)
                or not isinstance(approved_manifest.get("moves"), list)
                or len(approved_manifest["moves"]) != len(moves)
                or request.input_payload.get("preflight_manifest_hash") != manifest_hash
            ):
                return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_MANIFEST_MISMATCH")
            if any(
                item.get("ordinal") != ordinal
                or item.get("source") != moves[ordinal].get("source")
                or item.get("destination") != moves[ordinal].get("destination")
                for ordinal, item in enumerate(approved_manifest["moves"])
            ):
                return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_MANIFEST_MISMATCH")
            return self._execute_real(
                request,
                root,
                moves,
                approved_manifest,
                manifest_hash,
                approved_rollback,
                rollback_hash,
            )

        plan: list[dict[str, Any]] = []
        seen_sources: set[str] = set()
        seen_destinations: set[str] = set()
        try:
            for item in moves:
                if not isinstance(item, dict):
                    raise ValueError("move must be an object")
                source_value = item.get("source")
                destination_value = item.get("destination")
                if not isinstance(source_value, str) or not isinstance(destination_value, str):
                    raise ValueError("move paths must be strings")
                source = self._resolve_inside(root, source_value)
                destination = self._resolve_inside(root, destination_value)
                source_key = str(source)
                destination_key = str(destination)
                duplicate_source = source_key in seen_sources
                duplicate_destination = destination_key in seen_destinations
                seen_sources.add(source_key)
                seen_destinations.add(destination_key)
                source_exists = source.exists()
                source_is_file = source.is_file()
                destination_exists = destination.exists()
                same_path = source == destination
                conflict_codes = [
                    code
                    for code, present in (
                        ("SOURCE_MISSING", not source_exists),
                        ("SOURCE_NOT_FILE", source_exists and not source_is_file),
                        ("DESTINATION_EXISTS", destination_exists),
                        ("DUPLICATE_SOURCE", duplicate_source),
                        ("DUPLICATE_DESTINATION", duplicate_destination),
                        ("SOURCE_EQUALS_DESTINATION", same_path),
                    )
                    if present
                ]
                plan.append(
                    {
                        "source": source_value,
                        "destination": destination_value,
                        "source_exists": source_exists,
                        "source_is_file": source_is_file,
                        "destination_exists": destination_exists,
                        "conflict_codes": conflict_codes,
                    }
                )
        except (OSError, ValueError):
            return ToolExecutionResult(False, {"executed": False}, "UNSAFE_FILE_PLAN")

        failed_moves = sum(bool(item["conflict_codes"]) for item in plan)
        manifest_moves = []
        try:
            for ordinal, (requested, inspected) in enumerate(zip(moves, plan)):
                source = self._resolve_inside(root, requested["source"])
                stat = source.stat() if inspected["source_is_file"] else None
                manifest_moves.append(
                    {
                        "ordinal": ordinal,
                        "source": requested["source"],
                        "destination": requested["destination"],
                        "preconditions": {
                            "source_size": stat.st_size if stat else None,
                            "source_mtime_ns": stat.st_mtime_ns if stat else None,
                            "destination_must_not_exist": True,
                        },
                    }
                )
        except OSError:
            # 扫描与生成清单之间状态发生变化时安全失败，不能签发陈旧清单。
            return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_STATE_CHANGED")
        operation_manifest = {
            "schema_version": 1,
            "tool_id": self.tool_id,
            "tool_version": self.tool_version,
            "root_path": str(root),
            "moves": manifest_moves,
        }
        # 回滚必须按执行顺序逆序进行，防止链式目标相互覆盖。
        rollback_manifest = {
            "schema_version": 1,
            "root_path": str(root),
            "actions": [
                {
                    "ordinal": item["ordinal"],
                    "source": item["destination"],
                    "destination": item["source"],
                    "preconditions": {
                        "source_size": item["preconditions"]["source_size"],
                        "source_mtime_ns": item["preconditions"]["source_mtime_ns"],
                        "destination_must_not_exist": True,
                    },
                }
                for item in reversed(manifest_moves)
            ],
        }
        manifest_bytes = json.dumps(
            operation_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        rollback_bytes = json.dumps(
            rollback_manifest, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        operation_manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        rollback_manifest_hash = hashlib.sha256(rollback_bytes).hexdigest()
        return ToolExecutionResult(
            True,
            {
                "adapter_id": "file.organize.dry_run",
                "adapter_version": "1",
                "executed": False,
                "dry_run": True,
                "root_path": str(root),
                "requested_moves": len(plan),
                "planned_moves": plan,
                "verified_sources": sum(item["source_exists"] and item["source_is_file"] for item in plan),
                "failed_moves": failed_moves,
                "operation_manifest": operation_manifest,
                "operation_manifest_hash": operation_manifest_hash,
                "rollback_manifest": rollback_manifest,
                "rollback_manifest_hash": rollback_manifest_hash,
                "rollback_available": False,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    @staticmethod
    def _path_hash(value: str) -> str:
        return hashlib.sha256(value.replace("\\", "/").encode("utf-8")).hexdigest()

    @staticmethod
    def _missing_parent_count(root: Path, destination: Path) -> int:
        count = 0
        current = destination.parent
        while current != root and not current.exists():
            count += 1
            current = current.parent
        return count

    @staticmethod
    def _fingerprint_matches(path: Path, size: int, mtime_ns: int) -> bool:
        try:
            stat = path.stat()
        except OSError:
            return False
        return path.is_file() and stat.st_size == size and stat.st_mtime_ns == mtime_ns

    def _execute_real(
        self,
        request: ToolExecutionRequest,
        root: Path,
        moves: list[dict[str, Any]],
        current_manifest: dict[str, Any],
        current_manifest_hash: str,
        rollback_manifest: dict[str, Any],
        rollback_manifest_hash: str,
    ) -> ToolExecutionResult:
        """按逐文件日志执行原子 rename；任何失败都会尝试逆序回滚。"""

        approved_manifest = request.input_payload.get("operation_manifest")
        approved_hash = request.input_payload.get("preflight_manifest_hash")
        if (
            request.input_payload.get("rollback_required") is not True
            or approved_manifest != current_manifest
            or approved_hash != current_manifest_hash
        ):
            return ToolExecutionResult(False, {"executed": False}, "PREFLIGHT_STATE_CHANGED")
        journal = request.journal
        assert journal is not None
        existing = {int(item["ordinal"]): item for item in journal.list()}
        completed: list[int] = []
        try:
            for item in current_manifest["moves"]:
                ordinal = int(item["ordinal"])
                requested = moves[ordinal]
                source = self._resolve_inside(root, requested["source"])
                destination = self._resolve_inside(root, requested["destination"])
                size = int(item["preconditions"]["source_size"])
                mtime_ns = int(item["preconditions"]["source_mtime_ns"])
                record = existing.get(ordinal)

                if record and record["status"] == "moved":
                    if source.exists() or not self._fingerprint_matches(destination, size, mtime_ns):
                        journal.transition(ordinal, "needs_attention", "RECONCILIATION_MISMATCH")
                        raise RuntimeError("NEEDS_ATTENTION_RECONCILIATION")
                    completed.append(ordinal)
                    continue
                if record and record["status"] != "prepared":
                    raise RuntimeError("NEEDS_ATTENTION_JOURNAL_STATE")
                if record and not source.exists() and self._fingerprint_matches(destination, size, mtime_ns):
                    journal.transition(ordinal, "moved")
                    completed.append(ordinal)
                    continue
                if not self._fingerprint_matches(source, size, mtime_ns) or destination.exists():
                    if record:
                        journal.transition(ordinal, "needs_attention", "PRECONDITION_MISMATCH")
                    raise RuntimeError("NEEDS_ATTENTION_PRECONDITION")

                created_parent_count = self._missing_parent_count(root, destination)
                if record is None:
                    record = journal.prepare(
                        {
                            "ordinal": ordinal,
                            "source_path_hash": self._path_hash(requested["source"]),
                            "destination_path_hash": self._path_hash(requested["destination"]),
                            "source_size": size,
                            "source_mtime_ns": str(mtime_ns),
                            "created_parent_count": created_parent_count,
                        }
                    )
                destination.parent.mkdir(parents=True, exist_ok=True)
                source.rename(destination)
                journal.transition(ordinal, "moved")
                completed.append(ordinal)
        except Exception as exc:
            rollback_failed = self._rollback(root, moves, current_manifest, journal, existing)
            code = str(exc)
            if rollback_failed:
                return ToolExecutionResult(False, {"executed": True, "rollback_complete": False}, "NEEDS_ATTENTION_ROLLBACK_FAILED")
            return ToolExecutionResult(False, {"executed": True, "rollback_complete": True}, "NO_RETRY_ROLLED_BACK")

        return ToolExecutionResult(
            True,
            {
                "adapter_id": "file.organize",
                "adapter_version": "1",
                "executed": True,
                "dry_run": False,
                "requested_moves": len(moves),
                "completed_moves": len(completed),
                "failed_moves": 0,
                "operation_manifest_hash": current_manifest_hash,
                "rollback_manifest": rollback_manifest,
                "rollback_manifest_hash": rollback_manifest_hash,
                "rollback_available": True,
                "completed_ordinals": completed,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    def _rollback(
        self,
        root: Path,
        moves: list[dict[str, Any]],
        manifest: dict[str, Any],
        journal: FileOperationJournal,
        existing: dict[int, dict[str, Any]],
    ) -> bool:
        """按清单逆序恢复；返回 True 表示至少一项需要人工处理。"""

        failed = False
        current_records = {int(item["ordinal"]): item for item in journal.list()}
        for item in reversed(manifest["moves"]):
            ordinal = int(item["ordinal"])
            record = current_records.get(ordinal)
            if not record or record["status"] not in {"prepared", "moved", "rollback_failed"}:
                continue
            requested = moves[ordinal]
            source = self._resolve_inside(root, requested["source"])
            destination = self._resolve_inside(root, requested["destination"])
            size = int(item["preconditions"]["source_size"])
            mtime_ns = int(item["preconditions"]["source_mtime_ns"])
            try:
                if record["status"] in {"moved", "rollback_failed"}:
                    if source.exists() or not self._fingerprint_matches(destination, size, mtime_ns):
                        raise OSError("rollback precondition mismatch")
                    destination.rename(source)
                current = destination.parent
                for _ in range(int(record.get("created_parent_count", 0))):
                    if current == root:
                        break
                    current.rmdir()
                    current = current.parent
                journal.transition(ordinal, "rolled_back")
            except OSError:
                failed = True
                try:
                    journal.transition(ordinal, "rollback_failed", "ROLLBACK_IO_ERROR")
                except Exception:
                    pass
        return failed


class ToolAdapterRegistry:
    """使用 tool_id + version 精确选择适配器，不允许隐式降级。"""

    def __init__(self) -> None:
        from runtime.read_report_adapter import ReadReportAdapter
        adapters = (ApplicationLaunchDryRunAdapter(), FileOrganizeDryRunAdapter(),
                    ReadReportAdapter('project.inspect'), ReadReportAdapter('materials.digest'))
        self._adapters = {(adapter.tool_id, adapter.tool_version): adapter for adapter in adapters}

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionResult:
        try:
            require_capability(request.tool_id, request.tool_version)
            if request.tool_id == 'application.launch' and not request.dry_run and request.input_payload.get('launch_manifest'):
                require_application_dispatch(request.input_payload)
        except PolicyDenied as exc:
            return ToolExecutionResult(False, {'executed': False, 'reason': str(exc)}, 'POLICY_DENIED')
        adapter = self._adapters.get((request.tool_id, request.tool_version))
        if adapter is None:
            return ToolExecutionResult(
                False,
                {"executed": False, "reason": "adapter is not registered"},
                "TOOL_ADAPTER_NOT_FOUND",
            )
        return adapter.execute(request)
