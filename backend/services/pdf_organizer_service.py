"""面向普通用户的 PDF 方案生成；只读本机文件，不调用模型、不赋予写权限。"""
import base64
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def safe_directory(value, *, browsing=False):
    """拒绝网络路径、设备路径和目录连接；首期不整理磁盘根或整个用户目录。"""
    if not isinstance(value, str) or not value or value.startswith(("\\\\", "//")):
        raise ValueError("请选择本机的具体文件夹，不支持网络或设备路径")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("请选择绝对目录，不允许上级路径跳转")
    for part in (path, *path.parents):
        if part.exists() and (part.is_symlink() or getattr(part.lstat(), "st_file_attributes", 0) & 0x400):
            raise ValueError("首期不处理符号链接或目录连接，请选择实际目录")
    root = path.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("所选路径不是文件夹")
    protected = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information"}
    if any(part.casefold() in protected for part in root.parts):
        raise ValueError("该系统目录不在整理范围内")
    if not browsing and (root == Path(root.anchor) or root == Path.home().resolve()):
        raise ValueError("请进入一个具体资料文件夹，不整理整块磁盘或整个用户目录")
    return root


def file_fingerprint(path):
    """有限大小流式校验，只保存摘要，不把 PDF 正文传给模型或浏览器。"""
    before = path.lstat()
    if path.is_symlink() or getattr(before, "st_file_attributes", 0) & 0x400 or not path.is_file():
        raise ValueError("文件是链接或不再是普通文件，请重新预览")
    if before.st_size > 50 * 1024 * 1024:
        raise ValueError("单个 PDF 超过本阶段 50 MiB 上限，请缩小文件范围")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError("读取期间文件发生变化，请重新预览")
    return {"size": after.st_size, "mtime_ns": str(after.st_mtime_ns), "sha256": digest.hexdigest()}


