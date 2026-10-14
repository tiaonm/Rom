"""Immutable bounded text snapshots. No filesystem, execution, grant or dispatch API."""
from dataclasses import dataclass, replace
import hashlib
import json

from domain.credential_redaction import REDACTION_POLICY_VERSION, redact_common_credentials
from domain.sandbox import relative_file


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def replacement_diff(file_id, before, after):
    """Linear full-file unified hunk: adversarial repeated lines cannot trigger LCS."""
    label = json.dumps(file_id, ensure_ascii=True)
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)
    result = [f'--- {label}:before\n', f'+++ {label}:proposed\n',
              f'@@ -{1 if old else 0},{len(old)} +{1 if new else 0},{len(new)} @@\n']
    for prefix, lines in (('-', old), ('+', new)):
        for line in lines:
            result.append(prefix + line)
            if not line.endswith('\n'):
                result.append('\n\\ No newline at end of file\n')
    return ''.join(result)


class SnapshotError(ValueError):
    def __init__(self, code, evidence=None):
        super().__init__(code)
        self.evidence = evidence


@dataclass(frozen=True)
class SourceFile:
    file_id: str
    name: str
    raw: bytes

    @property
    def sha256(self):
        return digest(self.raw)


@dataclass(frozen=True)
class RepositorySnapshot:
    files: tuple[SourceFile, ...]
    writable: frozenset[str]
    protected: frozenset[str]
    executable: frozenset[str]
    manifest_sha256: str

    @classmethod
    def create(cls, files, *, writable, protected, executable, source_digest):
        if not isinstance(files, dict) or not 1 <= len(files) <= 128:
            raise SnapshotError('SNAPSHOT_SIZE')
        if len(source_digest) != 64 or any(c not in '0123456789abcdef' for c in source_digest):
            raise SnapshotError('SOURCE_BINDING_REQUIRED')
        if not 1 <= len(writable) <= 4 or not protected or set(writable) & set(protected):
            raise SnapshotError('INVALID_WRITE_TEST_SCOPE')
        if not set(writable) | set(protected) <= set(executable) <= set(files) or len(executable) > 32:
            raise SnapshotError('EXECUTION_SCOPE_UNSUPPORTED')
        entries = []
        for index, (name, raw) in enumerate(sorted(files.items()), 1):
            relative_file(name)
            if len(name.split('/')) > 8 or not isinstance(raw, bytes):
                raise SnapshotError('SNAPSHOT_INVALID')
            try:
                text = raw.decode('utf-8')
            except UnicodeError as exc:
                raise SnapshotError('UNSUPPORTED_ENCODING') from exc
            if '\x00' in text or redact_common_credentials(text) != text:
                raise SnapshotError('SENSITIVE_OR_BINARY_SOURCE')
            if name in executable and not name.endswith('.py'):
                raise SnapshotError('EXECUTION_SCOPE_UNSUPPORTED')
            entries.append(SourceFile(f'f{index:03}', name, raw))
        if len({f.name.casefold() for f in entries}) != len(entries) or sum(len(f.raw) for f in entries) > 512 * 1024:
            raise SnapshotError('SNAPSHOT_SIZE_OR_COLLISION')
        mapping = {f.name: f.file_id for f in entries}
        w, v, x = (frozenset(mapping[name] for name in group) for group in (writable, protected, executable))
        manifest = {'source_digest': source_digest, 'files': [
            {'file_id': f.file_id, 'name': f.name, 'sha256': f.sha256, 'size': len(f.raw)} for f in entries],
            'W': sorted(w), 'V': sorted(v), 'X': sorted(x), 'redact_policy_version': REDACTION_POLICY_VERSION}
        return cls(tuple(entries), w, v, x, digest(encoded(manifest)))

    @property
    def checkpoint_id(self):
        return digest(encoded({'manifest': self.manifest_sha256, 'files': {f.file_id: f.sha256 for f in self.files}}))

    def require_checkpoint(self, checkpoint):
        if checkpoint != self.checkpoint_id:
            raise SnapshotError('STALE_CHECKPOINT')

    def file(self, file_id):
        for item in self.files:
            if item.file_id == file_id:
                return item
        raise SnapshotError('SCOPE_DENIED')

    def catalog(self):
        value = {'checkpoint_id': self.checkpoint_id, 'mode': 'directory', 'initial_source_bytes': 0,
                 'origin': 'host_catalog', 'trust': 'untrusted_data', 'files': [
            {'file_id': f.file_id, 'path': f.name, 'sha256': f.sha256, 'size': len(f.raw),
             'writable': f.file_id in self.writable, 'protected': f.file_id in self.protected} for f in self.files]}
        if len(encoded(value)) > 16 * 1024:
            raise SnapshotError('CATALOG_TOO_LARGE')
        return value

    def patch(self, checkpoint, edits):
        """All entries are assessed before producing a new immutable candidate.

        The caller must persist evidence BEFORE making this candidate current.
        Rejection carries each proposed difference, including non-W proposals.
        """
        if not isinstance(edits, list) or not 1 <= len(edits) <= 4 or len(encoded(edits)) > 128 * 1024:
            raise SnapshotError('PATCH_SIZE')
        evidence, changes, errors, seen = [], {}, [], set()
        if checkpoint != self.checkpoint_id:
            errors.append('STALE_CHECKPOINT')
        for edit in edits:
            shapes=({'file_id','base_sha256','content'},{'file_id','base_sha256','replacements'})
            if not isinstance(edit,dict) or set(edit) not in shapes:
                raise SnapshotError('PATCH_INVALID')
            key = edit['file_id']
            try:
                source = self.file(key)
            except SnapshotError:
                source = None
            before = source.raw.decode('utf-8') if source else ''
            if key in seen: errors.append('DUPLICATE_EDIT')
            seen.add(key)
            if source is None or key not in self.writable: errors.append('SCOPE_DENIED')
            elif source.sha256 != edit['base_sha256']: errors.append('STALE_BASE')
            spans=[]; requested=[]; after=before
            if 'content' in edit:
                if not isinstance(edit['content'],str): raise SnapshotError('PATCH_INVALID')
                after=edit['content']
            else:
                replacements=edit['replacements']
                if not isinstance(replacements,list) or not 1<=len(replacements)<=16: raise SnapshotError('PATCH_INVALID')
                for item in replacements:
                    if (not isinstance(item,dict) or set(item)!={'old_text','new_text'} or
                        not isinstance(item['old_text'],str) or not 1<=len(item['old_text'])<=32768 or
                        not isinstance(item['new_text'],str) or len(item['new_text'])>32768):
                        raise SnapshotError('PATCH_INVALID')
                    old,new=item['old_text'],item['new_text']
                    requested.append({**item,'diff':replacement_diff(key,old,new)})
                    position=before.find(old)
                    if position<0 or before.find(old,position+1)>=0:
                        errors.append('REPLACEMENT_NOT_UNIQUE'); continue
                    end=position+len(old)
                    spans.append((position,end,new))
                ordered=sorted(spans)
                if any(left[1]>right[0] for left,right in zip(ordered,ordered[1:])):
                    errors.append('REPLACEMENT_OVERLAP')
                else:
                    for start,end,new in reversed(ordered): after=after[:start]+new+after[end:]
            evidence.append({'file_id': key, 'base_sha256': edit['base_sha256'], 'proposed_content': after,
                'diff': replacement_diff(key, before, after),**({'replacement_requests':requested} if requested else {})})
            if '\x00' in after or redact_common_credentials(after) != after:
                errors.append('SENSITIVE_OR_BINARY_SOURCE')
            changes[key] = after.encode('utf-8')
        candidate = replace(self, files=tuple(replace(f, raw=changes[f.file_id]) if f.file_id in changes else f for f in self.files))
        if sum(len(f.raw) for f in candidate.files) > 512 * 1024:
            errors.append('SNAPSHOT_SIZE')
        if candidate.checkpoint_id == self.checkpoint_id:
            errors.append('NO_CHANGE')
        details = {'checkpoint_id': self.checkpoint_id, 'edits': evidence, 'errors': sorted(set(errors))}
        if errors:
            raise SnapshotError(errors[0], details)
        return candidate, details

    def execution_files(self):
        return {f.name: f.raw for f in self.files if f.file_id in self.executable}

    def _origin(self, source, operation_id, start, end, line_start, line_end):
        return {'file_id': source.file_id, 'source_sha256': source.sha256, 'checkpoint_id': self.checkpoint_id,
                'byte_start': start, 'byte_end': end, 'line_start': line_start, 'line_end': line_end,
                'operation_id': operation_id, 'transformation': 'raw'}

    def read(self, checkpoint, file_id, start_line, line_count, *, operation_id):
        self.require_checkpoint(checkpoint)
        if type(start_line) is not int or start_line < 1 or type(line_count) is not int or not 1 <= line_count <= 200:
            raise SnapshotError('READ_LIMIT')
        source = self.file(file_id)
        lines = source.raw.splitlines(keepends=True)
        if start_line > max(1, len(lines)):
            raise SnapshotError('LINE_RANGE')
        start = sum(len(line) for line in lines[:start_line - 1])
        chosen = lines[start_line - 1:start_line - 1 + line_count]
        raw = b''.join(chosen)
        content = raw[:12000].decode('utf-8', errors='ignore')
        truncated = len(content.encode()) < len(raw)
        value = {'origin': 'tool', 'trust': 'untrusted_data', 'file_id': file_id,
            'checkpoint_id': self.checkpoint_id, 'sha256': source.sha256, 'content': content,
            'start_line': start_line, 'end_line': start_line + len(chosen) - 1, 'truncated': truncated,
            'next_line': start_line if truncated else start_line + len(chosen),
            'source_read_bytes': len(source.raw), 'provenance': self._origin(source, operation_id,
                start, start + len(raw), start_line, start_line + len(chosen) - 1)}
        while len(encoded(value)) > 16 * 1024:
            value['content'] = value['content'][:-256]
            value['truncated'], value['next_line'] = True, start_line
        visible = value['content'].encode('utf-8')
        value['end_line'] = start_line + max(1, len(visible.splitlines())) - 1
        value['next_line'] = value['end_line'] + (1 if visible.endswith((b'\r', b'\n')) else 0)
        if not value['truncated']:
            value['next_line'] = start_line + len(chosen)
        value['provenance'] = self._origin(source, operation_id, start, start + len(visible), start_line, value['end_line'])
        return value

    def search(self, checkpoint, query, file_ids, max_results, *, operation_id):
        self.require_checkpoint(checkpoint)
        if (not isinstance(query, str) or not 1 <= len(query) <= 256 or not isinstance(file_ids, list)
                or not 1 <= len(file_ids) <= 128 or len(set(file_ids)) != len(file_ids)
                or type(max_results) is not int or not 1 <= max_results <= 20):
            raise SnapshotError('SEARCH_LIMIT')
        sources = [self.file(key) for key in sorted(file_ids)]
        value = {'origin': 'tool', 'trust': 'untrusted_data', 'checkpoint_id': self.checkpoint_id,
                 'matches': [], 'truncated': False, 'source_read_bytes': sum(len(f.raw) for f in sources)}
        for source in sources:
            offset = 0
            for number, raw in enumerate(source.raw.splitlines(keepends=True), 1):
                line = raw.decode('utf-8')
                if query in line:
                    snippet = raw[:512].decode('utf-8', errors='ignore')
                    hit = {'file_id': source.file_id, 'line': number, 'snippet': snippet,
                           'truncated': len(snippet.encode()) < len(raw),
                           'provenance': self._origin(source, operation_id, offset, offset + len(raw), number, number)}
                    if len(value['matches']) == max_results or len(encoded({**value, 'matches': value['matches'] + [hit]})) > 16 * 1024:
                        value['truncated'] = True
                        return value
                    value['matches'].append(hit)
                offset += len(raw)
        return value
