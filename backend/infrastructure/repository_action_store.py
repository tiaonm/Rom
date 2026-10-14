"""Host-only dynamic Step/ToolCall projections, never queued to legacy Workers.

All functions share the caller's root transaction. Action identity and parameters
are immutable; max_attempts=1 and a separate executor CAS prevent lease replay.
"""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import math
from sqlalchemy import func, insert, select, update

from domain.repository_budget import BudgetError
from domain.task_kernel import (Step, StepStatus, ToolCall, ToolCallStatus, RiskLevel, Approval,
    ApprovalDecision, new_uuid7, utc_now, hash_resource_scope, transition_step, transition_tool_call)
from infrastructure.task_event_store import _step_from_row, _tool_call_from_row, IdempotencyConflict
from infrastructure.task_kernel_schema import repository_actions as actions, steps, tool_calls, approvals, task_payloads
from domain.repository_tools import descriptor

KINDS = {'model.request', 'repo.read', 'repo.search', 'repo.patch', 'tests.run', 'context.index'}


def find_action(connection, root, request):
    return connection.execute(select(actions).where(actions.c.root_task_id == root,
        actions.c.request_id == request)).mappings().one_or_none()


def prepare_action(budget, connection, root, request, kind, parameters):
    from infrastructure.repository_budget_store import canonical, digest
    if kind not in KINDS:
        raise BudgetError('unregistered repository action')
    op = budget._operation(connection, root, request)
    binding = json.loads(op['binding_json'])
    if digest(parameters) != binding['parameter_hash'] or op['state'] != 'reserved':
        raise BudgetError('action differs from its reserved parameters')
    old = find_action(connection, root, request)
    if old:
        if old['kind'] != kind:
            raise IdempotencyConflict('action kind changed')
        return dict(old)
    task_id = binding.get('task_id', root)
    task = budget.store._projection_row(connection, task_id)
    ordinal = (connection.scalar(select(func.max(steps.c.ordinal)).where(steps.c.task_id == task_id)) or 0) + 1
    ref, step_id = new_uuid7(), new_uuid7()
    raw = canonical(parameters).encode('utf-8')
    connection.execute(insert(task_payloads).values(payload_ref=ref, task_id=root, content=raw,
        payload_hash=hashlib.sha256(raw).hexdigest(), sensitivity='private', status='available', created_at=utc_now()))
    step = Step(step_id=step_id, task_id=task_id, ordinal=ordinal, kind='repository:' + kind,
        acceptance_criteria=('durable_result_or_explicit_unknown',), input_refs=(ref,),
        max_attempts=1, timeout_seconds=max(1, math.ceil(op['timeout_ms'] / 1000)))
    step = transition_step(step, StepStatus.READY, expected_version=step.version)
    connection.execute(insert(steps).values(**budget.store._step_values(step)))
    call_id = None
    if kind.startswith('repo.') or kind == 'tests.run':
        call_id = new_uuid7()
        rule=descriptor(kind)
        call = ToolCall(tool_call_id=call_id, task_id=task_id, step_id=step_id, tool_id=kind,
            tool_version=rule['tool_version'], input_schema_version=rule['input_schema_version'], input_payload_ref=ref,
            parameter_hash=binding['parameter_hash'], resource_scope=(binding['resource_manifest_sha256'],),
            risk_level=RiskLevel(descriptor(kind)['minimum_risk']), dry_run=False,
            idempotency_key=request, timeout_seconds=step.timeout_seconds,
            worker_profile='repository-agent-v1', task_version=task['version'])
        connection.execute(insert(tool_calls).values(**budget.store._tool_call_values(call)))
    connection.execute(insert(actions).values(root_task_id=root, request_id=request,
        step_id=step_id, tool_call_id=call_id, kind=kind))
    budget._record(connection, root, 'agent.action.appended', {'request_id': request,
        'kind': kind, 'step_id': step_id, 'tool_call_id': call_id, 'evidence_refs': [ref]}, binding)
    return dict(find_action(connection, root, request))


