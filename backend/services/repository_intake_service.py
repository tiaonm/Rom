"""Local project metadata and consented snapshots. No cloud/model/execution calls."""
from dataclasses import asdict
from contextlib import ExitStack, contextmanager
import json
import time

from sqlalchemy import insert, select

from domain.credential_redaction import redact_common_credentials
from domain.execution_manifest import protected_test
from domain.repository_budget import vector
from domain.repository_snapshot import RepositorySnapshot, digest, encoded
from domain.sandbox import relative_file
from domain.task_kernel import Task, new_uuid7, utc_now
from infrastructure.repository_budget_store import RepositoryBudgetStore
from infrastructure.repository_lifecycle_store import RepositoryLifecycleStore
from infrastructure.task_kernel_schema import repository_intakes, task_payloads
from runtime.repository_windows_files import WindowsRepositoryFiles, FileIdentity, RepositoryPathError
from services.repository_invocations import SourceConflict


class RepositoryIntakeService:
    def __init__(self, store, *, internal_roots):
        self.store, self.internal_roots = store, tuple(internal_roots)
        self.budget = RepositoryBudgetStore(store)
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
        # No unlisted source may silently affect the frozen execution closure.
        # Users can select a smaller project root instead of weakening this gate.
        if any(row['name'].endswith('.py') and not row['directory'] and not row['excluded']
               and row['name'] not in x for row in inventory):
            raise ValueError('UNCONFIRMED_PYTHON_EXECUTION_CLOSURE')
        body = {'root_path': files.root, 'R': sorted(r), 'W': sorted(w), 'V': sorted(v),
                'X': sorted(x), 'H': sorted(h), 'inventory': inventory,
                'test_template': 'unittest-discover-test-star-py-v1'}
        return files, body

    def preview(self, **selection):
        _, body = self.selection(**selection)
        # Trusted local UI only. No source body is opened by this operation.
        return {**body, 'preview_sha256': digest(encoded(body)), 'source_bytes_read': 0,
                'cloud_disclosure': False, 'execution_enabled': False}

    def intake(self, *, preview_sha256, confirmed, tests_confirmed, user_action_id, issuer, goal, **selection):
        if confirmed is not True or tests_confirmed is not True:
            raise ValueError('INTAKE_AND_INDEPENDENT_TEST_CONFIRMATION_REQUIRED')
        if not isinstance(goal, str) or not goal.strip() or len(goal.encode()) > 16384:
            raise ValueError('PROJECT_GOAL_REQUIRED')
        from infrastructure.repository_budget_store import identifier
        identifier(user_action_id, 64)
        identifier(issuer, 128)
        request_hash = digest(encoded({'selection': selection, 'preview': preview_sha256,
            'goal': goal, 'confirmed': confirmed, 'tests_confirmed': tests_confirmed, 'issuer': issuer}))
        replay = self.store.replay_idempotency('task.create', 'repository-intake:' + user_action_id, request_hash)
        if replay is not None:
            # A crashed/unknown intake is not replayed merely because HTTP retries.
            return self.status(replay.task.task_id)
        files, body = self.selection(**selection)
        if digest(encoded(body)) != preview_sha256:
            raise ValueError('PROJECT_PREVIEW_CHANGED')
        root, now = new_uuid7(), self.now()
        created = self.store.create_task(Task(task_id=root, goal_payload_ref='goal:' + root), goal.encode(),
            actor_type='user', actor_id=issuer, correlation_id=root,
            idempotency_key='repository-intake:' + user_action_id, request_hash=request_hash)
        if created.replayed:
            return self.status(created.task.task_id)
        self.budget.open_account(root, vector({'source_read_bytes': 2097152,
            'evidence_bytes': 16777216, 'tool_time_ms': 600000, 'elapsed_ms': 1800000}),
            currency='USD', now_ms=now)
        operation = 'intake-' + new_uuid7()
        binding = {'grant_id': 'intake:' + root, 'grant_version': 1,
            'resource_manifest_sha256': preview_sha256, 'checkpoint_id': preview_sha256,
            'round_id': None, 'parameter_hash': request_hash}
        self.budget.reserve(root, operation, {'source_read_bytes': 1048576,
            'tool_time_ms': 30000, 'evidence_bytes': 8388608}, binding=binding,
            timeout_ms=30000, epoch=1, now_ms=self.now())
        with self.budget._transaction(root, self.now()) as connection:
            self.budget._record(connection, root, 'agent.intake.confirmed', {
                'user_action_id': user_action_id, 'preview_sha256': preview_sha256,
                'test_source': 'user_confirmed_existing_tests', 'issuer': issuer})
        self.budget.mark_dispatched(root, operation, epoch=1, now_ms=self.now())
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
                'evidence_bytes': len(encoded(result)) + 8192})
            if actual['tool_time_ms'] > 30000:
                raise ValueError('INTAKE_TIMEOUT')
            receipt = self.budget.complete_operation(root, operation, result=result, actual=actual, now_ms=self.now())
            # A crash between receipt and projection leaves a recoverable receipt;
            # it cannot cause another scan or confer execution permission.
            with self.budget._transaction(root, self.now()) as connection:
                connection.execute(insert(repository_intakes).values(root_task_id=root,
                    payload_ref=receipt['payload_ref'], manifest_sha256=snapshot.manifest_sha256,
                    acceptance_sha256=acceptance, completed_at_ms=self.now()))
            self.lifecycle.attach(root, snapshot.checkpoint_id, now_ms=self.now())
            profile = self.lifecycle.get(root)
            self.lifecycle.transition(root, 'awaiting_scope', expected_version=profile['version'], now_ms=self.now())
            return self.status(root)
        except BaseException:
            with self.store.engine.connect() as connection:
                state = self.budget._operation(connection, root, operation)['state']
            if state == 'dispatched':
                self.budget.resolve(root, operation, state='unknown', now_ms=self.now())
            raise

    def load(self, root):
        with self.store.engine.connect() as connection:
            row = connection.execute(select(repository_intakes).where(repository_intakes.c.root_task_id == root)).mappings().one_or_none()
            if row is None:
                raise ValueError('PROJECT_INTAKE_NOT_COMPLETE')
            payload = self.store.read_payload(row['payload_ref'])
            if payload.task_id != root or payload.status != 'available' or payload.content is None:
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
                'catalog': snapshot.catalog(), 'acceptance_sha256': row['acceptance_sha256'],
                'monitor_names': source['H'], 'execution_enabled': False,
                'cloud_disclosure': False, 'original_write_back': False}
        return {'task_id': root, 'status': 'needs_verification', 'execution_enabled': False,
                'reason': 'INTAKE_REQUIRES_RECONCILIATION'}
