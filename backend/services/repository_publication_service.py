"""Independent, journalled publication using the same verified NTFS handles."""
from contextlib import ExitStack
from dataclasses import asdict
import json
import threading
import time

from sqlalchemy import select, update
from domain.repository_snapshot import digest, encoded
from domain.repository_budget import vector
from domain.task_kernel import VerificationResult, VerificationVerdict, utc_now
from infrastructure.repository_budget_store import canonical
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_kernel_schema import repository_budget_accounts as accounts, repository_control_commands as commands
from runtime.repository_windows_files import WindowsRepositoryFiles, FileIdentity
from services.repository_review_service import reconstruct_candidate, review_value
from domain.repository_tools import decision


class RepositoryPublicationService:
    _gate = threading.Lock()

    def __init__(self, budget, intake, *, task_id=None):
        self.budget, self.intake = budget.for_task(task_id) if task_id else budget, intake
        self.lifecycle = RepositoryLifecycleStore(self.budget)

    @staticmethod
    def now():
        return int(time.time() * 1000)

    @staticmethod
    def write_risk(kind):
        return decision(kind, {'capabilities':['external_write'],'broker':'ntfs-same-handle-v1',
            'fixed_snapshot':True,'backend':'host-files-only','pins_verified':False,'mandatory_canary':False,
            'independent_approval':True,'verified_handles':True})

    def _stop_operation(self, root, operation):
        # The persisted dispatch fact is authoritative, including when commit
        # succeeds but its caller fails. Only proven undispatched work is free.
        view = self.budget.recovery_view(root, now_ms=self.now())
        row = next((op for op in view['operations'] if op['request_id'] == operation), None)
        if row and row['state'] in ('reserved', 'dispatched'):
            self.budget.resolve(root, operation,
                state='released' if row['state'] == 'reserved' else 'unknown', now_ms=self.now())

    def preview(self, root):
        if self.lifecycle.get(root)['state'] != 'awaiting_review':
            raise ValueError('CANDIDATE_NOT_AWAITING_REVIEW')
        return review_value(self.budget, self.intake, root)

    def latest(self, root):
        with self.budget.store.engine.connect() as connection:
            candidates = connection.execute(select(commands).where(commands.c.root_task_id == self.budget.account_for_task(root),
                commands.c.kind == 'publish').order_by(commands.c.observed_at_ms.desc())).mappings().all()
            command = None
            for row in candidates:
                payload = self.budget.store.read_payload(row['payload_ref'])
                if not payload.content or digest(payload.content) != payload.payload_hash:
                    raise ValueError('PUBLICATION_EVIDENCE_UNAVAILABLE')
                body = json.loads(payload.content)['details']['command']
                if body.get('task_id', self.budget.account_for_task(root)) == root:
                    command = row['result_json']; break
        if command is None: raise ValueError('PUBLICATION_NOT_FOUND')
        return self.status(root, json.loads(command)['publication_id'])

    def _facts(self, root, publication_id):
        result = []
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if row.event.event_type.startswith('agent.publication.'):
                payload = self.budget.store.read_payload(row.event.payload_ref)
                if payload.content is None or digest(payload.content) != payload.payload_hash:
                    raise ValueError('PUBLICATION_EVIDENCE_UNAVAILABLE')
                details = json.loads(payload.content)['details']
                if details.get('publication_id') == publication_id:
                    result.append((row.event.event_type, details))
        return result

    def status(self, root, publication_id):
        facts = self._facts(root, publication_id)
        approval = next((d for t, d in facts if t == 'agent.publication.authorized'), None)
        if approval is None:
            raise ValueError('PUBLICATION_NOT_FOUND')
        files = []
        for item in approval['files']:
            stages = [t for t, d in facts if d.get('path') == item['path']]
            state = 'written_verified' if 'agent.publication.file_written' in stages else (
                'unknown' if 'agent.publication.file_started' in stages else 'not_started')
            files.append({'path': item['path'], 'state': state, 'before_sha256': item['before_sha256'],
                'after_sha256': item['after_sha256']})
        return {'publication_id': publication_id, 'files': files,
            'status': self.lifecycle.get(root)['state'], 'published': any(t == 'agent.publication.saved' for t, _ in facts)}

    def restore_preview(self, root, publication_id):
        if self.lifecycle.get(root)['state'] != 'publish_interrupted':
            raise ValueError('PUBLICATION_NOT_INTERRUPTED')
        status = self.status(root, publication_id)
        value = {'task_id': root, 'publication_id': publication_id, 'files': status['files'],
            'required_current_content': 'exact_original_or_exact_task_written_hash_only',
            'unknown_accounting': 'charge_full_held_reservation_no_refund', 'timeout_ms': 30000,
            'after_restore': 'remain_interrupted_until_independent_review', 'restores_backup_mtime': True}
        return {**value, 'restore_sha256': digest(encoded(value))}

    def restore(self, root, *, publication_id, restore_sha256, confirmed, user_action_id, issuer):
        if confirmed is not True:
            raise ValueError('EXPLICIT_BACKUP_RESTORE_APPROVAL_REQUIRED')
        body = {'publication_id': publication_id, 'restore_sha256': restore_sha256, 'issuer': issuer, 'task_id': root}
        with self.budget.store.engine.connect() as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'restore', body)
        if replay is not None:
            return replay
        if not self._gate.acquire(blocking=False):
            raise ValueError('PUBLICATION_BUSY')
        operation = 'restore:' + digest(encoded({'root': root, 'action': user_action_id}))[:48]
        dispatched = False
        started = time.monotonic()
        try:
            if self.restore_preview(root, publication_id)['restore_sha256'] != restore_sha256:
                raise ValueError('RESTORE_REVIEW_CHANGED')
            facts = self._facts(root, publication_id)
            approval = next(d for t, d in facts if t == 'agent.publication.authorized')
            original, source, _ = self.intake.load(root)
            view = self.budget.recovery_view(root, now_ms=self.now())
            for op in view['operations']:
                if op['state'] in ('reserved', 'dispatched') or op['state'] == 'unknown' and op['request_id'] != publication_id:
                    raise ValueError('RESTORE_HAS_UNRELATED_PENDING_OPERATION')
                if op['state'] == 'unknown':
                    self.budget.abandon_unknown(root, publication_id, user_action_id=user_action_id + '-charge', issuer=issuer, now_ms=self.now())
            with self.budget._transaction(root, self.now()) as connection:
                account = self.budget._account(connection, root)
                if account['blocked_reason'] not in (None, 'recovery_requires_authorization'):
                    raise ValueError('RESTORE_ACCOUNT_REQUIRES_RECONCILIATION')
                connection.execute(update(accounts).where(accounts.c.root_task_id == self.budget.account_for_task(root)).values(
                    epoch=accounts.c.epoch+1, blocked_reason=None))
                epoch = account['epoch']+1
                self.budget._record(connection, root, 'agent.publication.restore_authorized', {**body,
                    'user_action_id': user_action_id, 'timeout_ms': 30000})
                self.budget.record_command(connection, root, user_action_id, 'restore', body,
                    {'task_id': root, 'restored': False, 'status': 'publish_interrupted', 'restore_id': operation}, self.now())
            maximum = {n: max(len(s.encode()), len(next((c['after_content'] for c in approval['files'] if c['path'] == n), s).encode()))
                for n, s in source['original'].items()}
            self.budget.reserve(root, operation, {'source_read_bytes': 4 * sum(maximum.values()),
                'tool_time_ms': 30000, 'evidence_bytes': 2097152}, binding={'grant_id': operation, 'grant_version': 1,
                'round_id': None, 'checkpoint_id': original.checkpoint_id, 'resource_manifest_sha256': original.manifest_sha256,
                'parameter_hash': restore_sha256}, timeout_ms=30000, epoch=epoch, now_ms=self.now())
            self.budget.mark_dispatched(root, operation, epoch=epoch, now_ms=self.now())
            dispatched = True
            files = WindowsRepositoryFiles(source['root_path'], source['H'], internal_roots=self.intake.internal_roots,
                write_names=source['W'])
            with ExitStack() as stack:
                _, root_id = stack.enter_context(files.directory())
                if asdict(root_id) != source['root_identity']: raise ValueError('SOURCE_CONFLICT')
                handles = {n: stack.enter_context(files.open(n, writable=n in source['W'],
                    expected_identity=FileIdentity(**source['identities'][n]))) for n in source['H']}
                with self.budget._transaction(root,self.now()) as connection:
                    self.budget._record(connection,root,'agent.publication.restore_handles_verified', {
                        'publication_id':publication_id,'restore_id':operation,**self.write_risk('host.restore')})
                inventory = files.inventory(locked_files=handles)
                changes = {item['path']: item for item in approval['files']}
                def structural(rows):
                    return [{k: v for k, v in row.items() if k not in ('size', 'mtime_ns') or row['name'] not in changes} for row in rows]
                if structural(inventory) != structural(source['inventory']): raise ValueError('SOURCE_CONFLICT')
                if any(row['size'] > maximum[row['name']] for row in inventory if row['name'] in maximum):
                    raise ValueError('RESTORE_WOULD_OVERWRITE_EXTERNAL_CONTENT')
                hashes = {n: digest(h.read()) for n, h in handles.items()}
                # Validate EVERY file before the first restore; user edits anywhere
                # in H block the whole batch, including other files already written.
                for n, current in hashes.items():
                    permitted = {source['source_hashes'][n]}
                    if n in changes: permitted.add(changes[n]['after_sha256'])
                    if current not in permitted: raise ValueError('RESTORE_WOULD_OVERWRITE_EXTERNAL_CONTENT')
                for n, change in changes.items():
                    if files.inventory(locked_files=handles) != inventory or time.monotonic()-started >= 30:
                        raise ValueError('RESTORE_WINDOW_OR_SOURCE_CHANGED')
                    with self.budget._transaction(root, self.now()) as connection:
                        self.budget._record(connection, root, 'agent.publication.restore_file_started',
                            {'publication_id': publication_id, 'restore_id': operation, 'path': n, 'current_sha256': hashes[n]})
                    if hashes[n] != change['before_sha256']:
                        handles[n].replace(change['after_sha256'], change['before_content'].encode())
                    handles[n].restore_mtime(next(row['mtime_ns'] for row in source['inventory'] if row['name'] == n))
                    inventory = files.inventory(locked_files=handles)
                    with self.budget._transaction(root, self.now()) as connection:
                        self.budget._record(connection, root, 'agent.publication.restore_file_written',
                            {'publication_id': publication_id, 'restore_id': operation, 'path': n, 'before_sha256': change['before_sha256'],
                             'backup_mtime_restored': True, 'observed_at_ms': self.now()})
                restored = {n: digest(h.read()) for n, h in handles.items()} == source['source_hashes'] and inventory == source['inventory']
                if not restored or time.monotonic()-started >= 30:
                    raise ValueError('RESTORE_FINAL_VERIFICATION_FAILED')
                result = {'request_id': operation, 'kind': 'host.restore', 'output': {'restored': True},
                    'private_evidence': {'publication_id': publication_id}, 'late_discarded': False}
                self.budget.complete_operation(root, operation, result=result, actual=vector({
                    'source_read_bytes': sum(h.read_bytes for h in handles.values()),
                    'tool_time_ms': max(1, int((time.monotonic()-started)*1000)), 'evidence_bytes': len(encoded(result))+16384}), now_ms=self.now())
                dispatched = False
                with self.budget._transaction(root, self.now()) as connection:
                    account = self.budget._account(connection, root)
                    if account['epoch'] != epoch or account['blocked_reason']:
                        raise ValueError('RESTORE_AUTHORIZATION_CHANGED')
                    final = {'task_id': root, 'restored': True, 'status': 'publish_interrupted', 'restore_id': operation}
                    self.budget._record(connection, root, 'agent.publication.restored', {**final,
                        'publication_id': publication_id, 'user_action_id': user_action_id, 'issuer': issuer})
                    # Update only the idempotency response, never its recorded
                    # authorization event. Replays return this verified outcome.
                    connection.execute(update(commands).where(commands.c.root_task_id == self.budget.account_for_task(root),
                        commands.c.user_action_id == user_action_id).values(result_json=canonical(final)))
                return final
        except BaseException:
            self._stop_operation(root, operation)
            raise
        finally:
            self._gate.release()

    def publish(self, root, *, review_sha256, confirmed, user_action_id, issuer):
        if confirmed is not True:
            raise ValueError('EXPLICIT_PUBLICATION_APPROVAL_REQUIRED')
        body = {'review_sha256': review_sha256, 'issuer': issuer, 'task_id': root}
        with self.budget.store.engine.connect() as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'publish', body)
        if replay is not None:
            return self.status(root, replay['publication_id'])  # Never resume partially written files.
        if not self._gate.acquire(blocking=False):
            raise ValueError('PUBLICATION_BUSY')
        operation = 'publish:' + digest(encoded({'root': root, 'action': user_action_id}))[:48]
        started, dispatched = time.monotonic(), False
        try:
            review = self.preview(root)
            if review['review_sha256'] != review_sha256:
                raise ValueError('REVIEW_CHANGED')
            original, candidate, source, _, test_ref = reconstruct_candidate(self.budget, self.intake, root)
            files = WindowsRepositoryFiles(source['root_path'], source['H'], internal_roots=self.intake.internal_roots,
                write_names=source['W'])
            with ExitStack() as stack:
                _, root_id = stack.enter_context(files.directory())
                if asdict(root_id) != source['root_identity']:
                    raise ValueError('SOURCE_CONFLICT')
                handles = {n: stack.enter_context(files.open(n, writable=n in source['W'],
                    expected_identity=FileIdentity(**source['identities'][n]))) for n in source['H']}
                if files.inventory(locked_files=handles) != source['inventory']:
                    raise ValueError('SOURCE_CONFLICT')
                now = self.now()
                approval = {'kind': 'approval', 'publication_id': operation, 'checkpoint_id': candidate.checkpoint_id,
                    **self.write_risk('host.publish'),
                    'user_action_id': user_action_id, 'issuer': issuer, 'review_sha256': review_sha256,
                    'expires_at_ms': now + 30000, 'files': [{**change, 'before_content': source['original'][change['path']],
                        'after_content': candidate.file(change['file_id']).raw.decode()} for change in review['changes']]}
                with self.budget._transaction(root, now) as connection:
                    now = self.budget.transaction_now(connection, now)
                    account = self.budget._account(connection, root)
                    if account['blocked_reason'] not in (None, 'recovery_requires_authorization'):
                        raise ValueError('PUBLICATION_ACCOUNT_REQUIRES_RECONCILIATION')
                    # This approval grants only a 30 s save. Incrementing the epoch
                    # fences every prior model/Worker grant, including on restart.
                    self.budget._can_start({**account, 'blocked_reason': None}, account['epoch'], 30000, now)
                    connection.execute(update(accounts).where(accounts.c.root_task_id == self.budget.account_for_task(root)).values(
                        epoch=accounts.c.epoch + 1, blocked_reason=None))
                    ref = self.budget._record(connection, root, 'agent.publication.authorized', approval)
                    self.budget.record_command(connection, root, user_action_id, 'publish', body,
                        {'publication_id': operation}, now)
                    profile = self.lifecycle._profile(connection, root)
                    self.lifecycle.transition(root, 'publishing', expected_version=profile['version'], evidence_ref=test_ref,
                        publication_ref=ref['payload_ref'], now_ms=now, _connection=connection)
                    epoch = account['epoch'] + 1
                binding = {'grant_id': operation, 'grant_version': 1, 'round_id': None,
                    'checkpoint_id': candidate.checkpoint_id, 'resource_manifest_sha256': original.manifest_sha256,
                    'parameter_hash': review_sha256}
                self.budget.reserve(root, operation, {'source_read_bytes': 3 * sum(len(s.encode()) for s in source['original'].values())
                    + 3 * sum(len(f.raw) for f in candidate.files), 'tool_time_ms': 30000, 'evidence_bytes': 2097152},
                    binding=binding, timeout_ms=30000, epoch=epoch, now_ms=self.now())
                self.budget.mark_dispatched(root, operation, epoch=epoch, now_ms=self.now())
                dispatched = True
                for n, handle in handles.items():
                    if digest(handle.read()) != source['source_hashes'][n]:
                        raise ValueError('SOURCE_CONFLICT')
                changed = {change['path']: change for change in review['changes']}
                expected_inventory = source['inventory']
                for change in review['changes']:
                    if self.now() >= approval['expires_at_ms'] or files.inventory(locked_files=handles) != expected_inventory:
                        raise ValueError('PUBLICATION_WINDOW_OR_SOURCE_CHANGED')
                    with self.budget._transaction(root, self.now()) as connection:
                        self.budget._record(connection, root, 'agent.publication.file_started',
                            {'publication_id': operation, 'path': change['path'], 'before_sha256': change['before_sha256'],
                             'after_sha256': change['after_sha256']})
                    handles[change['path']].replace(change['before_sha256'], candidate.file(change['file_id']).raw)
                    expected_inventory = files.inventory(locked_files=handles)
                    # Only size/mtime of our exact existing W identity may change.
                    def structural(rows):
                        return [{k: v for k, v in row.items() if k not in ('size', 'mtime_ns') or row['name'] not in changed}
                            for row in rows]
                    if structural(expected_inventory) != structural(source['inventory']):
                        raise ValueError('SOURCE_CONFLICT')
                    with self.budget._transaction(root, self.now()) as connection:
                        self.budget._record(connection, root, 'agent.publication.file_written',
                            {'publication_id': operation, 'path': change['path'], 'after_sha256': change['after_sha256']})
                hashes = {n: digest(handle.read()) for n, handle in handles.items()}
                expected = {**source['source_hashes'], **{change['path']: change['after_sha256'] for change in review['changes']}}
                if hashes != expected or files.inventory(locked_files=handles) != expected_inventory or self.now() >= approval['expires_at_ms']:
                    raise ValueError('PUBLICATION_FINAL_VERIFICATION_FAILED')
                result = {'request_id': operation, 'kind': 'host.publish', 'output': {'checkpoint_id': candidate.checkpoint_id,
                    'hashes': hashes, 'all_files_verified': True}, 'private_evidence': {}, 'late_discarded': False}
                receipt = self.budget.complete_operation(root, operation, result=result,
                    actual=vector({'source_read_bytes': sum(handle.read_bytes for handle in handles.values()),
                        'tool_time_ms': max(1, int((time.monotonic() - started) * 1000)),
                        'evidence_bytes': len(encoded(result)) + len(encoded(approval)) + 16384}), now_ms=self.now())
                dispatched = False
                with self.budget._transaction(root, self.now()) as connection:
                    account = self.budget._account(connection, root)
                    if account['epoch'] != epoch or account['blocked_reason']:
                        raise ValueError('PUBLICATION_AUTHORIZATION_CHANGED')
                    saved = self.budget._record(connection, root, 'agent.publication.saved', {'kind': 'receipt',
                        'publication_id': operation, 'checkpoint_id': candidate.checkpoint_id, 'all_files_verified': True,
                        'user_action_id': user_action_id, 'issuer': issuer, 'evidence_refs': [receipt['payload_ref']], 'hashes': hashes})
                    verification = VerificationResult(operation, root, operation, operation, 'repository-publication', '1', 1,
                        VerificationVerdict.PASSED, utc_now(), ('same_handles_written_flushed_rechecked',),
                        (saved['payload_ref'],), (), saved['payload_sha256'])
                    profile = self.lifecycle._profile(connection, root)
                    self.lifecycle.transition(root, 'saved', expected_version=profile['version'], evidence_ref=saved['payload_ref'],
                        publication_ref=saved['payload_ref'], verification=verification, now_ms=self.now(), _connection=connection)
            return self.status(root, operation)
        except BaseException:
            self._stop_operation(root, operation)
            profile = self.lifecycle.get(root)
            if profile['state'] == 'publishing':
                self.lifecycle.transition(root, 'publish_interrupted', expected_version=profile['version'],
                    reason_code='PUBLICATION_REQUIRES_FILE_RECONCILIATION', now_ms=self.now())
            raise
        finally:
            self._gate.release()