class PdfOrganizerService:
    def __init__(self, secret):
        # 与 Worker 身份令牌使用不同的派生域；票据仅确认方案，不是执行授权。
        self.key = hmac.new(secret.encode(), b"pdf-preview-v1", hashlib.sha256).digest()

    @staticmethod
    def directories(value=None):
        root = safe_directory(value or str(Path.home()), browsing=True)
        directories = []
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 2000:
                    raise ValueError("目录项目过多，请直接填写更具体的文件夹路径")
                if entry.is_dir(follow_symlinks=False):
                    try:
                        child = safe_directory(entry.path, browsing=True)
                        directories.append({"name": entry.name, "path": str(child)})
                    except (OSError, ValueError):
                        continue
        drives = [f"{letter}:\\" for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ" if Path(f"{letter}:\\").is_dir()] if os.name == "nt" else ["/"]
        return {"path": str(root), "parent": str(root.parent), "directories": sorted(directories, key=lambda x: x["name"].casefold()), "drives": drives}

    @staticmethod
    def month_from_name(name):
        # 支持明确的年月及常见紧凑日期；多个不同年月必须澄清，不能取第一个。
        matches = re.findall(r"(?<!\d)((?:19|20)\d{2})[-_.年 ](0?[1-9]|1[0-2])(?=[-_.月 ]|$)", Path(name).stem)
        matches += re.findall(r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(?:[0-3]\d)?(?!\d)", Path(name).stem)
        values = {f"{year}-{int(month):02d}" for year, month in matches}
        return next(iter(values)) if len(values) == 1 else None

    def preview(self, task_id, task_version, recipe, *, anchor_binding=None):
        root = safe_directory(recipe["root_path"])
        date_source = recipe.get("date_source")
        if date_source not in {"filename", "modified_time"}:
            return {"status": "needs_clarification", "questions": ["按文件名里的年月，还是文件最后修改时间来分类？不会读取 PDF 正文判断日期。"]}
        missing = recipe.get("missing_policy", "skip")
        conflict = recipe.get("conflict_policy", "skip")
        if missing not in {"skip", "stop"} or conflict not in {"skip", "stop"}:
            raise ValueError("不支持的冲突处理规则")
        names = []
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 2000:
                    raise ValueError("目录超过 2000 个项目，请选择更小的资料目录")
                if entry.name.lower().endswith(".pdf"):
                    names.append(entry.name)
        if len(names) > 100:
            raise ValueError("本阶段每次最多整理 100 个 PDF，请分批选择目录")
        rows, moves, sources, total_bytes = [], [], [], 0
        for name in sorted(names, key=str.casefold):
            source = root / name
            if not source.is_file() or source.is_symlink() or getattr(source.lstat(), "st_file_attributes", 0) & 0x400:
                rows.append({"source": name, "destination": None, "status": "skipped", "reason": "链接或非普通文件不处理"})
                continue
            stamp = source.stat()
            month = self.month_from_name(name) if date_source == "filename" else datetime.fromtimestamp(stamp.st_mtime).strftime("%Y-%m")
            reason = "文件名没有唯一明确年月" if not month else ""
            destination = f"{month}/{name}" if month else None
            if destination:
                parent = root / month
                if parent.exists():
                    try:
                        safe_directory(str(parent))
                    except (OSError, ValueError):
                        raise ValueError("归档目标目录不可用或是链接，请先处理该目录")
                if (root / destination).exists() or (root / destination).is_symlink():
                    reason = "目标已存在，不覆盖"
            if reason:
                stop = missing == "stop" if not month else conflict == "stop"
                rows.append({"source": name, "destination": destination, "status": "blocked" if stop else "skipped", "reason": reason})
                continue
            total_bytes += stamp.st_size
            if total_bytes > 250 * 1024 * 1024:
                raise ValueError("本次 PDF 总量超过 250 MiB，请分批处理")
            sources.append({"source": name, **file_fingerprint(source)})
            moves.append({"source": name, "destination": destination})
            rows.append({"source": name, "destination": destination, "status": "planned", "reason": "待你确认，尚未移动"})
        metadata = {"kind": "pdf-by-month-v1", "date_source": date_source, "missing_policy": missing,
                    "conflict_policy": conflict, "rows": rows, "sources": sources,
                    "description": "只处理当前目录的 PDF，不递归、不覆盖、不外发正文；按已确认日期来源归入年月目录"}
        proposal = {"task_id": task_id, "task_version": task_version, "anchor_binding": anchor_binding,
                    "intent": {"root_path": str(root), "moves": moves}, "organizer_metadata": metadata}
        blocked = any(row["status"] == "blocked" for row in rows)
        return {"status": "blocked" if blocked else "ready" if moves else "nothing_to_do",
                "proposal": proposal, "planned": len(moves), "skipped": sum(r["status"] == "skipped" for r in rows),
                "ticket": self.sign(proposal) if moves and not blocked else None}

    def sign(self, proposal):
        payload = base64.urlsafe_b64encode(canonical({"expires_at": int(time.time()) + 900, "proposal": proposal})).decode()
        return payload + "." + hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()

    def verify(self, ticket):
        try:
            if len(ticket) > 160_000:
                raise ValueError()
            payload, signature = ticket.rsplit(".", 1)
            if not hmac.compare_digest(signature, hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()):
                raise ValueError()
            data = json.loads(base64.urlsafe_b64decode(payload))
            if time.time() >= data["expires_at"]:
                raise ValueError()
            return data["proposal"]
        except (ValueError, KeyError, TypeError):
            raise ValueError("预览已过期、服务已重启或内容被改动，请重新预览") from None

    @staticmethod
    def recheck(proposal):
        root = safe_directory(proposal["intent"]["root_path"])
        for item, move in zip(proposal["organizer_metadata"]["sources"], proposal["intent"]["moves"]):
            target = root / move["destination"]
            if target.parent.exists():
                safe_directory(str(target.parent))
            if target.exists() or target.is_symlink() or file_fingerprint(root / item["source"]) != {key: item[key] for key in ("size", "mtime_ns", "sha256")}:
                raise ValueError("预览后的源文件或目标位置发生变化，请重新预览")
