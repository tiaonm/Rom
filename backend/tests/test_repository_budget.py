"""Budget crash cuts use migrated SQLite, not a simulated in-memory ledger."""
import os
from pathlib import Path
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase, skipUnless
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain.repository_budget import BudgetError, balances, vector

ENABLED = os.environ.get("ASTRACORE_RUNTIME_SMOKE") == "1"
if ENABLED:
    from sqlalchemy import select, text
    from domain.task_kernel import Task
    from infrastructure.migrations import upgrade_database
    from infrastructure.task_event_store import TaskEventStore, IdempotencyConflict
    from infrastructure.repository_budget_store import RepositoryBudgetStore
    from infrastructure.task_kernel_schema import repository_budget_operations, task_payloads


class BudgetArithmeticTests(TestCase):
    def test_non_integer_missing_and_unknown_limits_are_rejected(self):
        for value in (True, -1, 1.2, float("nan"), "1", 2**63):
            with self.subTest(value=value), self.assertRaises(BudgetError):
                vector({"model_requests": value})
        with self.assertRaises(BudgetError):
            vector({"invented": 1})
        with self.assertRaises(BudgetError):
            vector({}, complete=True)

    def test_unknown_is_held_and_overrun_is_not_hidden(self):
        limits = vector({"cost_microunits": 100, "elapsed_ms": 1000})
        state = balances(limits, [
            {"state": "unknown", "reserved": vector({"cost_microunits": 70})},
            {"state": "settled", "actual": vector({"cost_microunits": 50})}], 1100)
        self.assertEqual({"limit": 100, "held": 70, "settled": 50, "available": 0, "overrun": 20}, state["cost_microunits"])
        self.assertEqual(100, state["elapsed_ms"]["overrun"])


