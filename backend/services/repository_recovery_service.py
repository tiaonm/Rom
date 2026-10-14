"""Explicit recovery facts and conservative settlement; never replays I/O."""
import ctypes
import json
import os
from pathlib import Path
import time
import psutil

from sqlalchemy import insert, select, update
from domain.repository_snapshot import digest, encoded
from domain.task_kernel import utc_now
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_kernel_schema import repository_budget_accounts as accounts, repository_task_projections as profiles, task_payloads
from runtime.appcontainer_backend import checked_tree
from services.repository_review_service import reconstruct_candidate


class RepositoryRecoveryService:
    def __init__(self, budget, intake, workspace, *, task_id=None):
        self.budget, self.intake, self.workspace = budget.for_task(task_id) if task_id else budget, intake, Path(workspace).resolve()
        self.lifecycle = RepositoryLifecycleStore(self.budget)

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def _runner_facts(self, root):
        prepared = {}
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if row.event.event_type != 'agent.runner.prepared':
                continue
            payload = self.budget.store.read_payload(row.event.payload_ref)
            if payload.content is None or digest(payload.content) != payload.payload_hash:
                raise ValueError('RUNNER_JOURNAL_UNAVAILABLE')
            facts = json.loads(payload.content)['details']
            if facts.get('task_id', self.budget.account_for_task(root)) != root: continue
            job = Path(facts['directory']).resolve()
            if job.parent != self.workspace / root or job.name != facts['run_id'] or len(job.name) != 32:
                raise ValueError('RUNNER_JOURNAL_PATH_INVALID')
            observed = {'run_id': job.name, 'request_id': facts['request_id'], 'cleanup_verified': False,
                'profile_deleted': False, 'tests_accepted': False, 'automatic_replay': False}
            # Only the pinned host helper can create control receipts. The guest
            # has no write access there. Missing receipts never prove tests passed.
            try:
                live = []
                for process in psutil.process_iter(['pid', 'name', 'cmdline']):
                    try:
                        if process.info['name'] == 'XingShu.AppContainerRunner.exe' and str(job) in (process.info['cmdline'] or []):
                            live.append(process.info['pid'])
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                observed['live_helper_pids'] = live
                tree = checked_tree(job, max_files=128, max_bytes=4194304) if job.exists() else []
                identity_file = job / 'control/native-identity.json'
                final_file = job / 'control/native-final.json'
                if live:
                    observed['reason'] = 'HOST_HELPER_STILL_RUNNING'
                elif not identity_file.exists():
                    # Identity is flushed before profile/process creation. Absence
                    # is not a successful run; it only closes local cleanup.
                    observed.update(cleanup_verified=True, profile_deleted=True, reason='NO_NATIVE_IDENTITY_NO_LIVE_HELPER')
                elif final_file.exists():
                    identity, final = json.loads(identity_file.read_bytes()), json.loads(final_file.read_bytes())
                    profile = identity['profile']
                    if not profile.startswith('XingShu.Run.') or len(profile) != 44:
                        raise ValueError('RUNNER_PROFILE_ID_INVALID')
                    deleted = self._profile_absent(profile)
                    observed.update(cleanup_verified=final.get('cleanup_verified') is True and deleted,
                        profile_deleted=deleted, reason='NATIVE_CLEANUP_RECEIPT_RECHECKED',
                        receipt_sha256=digest(final_file.read_bytes()), artifacts=tree)
                else:
                    observed['reason'] = 'NATIVE_CLEANUP_NOT_PROVEN'
            except (OSError, ValueError) as exc:
                observed['reason'] = 'RUNNER_ARTIFACTS_NOT_VERIFIABLE'
            prepared[facts['request_id']] = observed
        return prepared

    @staticmethod
    def _profile_absent(profile):
        if os.name != 'nt':
            return False
        import winreg
        dll = ctypes.WinDLL('userenv')
        sid = ctypes.c_void_p()
        dll.DeriveAppContainerSidFromAppContainerName.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
        dll.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
        if dll.DeriveAppContainerSidFromAppContainerName(profile, ctypes.byref(sid)) < 0:
            return False
        text = ctypes.c_wchar_p()
        advapi, kernel = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
        advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
        advapi.FreeSid.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        try:
            if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                return False
            key = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Mappings' + '\\' + text.value
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key):
                    return False
            except FileNotFoundError:
                return True
        finally:
            if text: kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
            advapi.FreeSid(sid)

    def inspect(self, root):
        intake_complete = True
        try: self.intake.load(root)
        except ValueError as exc:
            if str(exc) != 'PROJECT_INTAKE_NOT_COMPLETE': raise
            intake_complete = False
        view = self.budget.recovery_view(root, now_ms=self.now())
        runners = self._runner_facts(root)
        workers = self._worker_facts(root)
        projection_complete = intake_complete
        try: profile = self.lifecycle.get(root)
        except ValueError:
            profile = {'task_id': root, 'state': 'needs_verification', 'intake_complete': intake_complete}
            projection_complete = False
        value = {'task_id': root, 'profile': profile, 'intake_complete': intake_complete, 'budget': view,
            'runners': list(runners.values()), 'automatic_replay': False,
            'model_workers': workers,
            'cleanup_verified': all(f['cleanup_verified'] and f['profile_deleted'] for f in runners.values())
                and all(f['cleanup_verified'] for f in workers),
            'unknown_fee_meaning': 'possibly_issued_requests_are_not_refundable',
            'resume_authorized': False}
        value['orphan_receipts'] = []
        unknown = {op['request_id'] for op in view['operations'] if op['state'] in ('unknown', 'abandoned')
            or not projection_complete and op['state']=='settled'}
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if row.event.event_type != 'agent.operation.receipt_prepared': continue
            payload = self.budget.store.read_payload(row.event.payload_ref)
            if not payload.content or digest(payload.content) != payload.payload_hash:
                raise ValueError('ORPHAN_RECEIPT_UNAVAILABLE')
            details = json.loads(payload.content)['details']
            if details.get('task_id', self.budget.account_for_task(root)) != root: continue
            if details['request_id'] in unknown:
                value['orphan_receipts'].append({'request_id': details['request_id'], 'kind': details['result']['kind'],
                    'receipt_sha256': payload.payload_hash, 'candidate_adoption_available': details['result']['kind'] == 'repo.patch'
                    and details['result'].get('output', {}).get('status') == 'succeeded' and not details['result'].get('late_discarded'),
                    'intake_adoption_available': not projection_complete and details['result']['kind']=='host.intake'
                        and not details['result'].get('late_discarded'),
                    'catalog': details['result']['output'].get('catalog'),
                    'edits': [{'file_id': edit['file_id'], 'diff': edit['diff']} for edit in
                        details['result'].get('private_evidence', {}).get('edits', [])]})
        stable = {**value, 'budget': {k: view[k] for k in ('root_account_id', 'epoch', 'blocked_reason',
            'deadline_ms', 'currency', 'operations')}}
        return {**value, 'recovery_sha256': digest(encoded(stable))}

    def _worker_facts(self, root):
        from runtime.repository_process_identity import process_fact
        prepared = {}
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if not row.event.event_type.startswith('agent.model_worker.'):
                continue
            payload = self.budget.store.read_payload(row.event.payload_ref)
            if not payload.content or digest(payload.content) != payload.payload_hash:
                raise ValueError('MODEL_WORKER_JOURNAL_UNAVAILABLE')
            value = json.loads(payload.content)['details']
            if value.get('task_id', self.budget.account_for_task(root)) != root: continue
            entry = prepared.setdefault(value['request_id'], {'request_id': value['request_id']})
            if row.event.event_type.endswith('.prepared'): entry['worker_path'] = value['worker_path']
            if row.event.event_type.endswith('.spawned'): entry['identity'] = value
        expected_worker = str(Path(__file__).resolve().parents[1] / 'runtime/repository_model_worker.py')
        for entry in prepared.values():
            if entry['worker_path'] != expected_worker:
                raise ValueError('MODEL_WORKER_JOURNAL_PATH_INVALID')
            entry['live_processes'], entry['cleanup_verified'] = [], True
            for process in psutil.process_iter(['pid', 'cmdline']):
                try:
                    argv = process.info['cmdline'] or []
                    if expected_worker in argv and '--operation-id' in argv and entry['request_id'] in argv:
                        fact = process_fact(process.info['pid'], expected=entry.get('identity'))
                        if not fact['exited']:
                            entry['live_processes'].append(fact); entry['cleanup_verified'] = False
                except psutil.NoSuchProcess:
                    continue
                except psutil.AccessDenied:
                    # Known identity gets its own same-handle query below. An
                    # inaccessible unidentified process cannot be used as proof.
                    if entry.get('identity', {}).get('pid') == process.info['pid']:
                        entry['cleanup_verified'] = False
            if 'identity' in entry:
                fact = process_fact(entry['identity']['pid'], expected=entry['identity'])
                if not fact['exited'] and not entry['live_processes']:
                    entry['live_processes'].append(fact); entry['cleanup_verified'] = False
        return list(prepared.values())

    def settle_unknown(self, root, *, recovery_sha256, confirmed, user_action_id, issuer):
        if confirmed is not True:
            raise ValueError('EXPLICIT_UNKNOWN_SETTLEMENT_REQUIRED')
        body = {'recovery_sha256': recovery_sha256, 'issuer': issuer}
        with self.budget.store.engine.connect() as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'reconcile', body)
        if replay is not None:
            return replay
        view = self.inspect(root)
        if view['recovery_sha256'] != recovery_sha256:
            raise ValueError('RECOVERY_FACTS_CHANGED')
        if any(not r['cleanup_verified'] for r in view['runners']):
            raise ValueError('RUNNER_CLEANUP_REQUIRES_REVIEW')
        from runtime.repository_process_identity import process_fact
        for worker in view['model_workers']:
            for identity in worker['live_processes']:
                with self.budget._transaction(root, self.now()) as connection:
                    self.budget._record(connection, root, 'agent.recovery.model_cleanup_started', {
                        'request_id': worker['request_id'], 'identity': identity, 'issuer': issuer, 'user_action_id': user_action_id})
                cleaned = process_fact(identity['pid'], expected=identity, terminate=True)
                if not cleaned['exited']:
                    raise ValueError('MODEL_WORKER_CLEANUP_REQUIRES_REVIEW')
        if not all(w['cleanup_verified'] for w in self._worker_facts(root)):
            raise ValueError('MODEL_WORKER_CLEANUP_REQUIRES_REVIEW')
        unknown = [op for op in view['budget']['operations'] if op['state'] == 'unknown']
        for operation in unknown:
            self.budget.abandon_unknown(root, operation['request_id'], user_action_id=user_action_id + '-accounting',
                issuer=issuer, now_ms=self.now())
        result = {'task_id': root, 'cleanup_verified': True, 'charged_full_reservation': bool(unknown),
            'actual_unknown': bool(unknown), 'adopted_unknown_results': False, 'resume_authorized': False}
        with self.budget._transaction(root, self.now()) as connection:
            self.budget._record(connection, root, 'agent.recovery.cleanup_verified', {
                'user_action_id': user_action_id, 'issuer': issuer, 'observed_at_ms': self.now(),
                'runners': view['runners'], 'evidence_refs': [], **result})
            self.budget.record_command(connection, root, user_action_id, 'reconcile', body, result, self.now())
        return result

    def adopt_patch(self, root, *, request_id, receipt_sha256, confirmed, user_action_id, issuer):
        if confirmed is not True:
            raise ValueError('EXPLICIT_ORPHAN_CANDIDATE_ADOPTION_REQUIRED')
        body = {'request_id': request_id, 'receipt_sha256': receipt_sha256, 'issuer': issuer}
        with self.budget.store.engine.connect() as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'adopt_patch', body)
        if replay is not None: return replay
        view = self.inspect(root)
        if not view['cleanup_verified']: raise ValueError('ORPHAN_EXECUTION_CLEANUP_NOT_PROVEN')
        receipt = None
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if row.event.event_type == 'agent.operation.receipt_prepared':
                payload = self.budget.store.read_payload(row.event.payload_ref)
                if payload.payload_hash == receipt_sha256 and payload.content and digest(payload.content) == receipt_sha256:
                    details = json.loads(payload.content)['details']
                    if details['request_id'] == request_id: receipt = details
        if receipt is None: raise ValueError('ORPHAN_RECEIPT_NOT_FOUND')
        original, current, source, _, _ = reconstruct_candidate(self.budget, self.intake, root, require_tests=False)
        result = receipt['result']
        if result['kind'] != 'repo.patch' or result.get('late_discarded') or result['output'].get('status') != 'succeeded':
            raise ValueError('ORPHAN_CANDIDATE_NOT_ADOPTABLE')
        private = result['private_evidence']
        candidate, _ = current.patch(private['checkpoint_id'], [{'file_id': e['file_id'],
            'base_sha256': e['base_sha256'], 'content': e['proposed_content']} for e in private['edits']])
        if candidate.checkpoint_id != result['output']['checkpoint_id']:
            raise ValueError('ORPHAN_CANDIDATE_HASH_INVALID')
        with self.budget.store.engine.connect() as connection:
            operation = self.budget._operation(connection, root, request_id)
            operation_binding = json.loads(operation['binding_json'])
            if (operation['state'] not in ('unknown', 'abandoned') or operation_binding['checkpoint_id'] != current.checkpoint_id
                    or operation_binding.get('task_id', self.budget.account_for_task(root)) != root):
                raise ValueError('ORPHAN_OPERATION_NOT_ADOPTABLE')
        if operation['state'] == 'unknown':
            self.budget.abandon_unknown(root, request_id, user_action_id=user_action_id + '-charge', issuer=issuer, now_ms=self.now())
        result = {**result, 'manual_adopted': True, 'adopted_at_ms': self.now(), 'usage_unknown_conservatively_charged': True}
        ref = 'result:' + digest(encoded({'root': self.budget.account_for_task(root), 'request': request_id}))[:56]
        with self.budget._transaction(root, self.now()) as connection:
            profile = self.lifecycle._profile(connection, root)
            if profile['cancel_requested'] or profile['checkpoint_id'] != current.checkpoint_id or profile['state'] != 'needs_verification':
                raise ValueError('ORPHAN_PROFILE_NOT_ADOPTABLE')
            connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=self.budget.account_for_task(root), content=encoded(result),
                payload_hash=digest(encoded(result)), status='available', sensitivity='private', created_at=utc_now()))
            connection.execute(update(profiles).where(profiles.c.task_id == root).values(checkpoint_id=candidate.checkpoint_id,
                version=profiles.c.version+1, updated_at_ms=self.now()))
            self.budget._record(connection, root, 'agent.recovery.patch_adopted', {**body,
                'checkpoint_id': candidate.checkpoint_id, 'parent_checkpoint_id': current.checkpoint_id,
                'user_action_id': user_action_id, 'evidence_refs': [ref], 'verified_at_ms': self.now(),
                'historical_completion_not_claimed': True, 'execution_authorized': False})
            self.lifecycle.transition(root, 'needs_authorization', expected_version=profile['version']+1,
                now_ms=self.now(), _connection=connection)
            outcome = {'task_id': root, 'status': 'needs_authorization', 'checkpoint_id': candidate.checkpoint_id,
                'resume_authorized': False, 'actual_unknown': True}
            self.budget.record_command(connection, root, user_action_id, 'adopt_patch', body, outcome, self.now())
        return outcome

    def adopt_review(self, root, *, confirmed, user_action_id, issuer):
        if confirmed is not True:
            raise ValueError('EXPLICIT_CANDIDATE_ADOPTION_REQUIRED')
        view = self.inspect(root)
        if not view['cleanup_verified'] or any(op['state'] in ('unknown', 'reserved', 'dispatched') for op in view['budget']['operations']):
            raise ValueError('RECOVERY_HAS_UNRECONCILED_EXECUTION')
        original, candidate, source, _, proof_ref = reconstruct_candidate(self.budget, self.intake, root)
        body = {'checkpoint_id': candidate.checkpoint_id, 'issuer': issuer}
        with self.budget.store.engine.connect() as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'adopt_review', body)
        if replay is not None: return replay
        profile = self.lifecycle.get(root)
        if profile['state'] == 'publish_interrupted':
            from services.repository_publication_service import RepositoryPublicationService
            publisher = RepositoryPublicationService(self.budget, self.intake, task_id=root)
            publication = publisher.latest(root)
            if not any(t == 'agent.publication.restored' for t, _ in publisher._facts(root, publication['publication_id'])):
                raise ValueError('INTERRUPTED_PUBLICATION_REQUIRES_VERIFIED_RESTORE')
        with self.budget._transaction(root, self.now()) as connection:
            account = self.budget._account(connection, root)
            if (profile['cancel_requested'] or profile['state'] not in ('needs_authorization', 'needs_verification', 'publish_interrupted')
                    or account['blocked_reason'] not in (None, 'recovery_requires_authorization')):
                raise ValueError('CANDIDATE_RECOVERY_NOT_ALLOWED')
            epoch = account['epoch'] + 1
            connection.execute(update(accounts).where(accounts.c.root_task_id == self.budget.account_for_task(root)).values(
                blocked_reason=None, epoch=epoch))
            self.budget._record(connection, root, 'agent.recovery.source_check_authorized', {**body,
                'user_action_id': user_action_id, 'execution_authorized': False})
        operation = 'recovery-source:' + digest(encoded({'task': root, 'action': user_action_id}))[:40]
        self.budget.reserve(root, operation, {'source_read_bytes': sum(len(s.encode()) for s in source['original'].values()),
            'tool_time_ms': 30000, 'evidence_bytes': 131072}, binding={'grant_id': operation, 'grant_version': 1,
            'round_id': None, 'checkpoint_id': candidate.checkpoint_id, 'resource_manifest_sha256': original.manifest_sha256,
            'parameter_hash': digest(encoded(body))}, timeout_ms=30000, epoch=epoch, now_ms=self.now())
        self.budget.mark_dispatched(root, operation, epoch=epoch, now_ms=self.now())
        try:
            with self.intake.guard_source(source) as meter: pass
            from domain.repository_budget import vector
            self.budget.complete_operation(root, operation, result={'request_id': operation, 'kind': 'host.verify_source',
                'output': meter, 'private_evidence': {}, 'late_discarded': False}, actual=vector({
                    'source_read_bytes': meter['source_read_bytes'], 'tool_time_ms': meter['tool_time_ms'],
                    'evidence_bytes': 16384}), now_ms=self.now())
        except BaseException:
            self.budget.resolve(root, operation, state='unknown', now_ms=self.now())
            raise
        with self.budget._transaction(root, self.now()) as connection:
            replay = self.budget.replay_command(connection, root, user_action_id, 'adopt_review', body)
            if replay is not None:
                return replay
            profile = self.lifecycle._profile(connection, root)
            account = self.budget._account(connection, root)
            if profile['cancel_requested'] or profile['state'] not in ('needs_authorization', 'needs_verification', 'publish_interrupted') or account['blocked_reason'] not in (None, 'recovery_requires_authorization'):
                raise ValueError('CANDIDATE_RECOVERY_NOT_ALLOWED')
            # Adoption restores only a reviewable checkpoint. All execution
            # grants/nonces remain fenced by a fresh epoch; no Worker is launched.
            connection.execute(update(accounts).where(accounts.c.root_task_id == self.budget.account_for_task(root)).values(
                blocked_reason=None, epoch=accounts.c.epoch + 1))
            self.budget._record(connection, root, 'agent.recovery.candidate_adopted', {'user_action_id': user_action_id,
                'issuer': issuer, 'checkpoint_id': candidate.checkpoint_id, 'source_verified': True,
                'execution_authorized': False, 'evidence_refs': [proof_ref]})
            self.lifecycle.transition(root, 'awaiting_review', expected_version=profile['version'],
                evidence_ref=proof_ref, now_ms=self.now(), _connection=connection)
            result = {'task_id': root, 'status': 'awaiting_review', 'checkpoint_id': candidate.checkpoint_id,
                'published': False, 'resume_authorized': False}
            self.budget.record_command(connection, root, user_action_id, 'adopt_review', body, result, self.now())
            return result
