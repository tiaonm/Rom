"""Fixed LPAC guest parser. Source bytes are data; no imports/eval of projects.

The host sends this version-controlled program plus a base64 JSON data module.
It runs under the existing native Job's 5-second / 128-MiB limits.
"""
import ast
import base64
import hashlib
import io
import json
import tokenize
import zlib

PARSER_VERSION = 'python-ast-v1'
MAX_INDEX = 256 * 1024


def parse_files(files):
    if not isinstance(files, list) or len(files) > 128:
        raise ValueError('INDEX_FILE_LIMIT')
    if sum(len(base64.b64decode(f['raw'], validate=True)) for f in files) > 512 * 1024:
        raise ValueError('INDEX_INPUT_LIMIT')
    entries, symbols, edges = [], 0, 0
    for f in files:
        raw = base64.b64decode(f['raw'], validate=True)
        if hashlib.sha256(raw).hexdigest() != f['sha256']:
            raise ValueError('INDEX_SOURCE_HASH')
        lines = raw.splitlines(keepends=True)
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        entry = {'name': f['name'], 'sha256': f['sha256'], 'symbols': [], 'imports': [], 'state': 'parsed'}
        def position(node):
            start = node.lineno
            end = getattr(node, 'end_lineno', start) or start
            # Entire declaration/import lines conservatively account disclosure.
            return {'line_start': start, 'line_end': end,
                    'byte_start': offsets[start - 1], 'byte_end': offsets[start]}
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            if encoding.lower().replace('_', '-') not in ('utf-8', 'utf-8-sig'):
                entry['state'] = 'unsupported_encoding'
            else:
                tree = ast.parse(raw, filename='<authorized-snapshot>', mode='exec')
                for node in ast.walk(tree):
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        entry['symbols'].append({'name': node.name,
                            'kind': 'class' if isinstance(node, ast.ClassDef) else 'function', **position(node)})
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            entry['imports'].append({'module': alias.name, 'name': '', 'level': 0,
                                'dynamic': False, **position(node)})
                    elif isinstance(node, ast.ImportFrom):
                        for alias in node.names:
                            entry['imports'].append({'module': node.module or '', 'name': alias.name,
                                'level': node.level, 'dynamic': False, **position(node)})
                    elif isinstance(node, ast.Call) and (
                            isinstance(node.func, ast.Name) and node.func.id == '__import__' or
                            isinstance(node.func, ast.Attribute) and node.func.attr == 'import_module'):
                        entry['imports'].append({'module': '', 'name': '', 'level': 0,
                            'dynamic': True, **position(node)})
        except (SyntaxError, UnicodeError, ValueError):
            entry['state'] = 'parse_error'
        entry['symbols'].sort(key=lambda s: (s['line_start'], s['name'], s['kind']))
        entry['imports'].sort(key=lambda s: (s['line_start'], s['module'], s['name'], s['level']))
        symbols += len(entry['symbols']); edges += len(entry['imports'])
        if symbols > 4096 or edges > 4096:
            raise ValueError('INDEX_FACT_LIMIT')
        entries.append(entry)
    result = {'parser_version': PARSER_VERSION, 'entries': entries}
    if len(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()) > MAX_INDEX:
        raise ValueError('INDEX_OUTPUT_LIMIT')
    return result


def guest_result(files):
    try:
        result = {'status': 'indexed', 'index': parse_files(files)}
    except ValueError as exc:
        result = {'status': 'unavailable', 'error_code': str(exc)}
    raw = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    wire = base64.b64encode(zlib.compress(raw)).decode()
    if len(wire) > 24000:
        wire = base64.b64encode(zlib.compress(b'{"status":"unavailable","error_code":"INDEX_TRANSPORT_LIMIT"}')).decode()
    print('ROM_CONTEXT_INDEX=' + wire, flush=True)
