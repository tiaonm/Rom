"""Exercise real SQLite authorization/nonce/budget races with host-owned fixtures."""
import copy
import os
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase, skipUnless
from unittest.mock import patch

from tests import test_repository_budget as fixture

ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"
if ENABLED:
    from sqlalchemy import select
    from infrastructure.repository_authorization_store import AuthorizationError, RepositoryAuthorizationStore, TOOL_VERSIONS
    from infrastructure.repository_budget_store import digest
    from infrastructure.task_event_store import IdempotencyConflict
    from infrastructure.task_kernel_schema import repository_budget_accounts as accounts, repository_invocation_permits as permits


@skipUnless(ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 for authorization persistence")
class RepositoryAuthorizationTests(TestCase):
    def setUp(self):
        fixture.RepositoryBudgetTests.setUp(self)
        self.auth = RepositoryAuthorizationStore(self.ledger, b"fixture-key-for-tests-only-32bytes")
        with self.store.engine.connect() as connection:
            account = connection.execute(select(accounts)).mappings().one()
            policy = self.auth.budget_policy(account)
        self.grant_body = {"profile": "repository-agent-v1", "resource_manifest_sha256": "a" * 64,
            "tool_versions": dict(TOOL_VERSIONS), "provider_id": "fixture-provider", "model_id": "fixed-model",
            "endpoint_config_digest": "c" * 64, "disclosure_policy": {"mode": "cloud", "allow_external": True, "file_ids": ["file-1"]},
            "acceptance_manifest_sha256": "d" * 64, "budget_policy_sha256": policy,
            "expires_at": 1950, "issuer": "local-ui:fixture-owner", "user_action_id": "scope-click-1"}
        self.grant = self.auth.issue_grant("root", self.grant_body, now_ms=1050)
        self.binding.update(grant_id=self.grant["grant_id"], grant_version=self.grant["version"])
        self.facts = {"resource_manifest_sha256": "a" * 64, "checkpoint_id": "checkpoint-1", "provider_id": "fixture-provider",
            "model_id": "fixed-model", "endpoint_config_digest": "c" * 64, "acceptance_manifest_sha256": "d" * 64,
            "backend_identity": "verified-fixture-host", "facts_sha256": "e" * 64}

    tearDown = fixture.RepositoryBudgetTests.tearDown

    def reserve(self, **kwargs):
        return fixture.RepositoryBudgetTests.reserve(self, epoch=self.grant["epoch"], **kwargs)

    def permit(self):
        return self.auth.issue_permit("root", "request-1", kind="model.request", host_facts=self.facts, now_ms=1120)

    def test_valid_grant_permit_dispatch_is_linked_to_root_chain(self):
        self.reserve()
        token = self.permit()
        self.assertEqual(token, self.permit())
        result = self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        self.assertTrue(result["dispatch_recorded"])
        self.assertFalse(self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)["dispatch_recorded"])
        self.assertTrue(self.store.verify_chain("root").valid)
        last = self.store.list_events("root")[-1].event
        payload = self.store.read_payload(last.payload_ref)
        self.assertIn(digest(token["body"]).encode(), payload.content)

    def test_tampered_unsigned_wrong_signer_and_unknown_tool_are_denied(self):
        self.reserve()
        token = self.permit()
        tampered = copy.deepcopy(token)
        tampered["body"]["expires_at"] += 1
        wrong = RepositoryAuthorizationStore(self.ledger, b"x" * 32)
        for authority, value in ((self.auth, tampered), (self.auth, {"body": token["body"]}), (wrong, token)):
            with self.assertRaises(AuthorizationError):
                authority.dispatch(value, host_facts=self.facts, now_ms=1150)
        with self.assertRaises(IdempotencyConflict):
            wrong.issue_permit("root", "request-1", kind="model.request", host_facts=self.facts, now_ms=1120)
        with self.assertRaises(AuthorizationError):
            self.auth.issue_permit("root", "request-1", kind="shell.exec", host_facts=self.facts, now_ms=1120)

    def test_config_manifest_checkpoint_acceptance_and_backend_changes_are_denied(self):
        self.reserve()
        token = self.permit()
        for field in self.facts:
            facts = dict(self.facts)
            facts[field] = "f" * 64 if field.endswith("sha256") or field == "endpoint_config_digest" else "changed"
            with self.subTest(field=field), self.assertRaises(AuthorizationError):
                self.auth.dispatch(token, host_facts=facts, now_ms=1150)
        self.assertTrue(self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)["dispatch_recorded"])

    def test_revoked_expired_and_restart_fenced_grants_do_not_dispatch(self):
        self.reserve()
        token = self.permit()
        self.auth.revoke("root", grant_id=self.grant["grant_id"], user_action_id="revoke-click", now_ms=1140)
        with self.assertRaises(AuthorizationError):
            self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1150)["balances"]["cost_microunits"]["held"])

    def test_expired_permit_never_gets_a_fresh_nonce_for_same_request(self):
        self.reserve()
        token = self.permit()
        with self.assertRaises(AuthorizationError):
            self.auth.dispatch(token, host_facts=self.facts, now_ms=1950)
        with self.assertRaises(AuthorizationError):
            self.auth.issue_permit("root", "request-1", kind="model.request", host_facts=self.facts, now_ms=1950)

    def test_remaining_scope_lifetime_must_cover_operation_timeout_before_dispatch(self):
        self.reserve()
        token = self.permit()
        for method in (
            lambda: self.auth.issue_permit('root', 'request-1', kind='model.request', host_facts=self.facts, now_ms=1900),
            lambda: self.auth.dispatch(token, host_facts=self.facts, now_ms=1900),
        ):
            with self.assertRaisesRegex(AuthorizationError, 'scope lifetime'):
                method()
        self.assertEqual('reserved', self.ledger.recovery_view('root', now_ms=1900)['operations'][0]['state'])

    def test_recovery_new_grant_invalidates_old_permits_without_resetting_budget(self):
        self.reserve()
        token = self.permit()
        self.ledger.freeze_for_recovery("root", now_ms=1200)
        renewed = {**self.grant_body, "user_action_id": "scope-click-2"}
        grant = self.auth.issue_grant("root", renewed, now_ms=1250)
        self.assertGreater(grant["epoch"], self.grant["epoch"])
        self.assertEqual(2, grant["version"])
        with self.assertRaises(AuthorizationError):
            self.auth.dispatch(token, host_facts=self.facts, now_ms=1300)
        self.assertEqual(2000, self.ledger.snapshot("root", now_ms=1300)["deadline_ms"])

    def test_unknown_operation_blocks_new_grant(self):
        self.reserve()
        token = self.permit()
        self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        self.ledger.freeze_for_recovery("root", now_ms=1200)
        with self.assertRaises(AuthorizationError):
            self.auth.issue_grant("root", {**self.grant_body, "user_action_id": "scope-click-2"}, now_ms=1250)
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1250)["balances"]["cost_microunits"]["held"])

    def test_double_consumer_dispatches_once(self):
        self.reserve()
        token = self.permit()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.auth.dispatch(token, host_facts=self.facts, now_ms=1150), range(2)))
        self.assertEqual(1, sum(result["dispatch_recorded"] for result in results))
        events = self.store.list_events("root")
        self.assertEqual(1, sum(e.event.event_type == "agent.operation.dispatched" for e in events))

    def test_event_failure_rolls_back_nonce_consumption_and_dispatch(self):
        self.reserve()
        token = self.permit()
        with patch.object(self.store, "_append_event", side_effect=OSError("ledger unavailable")):
            with self.assertRaises(OSError):
                self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)
        with self.store.engine.connect() as connection:
            self.assertIsNone(connection.execute(select(permits.c.consumed_at_ms)).scalar_one())
        self.assertTrue(self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)["dispatch_recorded"])

    def test_scope_action_id_cannot_be_reused_for_changed_authority(self):
        self.assertTrue(self.auth.issue_grant("root", self.grant_body, now_ms=1060)["replayed"])
        with self.assertRaises(IdempotencyConflict):
            self.auth.issue_grant("root", {**self.grant_body, "model_id": "other"}, now_ms=1070)
        expanded = copy.deepcopy(self.grant_body)
        expanded["tool_versions"]["shell.exec"] = "1"
        with self.assertRaises(AuthorizationError):
            self.auth.issue_grant("root", expanded, now_ms=1070)

    def test_permit_kind_cannot_undercharge_tool_or_model_attempts(self):
        self.reserve()
        with self.assertRaises(AuthorizationError):
            self.auth.issue_permit("root", "request-1", kind="repo.read", host_facts=self.facts, now_ms=1120)
        with self.assertRaises(AuthorizationError):
            self.auth.issue_permit("root", "request-1", kind="context.index", host_facts=self.facts, now_ms=1120)

    def test_new_scope_keeps_prior_settlement_and_retires_old_grant(self):
        self.reserve()
        self.auth.dispatch(self.permit(), host_facts=self.facts, now_ms=1150)
        self.ledger.resolve("root", "request-1", state="settled", actual=fixture.vector({
            "model_requests": 1, "rounds": 1, "cost_microunits": 35}), evidence_refs=["verified:receipt"], now_ms=1200)
        renewed = self.auth.issue_grant("root", {**self.grant_body, "user_action_id": "scope-click-2"}, now_ms=1250)
        self.assertEqual(2, renewed["version"])
        current = self.ledger.snapshot("root", now_ms=1250)
        self.assertEqual(35, current["balances"]["cost_microunits"]["settled"])
        self.assertEqual(65, current["balances"]["cost_microunits"]["available"])

    def test_revoke_vs_dispatch_race_preserves_one_committed_order(self):
        self.reserve()
        token = self.permit()
        def dispatch():
            try:
                return self.auth.dispatch(token, host_facts=self.facts, now_ms=1150)["dispatch_recorded"]
            except AuthorizationError:
                return False
        def revoke():
            self.auth.revoke("root", grant_id=self.grant["grant_id"], user_action_id="revoke-click", now_ms=1150)
        with ThreadPoolExecutor(max_workers=2) as pool:
            sending, revoking = pool.submit(dispatch), pool.submit(revoke)
            dispatched = sending.result()
            revoking.result()
        events = [item.event.event_type for item in self.store.list_events("root")]
        if dispatched:
            self.assertLess(events.index("agent.operation.dispatched"), events.index("agent.grant.revoked"))
        else:
            self.assertNotIn("agent.operation.dispatched", events)
        self.assertEqual("grant_revoked", self.ledger.snapshot("root", now_ms=1150)["blocked_reason"])
