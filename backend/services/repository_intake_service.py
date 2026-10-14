"""Local project metadata and consented snapshots. No cloud/model/execution calls."""
from dataclasses import asdict
from contextlib import ExitStack, contextmanager
import json
import time
import secrets

from sqlalchemy import insert, select

from domain.credential_redaction import redact_common_credentials
from domain.execution_manifest import protected_test
from domain.repository_budget import vector, increased_limits
from domain.repository_snapshot import RepositorySnapshot, digest, encoded
from domain.sandbox import relative_file
from domain.task_kernel import Task, new_uuid7, utc_now
from infrastructure.repository_budget_store import RepositoryBudgetStore
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_kernel_schema import repository_intakes, task_payloads, repository_control_commands as commands
from runtime.repository_windows_files import WindowsRepositoryFiles, FileIdentity, RepositoryPathError
from services.repository_invocations import SourceConflict


class RepositoryIntakeService:
    def __init__(self, store, *, internal_roots):
        self.store, self.internal_roots = store, tuple(internal_roots)
        self.budget = RepositoryBudgetStore(store, clock=lambda: self.now())
        self.lifecycle = RepositoryLifecycleStore(self.budget)

    @staticmethod
    def now():
        return int(time.time() * 1000)

    def selection(self, *, root_path, readable, writable, protected, executable, monitored):
        groups = [readable, writable, protected, executable, monitored]
        if any(not isinstance(g, list) or not g or len(g) > 128
               or any(not isinstance(name, str) for name in g) or len(set(g)) != len(g) for g in groups):
            raise ValueError('EXPLICIT_FILE_LISTS_REQUIRED')
        for group in groups:
            for name in group:
                relative_file(name)
        r, w, v, x, h = map(set, groups)
        if (not w <= r <= h or not v <= r or w & v or not w | v <= x <= r
                or len(w) > 4 or len(x) > 32
                or any(not name.endswith('.py') for name in x)
                or any(protected_test(name) for name in w)
                or not any(name.rsplit('/', 1)[-1].startswith('test_') for name in v)):
            raise ValueError('INVALID_PROJECT_SCOPE')
        files = WindowsRepositoryFiles(root_path, sorted(h), internal_roots=self.internal_roots,
                                       write_names=sorted(w))
        inventory = files.inventory()
        by_name = {row['name']: row for row in inventory}
        if any(name not in by_name or by_name[name]['directory'] or by_name[name]['excluded'] for name in h):
            raise ValueError('SELECTED_RESOURCE_UNAVAILABLE')
        if sum(by_name[name]['size'] for name in h) > 512 * 1024:
            raise ValueError('INTAKE_SIZE_LIMIT')
        # X is the confirmed execution closure, not every Python file in the
        # original directory. The isolated Runner materializes exactly X;
        # R\\X and unselected files are never mounted into its work tree.
        # W/V are already required to be within X above. Expanding X requires
        # a new intake and grant; a missing dependency fails the frozen tests.
        body = {'root_path': files.root, 'R': sorted(r), 'W': sorted(w), 'V': sorted(v),
                'X': sorted(x), 'H': sorted(h), 'inventory': inventory,
                'test_template': 'unittest-discover-test-star-py-v1'}
        return files, body

    def preview(self, **selection):
        _, body = self.selection(**selection)
        # Trusted local UI only. No source body is opened by this operation.
        return {**body, 'preview_sha256': digest(encoded(body)), 'source_bytes_read': 0,
                'cloud_disclosure': False, 'execution_enabled': False}

    def prepare(self, *, goal, user_action_id, issuer, parent_task_id=None, **selection):
        """Metadata-only approval identity. No file body, grant, worker or model."""
        if not isinstance(goal, str) or not goal.strip() or len(goal.encode()) > 16384:
            raise ValueError('PROJECT_GOAL_REQUIRED')
        if parent_task_id is not None: self.load(parent_task_id)
        preview = self.preview(**selection)
        body = {'selection': selection, 'preview_sha256': preview['preview_sha256'], 'goal': goal,
            'issuer': issuer, 'parent_task_id': parent_task_id}
        request_hash = digest(encoded(body))
        replay = self.store.replay_idempotency('task.create', 'repository-prepare:' + user_action_id, request_hash)
        if replay is not None: return self.pending_preview(replay.task.task_id, issuer=issuer)
        root = new_uuid7(); now = self.now()
        created = self.store.create_task(Task(task_id=root, goal_payload_ref='goal:' + root), goal.encode(),
            actor_type='user', actor_id=issuer, correlation_id=root, idempotency_key='repository-prepare:' + user_action_id,
            request_hash=request_hash)
        if created.replayed: return self.pending_preview(created.task.task_id, issuer=issuer)
        if parent_task_id is None:
            self.budget.open_account(root, vector({'source_read_bytes': 2097152, 'evidence_bytes': 16777216,
                'tool_time_ms': 600000, 'elapsed_ms': 1800000}), currency='USD', now_ms=now)
        else:
            self.budget.link_task(self.budget.account_for_task(parent_task_id), root,
                user_action_id=user_action_id+'-link', issuer=issuer, now_ms=now)
        budget = self.budget.for_task(root)
        with budget._transaction(root, self.now()) as connection:
            budget.record_command(connection, root, user_action_id, 'prepare_intake', {**body, 'task_id': root},
                {'task_id': root, 'preview_sha256': preview['preview_sha256']}, self.now())
        return {**preview, 'task_id': root, 'prepared_task_id': root, 'goal': goal,
            'parent_task_id': parent_task_id, 'approval_kind': 'intake'}

    def pending_preview(self, root, *, issuer):
        account_root = self.budget.account_for_task(root)
        with self.store.engine.connect() as connection:
            rows = connection.execute(select(commands.c.payload_ref).where(commands.c.root_task_id == account_root,
                commands.c.kind == 'prepare_intake')).scalars().all()
        for ref in rows:
            payload = self.store.read_payload(ref)
            if not payload.content or digest(payload.content) != payload.payload_hash:
                raise ValueError('INTAKE_PREPARATION_UNAVAILABLE')
            body = json.loads(payload.content)['details']['command']
            if body['task_id'] != root: continue
            if body['issuer'] != issuer: raise ValueError('INTAKE_OWNER_MISMATCH')
            preview = self.preview(**body['selection'])
            if preview['preview_sha256'] != body['preview_sha256']: raise ValueError('PROJECT_PREVIEW_CHANGED')
            return {**preview, 'task_id': root, 'prepared_task_id': root, 'goal': body['goal'],
                'parent_task_id': body['parent_task_id'], 'approval_kind': 'intake'}
        raise ValueError('INTAKE_PREPARATION_NOT_FOUND')

    def intake(self, *, preview_sha256, confirmed, tests_confirmed, user_action_id, issuer, goal,
               parent_task_id=None, budget_increment=None, prepared_task_id=None, **selection):
        if confirmed is not True or tests_confirmed is not True:
            raise ValueError('INTAKE_AND_INDEPENDENT_TEST_CONFIRMATION_REQUIRED')
        if not isinstance(goal, str) or not goal.strip() or len(goal.encode()) > 16384:
            raise ValueError('PROJECT_GOAL_REQUIRED')
        from infrastructure.repository_budget_store import identifier
        identifier(user_action_id, 64)
        identifier(issuer, 128)
        request_body = {'selection': selection, 'preview': preview_sha256,
            'goal': goal, 'confirmed': confirmed, 'tests_confirmed': tests_confirmed, 'issuer': issuer}
        if parent_task_id is not None:
            self.load(parent_task_id)
            request_body.update(parent_task_id=parent_task_id, budget_increment=vector(budget_increment or {}))
        elif budget_increment:
            raise ValueError('BUDGET_INCREMENT_REQUIRES_LINKED_INTAKE')
        increment = vector(budget_increment or {})
        if any(increment[d] for d in ('model_requests','rounds','tool_calls','context_bytes','model_output_bytes','tool_output_bytes','test_time_ms','cost_microunits')):
            raise ValueError('INTAKE_MAY_ONLY_EXTEND_EXPLICIT_LOCAL_READ_BUDGET')
        if prepared_task_id is not None:
            request_body['prepared_task_id'] = prepared_task_id
        request_hash = digest(encoded(request_body))
        replay = self.store.replay_idempotency('task.create', 'repository-intake:' + user_action_id, request_hash)
        if replay is not None:
            # A crashed/unknown intake is not replayed merely because HTTP retries.
            return self.status(replay.task.task_id)
        files, body = self.selection(**selection)
        if digest(encoded(body)) != preview_sha256:
            raise ValueError('PROJECT_PREVIEW_CHANGED')
        root, now = prepared_task_id or new_uuid7(), self.now()
        if prepared_task_id is not None:
            budget = self.budget.for_task(root)
            with self.store.engine.connect() as connection:
                replay = budget.replay_command(connection, root, user_action_id, 'execute_intake', request_body)
            if replay is not None: return self.status(root)
            pending = self.pending_preview(root, issuer=issuer)
            if (pending['preview_sha256'] != preview_sha256 or pending['goal'] != goal
                    or pending['parent_task_id'] != parent_task_id or self.store.get_task(root).status.value != 'created'):
                raise ValueError('INTAKE_PREPARATION_CHANGED')
            from sqlalchemy import update
            from infrastructure.task_kernel_schema import repository_budget_accounts as accounts
            with budget._transaction(root, self.now()) as connection:
                account = budget._account(connection, root)
                if account['blocked_reason'] not in (None, 'recovery_requires_authorization'):
                    raise ValueError('INTAKE_PREPARATION_REQUIRES_RECONCILIATION')
                connection.execute(update(accounts).where(accounts.c.root_task_id == budget.root_id).values(blocked_reason=None))
                budget.record_command(connection, root, user_action_id, 'execute_intake', request_body,
                    {'task_id': root, 'automatic_replay': False}, self.now())
        else:
            created = self.store.create_task(Task(task_id=root, goal_payload_ref='goal:' + root), goal.encode(),
                actor_type='user', actor_id=issuer, correlation_id=root,
                idempotency_key='repository-intake:' + user_action_id, request_hash=request_hash)
            if created.replayed: return self.status(created.task.task_id)
        epoch, grant_id = 1, 'intake:' + root
        if parent_task_id is None:
            if prepared_task_id is None:
                self.budget.open_account(root, vector({'source_read_bytes': 2097152,
                    'evidence_bytes': 16777216, 'tool_time_ms': 600000, 'elapsed_ms': 1800000}), currency='USD', now_ms=now)
            budget = self.budget
            with self.store.engine.connect() as connection: epoch = budget._account(connection, root)['epoch']
        else:
            from infrastructure.repository_authorization_store import RepositoryAuthorizationStore, TOOL_VERSIONS
            account_root = self.budget.account_for_task(parent_task_id)
            if prepared_task_id is None:
                self.budget.link_task(account_root, root, user_action_id=user_action_id + '-link', issuer=issuer, now_ms=now)
            budget = self.budget.for_task(root)
            with self.store.engine.connect() as connection:
                account = dict(budget._account(connection, root))
            # Preparation may have appended a newer clock observation. Never
            # reuse the request's earlier timestamp for the new scope grant.
            now = self.now()
            if any(increment.values()):
                account.update(limits_json=json.dumps(increased_limits(json.loads(account['limits_json']), increment)),
                    deadline_ms=account['deadline_ms'] + increment['elapsed_ms'])
            auth = RepositoryAuthorizationStore(self.budget, secrets.token_bytes(32))
            grant = auth.issue_grant(account_root, {'profile': 'repository-agent-v1', 'resource_manifest_sha256': preview_sha256,
                'tool_versions': TOOL_VERSIONS, 'provider_id': 'host-intake-only', 'model_id': 'no-model-dispatch',
                'endpoint_config_digest': digest(encoded({'mode': 'host-intake-only'})),
                'disclosure_policy': {'mode': 'local', 'allow_external': False,
                    'file_ids': [f'f{i:03}' for i in range(1, len(body['R'])+1)]},
                'acceptance_manifest_sha256': preview_sha256, 'budget_policy_sha256': auth.budget_policy(account),
                'expires_at': min(account['deadline_ms'], now+1800000), 'issuer': issuer, 'user_action_id': user_action_id+'-preparation'},
                now_ms=now, budget_increment=increment if any(increment.values()) else None)
            epoch, grant_id = grant['epoch'], grant['grant_id']
        operation = 'intake-' + new_uuid7()
        binding = {'grant_id': grant_id, 'grant_version': grant['version'] if parent_task_id else 1,
            'resource_manifest_sha256': preview_sha256, 'checkpoint_id': preview_sha256,
            'round_id': None, 'parameter_hash': request_hash}
        budget.reserve(root, operation, {'source_read_bytes': 1048576,
            'tool_time_ms': 30000, 'evidence_bytes': 8388608}, binding=binding,
            timeout_ms=30000, epoch=epoch, now_ms=self.now())
        with budget._transaction(root, self.now()) as connection:
            budget._record(connection, root, 'agent.intake.confirmed', {
                'user_action_id': user_action_id, 'preview_sha256': preview_sha256,
                'test_source': 'user_confirmed_existing_tests', 'issuer': issuer})
        budget.mark_dispatched(root, operation, epoch=epoch, now_ms=self.now())
        started = time.monotonic()
        try:
            raw, identities = {}, {}
            with ExitStack() as stack:
                _, root_identity = stack.enter_context(files.directory())
                handles = {name: stack.enter_context(files.open(name)) for name in body['H']}
                for name in body['H']:
                    if time.monotonic() - started >= 30:
                        raise ValueError('INTAKE_TIMEOUT')
                    handle = handles[name]
                    raw[name] = handle.read(512 * 1024 - sum(map(len, raw.values())))
                    identities[name] = asdict(handle.identity)
                    text = raw[name].decode('utf-8')
                    if '\x00' in text or redact_common_credentials(text) != text:
                        raise ValueError('SENSITIVE_OR_BINARY_SOURCE')
                snapshot = RepositorySnapshot.create({n: raw[n] for n in body['R']},
                    writable=body['W'], protected=body['V'], executable=body['X'],
                    source_digest=preview_sha256)
                source = {**body, 'root_identity': asdict(root_identity), 'identities': identities,
                    'original': {n: data.decode('utf-8') for n, data in raw.items()},
                    'source_hashes': {n: digest(data) for n, data in raw.items()}}
                # Detect content changes during intake, not just metadata changes.
                self.verify_source(source)
            acceptance = digest(encoded({'V': {n: digest(raw[n]) for n in body['V']},
                'X': body['X'], 'test_template': body['test_template'], 'source': 'user_confirmed_existing_tests'}))
            result = {'request_id': operation, 'kind': 'host.intake', 'output': {
                'checkpoint_id': snapshot.checkpoint_id, 'catalog': snapshot.catalog(),
                'acceptance_sha256': acceptance}, 'private_evidence': source, 'late_discarded': False}
            actual = vector({'source_read_bytes': 2 * sum(map(len, raw.values())),
                'tool_time_ms': max(1, int((time.monotonic() - started) * 1000)),
                'evidence_bytes': 2 * len(encoded(result)) + 16384})
            if actual['tool_time_ms'] > 30000:
                raise ValueError('INTAKE_TIMEOUT')
            with budget._transaction(root, self.now()) as connection:
                budget._record(connection, root, 'agent.operation.receipt_prepared', {'request_id': operation,
                    'result': result, 'actual': actual, 'result_sha256': digest(encoded(result))}, binding)
            receipt = budget.complete_operation(root, operation, result=result, actual=actual, now_ms=self.now())
            # A crash between receipt and projection leaves a recoverable receipt;
            # it cannot cause another scan or confer execution permission.
            with budget._transaction(root, self.now()) as connection:
                connection.execute(insert(repository_intakes).values(root_task_id=root,
                    payload_ref=receipt['payload_ref'], manifest_sha256=snapshot.manifest_sha256,
                    acceptance_sha256=acceptance, completed_at_ms=self.now()))
            self.lifecycle.attach(root, snapshot.checkpoint_id, now_ms=self.now())
            profile = self.lifecycle.get(root)
            self.lifecycle.transition(root, 'awaiting_scope', expected_version=profile['version'], now_ms=self.now())
            return self.status(root)
        except BaseException:
            with self.store.engine.connect() as connection:
                state = budget._operation(connection, root, operation)['state']
            if state == 'dispatched':
                budget.resolve(root, operation, state='unknown', now_ms=self.now())
            raise

    def load(self, root):
        with self.store.engine.connect() as connection:
            row = connection.execute(select(repository_intakes).where(repository_intakes.c.root_task_id == root)).mappings().one_or_none()
            if row is None:
                raise ValueError('PROJECT_INTAKE_NOT_COMPLETE')
            payload = self.store.read_payload(row['payload_ref'])
            if payload.task_id != self.budget.account_for_task(root) or payload.status != 'available' or payload.content is None:
                raise ValueError('PROJECT_INTAKE_EVIDENCE_UNAVAILABLE')
            if digest(payload.content) != payload.payload_hash:
                raise ValueError('PROJECT_INTAKE_EVIDENCE_CORRUPT')
            result = json.loads(payload.content)
            source = result['private_evidence']
            snapshot = RepositorySnapshot.create({n: source['original'][n].encode() for n in source['R']},
                writable=source['W'], protected=source['V'], executable=source['X'],
                source_digest=digest(encoded({k: source[k] for k in ('root_path','R','W','V','X','H','inventory','test_template')})))
            if snapshot.manifest_sha256 != row['manifest_sha256']:
                raise ValueError('PROJECT_INTAKE_MANIFEST_MISMATCH')
            acceptance = digest(encoded({'V': {n: digest(source['original'][n].encode()) for n in source['V']},
                'X': source['X'], 'test_template': source['test_template'], 'source': 'user_confirmed_existing_tests'}))
            if acceptance != row['acceptance_sha256'] or snapshot.checkpoint_id != result['output']['checkpoint_id']:
                raise ValueError('PROJECT_INTAKE_MANIFEST_MISMATCH')
            return snapshot, source, dict(row)

    def recover(self, root, *, request_id, receipt_sha256, confirmed, user_action_id, issuer):
        """Manually rebuild a missing intake projection; never repeat source I/O."""
        if confirmed is not True: raise ValueError('EXPLICIT_INTAKE_RECOVERY_REQUIRED')
        budget = self.budget.for_task(root)
        body = {'request_id': request_id, 'receipt_sha256': receipt_sha256, 'issuer': issuer}
        with self.store.engine.connect() as connection:
            replay = budget.replay_command(connection, root, user_action_id, 'recover_intake', body)
            operation = dict(budget._operation(connection, root, request_id))
        if replay is not None: return replay
        if operation['state'] not in ('settled','unknown','abandoned'): raise ValueError('INTAKE_RECOVERY_NOT_READY')
        binding = json.loads(operation['binding_json'])
        if binding.get('task_id', budget.root_id) != root: raise ValueError('INTAKE_RECOVERY_TASK_MISMATCH')
        result = None
        for row in self.store.list_events(budget.root_id):
            if row.event.event_type != 'agent.operation.receipt_prepared': continue
            payload = self.store.read_payload(row.event.payload_ref)
            if payload.payload_hash == receipt_sha256 and payload.content and digest(payload.content) == receipt_sha256:
                details = json.loads(payload.content)['details']
                if details['request_id'] == request_id and details.get('task_id', budget.root_id) == root: result = details['result']
        if result is None or result['kind'] != 'host.intake' or result.get('late_discarded'):
            raise ValueError('INTAKE_RECOVERY_RECEIPT_UNAVAILABLE')
        source = result['private_evidence']
        preview = digest(encoded({k: source[k] for k in ('root_path','R','W','V','X','H','inventory','test_template')}))
        snapshot = RepositorySnapshot.create({n: source['original'][n].encode() for n in source['R']},
            writable=source['W'], protected=source['V'], executable=source['X'], source_digest=preview)
        acceptance = digest(encoded({'V': {n: digest(source['original'][n].encode()) for n in source['V']},
            'X': source['X'], 'test_template': source['test_template'], 'source': 'user_confirmed_existing_tests'}))
        if (binding['resource_manifest_sha256'] != preview or snapshot.checkpoint_id != result['output']['checkpoint_id']
                or acceptance != result['output']['acceptance_sha256'] or
                {n: digest(s.encode()) for n,s in source['original'].items()} != source['source_hashes']):
            raise ValueError('INTAKE_RECOVERY_RECEIPT_INVALID')
        if operation['state'] == 'unknown':
            budget.abandon_unknown(root, request_id, user_action_id=user_action_id+'-charge', issuer=issuer, now_ms=self.now())
        ref = 'result:' + digest(encoded({'root': budget.root_id, 'request': request_id}))[:56]
        with budget._transaction(root, self.now()) as connection:
            payload = connection.execute(select(task_payloads).where(task_payloads.c.payload_ref==ref)).mappings().one_or_none()
            if payload is None:
                result = {**result, 'manual_adopted': True, 'usage_unknown_conservatively_charged': True}
                connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=budget.root_id, content=encoded(result),
                    payload_hash=digest(encoded(result)), status='available', sensitivity='private', created_at=utc_now()))
            elif not payload['content'] or digest(payload['content']) != payload['payload_hash']:
                raise ValueError('INTAKE_RECOVERY_RESULT_UNAVAILABLE')
            if connection.execute(select(repository_intakes).where(repository_intakes.c.root_task_id==root)).first() is None:
                connection.execute(insert(repository_intakes).values(root_task_id=root, payload_ref=ref,
                    manifest_sha256=snapshot.manifest_sha256, acceptance_sha256=acceptance, completed_at_ms=self.now()))
            budget._record(connection, root, 'agent.intake.recovered', {**body, 'user_action_id': user_action_id,
                'checkpoint_id': snapshot.checkpoint_id, 'evidence_refs': [ref], 'source_read_bytes': 0,
                'execution_authorized': False, 'historical_completion_not_claimed': operation['state'] != 'settled'})
        try: profile = self.lifecycle.get(root)
        except ValueError:
            self.lifecycle.attach(root, snapshot.checkpoint_id, now_ms=self.now()); profile = self.lifecycle.get(root)
        if profile['state'] == 'preparing':
            self.lifecycle.transition(root, 'awaiting_scope', expected_version=profile['version'], now_ms=self.now())
        result = self.status(root)
        with budget._transaction(root, self.now()) as connection:
            budget.record_command(connection, root, user_action_id, 'recover_intake', body, result, self.now())
        return result

    def verify_source(self, source):
        with self.guard_source(source):
            pass
        return WindowsRepositoryFiles(source['root_path'], source['H'],
            internal_roots=self.internal_roots, write_names=source['W'])

    @contextmanager
    def guard_source(self, source):
        """Hold every H file and all ancestors across an operation, then recheck metadata."""
        files = WindowsRepositoryFiles(source['root_path'], source['H'],
            internal_roots=self.internal_roots, write_names=source['W'])
        started = time.monotonic()
        with ExitStack() as stack:
            try:
                _, identity = stack.enter_context(files.directory())
                if asdict(identity) != source['root_identity'] or files.inventory() != source['inventory']:
                    raise SourceConflict('SOURCE_CONFLICT')
                handles = {name: stack.enter_context(files.open(name,
                    expected_identity=FileIdentity(**source['identities'][name]))) for name in source['H']}
                read_bytes = 0
                for name in source['H']:
                    raw = handles[name].read(512 * 1024 - read_bytes)
                    read_bytes += len(raw)
                    if digest(raw) != source['source_hashes'][name]:
                        raise SourceConflict('SOURCE_CONFLICT')
                before = max(1, int((time.monotonic() - started) * 1000))
                if before > 30000:
                    raise ValueError('SOURCE_MONITOR_TIMEOUT')
                meter = {'source_read_bytes': read_bytes, 'tool_time_ms': before,
                    'source_sha256': digest(encoded(source['source_hashes'])), 'verified': True}
            except (OSError, RepositoryPathError) as exc:
                raise SourceConflict('SOURCE_CONFLICT') from exc
            # Exceptions from the model or executor are not source conflicts.
            yield meter
            finished = time.monotonic()
            try:
                if files.inventory() != source['inventory']:
                    raise SourceConflict('SOURCE_CONFLICT')
                meter['tool_time_ms'] += max(1, int((time.monotonic() - finished) * 1000))
                if meter['tool_time_ms'] > 30000:
                    raise ValueError('SOURCE_MONITOR_TIMEOUT')
            except (OSError, RepositoryPathError) as exc:
                raise SourceConflict('SOURCE_CONFLICT') from exc

    def status(self, root):
        self.store.get_task(root)
        with self.store.engine.connect() as connection:
            ready = connection.execute(select(repository_intakes.c.root_task_id).where(repository_intakes.c.root_task_id == root)).first()
        if ready:
            snapshot, source, row = self.load(root)
            try:
                state = self.lifecycle.get(root)['state']
            except ValueError:
                state = 'needs_verification'
            return {'task_id': root, 'status': state,
                'root_account_id': self.budget.account_for_task(root), 'shared_budget': self.budget.account_for_task(root) != root,
                'catalog': snapshot.catalog(), 'acceptance_sha256': row['acceptance_sha256'],
                'monitor_names': source['H'], 'execution_enabled': False,
                'cloud_disclosure': False, 'original_write_back': False}
        return {'task_id': root, 'status': 'needs_verification', 'execution_enabled': False,
                'reason': 'INTAKE_REQUIRES_RECONCILIATION'}
