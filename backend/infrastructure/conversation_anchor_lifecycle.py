"""Delete conversation context without deleting project files or audit history.

Terminal tasks can contain projections left behind by a crash or timeout. Those
projections are reconciled to cancelled before the anchor is deleted, but the
execution records themselves remain for audit. The append-only deletion event is
the durable tombstone. No schema migration is needed; all user text stays in
the existing erasable payload layer.
"""
import hashlib
import json

from sqlalchemy import and_, func, or_, select, update

from domain.task_kernel import utc_now
from infrastructure.task_event_store import ProjectionVersionConflict, _task_from_row
from infrastructure.task_kernel_schema import (
    approvals, context_packages, execution_jobs, memory_candidates, memory_entries,
    steps, task_anchors, task_events, task_payloads, tasks, tool_calls,
)

DELETED_EVENT = "conversation.anchor.deleted"
STALE_EXECUTION_CLOSED_EVENT = "execution.stale_closed"

_TERMINAL_TASK_STATUSES = {"succeeded", "failed", "cancelled", "timed_out"}
_CLOSEABLE_JOB_STATUSES = ("queued",)
_CLOSEABLE_STEP_STATUSES = ("pending", "ready", "awaiting_approval")
_CLOSEABLE_TOOL_STATUSES = ("proposed", "authorized")
_ACTIVE_APPROVAL_DECISIONS = ("pending", "approved_once")


def deleted_predicate(task_id):
    return select(task_events.c.event_id).where(
        task_events.c.task_id == task_id, task_events.c.event_type == DELETED_EVENT,
    ).exists()


def require_live_context(connection, task_id):
    # Serialize context writers with deletion (also works with SQLite's writer
    # lock). Check AFTER locking so an in-flight compiler cannot restore text.
    connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(version=tasks.c.version))
    if connection.scalar(select(deleted_predicate(task_id))):
        raise ProjectionVersionConflict("该对话锚点已删除，请新建锚点后继续")


