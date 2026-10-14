"""Host-only scope/permit transactions. Never accepts authority from model text.

HTTP authentication and resource intake live above this adapter. The adapter binds
their confirmed facts, not a natural-language approval, to durable single-use claims.
"""
import hashlib
import hmac
import json

from sqlalchemy import func, insert, select, update

from domain.repository_budget import BudgetError, MAX_INTEGER, INITIAL_RUNTIME_CAPS, increased_limits, vector
from domain.task_kernel import new_uuid7
from infrastructure.repository_budget_store import RepositoryBudgetStore, canonical, digest, identifier
from infrastructure.task_event_store import IdempotencyConflict
from infrastructure.repository_action_store import find_action, start_action
from infrastructure.task_kernel_schema import (
    repository_budget_accounts as accounts, repository_budget_operations as operations,
    repository_scope_grants as grants, repository_invocation_permits as permits,
    repository_actions as actions, repository_intakes as intakes, repository_task_projections as profiles,
)

TOOL_VERSIONS = {"repo.search": "1", "repo.read": "1", "repo.patch": "2", "tests.run": "1"}
INTERNAL_KINDS = {"model.request", "context.index"}


class AuthorizationError(BudgetError):
    pass


def sha256(value):
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise AuthorizationError("SHA-256 binding required")
    return value


