"""Bounded native indexing and a project-fact cache, separate from task history."""
import base64
from collections import OrderedDict
import copy
import json
from pathlib import Path
import threading
import time
import uuid
import zlib

from domain.execution_manifest import ExecutionManifest
from domain.repository_snapshot import digest, encoded, REDACTION_POLICY_VERSION
from runtime.appcontainer_backend import checked_tree
from runtime.python_runner_verifier import verify_result
from runtime.runner_evidence import persist_evidence

POLICY_VERSION = 'repository-context-v2'
PARSER_VERSION = 'python-ast-v1'


class ProjectFactCache:
    """Only static facts. No source text, authority, goal, response or test state."""
    def __init__(self, max_bytes=2 * 1024 * 1024):
        self.max_bytes, self.size = max_bytes, 0
        self.entries, self.lock = OrderedDict(), threading.Lock()

    @staticmethod
    def key(project, source):
        return (project, source.name, source.sha256, PARSER_VERSION, POLICY_VERSION, REDACTION_POLICY_VERSION)

    def get(self, project, source):
        with self.lock:
            key = self.key(project, source)
            value = self.entries.get(key)
            if value is not None:
                self.entries.move_to_end(key)
            return copy.deepcopy(value)

    def put(self, project, source, entry):
        raw_size = len(encoded(entry)) + len(encoded(list(self.key(project, source))))
        if raw_size > self.max_bytes:
            return
        with self.lock:
            key = self.key(project, source)
            old = self.entries.pop(key, None)
            if old is not None:
                self.size -= old[1]
            self.entries[key] = (copy.deepcopy(entry), raw_size)
            self.size += raw_size
            while self.size > self.max_bytes:
                _, (_, size) = self.entries.popitem(last=False)
                self.size -= size

    def lookup(self, project, source):
        value = self.get(project, source)
        return value[0] if value is not None else None


def validate_entries(entries, sources):
    """Validate fixed worker output against the actual authorized input bytes."""
    if not isinstance(entries, list) or len(entries) != len(sources):
        raise ValueError('INDEX_ENTRY_SCOPE')
    mapped = {f.name: f for f in sources}
    seen = set(); symbols = edges = 0
    for row in entries:
        if not isinstance(row, dict) or set(row) != {'name', 'sha256', 'symbols', 'imports', 'state'}:
            raise ValueError('INDEX_ENTRY_SCHEMA')
        f = mapped.get(row['name'])
        if f is None or f.name in seen or row['sha256'] != digest(f.raw):
            raise ValueError('INDEX_ENTRY_SCOPE')
        seen.add(f.name)
        if row['state'] not in ('parsed', 'parse_error', 'unsupported_encoding'):
            raise ValueError('INDEX_ENTRY_STATE')
        lines = f.raw.splitlines(keepends=True); offsets = [0]
        for line in lines: offsets.append(offsets[-1] + len(line))
        for kind, values in (('symbol', row['symbols']), ('import', row['imports'])):
            if not isinstance(values, list): raise ValueError('INDEX_FACT_SCHEMA')
            for fact in values:
                fields = {'line_start', 'line_end', 'byte_start', 'byte_end'} | (
                    {'name', 'kind'} if kind == 'symbol' else {'module', 'name', 'level', 'dynamic'})
                if not isinstance(fact, dict) or set(fact) != fields:
                    raise ValueError('INDEX_FACT_SCHEMA')
                if any(type(fact[k]) is not int for k in ('line_start', 'line_end', 'byte_start', 'byte_end')):
                    raise ValueError('INDEX_SOURCE_RANGE')
                start, end = fact['line_start'], fact['line_end']
                if not 1 <= start <= end <= len(lines) or (fact['byte_start'], fact['byte_end']) != (offsets[start-1], offsets[start]):
                    raise ValueError('INDEX_SOURCE_RANGE')
                if not isinstance(fact['name'], str) or len(fact['name']) > 512:
                    raise ValueError('INDEX_FACT_SCHEMA')
                if kind == 'symbol' and fact['kind'] not in ('class', 'function'):
                    raise ValueError('INDEX_FACT_SCHEMA')
                if kind == 'import' and (type(fact['level']) is not int or fact['level'] < 0 or
                    type(fact['dynamic']) is not bool or not isinstance(fact['module'], str) or len(fact['module']) > 512):
                    raise ValueError('INDEX_FACT_SCHEMA')
        symbols += len(row['symbols']); edges += len(row['imports'])
    if symbols > 4096 or edges > 4096 or len(encoded(entries)) > 256 * 1024:
        raise ValueError('INDEX_FACT_LIMIT')
    return entries