@skipUnless(ENABLED, "set ASTRACORE_RUNTIME_SMOKE=1 for migrated budget persistence")
class RepositoryBudgetTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "budget.db"
        self.url = "sqlite:///" + self.path.as_posix()
        upgrade_database(self.url)
        self.store = TaskEventStore(self.url)
        self.ledger = RepositoryBudgetStore(self.store)
        self.store.create_task(Task(task_id="root", goal_payload_ref="goal"), b"repair", actor_type="user",
            actor_id="test", correlation_id="root", idempotency_key="create", request_hash="create")
        self.limits = vector({"model_requests": 2, "rounds": 2, "cost_microunits": 100, "elapsed_ms": 1000})
        self.ledger.open_account("root", self.limits, currency="USD", now_ms=1000)
        self.binding = {"grant_id": "fixture-host-grant", "grant_version": 1,
            "resource_manifest_sha256": "a" * 64, "checkpoint_id": "checkpoint-1",
            "round_id": "round-1", "parameter_hash": "b" * 64}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def reserve(self, request="request-1", **overrides):
        args = dict(binding=self.binding, timeout_ms=100, epoch=1, now_ms=1100)
        args.update(overrides)
        return self.ledger.reserve("root", request, {"model_requests": 1, "rounds": 1, "cost_microunits": 60}, **args)

    def dispatch(self):
        return self.ledger.mark_dispatched("root", "request-1", epoch=1, now_ms=1150)

    def test_reservation_commits_before_dispatch_and_replay_never_dispatches_twice(self):
        self.reserve()
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1100)["balances"]["cost_microunits"]["held"])
        self.assertTrue(self.reserve()["replayed"])
        self.assertTrue(self.dispatch()["dispatch_recorded"])
        self.assertFalse(self.dispatch()["dispatch_recorded"])
        self.assertTrue(self.store.verify_chain("root").valid)
        self.assertEqual([1, 2, 2, 2], [event.event.schema_version for event in self.store.list_events("root")])

    def test_request_id_conflict_and_second_active_action_are_rejected(self):
        self.reserve()
        with self.assertRaises(IdempotencyConflict):
            self.reserve(timeout_ms=101)
        with self.assertRaises(BudgetError):
            self.reserve("request-2")

    def test_crash_before_dispatch_releases_and_freezes_without_deadline_reset(self):
        self.reserve()
        self.store.close()
        self.store = TaskEventStore(self.url)
        self.ledger = RepositoryBudgetStore(self.store)
        self.ledger.freeze_for_recovery("root", now_ms=1200)
        snapshot = self.ledger.snapshot("root", now_ms=1500)
        self.assertEqual(2000, snapshot["deadline_ms"])
        self.assertEqual(500, snapshot["balances"]["elapsed_ms"]["available"])
        self.assertEqual(0, snapshot["balances"]["cost_microunits"]["held"])
        self.assertFalse(self.ledger.mark_dispatched("root", "request-1", epoch=1, now_ms=1500)["dispatch_recorded"])
        with self.assertRaises(BudgetError):
            self.reserve("request-2", epoch=2, now_ms=1500)

    def test_crash_after_dispatch_keeps_unknown_held_and_cannot_release(self):
        self.reserve()
        self.dispatch()
        self.ledger.freeze_for_recovery("root", now_ms=1200)
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1200)["balances"]["cost_microunits"]["held"])
        with self.assertRaises(BudgetError):
            self.ledger.resolve("root", "request-1", state="released", now_ms=1200)
        self.ledger.resolve("root", "request-1", state="abandoned", evidence_refs=["human:decision-1"], now_ms=1300)
        snapshot = self.ledger.snapshot("root", now_ms=1300)
        self.assertEqual(60, snapshot["balances"]["cost_microunits"]["settled"])
        with self.store.engine.connect() as connection:
            self.assertEqual(1, connection.execute(select(repository_budget_operations.c.actual_unknown)).scalar_one())

    def test_settlement_is_idempotent_and_attempt_counts_cannot_be_refunded(self):
        self.reserve()
        self.dispatch()
        actual = vector({"model_requests": 1, "rounds": 1, "cost_microunits": 35})
        args = dict(state="settled", actual=actual, evidence_refs=["verified:receipt"], now_ms=1200)
        self.ledger.resolve("root", "request-1", **args)
        self.assertTrue(self.ledger.resolve("root", "request-1", **args)["replayed"])
        snapshot = self.ledger.snapshot("root", now_ms=1200)
        self.assertEqual(65, snapshot["balances"]["cost_microunits"]["available"])
        self.assertEqual(1, snapshot["balances"]["model_requests"]["settled"])
        args["actual"] = vector({})
        with self.assertRaises(BudgetError):
            self.ledger.resolve("root", "request-1", **args)

    def test_overrun_records_actual_and_blocks_further_reservations(self):
        self.reserve()
        self.dispatch()
        self.ledger.resolve("root", "request-1", state="settled", actual=vector({
            "model_requests": 1, "rounds": 1, "cost_microunits": 120}), evidence_refs=["verified:overrun"], now_ms=1200)
        snapshot = self.ledger.snapshot("root", now_ms=1200)
        self.assertEqual("actual_overrun", snapshot["blocked_reason"])
        self.assertEqual(120, snapshot["balances"]["cost_microunits"]["settled"])
        self.assertEqual(20, snapshot["balances"]["cost_microunits"]["overrun"])
        with self.assertRaises(BudgetError):
            self.reserve("request-2", now_ms=1200, epoch=snapshot["epoch"])

    def test_clock_rollback_persists_fence_and_deadline_is_checked_again_at_dispatch(self):
        self.reserve(now_ms=1800)
        with self.assertRaises(BudgetError):
            self.ledger.mark_dispatched("root", "request-1", epoch=1, now_ms=1901)
        with self.assertRaises(BudgetError):
            self.ledger.mark_dispatched("root", "request-1", epoch=1, now_ms=1799)
        self.assertEqual("clock_rollback", self.ledger.snapshot("root", now_ms=1800)["blocked_reason"])

    def test_live_clock_is_sampled_after_writer_lock_and_stale_call_does_not_freeze(self):
        import threading
        from sqlalchemy import event
        entered = threading.Event()
        clock_reads = []
        other = TaskEventStore(self.url)
        live = RepositoryBudgetStore(other, clock=lambda: clock_reads.append(1500) or 1500)
        def observe_begin(connection, cursor, statement, parameters, context, executemany):
            if statement == 'BEGIN IMMEDIATE':
                entered.set()
        event.listen(other.engine, 'before_cursor_execute', observe_begin)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.ledger._transaction('root', 1200):
                    future = pool.submit(live.reserve, 'root', 'delayed-clock-request',
                        {'model_requests':1, 'rounds':1, 'cost_microunits':60},
                        binding=self.binding, timeout_ms=100, epoch=1, now_ms=1100)
                    self.assertTrue(entered.wait(2))
                    self.assertFalse(future.done())
                    self.assertEqual([], clock_reads)
                self.assertFalse(future.result(timeout=3)['replayed'])
            self.assertEqual([1500], clock_reads)
            state = live.snapshot('root', now_ms=1500)
            self.assertIsNone(state['blocked_reason'])
            self.assertEqual(60, state['balances']['cost_microunits']['held'])
            self.assertTrue(self.store.verify_chain('root').valid)
            with other.engine.connect() as connection:
                self.assertNotIn('repository_transaction_now_ms', connection.info)
        finally:
            event.remove(other.engine, 'before_cursor_execute', observe_begin)
            other.close()

    def test_live_clock_rollback_fences_even_with_a_newer_caller_timestamp(self):
        self.reserve(now_ms=1500)
        live = RepositoryBudgetStore(self.store, clock=lambda:1499)
        with self.assertRaisesRegex(BudgetError, 'clock rollback'):
            live.mark_dispatched('root', 'request-1', epoch=1, now_ms=1800)
        state = live.recovery_view('root', now_ms=1800)
        self.assertEqual('clock_rollback', state['blocked_reason'])
        self.assertEqual('reserved', state['operations'][0]['state'])
        self.assertEqual(60, state['balances']['cost_microunits']['held'])
        self.assertFalse(any(e.event.event_type=='agent.operation.dispatched' for e in self.store.list_events('root')))

    def test_live_account_replay_keeps_original_deadline_and_uses_fresh_observation(self):
        live=RepositoryBudgetStore(self.store,clock=lambda:1500)
        live.open_account('root',self.limits,currency='USD',now_ms=1000)
        state=live.snapshot('root',now_ms=1500)
        self.assertIsNone(state['blocked_reason'])
        self.assertEqual(2000,state['deadline_ms'])
        self.assertEqual(500,state['balances']['elapsed_ms']['available'])
        self.assertTrue(self.store.verify_chain('root').valid)

    def test_live_dispatch_uses_post_lock_time_for_unchanged_deadline(self):
        self.reserve(now_ms=1800)
        live = RepositoryBudgetStore(self.store, clock=lambda:1901)
        with self.assertRaises(BudgetError):
            live.mark_dispatched('root', 'request-1', epoch=1, now_ms=1850)
        state = live.recovery_view('root', now_ms=1901)
        self.assertIsNone(state['blocked_reason'])
        self.assertEqual(2000, state['deadline_ms'])
        self.assertEqual('reserved', state['operations'][0]['state'])
        self.assertFalse(any(e.event.event_type=='agent.operation.dispatched' for e in self.store.list_events('root')))

    def test_event_write_failure_rolls_back_reservation_and_balances(self):
        before = len(self.store.list_events("root"))
        with patch.object(self.store, "_append_event", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.reserve()
        self.assertEqual(before, len(self.store.list_events("root")))
        self.assertEqual(0, self.ledger.snapshot("root", now_ms=1100)["balances"]["cost_microunits"]["held"])
        self.assertFalse(self.reserve()["replayed"])

    def test_concurrent_connections_allow_only_one_inflight_reservation(self):
        def reserve_other(request):
            store = TaskEventStore(self.url)
            try:
                return RepositoryBudgetStore(store).reserve("root", request,
                    {"model_requests": 1, "rounds": 1, "cost_microunits": 60},
                    binding=self.binding, timeout_ms=100, epoch=1, now_ms=1100)
            except BudgetError:
                return None
            finally:
                store.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve_other, ["request-a", "request-b"]))
        self.assertEqual(1, sum(result is not None for result in results))
        self.assertTrue(self.store.verify_chain("root").valid)

    def test_deleted_payloads_do_not_refund_budget_and_account_cannot_reset(self):
        self.reserve()
        with self.store.engine.begin() as connection:
            connection.execute(task_payloads.update().values(content=None, status="deleted"))
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1100)["balances"]["cost_microunits"]["held"])
        self.assertTrue(self.store.verify_chain("root").valid)
        with self.assertRaises(IdempotencyConflict):
            self.ledger.open_account("root", self.limits, currency="EUR", now_ms=1100)

    def test_migration_adds_partial_unique_index(self):
        with self.store.engine.connect() as connection:
            sql = connection.execute(text("SELECT sql FROM sqlite_master WHERE name='uq_repository_budget_active'")).scalar_one()
        self.assertIn("UNIQUE", sql)
        self.assertIn("WHERE", sql)

    def test_exhaustion_is_checked_before_reserving_and_release_is_once(self):
        self.reserve()
        self.ledger.resolve("root", "request-1", state="released", now_ms=1150)
        self.assertTrue(self.ledger.resolve("root", "request-1", state="released", now_ms=1150)["replayed"])
        self.reserve("request-2", now_ms=1200)
        self.ledger.mark_dispatched("root", "request-2", epoch=1, now_ms=1250)
        self.ledger.resolve("root", "request-2", state="settled", actual=vector({
            "model_requests": 1, "rounds": 1, "cost_microunits": 60}), evidence_refs=["verified:receipt"], now_ms=1300)
        before = len(self.store.list_events("root"))
        with self.assertRaisesRegex(BudgetError, "cost_microunits"):
            self.reserve("request-3", now_ms=1400)
        self.assertEqual(before, len(self.store.list_events("root")))
        self.assertEqual(40, self.ledger.snapshot("root", now_ms=1400)["balances"]["cost_microunits"]["available"])

    def test_dispatch_and_settlement_event_failures_rollback_whole_transaction(self):
        self.reserve()
        with patch.object(self.store, "_append_event", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.dispatch()
        self.assertTrue(self.dispatch()["dispatch_recorded"])
        args = dict(state="settled", actual=vector({"model_requests": 1, "rounds": 1, "cost_microunits": 20}),
                    evidence_refs=["verified:receipt"], now_ms=1200)
        with patch.object(self.store, "_append_event", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.ledger.resolve("root", "request-1", **args)
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1200)["balances"]["cost_microunits"]["held"])
        self.ledger.resolve("root", "request-1", **args)
        self.assertEqual(20, self.ledger.snapshot("root", now_ms=1200)["balances"]["cost_microunits"]["settled"])

    def test_dispatched_counter_refund_and_missing_evidence_are_rejected(self):
        self.reserve()
        self.dispatch()
        with self.assertRaisesRegex(BudgetError, "refunded"):
            self.ledger.resolve("root", "request-1", state="settled", actual=vector({}), evidence_refs=["verified:receipt"], now_ms=1200)
        with self.assertRaisesRegex(BudgetError, "evidence"):
            self.ledger.resolve("root", "request-1", state="settled", actual=vector({}), now_ms=1200)
        self.assertEqual(60, self.ledger.snapshot("root", now_ms=1200)["balances"]["cost_microunits"]["held"])

    def test_same_request_concurrently_reserves_only_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.reserve(), range(2)))
        self.assertEqual([False, True], sorted(result["replayed"] for result in results))
        self.assertEqual(3, len(self.store.list_events("root")))

    def test_partial_unique_index_rejects_second_active_row_without_service(self):
        from sqlalchemy.exc import IntegrityError
        self.reserve()
        with self.store.engine.connect() as connection:
            row = dict(connection.execute(select(repository_budget_operations)).mappings().one())
        row["request_id"] = "bypassed-service"
        with self.assertRaises(IntegrityError), self.store.engine.begin() as connection:
            connection.execute(repository_budget_operations.insert().values(**row))

    def test_counter_overrun_is_retained_as_fact_instead_of_rejected(self):
        self.reserve()
        self.dispatch()
        self.ledger.resolve("root", "request-1", state="settled", actual=vector({
            "model_requests": 3, "rounds": 1, "cost_microunits": 60}),
            evidence_refs=["verified:provider-unexpected-retries"], now_ms=1200)
        snapshot = self.ledger.snapshot("root", now_ms=1200)
        self.assertEqual("actual_overrun", snapshot["blocked_reason"])
        self.assertEqual(3, snapshot["balances"]["model_requests"]["settled"])
        self.assertEqual(1, snapshot["balances"]["model_requests"]["overrun"])