def start_action(budget, connection, root, request, permit, grant_body, now_ms):
    action = find_action(connection, root, request)
    if action is None:
        return  # Low-level ledger primitive; runtime invocations always prepare.
    if permit.get('step_id') != action['step_id'] or permit.get('tool_call_id') != action['tool_call_id']:
        raise BudgetError('permit action identity changed')
    step = _step_from_row(budget.store._step_row(connection, action['step_id']))
    step = transition_step(step, StepStatus.RUNNING, expected_version=step.version)
    connection.execute(update(steps).where(steps.c.step_id == step.step_id).values(**budget.store._step_values(step, include_identity=False)))
    if action['tool_call_id']:
        call = _tool_call_from_row(budget.store._tool_call_row(connection, action['tool_call_id']))
        if (permit['tool_version']!=call.tool_version or permit['input_schema_version']!=call.input_schema_version or
            grant_body['tool_versions'].get(call.tool_id)!=call.tool_version):
            raise BudgetError('permit tool version differs from action and grant')
        timestamp = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
        approval = Approval(approval_id=new_uuid7(), task_id=step.task_id, step_id=step.step_id,
            tool_call_id=call.tool_call_id, tool_version=call.tool_version, task_version=call.task_version,
            parameter_hash=call.parameter_hash, resource_scope_hash=hash_resource_scope(call.resource_scope),
            risk_level=call.risk_level, decision=ApprovalDecision.CONSUMED,
            issued_by=grant_body['issuer'], issued_at=timestamp,
            expires_at=datetime.fromtimestamp(permit['expires_at'] / 1000, timezone.utc),
            nonce=permit['nonce'], consumed_at=timestamp,
            reason='Derived once from ScopeGrant ' + permit['grant_id'] + '; no additional user decision')
        connection.execute(insert(approvals).values(**budget.store._approval_values(approval)))
        call = transition_tool_call(call, ToolCallStatus.AUTHORIZED, expected_version=call.version, approval=approval, now=timestamp)
        call = replace(call, approval_id=approval.approval_id)
        call = transition_tool_call(call, ToolCallStatus.RUNNING, expected_version=call.version, now=timestamp)
        connection.execute(update(tool_calls).where(tool_calls.c.tool_call_id == call.tool_call_id).values(
            **budget.store._tool_call_values(call, include_identity=False)))


def finish_action(budget, connection, root, request, state, *, result=None, result_ref=None):
    action = find_action(connection, root, request)
    if action is None:
        return
    step = _step_from_row(budget.store._step_row(connection, action['step_id']))
    if step.status in (StepStatus.SUCCEEDED, StepStatus.FAILED, StepStatus.CANCELLED):
        return
    failed = state in ('unknown', 'abandoned') or (result is not None and
        (result.get('late_discarded') or result.get('output', {}).get('status') in ('rejected', 'failed')))
    if state == 'released':
        step = transition_step(step, StepStatus.CANCELLED, expected_version=step.version)
    elif failed:
        step = transition_step(step, StepStatus.FAILED, expected_version=step.version)
    else:
        step = transition_step(step, StepStatus.VERIFYING, expected_version=step.version)
        step = transition_step(step, StepStatus.SUCCEEDED, expected_version=step.version)
    connection.execute(update(steps).where(steps.c.step_id == step.step_id).values(**budget.store._step_values(step, include_identity=False)))
    if action['tool_call_id']:
        call = _tool_call_from_row(budget.store._tool_call_row(connection, action['tool_call_id']))
        status = ToolCallStatus.CANCELLED if state == 'released' else ToolCallStatus.FAILED if failed else ToolCallStatus.SUCCEEDED
        call = transition_tool_call(call, status, expected_version=call.version)
        call = replace(call, output_payload_ref=result_ref, error_code='OUTCOME_UNKNOWN' if state == 'unknown' else
            'OPERATION_REJECTED_OR_DISCARDED' if failed else None)
        connection.execute(update(tool_calls).where(tool_calls.c.tool_call_id == call.tool_call_id).values(
            **budget.store._tool_call_values(call, include_identity=False)))