class RepositoryAuthorizationStore:
    def __init__(self, budget: RepositoryBudgetStore, signing_key: bytes):
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise AuthorizationError("host signing key requires at least 256 bits")
        self.budget = budget
        self._key = signing_key
        self._signer_id = hmac.new(signing_key, b"repository-permit-signer-v1", hashlib.sha256).hexdigest()

    @staticmethod
    def budget_policy(account):
        return digest({"limits": json.loads(account["limits_json"]), "currency": account["currency"],
                       "deadline_ms": account["deadline_ms"]})

    def issue_grant(self, root, body, *, now_ms, budget_increment=None, initial_limits=None,
                    initial_preview_sha256=None):
        """Called only after a trusted UI action; changing any bound fact needs a new action."""
        required = {"profile", "resource_manifest_sha256", "tool_versions", "provider_id", "model_id",
                    "endpoint_config_digest", "disclosure_policy", "acceptance_manifest_sha256",
                    "budget_policy_sha256", "expires_at", "issuer", "user_action_id"}
        if not isinstance(body, dict) or set(body) != required or body["profile"] != "repository-agent-v1":
            raise AuthorizationError("invalid scope grant shape")
        if body["tool_versions"] != TOOL_VERSIONS:
            raise AuthorizationError("tool registry cannot be supplied or expanded")
        for field in ("resource_manifest_sha256", "endpoint_config_digest", "acceptance_manifest_sha256", "budget_policy_sha256"):
            sha256(body[field])
        for field in ("provider_id", "model_id", "issuer", "user_action_id"):
            identifier(body[field])
        disclosure = body["disclosure_policy"]
        if (not isinstance(disclosure, dict) or set(disclosure) != {"mode", "allow_external", "file_ids"}
                or disclosure["mode"] not in ("local", "cloud") or type(disclosure["allow_external"]) is not bool
                or disclosure["allow_external"] != (disclosure["mode"] == "cloud")):
            raise AuthorizationError("explicit provider disclosure required")
        ids = disclosure["file_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= 128:
            raise AuthorizationError("bounded disclosure allowlist required")
        for file_id in ids:
            identifier(file_id, 64)
        if len(ids) != len(set(ids)):
            raise AuthorizationError("duplicate disclosure id")
        expires = body["expires_at"]
        if type(expires) is not int or not now_ms < expires <= now_ms + 1800000:
            raise AuthorizationError("scope grant TTL exceeds thirty minutes")
        encoded, body_hash = canonical(body), digest(body)
        renewal = None if budget_increment is None else vector(budget_increment, complete=True)
        initial = None if initial_limits is None else vector(initial_limits, complete=True)
        if initial is not None and (renewal is not None or not initial['elapsed_ms']
                or any(initial[d] > INITIAL_RUNTIME_CAPS[d] for d in initial)):
            raise AuthorizationError('invalid initial runtime limits')
        command = {'grant': body, 'budget_increment': renewal}
        if initial is not None:
            command['initial_limits'] = initial
            if initial_preview_sha256 is not None:
                command['initial_preview_sha256'] = sha256(initial_preview_sha256)
        elif initial_preview_sha256 is not None:
            raise AuthorizationError('initial preview without activation limits')
        activation_started_at_ms = now_ms
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            if not now_ms < expires <= now_ms + 1800000:
                raise AuthorizationError('scope grant TTL exceeds thirty minutes')
            account = self.budget._account(connection, root)
            replay = self.budget.replay_command(connection, root, body['user_action_id'], 'grant', command)
            if replay is not None:
                return {**replay, 'replayed': True}
            previous = connection.execute(select(grants).where(grants.c.root_task_id == root,
                grants.c.user_action_id == body["user_action_id"])).mappings().one_or_none()
            if previous:
                if previous["body_hash"] != body_hash or renewal is not None:
                    raise IdempotencyConflict("approval action reused for a different grant")
                return {"grant_id": previous["grant_id"], "version": previous["version"], "epoch": previous["epoch"], "replayed": True}
            if account["blocked_reason"] not in (None, "recovery_requires_authorization", "grant_revoked"):
                raise AuthorizationError("account needs independent reconciliation")
            if initial is not None:
                intake = connection.execute(select(intakes).where(intakes.c.root_task_id == root)).mappings().one_or_none()
                profile = connection.execute(select(profiles).where(profiles.c.task_id == root)).mappings().one_or_none()
                previous_grant = connection.execute(select(grants.c.grant_id).where(grants.c.root_task_id == root)).first()
                if (not intake or not profile or profile['state'] not in ('awaiting_scope', 'needs_authorization')
                        or previous_grant or intake['manifest_sha256'] != body['resource_manifest_sha256']
                        or intake['acceptance_sha256'] != body['acceptance_manifest_sha256']):
                    raise AuthorizationError('initial runtime activation requires a completed matching intake')
                active = connection.execute(select(operations.c.request_id).where(operations.c.root_task_id == root,
                    operations.c.state.in_(("reserved", "dispatched", "unknown")))).first()
                if active:
                    raise AuthorizationError('initial runtime activation cannot release pending operations')
                spent = self.budget._balances(connection, account, now_ms)
                if any(initial[d] < spent[d]['settled'] for d in initial if d != 'elapsed_ms'):
                    raise AuthorizationError('initial runtime limits cannot refund preparation usage')
                # The caller already bound this deadline in the approved policy.
                # Writer-lock wait consumes time; it must never extend approval.
                deadline = activation_started_at_ms + initial['elapsed_ms']
                if deadline > MAX_INTEGER:
                    raise AuthorizationError('initial runtime deadline overflow')
                connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(
                    limits_json=canonical(initial), started_at_ms=activation_started_at_ms, deadline_ms=deadline))
                self.budget._record(connection, root, 'agent.budget.runtime_activated', {
                    'limits': initial, 'preparation_started_at_ms': account['started_at_ms'],
                    'preparation_elapsed_ms': max(0, now_ms - account['started_at_ms']),
                    'preparation_usage_retained': True, 'deadline_ms': deadline,
                    'user_action_id': body['user_action_id'], 'observed_at': now_ms})
                account = self.budget._account(connection, root)
            if renewal is not None:
                limits = increased_limits(json.loads(account['limits_json']), renewal)
                deadline = account['deadline_ms'] + renewal['elapsed_ms']
                if deadline > MAX_INTEGER:
                    raise AuthorizationError('renewed deadline overflow')
                connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(
                    limits_json=canonical(limits), deadline_ms=deadline))
                self.budget._record(connection, root, 'agent.budget.increased', {
                    'increment': renewal, 'limits': limits, 'deadline_ms': deadline,
                    'user_action_id': body['user_action_id'], 'observed_at': now_ms})
                account = self.budget._account(connection, root)
            if self.budget_policy(account) != body["budget_policy_sha256"] or expires > account["deadline_ms"]:
                raise AuthorizationError("grant does not match persistent budget policy")
            active = connection.execute(select(operations.c.request_id).where(operations.c.root_task_id == root,
                operations.c.state.in_(("reserved", "dispatched", "unknown")))).first()
            if active:
                raise AuthorizationError("resolve in-flight/unknown reservations before a new grant")
            version = (connection.scalar(select(func.max(grants.c.version)).where(grants.c.root_task_id == root)) or 0) + 1
            epoch, grant_id = account["epoch"] + 1, new_uuid7()
            old = connection.execute(select(grants).where(grants.c.root_task_id == root, grants.c.revoked_at_ms.is_(None))).mappings().all()
            for row in old:
                connection.execute(update(grants).where(grants.c.grant_id == row["grant_id"]).values(revoked_at_ms=now_ms))
                self.budget._record(connection, root, "agent.grant.revoked", {
                    "reason_code": "superseded", "grant_id": row["grant_id"], "observed_at": now_ms},
                    {"grant_id": row["grant_id"], "grant_version": row["version"]})
            connection.execute(insert(grants).values(grant_id=grant_id, root_task_id=root, version=version,
                body_json=encoded, body_hash=body_hash, user_action_id=body["user_action_id"],
                issued_at_ms=now_ms, expires_at_ms=expires, epoch=epoch))
            connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(epoch=epoch, blocked_reason=None))
            self.budget._record(connection, root, "agent.grant.issued", {
                "grant": body, "grant_sha256": body_hash, "observed_at": now_ms},
                {**body, "grant_id": grant_id, "grant_version": version})
            result = {"grant_id": grant_id, "version": version, "epoch": epoch, "replayed": False}
            self.budget.record_command(connection, root, body['user_action_id'], 'grant', command, result, now_ms)
            return result

    def _valid_grant(self, connection, root, grant_id, now):
        account = self.budget._account(connection, root)
        row = connection.execute(select(grants).where(grants.c.root_task_id == root, grants.c.grant_id == grant_id)).mappings().one_or_none()
        if row is None or row["revoked_at_ms"] is not None or now >= row["expires_at_ms"]:
            raise AuthorizationError("grant missing, revoked or expired")
        if account["blocked_reason"] or account["epoch"] != row["epoch"]:
            raise AuthorizationError("grant fenced")
        body = json.loads(row["body_json"])
        if digest(body) != row["body_hash"] or self.budget_policy(account) != body["budget_policy_sha256"]:
            raise AuthorizationError("grant or budget binding changed")
        return row, body

    @staticmethod
    def _require_operation_window(grant, operation, now_ms):
        if now_ms + operation['timeout_ms'] > grant['expires_at_ms']:
            raise AuthorizationError('operation cannot finish within scope lifetime')

    @staticmethod
    def _validate_dispatch_facts(body, grant, operation, facts):
        """facts must come from host snapshot/provider/backend registries, never tool output."""
        required = {"resource_manifest_sha256", "checkpoint_id", "provider_id", "model_id",
                    "endpoint_config_digest", "acceptance_manifest_sha256", "backend_identity", "facts_sha256"}
        if not isinstance(facts, dict) or set(facts) not in (required, required | {'capability_facts'}):
            raise AuthorizationError("complete current host facts required")
        for key in ("resource_manifest_sha256", "endpoint_config_digest", "acceptance_manifest_sha256", "facts_sha256"):
            sha256(facts[key])
        for key in ("checkpoint_id", "provider_id", "model_id", "backend_identity"):
            identifier(facts[key])
        for key in ("resource_manifest_sha256", "provider_id", "model_id", "endpoint_config_digest", "acceptance_manifest_sha256"):
            if facts[key] != grant[key]:
                raise AuthorizationError("current host configuration differs from grant")
        binding = json.loads(operation["binding_json"])
        if facts["checkpoint_id"] != binding["checkpoint_id"] or facts["resource_manifest_sha256"] != binding["resource_manifest_sha256"]:
            raise AuthorizationError("reservation checkpoint or manifest is stale")
        if body and (body["host_facts"] != facts or body["parameter_hash"] != binding["parameter_hash"]):
            raise AuthorizationError("permit differs from current host facts")
        if body and body.get('context_pack_sha256')!=binding.get('context_pack_sha256'):
            raise AuthorizationError('permit differs from its context pack')
        if body:
            from domain.repository_tools import decision
            try: risk=decision(body['kind'],facts.get('capability_facts'))
            except ValueError as exc: raise AuthorizationError(str(exc)) from exc
            if any(body.get(k)!=v for k,v in risk.items()): raise AuthorizationError('RISK_POLICY_CHANGED')

    def _sign(self, body):
        return {"body": body, "signature": hmac.new(self._key, canonical(body).encode("utf-8"), hashlib.sha256).hexdigest()}

    def issue_permit(self, root, request_id, *, kind, host_facts, now_ms):
        if kind not in TOOL_VERSIONS and kind not in INTERNAL_KINDS:
            raise AuthorizationError("unregistered invocation kind")
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            operation = self.budget._operation(connection, root, request_id)
            binding = json.loads(operation["binding_json"])
            grant, grant_body = self._valid_grant(connection, root, binding["grant_id"], now_ms)
            self._require_operation_window(grant, operation, now_ms)
            if operation["state"] != "reserved" or binding["grant_version"] != grant["version"] or operation["epoch"] != grant["epoch"]:
                raise AuthorizationError("reservation is not current and dispatchable")
            amounts = json.loads(operation["reserved_json"])
            if kind == "model.request":
                valid_counts = amounts["model_requests"] == amounts["rounds"] == 1 and amounts["tool_calls"] == 0
            elif kind == "context.index":
                valid_counts = amounts["model_requests"] == amounts["rounds"] == amounts["tool_calls"] == 0
            else:
                valid_counts = amounts["tool_calls"] == 1 and amounts["model_requests"] == amounts["rounds"] == 0
            if not valid_counts:
                raise AuthorizationError("operation counters differ from invocation kind")
            self._validate_dispatch_facts(None, grant_body, operation, host_facts)
            existing = connection.execute(select(permits).where(permits.c.root_task_id == root, permits.c.request_id == request_id)).mappings().one_or_none()
            if existing:
                body = json.loads(existing["body_json"])
                if body["kind"] != kind or body["host_facts"] != host_facts or body["signer_id"] != self._signer_id:
                    raise IdempotencyConflict("permit request changed")
                if now_ms >= existing["expires_at_ms"]:
                    raise AuthorizationError("expired nonce cannot be renewed")
                return self._sign(body)
            nonce = new_uuid7()
            expires = min(now_ms + 60000, grant["expires_at_ms"])
            body = {"nonce": nonce, "signer_id": self._signer_id, "root_task_id": root, "grant_id": grant["grant_id"],
                    "grant_version": grant["version"], "epoch": grant["epoch"], "request_id": request_id,
                    "kind": kind, "tool_version": TOOL_VERSIONS.get(kind,"1"), "input_schema_version": 2 if kind=='repo.patch' else 1,
                    "parameter_hash": binding["parameter_hash"], "reservation_id": request_id,
                    "host_facts": host_facts, "issued_at": now_ms, "expires_at": expires}
            if binding.get('context_pack_sha256'):
                if kind != 'model.request': raise AuthorizationError('context pack belongs to a model request')
                body['context_pack_sha256'] = binding['context_pack_sha256']
            from domain.repository_tools import decision
            try: body.update(decision(kind,host_facts.get('capability_facts')))
            except ValueError as exc: raise AuthorizationError(str(exc)) from exc
            action = find_action(connection, root, request_id)
            if action:
                if action['kind'] != kind:
                    raise AuthorizationError('permit kind differs from immutable action')
                body.update(step_id=action['step_id'], tool_call_id=action['tool_call_id'])
            connection.execute(insert(permits).values(nonce=nonce, root_task_id=root, grant_id=grant["grant_id"],
                request_id=request_id, body_json=canonical(body), body_hash=digest(body),
                issued_at_ms=now_ms, expires_at_ms=expires))
            self.budget._record(connection, root, "agent.permit.issued", {
                "request_id": request_id, "permit_sha256": digest(body), "observed_at": now_ms,
                **{k:body[k] for k in ('risk_level','risk_policy_version','descriptor_sha256','environment_verification')}}, binding)
            return self._sign(body)

    def dispatch(self, token, *, host_facts, now_ms):
        """Consume one nonce and record budget dispatch in ONE transaction, before I/O."""
        if not isinstance(token, dict) or set(token) != {"body", "signature"} or not isinstance(token["signature"], str):
            raise AuthorizationError("invalid permit token")
        body = token["body"]
        if not isinstance(body, dict) or not hmac.compare_digest(self._sign(body)["signature"], token["signature"]):
            raise AuthorizationError("invalid host signature")
        root, request = body["root_task_id"], body["request_id"]
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            permit = connection.execute(select(permits).where(permits.c.nonce == body["nonce"], permits.c.root_task_id == root)).mappings().one_or_none()
            if permit is None or permit["body_hash"] != digest(body) or permit["body_json"] != canonical(body):
                raise AuthorizationError("permit record does not match signed body")
            if permit["consumed_at_ms"] is not None:
                return {"dispatch_recorded": False, "reason": "already_consumed"}
            if now_ms >= permit["expires_at_ms"]:
                raise AuthorizationError("permit expired")
            grant, grant_body = self._valid_grant(connection, root, body["grant_id"], now_ms)
            operation = self.budget._operation(connection, root, request)
            self._require_operation_window(grant, operation, now_ms)
            binding = json.loads(operation["binding_json"])
            if (body["grant_version"] != grant["version"] or body["epoch"] != grant["epoch"]
                    or binding["grant_id"] != grant["grant_id"] or operation["state"] != "reserved"):
                raise AuthorizationError("permit grant or reservation changed")
            self._validate_dispatch_facts(body, grant_body, operation, host_facts)
            result = connection.execute(update(permits).where(permits.c.nonce == body["nonce"],
                permits.c.consumed_at_ms.is_(None)).values(consumed_at_ms=now_ms))
            if result.rowcount != 1:
                raise AuthorizationError("nonce already consumed")
            start_action(self.budget, connection, root, request, body, grant_body, now_ms)
            return self.budget._mark_dispatched(connection, root, request, epoch=body["epoch"],
                                                now_ms=now_ms, permit_hash=digest(body))

    def claim_execution(self, token, *, host_facts, parameter_hash, now_ms):
        """Broker/Worker independently rechecks and claims an already dispatched
        action once. Committed claim + lost response is unknown, never a retry.
        """
        if not isinstance(token, dict) or set(token) != {'body', 'signature'} or not isinstance(token['signature'], str):
            raise AuthorizationError('invalid executor token')
        body = token['body']
        if not isinstance(body, dict) or not hmac.compare_digest(self._sign(body)['signature'], token['signature']):
            raise AuthorizationError('invalid executor signature')
        root, request = body['root_task_id'], body['request_id']
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            permit = connection.execute(select(permits).where(permits.c.nonce == body['nonce'], permits.c.root_task_id == root)).mappings().one_or_none()
            action = find_action(connection, root, request)
            if (permit is None or action is None or permit['body_hash'] != digest(body)
                    or permit['consumed_at_ms'] is None or now_ms >= permit['expires_at_ms']
                    or body.get('step_id') != action['step_id'] or body.get('tool_call_id') != action['tool_call_id']):
                raise AuthorizationError('executor action or permit is invalid')
            grant, grant_body = self._valid_grant(connection, root, body['grant_id'], now_ms)
            op = self.budget._operation(connection, root, request)
            self._require_operation_window(grant, op, now_ms)
            if op['state'] != 'dispatched' or body['epoch'] != grant['epoch'] or op['epoch'] != grant['epoch']:
                raise AuthorizationError('executor operation is fenced')
            self._validate_dispatch_facts(body, grant_body, op, host_facts)
            if parameter_hash != body['parameter_hash']:
                raise AuthorizationError('executor parameters differ from permit')
            changed = connection.execute(update(actions).where(actions.c.root_task_id == root,
                actions.c.request_id == request, actions.c.executor_claimed_at_ms.is_(None)).values(executor_claimed_at_ms=now_ms))
            if changed.rowcount != 1:
                raise AuthorizationError('executor action was already claimed')
            self.budget._record(connection, root, 'agent.execution.claimed', {
                'request_id': request, 'step_id': action['step_id'], 'tool_call_id': action['tool_call_id'],
                'permit_sha256': digest(body), 'observed_at': now_ms}, json.loads(op['binding_json']))
            return {'execute': True, 'step_id': action['step_id'], 'tool_call_id': action['tool_call_id']}

    def revoke(self, root, *, grant_id, user_action_id, now_ms):
        identifier(user_action_id)
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            row = connection.execute(select(grants).where(grants.c.root_task_id == root, grants.c.grant_id == grant_id)).mappings().one_or_none()
            if row is None:
                raise AuthorizationError("grant missing")
            if row["revoked_at_ms"] is not None:
                return
            account = self.budget._account(connection, root)
            connection.execute(update(grants).where(grants.c.grant_id == grant_id).values(revoked_at_ms=now_ms))
            connection.execute(update(accounts).where(accounts.c.root_task_id == root).values(
                epoch=accounts.c.epoch + 1, blocked_reason=account['blocked_reason'] or "grant_revoked"))
            self.budget._record(connection, root, "agent.grant.revoked", {
                "user_action_id": user_action_id, "reason_code": "user_revoked", "observed_at": now_ms},
                {"grant_id": grant_id, "grant_version": row["version"]})