def bind_index(snapshot, entries, operation):
    mapped = {f.name: f for f in snapshot.files}
    modules = {}
    for f in snapshot.files:
        if f.name.endswith('.py'):
            module = f.name[:-3].replace('/', '.')
            if module.endswith('.__init__'): module = module[:-9]
            modules.setdefault(module, []).append(f.file_id)
    result = []
    for row in sorted(entries, key=lambda e: mapped[e['name']].file_id):
        f = mapped[row['name']]
        current = copy.deepcopy(row)
        current.update(file_id=f.file_id, checkpoint_id=snapshot.checkpoint_id,
            operation_id=operation, parser_version=PARSER_VERSION, policy_version=POLICY_VERSION)
        for fact in current['symbols'] + current['imports']:
            fact['provenance'] = {'file_id': f.file_id, 'source_sha256': f.sha256,
                'checkpoint_id': snapshot.checkpoint_id, 'operation_id': operation,
                **{k: fact[k] for k in ('line_start','line_end','byte_start','byte_end')},
                'transformation': 'symbol' if 'kind' in fact else 'import'}
        for edge in current['imports']:
            module = edge['module']
            if edge['level']:
                package = f.name[:-3].replace('/', '.').split('.')[:-1]
                if f.name.endswith('/__init__.py'): package = f.name[:-12].replace('/', '.').split('.')
                if edge['level'] > len(package): module = None
                else: module = '.'.join(package[:len(package)-edge['level']+1] + ([module] if module else []))
            candidates = []
            if not edge['dynamic'] and edge['name'] != '*' and module is not None:
                candidates = modules.get('.'.join(p for p in (module, edge['name']) if p), []) if edge['name'] else []
                if not candidates: candidates = modules.get(module, [])
            edge['target_ids'] = sorted(candidates)
            edge['state'] = 'resolved' if len(candidates) == 1 else 'ambiguous' if candidates else 'unresolved'
        result.append(current)
    value = {'parser_version': PARSER_VERSION, 'policy_version': POLICY_VERSION,
        'checkpoint_id': snapshot.checkpoint_id, 'manifest_sha256': snapshot.manifest_sha256,
        'entries': result, 'non_python_files': [f.file_id for f in snapshot.files if not f.name.endswith('.py')]}
    if len(encoded(value)) > 256 * 1024: raise ValueError('INDEX_OUTPUT_LIMIT')
    return value


class RepositoryIndexRunner:
    def __init__(self, tester):
        self.tester = tester

    def __call__(self, sources, operation, cancel):
        tester = self.tester
        tester.facts()
        program = (Path(__file__).resolve().parents[1] / 'runtime/repository_index_parser.py').read_bytes()
        payload = [{'name': f.name, 'sha256': f.sha256, 'raw': base64.b64encode(f.raw).decode()} for f in sources]
        data = base64.b64encode(encoded(payload)).decode()
        files = {'index_parser.py': program,
            'index_data.py': ('import base64, json\nFILES = json.loads(base64.b64decode(' + repr(data) + '))\n').encode(),
            'test_index.py': b'import unittest\nfrom index_parser import guest_result\nfrom index_data import FILES\n'
                b'class Index(unittest.TestCase):\n    def test_parse(self):\n        guest_result(FILES)\n'}
        hashes = {name: digest(raw) for name, raw in files.items()}
        job = tester.directory / uuid.uuid4().hex
        if tester.budget is not None:
            with tester.budget._transaction(tester.root, int(time.time()*1000)) as connection:
                tester.budget._record(connection, tester.root, 'agent.runner.prepared', {
                    'request_id': operation, 'run_id': job.name, 'directory': str(job),
                    'helper_sha256': tester.backend.helper_sha256, 'runtime_sha256': tester.backend.runtime_sha256,
                    'input_hashes': hashes, 'work_hashes': hashes, 'purpose': 'static_context_index',
                    'parser_sha256': digest(program), 'launch_order': 'identity_before_process'})
        job.mkdir(parents=True, exist_ok=False)
        for folder in ('input', 'work'):
            (job / folder).mkdir()
            for name, raw in files.items(): (job / folder / name).write_bytes(raw)
        manifest = ExecutionManifest(task_id=tester.root, run_id=job.name,
            input_hashes=hashes, work_hashes=hashes, writable_files=(),
            helper_sha256=tester.backend.helper_sha256, runtime_sha256=tester.backend.runtime_sha256,
            timeout_seconds=5, memory_mb=128, max_output_bytes=32768)
        native = tester.backend.execute_manifest(job, manifest, cancel)
        evidence = verify_result(manifest, native, input_unchanged=checked_tree(job / 'input')==hashes,
            work_unchanged=checked_tree(job / 'work')==hashes, original_scope_unchanged=True)
        persist_evidence(job, evidence)
        private = {'evidence': evidence, 'parser_sha256': digest(program),
            'artifacts': {name: (job / 'control' / name).read_bytes().decode() for name in
                ('manifest.json','junit.xml','stdout.txt','stderr.txt')}}
        if evidence['native'].get('cleanup_verified') and evidence['native'].get('profile_deleted') and tester.budget is not None:
            with tester.budget._transaction(tester.root, int(time.time()*1000)) as connection:
                tester.budget._record(connection, tester.root, 'agent.runner.completed', {
                    'request_id': operation, 'run_id': job.name, 'evidence_sha256': evidence['evidence_sha256'],
                    'cleanup_verified': True, 'profile_deleted': True, 'purpose': 'static_context_index'})
        if not evidence['verifier_passed']:
            if not evidence['native'].get('cleanup_verified') or not evidence['native'].get('profile_deleted'):
                raise ValueError('INDEX_CLEANUP_UNKNOWN')
            return {'status':'unavailable','error_code':'INDEX_NATIVE_LIMIT_OR_PREFLIGHT'}, private
        records = [s.split('=',1)[1] for s in native['stdout'].splitlines() if s.startswith('ROM_CONTEXT_INDEX=')]
        if len(records) != 1 or not evidence['tests_passed']:
            return {'status':'unavailable','error_code':'INDEX_NATIVE_LIMIT_OR_OUTPUT'}, private
        compressed = base64.b64decode(records[0], validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(compressed, 256 * 1024 + 1)
        if len(raw) > 256 * 1024 or not decoder.eof or decoder.unused_data:
            raise ValueError('INDEX_OUTPUT_LIMIT')
        value = json.loads(raw)
        if value['status'] == 'indexed':
            if value['index']['parser_version'] != PARSER_VERSION: raise ValueError('INDEX_PARSER_VERSION')
            validate_entries(value['index']['entries'], sources)
        return value, private
