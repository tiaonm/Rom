"""静态项目检查能力：只读文件和清单，不 import 项目、不执行安装/测试脚本。"""
import hashlib
import json
import os
from pathlib import Path
import time

from runtime.execution_policy import ExecutionPolicy, PolicyDenied, require_capability
from services.pdf_organizer_service import safe_directory


class ProjectInspectionService:
    IGNORED = {'.git', '.venv', 'venv', 'node_modules', '__pycache__', 'dist', 'build',
               'binaries', '.ssh', '.aws', '.azure', '.codex', 'data', 'logs'}
    TEXT_SUFFIXES = {'.py', '.js', '.jsx', '.ts', '.tsx', '.json', '.toml', '.txt', '.md', '.yml', '.yaml'}
    ENTRY_NAMES = {'main.py', 'app.py', 'run.py', 'manage.py', 'index.js', 'index.ts', 'main.ts', 'main.tsx', 'main.jsx'}
    MANIFEST_NAMES = {'package.json', 'pyproject.toml', 'requirements.txt', 'requirements-runtime.txt', 'Cargo.toml'}

    def enrich_source(self, item, text):
        """扩展点只接收已通过路径、预算、身份检查的文本，禁止子类另开文件。"""
        return None

    def decode_source(self, path, raw):
        """默认仅解码文本；文档子类只拿到已验证身份的字节，不重新打开路径。"""
        return raw.decode('utf-8-sig')

    @staticmethod
    def _is_link(path):
        return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)

    def inspect(self, root_path, *, allow_read=False, policy=None):
        require_capability('project.inspect')
        if allow_read is not True:
            raise PolicyDenied('请先确认允许只读检查所选目录')
        root = safe_directory(root_path)
        policy = policy or ExecutionPolicy(root, (root,))
        policy.require_static()
        if policy.working_directory != root or policy.read_only_roots != (root,):
            raise PolicyDenied('策略必须绑定本次选择的唯一目录')
        started = time.monotonic()
        sources, omitted, stack = [], [], [root]
        seen = total = 0
        exhausted = False
        while stack and not exhausted:
            directory = stack.pop()
            # 每轮重验所有父目录，防止扫描后目录被换成 junction。
            safe_directory(str(directory))
            directory.relative_to(root)
            with os.scandir(directory) as iterator:
                for entry in iterator:
                    seen += 1
                    if seen > policy.max_entries or time.monotonic() - started > policy.timeout_seconds:
                        omitted.append({'path': '.', 'reason': 'BUDGET_EXHAUSTED'})
                        exhausted = True
                        break
                    path = Path(entry.path)
                    relative = path.relative_to(root).as_posix()
                    name = path.name.casefold()
                    if name in self.IGNORED or name.startswith('.') or any(word in name for word in ('secret', 'credential', 'token', 'password')):
                        continue
                    try:
                        if self._is_link(path):
                            omitted.append({'path': relative, 'reason': 'LINK_DENIED'})
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if len(path.relative_to(root).parts) <= 5:
                                stack.append(path)
                            else:
                                omitted.append({'path': relative, 'reason': 'DEPTH_LIMIT'})
                            continue
                        if path.suffix.lower() not in self.TEXT_SUFFIXES or not entry.is_file(follow_symlinks=False):
                            continue
                        before = path.stat()
                        if before.st_size > policy.max_file_bytes or total + before.st_size > policy.max_total_bytes:
                            omitted.append({'path': relative, 'reason': 'SIZE_LIMIT'})
                            continue
                        safe_directory(str(path.parent))
                        if self._is_link(path):
                            raise PolicyDenied('文件已变成链接')
                        with path.open('rb') as stream:
                            opened = os.fstat(stream.fileno())
                            # 对账打开的对象，不信任枚举时的路径；发现身份变化不输出内容。
                            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                                raise PolicyDenied('文件在读取前已变化')
                            raw = stream.read(min(policy.max_file_bytes, policy.max_total_bytes - total) + 1)
                            after = os.fstat(stream.fileno())
                        if len(raw) > policy.max_file_bytes or total + len(raw) > policy.max_total_bytes:
                            raise PolicyDenied('文件读取超出预算')
                        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                            raise PolicyDenied('文件在读取期间已变化')
                        text = self.decode_source(path, raw)
                        if '\x00' in text:
                            raise ValueError('binary')
                        total += len(raw)
                        item = {'path': relative, 'sha256': hashlib.sha256(raw).hexdigest(),
                                'bytes': len(raw), 'lines': len(text.splitlines()),
                                'entry_candidate': path.name in self.ENTRY_NAMES}
                        if path.name in self.MANIFEST_NAMES:
                            item['manifest_excerpt'] = '\n'.join(text.splitlines()[:60])[:6000]
                        if path.name == 'package.json':
                            package = json.loads(text)
                            if isinstance(package, dict):
                                # 脚本仅作为声明呈现；从不派生 npm 或任何项目命令。
                                item['declared_scripts'] = package.get('scripts', {})
                        self.enrich_source(item, text)
                        sources.append(item)
                    except (OSError, ValueError, PolicyDenied) as exc:
                        # 只回传固定解析错误码，不把库异常里的正文/凭据放进 UI 或审计。
                        document_codes = {'PDF_NO_TEXT_REQUIRES_OCR', 'PDF_ENCRYPTED_OR_PAGE_LIMIT',
                            'DOCX_ENTRY_LIMIT', 'DOCX_XML_LIMIT', 'XML_ENTITY_DENIED',
                            'DOCUMENT_TEXT_LIMIT', 'DOCUMENT_RESOURCE_LIMIT', 'DOCUMENT_PARSE_FAILED'}
                        reason = str(exc) if str(exc) in document_codes else 'UNREADABLE_OR_CHANGED'
                        omitted.append({'path': relative, 'reason': reason, 'error_type': type(exc).__name__})
        sources.sort(key=lambda row: row['path'])
        entries = [row['path'] for row in sources if row['entry_candidate']]
        manifests = [row['path'] for row in sources if Path(row['path']).name in self.MANIFEST_NAMES]
        findings = []
        if not entries:
            findings.append('扫描范围内未找到常见入口文件；这不证明项目无法启动。')
        if not manifests:
            findings.append('扫描范围内未找到支持的依赖清单。')
        findings.append('启动命令仅来自文件声明；未安装依赖、运行源码、测试或构建，运行正确性尚未验证。')
        report = ['# 项目静态检查报告', '', '## 入口候选', *[f'- {p}' for p in entries],
                  '', '## 依赖清单', *[f'- {p}' for p in manifests], '', '## 检查结论',
                  *[f'- {finding}' for finding in findings], '', '## 来源清单',
                  *[f'- {row["path"]} | SHA256 {row["sha256"]}' for row in sources],
                  '', '## 未读取项与限制', *[f'- {row["path"]}：{row["reason"]}' for row in omitted],
                  '- 默认排除隐藏文件、凭据类文件、依赖/构建产物、data 和 logs；最多扫描五层子目录、1000 项、4 MiB 文本。']
        return {'status': 'partial' if omitted else 'completed', 'tool_id': 'project.inspect',
                'tool_version': '1', 'root_path': str(root), 'sources': sources, 'omitted': omitted,
                'entry_candidates': entries, 'dependency_manifests': manifests, 'findings': findings,
                'bytes_read': total, 'executed_repository_code': False, 'network_used': False,
                'report_markdown': '\n'.join(report), 'verification_scope': '静态来源与读取边界，不含程序运行验证'}
