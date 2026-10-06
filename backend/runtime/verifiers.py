"""与执行适配器隔离的确定性验证器。

验证器只比较已授权输入和 Worker 输出，不调用语言模型，也不接受调用方提供
的 verdict。Evidence Package 记录每项检查及输入/输出摘要，供后续审计复核。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import psutil

from domain.task_kernel import VerificationVerdict


@dataclass(frozen=True, slots=True)
class VerificationRequest:
    task_id: str
    step_id: str
    tool_call_id: str
    tool_id: str
    tool_version: str
    dry_run: bool
    parameter_hash: str
    input_payload: dict[str, Any]
    output_payload: dict[str, Any]
    output_payload_hash: str
    resource_scope: tuple[str, ...]
    operation_journal: tuple[dict[str, Any], ...] = ()
    process_launch_journal: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class VerificationDecision:
    verifier_id: str
    verifier_version: str
    criteria_version: int
    verdict: VerificationVerdict
    observations: tuple[str, ...]
    failure_codes: tuple[str, ...]
    evidence_package: dict[str, Any]


class ToolVerifier(Protocol):
    tool_id: str
    tool_version: str

    def verify(self, request: VerificationRequest) -> VerificationDecision:
        """根据可信输入与执行输出生成不可由模型替代的确定性判定。"""


class ApplicationLaunchDryRunVerifier:
    """验证应用启动预演没有执行副作用，且输出精确对应请求。"""

    tool_id = "application.launch"
    tool_version = "1"
    verifier_id = "application.launch.dry_run.verifier"
    verifier_version = "1"
    criteria_version = 1

    def verify(self, request: VerificationRequest) -> VerificationDecision:
        if not request.dry_run:
            return self._verify_real(request)
        application_id = request.input_payload.get("application_id")
        arguments = request.input_payload.get("arguments", [])
        manifest = request.input_payload.get("launch_manifest")
        output_manifest = request.output_payload.get("launch_manifest")
        expected_hash = payload_hash(canonical_payload(manifest)) if isinstance(manifest, dict) else None
        checks = {
            "request_is_dry_run": request.dry_run is True,
            "adapter_identity_matches": (
                request.output_payload.get("adapter_id") == "application.launch.dry_run"
                and request.output_payload.get("adapter_version") == "1"
            ),
            "no_side_effect_reported": request.output_payload.get("executed") is False,
            "output_is_dry_run": request.output_payload.get("dry_run") is True,
            "application_matches": request.output_payload.get("would_launch") == application_id,
            "arguments_match": request.output_payload.get("arguments") == arguments,
            # 生产清单存在时必须完整回显并匹配哈希；旧纯领域测试无清单时不伪造检查。
            "trusted_manifest_matches": (
                manifest is None
                or (
                    output_manifest == manifest
                    and request.input_payload.get("launch_manifest_hash") == expected_hash
                    and request.output_payload.get("launch_manifest_hash") == expected_hash
                    and request.output_payload.get("fingerprint_verified") is True
                )
            ),
        }
        failed = tuple(name.upper() for name, passed in checks.items() if not passed)
        verdict = VerificationVerdict.PASSED if not failed else VerificationVerdict.FAILED
        checked_at = datetime.now(timezone.utc).isoformat()
        evidence = {
            "schema_version": 1,
            "evidence_type": "tool.dry_run.verification",
            "task_id": request.task_id,
            "step_id": request.step_id,
            "tool_call_id": request.tool_call_id,
            "tool_id": request.tool_id,
            "tool_version": request.tool_version,
            "verifier_id": self.verifier_id,
            "verifier_version": self.verifier_version,
            "criteria_version": self.criteria_version,
            "checked_at": checked_at,
            "parameter_hash": request.parameter_hash,
            "output_payload_hash": request.output_payload_hash,
            "checks": checks,
            "verdict": verdict.value,
        }
        return VerificationDecision(
            verifier_id=self.verifier_id,
            verifier_version=self.verifier_version,
            criteria_version=self.criteria_version,
            verdict=verdict,
            observations=(
                *tuple(f"{name}:{'passed' if passed else 'failed'}" for name, passed in checks.items()),
                *(
                    (f"launch_manifest_hash:{expected_hash}",)
                    if expected_hash is not None
                    else ()
                ),
            ),
            failure_codes=failed,
            evidence_package=evidence,
        )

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

    def _verify_real(self, request: VerificationRequest) -> VerificationDecision:
        """独立读取 PID、EXE 路径、创建时间与磁盘指纹，不接受 Worker 自报 verdict。"""

        manifest = request.input_payload.get("launch_manifest")
        journal = request.process_launch_journal or {}
        application_id = request.input_payload.get("application_id")
        arguments = request.input_payload.get("arguments", [])
        manifest_hash = payload_hash(canonical_payload(manifest)) if isinstance(manifest, dict) else ""
        safe = isinstance(manifest, dict)
        executable = Path()
        disk_fingerprint_matches = False
        process_identity_matches = False
        try:
            executable = Path(str(manifest["executable_path"])).resolve(strict=True)
            stat = executable.stat()
            disk_fingerprint_matches = (
                executable.is_file()
                and stat.st_size == int(manifest["file_size"])
                and stat.st_mtime_ns == int(manifest["file_mtime_ns"])
                and self._file_sha256(executable) == manifest["executable_sha256"]
            )
            pid = int(request.output_payload["pid"])
            create_time = str(request.output_payload["process_create_time"])
            process = psutil.Process(pid)
            process_identity_matches = (
                process.is_running()
                and Path(process.exe()).resolve(strict=False) == executable
                and abs(process.create_time() - float(create_time)) < 0.01
            )
        except (KeyError, OSError, psutil.Error, TypeError, ValueError):
            safe = False
        path_hash = self._path_hash(executable) if safe else ""
        arguments_hash = payload_hash(canonical_payload(arguments))
        checks = {
            "request_is_real_execution": request.dry_run is False,
            "manifest_is_complete": safe,
            "resource_scope_matches": request.resource_scope == (f"application:{application_id}",),
            "adapter_identity_matches": (
                request.output_payload.get("adapter_id") == "application.launch"
                and request.output_payload.get("adapter_version") == "1"
            ),
            "execution_reported": request.output_payload.get("executed") is True,
            "application_and_arguments_match": (
                request.output_payload.get("application_id") == application_id
                and request.output_payload.get("arguments") == arguments
            ),
            "manifest_hash_matches": (
                request.input_payload.get("launch_manifest_hash") == manifest_hash
                and request.output_payload.get("launch_manifest_hash") == manifest_hash
            ),
            "disk_fingerprint_matches": disk_fingerprint_matches,
            "process_identity_matches": process_identity_matches,
            "journal_confirms_process": (
                journal.get("status") == "started"
                and journal.get("application_id") == application_id
                and journal.get("executable_path_hash") == path_hash
                and journal.get("executable_sha256") == (manifest or {}).get("executable_sha256")
                and journal.get("arguments_hash") == arguments_hash
                and journal.get("pid") == request.output_payload.get("pid")
                and journal.get("process_create_time") == request.output_payload.get("process_create_time")
            ),
            "startup_was_observed": request.output_payload.get("startup_verified") is True,
        }
        failed = tuple(name.upper() for name, passed in checks.items() if not passed)
        verdict = VerificationVerdict.PASSED if not failed else VerificationVerdict.FAILED
        evidence = {
            "schema_version": 1,
            "evidence_type": "application.launch.execution.verification",
            "task_id": request.task_id,
            "step_id": request.step_id,
            "tool_call_id": request.tool_call_id,
            "verifier_id": self.verifier_id,
            "verifier_version": self.verifier_version,
            "criteria_version": self.criteria_version,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "parameter_hash": request.parameter_hash,
            "output_payload_hash": request.output_payload_hash,
            "launch_manifest_hash": manifest_hash,
            "executable_path_hash": path_hash,
            "pid": request.output_payload.get("pid"),
            "checks": checks,
            "verdict": verdict.value,
        }
        return VerificationDecision(
            verifier_id=self.verifier_id,
            verifier_version=self.verifier_version,
            criteria_version=self.criteria_version,
            verdict=verdict,
            observations=tuple(
                [
                    *(f"{name}:{'passed' if passed else 'failed'}" for name, passed in checks.items()),
                    f"pid:{request.output_payload.get('pid')}",
                    f"launch_manifest_hash:{manifest_hash}",
                ]
            ),
            failure_codes=failed,
            evidence_package=evidence,
        )


class FileOrganizeDryRunVerifier:
    """独立复算文件状态与移动计划，不相信 Worker 自报的计数或冲突。"""

    tool_id = "file.organize"
    tool_version = "1"
    verifier_id = "file.organize.dry_run.verifier"
    verifier_version = "1"
    criteria_version = 1

    @staticmethod
    def _resolve_inside(root: Path, relative: str) -> Path:
        candidate_input = Path(relative)
        if candidate_input.is_absolute() or not relative.strip() or len(relative) > 1024:
            raise ValueError("invalid relative path")
        candidate = (root / candidate_input).resolve(strict=False)
        candidate.relative_to(root)
        return candidate

    def _independent_plan(self, root: Path, moves: list[Any]) -> list[dict[str, Any]]:
        plan: list[dict[str, Any]] = []
        seen_sources: set[str] = set()
        seen_destinations: set[str] = set()
        for item in moves:
            if not isinstance(item, dict):
                raise ValueError("invalid move")
            source_value = item.get("source")
            destination_value = item.get("destination")
            if not isinstance(source_value, str) or not isinstance(destination_value, str):
                raise ValueError("invalid move paths")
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
            conflict_codes = [
                code
                for code, present in (
                    ("SOURCE_MISSING", not source_exists),
                    ("SOURCE_NOT_FILE", source_exists and not source_is_file),
                    ("DESTINATION_EXISTS", destination_exists),
                    ("DUPLICATE_SOURCE", duplicate_source),
                    ("DUPLICATE_DESTINATION", duplicate_destination),
                    ("SOURCE_EQUALS_DESTINATION", source == destination),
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
        return plan

    def _independent_manifests(
        self, root: Path, moves: list[Any], plan: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """使用验证时重新读取的 stat 信息重建执行与回滚清单。"""

        manifest_moves = []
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
        operation = {
            "schema_version": 1,
            "tool_id": self.tool_id,
            "tool_version": self.tool_version,
            "root_path": str(root),
            "moves": manifest_moves,
        }
        rollback = {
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
        return operation, rollback

    def verify(self, request: VerificationRequest) -> VerificationDecision:
        if not request.dry_run:
            return self._verify_real(request)
        root_value = request.input_payload.get("root_path")
        moves = request.input_payload.get("moves")
        safe_input = (
            isinstance(root_value, str)
            and Path(root_value).expanduser().is_absolute()
            and isinstance(moves, list)
            and 1 <= len(moves) <= 100
        )
        root = Path(root_value).expanduser().resolve(strict=False) if isinstance(root_value, str) else Path()
        try:
            expected_plan = self._independent_plan(root, moves) if safe_input and root.is_dir() else []
            expected_manifest, expected_rollback = self._independent_manifests(
                root, moves, expected_plan
            ) if expected_plan else ({}, {})
        except (OSError, ValueError):
            safe_input = False
            expected_plan = []
            expected_manifest, expected_rollback = {}, {}
        expected_scope = f"directory:{root}"
        no_conflicts = bool(expected_plan) and all(not item["conflict_codes"] for item in expected_plan)
        manifest_bytes = canonical_payload(expected_manifest)
        rollback_bytes = canonical_payload(expected_rollback)
        checks = {
            "request_is_dry_run": request.dry_run is True,
            "input_paths_are_safe": safe_input,
            "resource_scope_matches": request.resource_scope == (expected_scope,),
            "adapter_identity_matches": (
                request.output_payload.get("adapter_id") == "file.organize.dry_run"
                and request.output_payload.get("adapter_version") == "1"
            ),
            "no_side_effect_reported": request.output_payload.get("executed") is False,
            "output_is_dry_run": request.output_payload.get("dry_run") is True,
            "root_matches": request.output_payload.get("root_path") == str(root),
            "plan_matches_independent_scan": request.output_payload.get("planned_moves") == expected_plan,
            "counts_match": (
                request.output_payload.get("requested_moves") == len(expected_plan)
                and request.output_payload.get("verified_sources")
                == sum(item["source_exists"] and item["source_is_file"] for item in expected_plan)
                and request.output_payload.get("failed_moves")
                == sum(bool(item["conflict_codes"]) for item in expected_plan)
            ),
            "operation_manifest_matches": (
                request.output_payload.get("operation_manifest") == expected_manifest
                and request.output_payload.get("operation_manifest_hash")
                == payload_hash(manifest_bytes)
            ),
            "rollback_manifest_matches": (
                request.output_payload.get("rollback_manifest") == expected_rollback
                and request.output_payload.get("rollback_manifest_hash")
                == payload_hash(rollback_bytes)
                and request.output_payload.get("rollback_available") is False
            ),
            "all_moves_are_conflict_free": no_conflicts,
        }
        failed = tuple(name.upper() for name, passed in checks.items() if not passed)
        verdict = VerificationVerdict.PASSED if not failed else VerificationVerdict.FAILED
        evidence = {
            "schema_version": 1,
            "evidence_type": "file.organize.dry_run.verification",
            "task_id": request.task_id,
            "step_id": request.step_id,
            "tool_call_id": request.tool_call_id,
            "tool_id": request.tool_id,
            "tool_version": request.tool_version,
            "verifier_id": self.verifier_id,
            "verifier_version": self.verifier_version,
            "criteria_version": self.criteria_version,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "parameter_hash": request.parameter_hash,
            "output_payload_hash": request.output_payload_hash,
            "requested_moves": len(expected_plan),
            "operation_manifest_hash": payload_hash(manifest_bytes),
            "rollback_manifest_hash": payload_hash(rollback_bytes),
            "checks": checks,
            "verdict": verdict.value,
        }
        return VerificationDecision(
            verifier_id=self.verifier_id,
            verifier_version=self.verifier_version,
            criteria_version=self.criteria_version,
            verdict=verdict,
            observations=(
                *tuple(f"{name}:{'passed' if passed else 'failed'}" for name, passed in checks.items()),
                f"operation_manifest_hash:{payload_hash(manifest_bytes)}",
                f"rollback_manifest_hash:{payload_hash(rollback_bytes)}",
            ),
            failure_codes=failed,
            evidence_package=evidence,
        )

    def _verify_real(self, request: VerificationRequest) -> VerificationDecision:
        """移动后独立检查磁盘状态、执行清单和逐文件持久化日志。"""

        root_value = request.input_payload.get("root_path")
        moves = request.input_payload.get("moves")
        manifest = request.input_payload.get("operation_manifest")
        safe = (
            isinstance(root_value, str)
            and Path(root_value).expanduser().is_absolute()
            and isinstance(moves, list)
            and isinstance(manifest, dict)
            and isinstance(manifest.get("moves"), list)
            and len(moves) == len(manifest["moves"])
        )
        root = Path(root_value).expanduser().resolve(strict=False) if isinstance(root_value, str) else Path()
        manifest_hash = payload_hash(canonical_payload(manifest if isinstance(manifest, dict) else {}))
        journal_by_ordinal = {
            int(item["ordinal"]): item
            for item in request.operation_journal
            if isinstance(item, dict) and "ordinal" in item
        }
        disk_matches = safe
        journal_matches = safe and len(journal_by_ordinal) == len(moves)
        if safe:
            try:
                for ordinal, (move, item) in enumerate(zip(moves, manifest["moves"])):
                    source = self._resolve_inside(root, move["source"])
                    destination = self._resolve_inside(root, move["destination"])
                    preconditions = item["preconditions"]
                    size = int(preconditions["source_size"])
                    mtime_ns = int(preconditions["source_mtime_ns"])
                    stat = destination.stat() if destination.is_file() else None
                    disk_matches = disk_matches and (
                        not source.exists()
                        and stat is not None
                        and stat.st_size == size
                        and stat.st_mtime_ns == mtime_ns
                    )
                    record = journal_by_ordinal.get(ordinal)
                    journal_matches = journal_matches and bool(
                        record
                        and record.get("status") == "moved"
                        and record.get("source_path_hash")
                        == hashlib.sha256(move["source"].replace("\\", "/").encode("utf-8")).hexdigest()
                        and record.get("destination_path_hash")
                        == hashlib.sha256(move["destination"].replace("\\", "/").encode("utf-8")).hexdigest()
                        and int(record.get("source_size", -1)) == size
                        and int(record.get("source_mtime_ns", -1)) == mtime_ns
                    )
            except (KeyError, OSError, TypeError, ValueError):
                safe = False
                disk_matches = False
                journal_matches = False
        checks = {
            "request_is_real_execution": request.dry_run is False,
            "input_paths_are_safe": safe,
            "resource_scope_matches": request.resource_scope == (f"directory:{root}",),
            "adapter_identity_matches": (
                request.output_payload.get("adapter_id") == "file.organize"
                and request.output_payload.get("adapter_version") == "1"
            ),
            "execution_reported": request.output_payload.get("executed") is True,
            "manifest_hash_matches": (
                request.input_payload.get("preflight_manifest_hash") == manifest_hash
                and request.output_payload.get("operation_manifest_hash") == manifest_hash
            ),
            "counts_match": (
                request.output_payload.get("requested_moves") == len(moves or [])
                and request.output_payload.get("completed_moves") == len(moves or [])
                and request.output_payload.get("failed_moves") == 0
            ),
            "journal_confirms_every_move": journal_matches,
            "filesystem_confirms_every_move": disk_matches,
            "rollback_is_available": request.output_payload.get("rollback_available") is True,
        }
        failed = tuple(name.upper() for name, passed in checks.items() if not passed)
        verdict = VerificationVerdict.PASSED if not failed else VerificationVerdict.FAILED
        evidence = {
            "schema_version": 1,
            "evidence_type": "file.organize.execution.verification",
            "task_id": request.task_id,
            "step_id": request.step_id,
            "tool_call_id": request.tool_call_id,
            "verifier_id": self.verifier_id,
            "verifier_version": self.verifier_version,
            "criteria_version": self.criteria_version,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "parameter_hash": request.parameter_hash,
            "output_payload_hash": request.output_payload_hash,
            "operation_manifest_hash": manifest_hash,
            "operation_count": len(moves or []),
            "checks": checks,
            "verdict": verdict.value,
        }
        return VerificationDecision(
            verifier_id=self.verifier_id,
            verifier_version=self.verifier_version,
            criteria_version=self.criteria_version,
            verdict=verdict,
            observations=tuple(f"{name}:{'passed' if passed else 'failed'}" for name, passed in checks.items()),
            failure_codes=failed,
            evidence_package=evidence,
        )


class VerifierRegistry:
    """精确匹配工具及版本，禁止未知版本沿用旧验证规则。"""

    def __init__(self) -> None:
        from runtime.read_report_verifier import ReadReportVerifier
        verifiers = (ApplicationLaunchDryRunVerifier(), FileOrganizeDryRunVerifier(),
                     ReadReportVerifier('project.inspect'), ReadReportVerifier('materials.digest'))
        self._verifiers = {
            (verifier.tool_id, verifier.tool_version): verifier for verifier in verifiers
        }

    def verify(self, request: VerificationRequest) -> VerificationDecision:
        verifier = self._verifiers.get((request.tool_id, request.tool_version))
        if verifier is None:
            raise ValueError("没有与工具版本精确匹配的 Verifier")
        return verifier.verify(request)


def canonical_payload(payload: dict[str, Any]) -> bytes:
    """生成 Evidence Package 的确定性 JSON 表示和摘要输入。"""

    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def payload_hash(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()