class ConversationAnchorLifecycle:
    def __init__(self, task_store):
        self.task_store = task_store
        self.engine = task_store.engine

    def list(self, limit=50, selected_task_id=None):
        with self.engine.connect() as connection:
            query = select(tasks).where(~deleted_predicate(tasks.c.task_id))
            rows = list(connection.execute(query.order_by(tasks.c.updated_at.desc()).limit(limit)).mappings())
            selected = None
            if selected_task_id:
                selected = connection.execute(query.where(tasks.c.task_id == selected_task_id)).mappings().one_or_none()
                if selected is not None and not any(row["task_id"] == selected_task_id for row in rows):
                    rows.append(selected)
            return {"tasks": [{"task_id": row["task_id"], "status": row["status"],
                               "version": row["version"], "updated_at": row["updated_at"].isoformat()}
                              for row in rows],
                    "selected_unavailable": bool(selected_task_id and selected is None)}

    def _preview(self, connection, task_id):
        row = self.task_store._projection_row(connection, task_id)
        deleted = bool(connection.scalar(select(deleted_predicate(task_id))))
        now = utc_now()
        terminal = row["status"] in _TERMINAL_TASK_STATUSES
        stale = self._stale_execution_counts(connection, task_id, now)
        blocked = not terminal and (row["status"] != "created" or bool(connection.scalar(
            select(steps.c.step_id).where(steps.c.task_id == task_id).limit(1))))
        # Stale-record reconciliation is only valid after the task itself is
        # terminal; never let a live task become deletable just because its
        # queue row happens to be non-dispatchable at this instant.
        blocked = blocked or (not terminal and bool(sum(stale.values())))
        # A terminal task may keep a queued projection for audit, but a leased
        # job is still owned by a worker and must be settled before deletion.
        blocked = blocked or bool(connection.scalar(select(execution_jobs.c.job_id).where(
            execution_jobs.c.task_id == task_id,
            execution_jobs.c.status.not_in(["queued", "completed", "failed", "cancelled"]),
        ).limit(1))) or bool(connection.scalar(select(tool_calls.c.tool_call_id).where(
            tool_calls.c.task_id == task_id,
            or_(
                tool_calls.c.status.not_in([
                    "proposed", "authorized", "succeeded", "failed", "timed_out", "cancelled", "awaiting_approval",
                ]),
                and_(
                    tool_calls.c.status == "awaiting_approval",
                    or_(
                        tool_calls.c.approval_id.is_(None),
                        select(approvals.c.approval_id).where(and_(
                            approvals.c.approval_id == tool_calls.c.approval_id,
                            approvals.c.decision.in_(["pending", "approved_once"]),
                            approvals.c.expires_at > now,
                        )).exists(),
                    ),
                ),
            ),
        ).limit(1)))
        def count(table, condition):
            return connection.scalar(select(func.count()).select_from(table).where(table.c.task_id == task_id, condition))
        return {"task_id": task_id, "expected_sequence": row["last_event_sequence"],
                "deleted": deleted, "can_delete": not blocked and not deleted,
                "blocked_reason": "该任务仍有未结束的执行或计划，请先在任务工具中结束任务，再删除锚点。" if blocked else "",
                "stale_execution_jobs": stale["jobs"],
                "stale_tool_calls": stale["tool_calls"],
                "stale_steps": stale["steps"],
                "will_close_stale_execution": bool(sum(stale.values())) and terminal,
                "anchor_versions": count(task_anchors, True),
                "memories": count(memory_entries, memory_entries.c.status != "deleted"),
                "candidates": count(memory_candidates, memory_candidates.c.status == "pending"),
                "contexts": count(context_packages, context_packages.c.status == "available")}

    @staticmethod
    def _stale_execution_counts(connection, task_id, now):
        """Return records that are safe to close after a task is terminal.

        Queued jobs cannot be leased because the queue only dispatches planning
        and running tasks. Proposed/authorized calls likewise have no running
        worker. An awaiting-approval call is closeable only when its approval
        is absent or no longer active. Leased/running records are deliberately
        excluded and continue to block deletion.
        """
        active_approval = select(approvals.c.approval_id).where(and_(
            approvals.c.approval_id == tool_calls.c.approval_id,
            approvals.c.decision.in_(_ACTIVE_APPROVAL_DECISIONS),
            approvals.c.expires_at > now,
        )).exists()
        closeable_tools = or_(
            tool_calls.c.status.in_(_CLOSEABLE_TOOL_STATUSES),
            and_(tool_calls.c.status == "awaiting_approval", ~active_approval),
        )

        def count(table, condition):
            return int(connection.scalar(select(func.count()).select_from(table).where(
                table.c.task_id == task_id, condition,
            )) or 0)

        return {
            "jobs": count(execution_jobs, execution_jobs.c.status.in_(_CLOSEABLE_JOB_STATUSES)),
            "tool_calls": count(tool_calls, closeable_tools),
            "steps": count(steps, steps.c.status.in_(_CLOSEABLE_STEP_STATUSES)),
        }

    def _close_terminal_stale_execution(self, connection, task_id, now, projection, *, actor_id, correlation_id):
        """Cancel non-dispatchable terminal projections and append one audit event."""
        if projection["status"] not in _TERMINAL_TASK_STATUSES:
            return projection

        active_approval = select(approvals.c.approval_id).where(and_(
            approvals.c.approval_id == tool_calls.c.approval_id,
            approvals.c.decision.in_(_ACTIVE_APPROVAL_DECISIONS),
            approvals.c.expires_at > now,
        )).exists()
        closeable_tools = or_(
            tool_calls.c.status.in_(_CLOSEABLE_TOOL_STATUSES),
            and_(tool_calls.c.status == "awaiting_approval", ~active_approval),
        )

        jobs_result = connection.execute(
            update(execution_jobs).where(and_(
                execution_jobs.c.task_id == task_id,
                execution_jobs.c.status.in_(_CLOSEABLE_JOB_STATUSES),
            )).values(
                status="cancelled",
                lease_expires_at=None,
                lease_token_hash=None,
                worker_id=None,
                last_error_code="terminal_task_cleanup",
                version=execution_jobs.c.version + 1,
                updated_at=now,
            )
        )
        tools_result = connection.execute(
            update(tool_calls).where(and_(
                tool_calls.c.task_id == task_id,
                closeable_tools,
            )).values(
                status="cancelled",
                finished_at=now,
                error_code="terminal_task_cleanup",
                version=tool_calls.c.version + 1,
            )
        )
        steps_result = connection.execute(
            update(steps).where(and_(
                steps.c.task_id == task_id,
                steps.c.status.in_(_CLOSEABLE_STEP_STATUSES),
            )).values(
                status="cancelled",
                version=steps.c.version + 1,
            )
        )
        closed = jobs_result.rowcount + tools_result.rowcount + steps_result.rowcount
        if not closed:
            return projection

        sequence = projection["last_event_sequence"] + 1
        event = self.task_store._append_event(
            connection,
            task_id=task_id,
            sequence=sequence,
            event_type=STALE_EXECUTION_CLOSED_EVENT,
            actor_type="system",
            actor_id=actor_id,
            correlation_id=correlation_id,
            previous_hash=projection["last_event_hash"],
        )
        result = connection.execute(
            update(tasks).where(and_(
                tasks.c.task_id == task_id,
                tasks.c.last_event_sequence == projection["last_event_sequence"],
                tasks.c.last_event_hash == projection["last_event_hash"],
            )).values(last_event_sequence=sequence, last_event_hash=event.envelope_hash)
        )
        if result.rowcount != 1:
            raise ProjectionVersionConflict("任务执行记录在删除期间发生变化，请重新查看后确认")
        return dict(projection, last_event_sequence=sequence, last_event_hash=event.envelope_hash)

    def preview(self, task_id):
        with self.engine.connect() as connection:
            return self._preview(connection, task_id)

    def delete(self, task_id, *, expected_sequence, idempotency_key, actor_id, correlation_id):
        if expected_sequence < 1:
            raise ValueError("删除确认版本无效")
        scope = f"conversation.delete:{task_id}"
        request_hash = hashlib.sha256(json.dumps([task_id, expected_sequence]).encode()).hexdigest()
        now = utc_now()
        with self.engine.begin() as connection:
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(version=tasks.c.version))
            replay = self.task_store._idempotent_replay(connection, scope, idempotency_key, request_hash)
            if replay:
                return {"task_id": task_id, "deleted": True, "replayed": True}
            preview = self._preview(connection, task_id)
            if preview["deleted"]:
                return {"task_id": task_id, "deleted": True, "replayed": True}
            if preview["expected_sequence"] != expected_sequence:
                raise ProjectionVersionConflict("确认期间锚点或记忆已变化，请重新查看删除范围后确认")
            if not preview["can_delete"]:
                raise ProjectionVersionConflict(preview["blocked_reason"])
            projection = self.task_store._projection_row(connection, task_id)
            projection = self._close_terminal_stale_execution(
                connection,
                task_id,
                now,
                projection,
                actor_id="conversation-anchor-delete",
                correlation_id=correlation_id,
            )
            refs = {projection["goal_payload_ref"]}
            for column in (task_anchors.c.frame_payload_ref, task_anchors.c.contract_payload_ref,
                           memory_entries.c.content_payload_ref, memory_candidates.c.content_payload_ref,
                           context_packages.c.content_payload_ref):
                refs.update(connection.scalars(select(column).where(column.table.c.task_id == task_id)))
            # Stay scoped to context references, not all task payloads (which
            # also contain execution evidence and tool inputs).
            for ref in refs:
                connection.execute(update(task_payloads).where(
                    task_payloads.c.task_id == task_id, task_payloads.c.payload_ref == ref,
                ).values(content=None, status="deleted", deleted_at=now))
            connection.execute(update(memory_entries).where(
                memory_entries.c.task_id == task_id, memory_entries.c.status != "deleted",
            ).values(status="deleted", deleted_at=now, version=memory_entries.c.version + 1))
            connection.execute(update(memory_candidates).where(
                memory_candidates.c.task_id == task_id, memory_candidates.c.status == "pending",
            ).values(status="rejected", reviewed_by=actor_id, reviewed_at=now,
                     decision="reject", decision_reason="conversation_anchor_deleted",
                     version=memory_candidates.c.version + 1))
            connection.execute(update(context_packages).where(
                context_packages.c.task_id == task_id, context_packages.c.status != "deleted",
            ).values(status="deleted", deleted_at=now))
            event = self.task_store._append_event(
                connection, task_id=task_id, sequence=projection["last_event_sequence"] + 1,
                event_type=DELETED_EVENT, actor_type="user", actor_id=actor_id,
                correlation_id=correlation_id, previous_hash=projection["last_event_hash"],
                payload_hash=request_hash,
            )
            connection.execute(update(tasks).where(tasks.c.task_id == task_id).values(
                last_event_sequence=projection["last_event_sequence"] + 1, last_event_hash=event.envelope_hash,
            ))
            self.task_store._save_idempotency(connection, scope, idempotency_key, request_hash,
                                              _task_from_row(projection), event)
            return {"task_id": task_id, "deleted": True, "replayed": False}
