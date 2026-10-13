"""Consistent snapshot export and offline verification; no source execution."""
import base64
from dataclasses import asdict
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select
from domain.repository_snapshot import encoded, digest
from domain.repository_budget import DIMENSIONS
from infrastructure.task_event_store import _stored_event_from_row
from infrastructure.task_kernel_schema import (tasks, task_events, task_payloads,
    repository_budget_accounts as accounts, repository_budget_operations as operations,
    repository_scope_grants as grants, repository_actions as actions, repository_task_projections as profiles,
    repository_control_commands as commands, repository_task_links as links)


def export_bundle(store, root, *, include_private=False):
    if type(include_private) is not bool:
        raise ValueError('EXPLICIT_EXPORT_MODE_REQUIRED')
    requested_task = root
    from infrastructure.repository_budget_store import RepositoryBudgetStore
    root = RepositoryBudgetStore(store).account_for_task(root)
    with store.engine.connect() as connection:
        connection.exec_driver_sql('BEGIN')
        task = dict(store._projection_row(connection, root))
        events = []
        for row in connection.execute(select(task_events).where(task_events.c.task_id == root).order_by(task_events.c.sequence)).mappings():
            event = _stored_event_from_row(row)
            value = asdict(event.event)
            value['occurred_at'] = value['occurred_at'].isoformat()
            events.append({'event': value, 'envelope_hash': event.envelope_hash})
        related_ids = connection.execute(select(links.c.task_id).where(links.c.root_task_id == root)).scalars().all()
        related_chains = []
        for task_id in sorted(related_ids):
            projection = store._projection_row(connection, task_id)
            chain = []
            for row in connection.execute(select(task_events).where(task_events.c.task_id == task_id)
                    .order_by(task_events.c.sequence)).mappings():
                stored = _stored_event_from_row(row); value = asdict(stored.event)
                value['occurred_at'] = value['occurred_at'].isoformat()
                chain.append({'event': value, 'envelope_hash': stored.envelope_hash})
            related_chains.append({'task_id': task_id, 'event_count': projection['last_event_sequence'],
                'head_sha256': projection['last_event_hash'], 'events': chain})
        payloads = []
        for row in connection.execute(select(task_payloads).where(task_payloads.c.task_id.in_([root, *related_ids]))
                .order_by(task_payloads.c.payload_ref)).mappings():
            state = 'available' if row['content'] is not None and row['status'] == 'available' else row['status']
            if state == 'available' and not include_private and row['sensitivity'] != 'public':
                state = 'withheld'
            if state == 'available' and row['content'] is None:
                state = 'missing'
            payloads.append({'payload_ref': row['payload_ref'], 'payload_sha256': row['payload_hash'],
                'state': state, 'stored_status': row['status'], 'deleted_at': str(row['deleted_at']) if row['deleted_at'] else None,
                'content_base64': base64.b64encode(row['content']).decode() if state == 'available' else None})
        projections = {}
        for table, key in ((accounts, 'root_task_id'), (operations, 'root_task_id'), (grants, 'root_task_id'),
                           (actions, 'root_task_id'), (profiles, 'root_account_id'), (commands, 'root_task_id'), (links, 'root_task_id')):
            # Credentials, signed invocation tokens and internal signer keys are never exported.
            projections[table.name] = [dict(row) for row in connection.execute(select(table).where(table.c[key] == root)).mappings()]
    manifest = {'schema_version': 1, 'task_id': root, 'scope': 'complete_task', 'sequence_start': 1,
        'sequence_end': task['last_event_sequence'], 'event_count': len(events), 'head_sha256': task['last_event_hash'],
        'payload_count': len(payloads), 'payload_inventory_sha256': digest(encoded([{k: p[k] for k in
            ('payload_ref', 'payload_sha256', 'state', 'stored_status', 'deleted_at')} for p in payloads])),
        'projection_status': task['status'], 'projections_sha256': digest(encoded(projections)),
        'private_export_authorized': include_private, 'selected_task_id': requested_task,
        'related_chains_sha256': digest(encoded(related_chains)),
        'completeness': 'not_attested', 'external_authenticity': 'not_attested'}
    return {'manifest': manifest, 'events': events, 'payloads': payloads, 'projections': projections,
        'related_chains': related_chains}


def verify_bundle(bundle, *, trusted_head=None):
    errors, unavailable = [], []
    def fail(code, sequence=None):
        errors.append({'code': code, 'sequence': sequence})
    try:
        manifest, events, payloads = bundle['manifest'], bundle['events'], bundle['payloads']
        root = manifest['task_id']
        if manifest['schema_version'] != 1 or manifest['scope'] != 'complete_task' or manifest['sequence_start'] != 1:
            fail('UNSUPPORTED_BUNDLE_SCHEMA')
        if not events:
            fail('EMPTY_CHAIN')
        if len(events) != manifest['event_count'] or len(events) != manifest['sequence_end']:
            fail('HEAD_COUNT_MISMATCH')
        previous, seen, data = None, set(), {}
        for index, row in enumerate(events, 1):
            event = row['event']
            if event['sequence'] != index or event['event_id'] in seen or event['task_id'] != root:
                fail('SEQUENCE_OR_ID_MISMATCH', index)
            seen.add(event['event_id'])
            if event['schema_version'] not in (1, 2):
                fail('UNKNOWN_EVENT_SCHEMA', index)
            if event['previous_hash'] != previous or digest(encoded(event)) != row['envelope_hash']:
                fail('BROKEN_ENVELOPE', index)
            previous = row['envelope_hash']
        if previous != manifest['head_sha256']:
            fail('HEAD_HASH_MISMATCH')
        if trusted_head is not None and (trusted_head.get('task_id') != root or
                trusted_head.get('event_count') != len(events) or trusted_head.get('head_sha256') != previous):
            fail('TRUSTED_HEAD_MISMATCH')
        related = bundle.get('related_chains', [])
        if digest(encoded(related)) != manifest.get('related_chains_sha256'):
            fail('RELATED_CHAIN_INVENTORY_HASH')
        related_ids = set()
        all_events = list(events)
        for chain in related:
            task_id = chain['task_id']; previous = None
            if task_id == root or task_id in related_ids or not chain['events']:
                fail('RELATED_CHAIN_ID_MISMATCH')
            related_ids.add(task_id)
            if len(chain['events']) != chain['event_count']: fail('RELATED_CHAIN_COUNT')
            for index, row in enumerate(chain['events'], 1):
                event = row['event']
                if (event['task_id'] != task_id or event['sequence'] != index or event['event_id'] in seen
                        or event['previous_hash'] != previous or event['schema_version'] not in (1,2)
                        or digest(encoded(event)) != row['envelope_hash']): fail('RELATED_CHAIN_INVALID', index)
                seen.add(event['event_id']); previous = row['envelope_hash']
            if previous != chain['head_sha256']: fail('RELATED_HEAD_MISMATCH')
            all_events.extend(chain['events'])
        refs = {p['payload_ref']: p for p in payloads}
        if len(refs) != len(payloads) or len(payloads) != manifest['payload_count']:
            fail('PAYLOAD_INVENTORY_COUNT')
        inventory = [{k: p[k] for k in ('payload_ref', 'payload_sha256', 'state', 'stored_status', 'deleted_at')} for p in payloads]
        if digest(encoded(inventory)) != manifest['payload_inventory_sha256']:
            fail('PAYLOAD_INVENTORY_HASH')
        for payload in payloads:
            ref, state = payload['payload_ref'], payload['state']
            if state == 'available':
                raw = base64.b64decode(payload['content_base64'], validate=True)
                if digest(raw) != payload['payload_sha256']:
                    fail('PAYLOAD_HASH_MISMATCH')
                else:
                    try:
                        data[ref] = json.loads(raw)
                    except (ValueError, UnicodeError):
                        pass  # Goal/plain-text payloads do not have a JSON schema.
            elif state == 'withheld':
                if manifest.get('private_export_authorized') is True:
                    fail('UNEXPECTED_WITHHELD_PAYLOAD')
                unavailable.append({'payload_ref': ref, 'reason': 'withheld'})
            elif state in ('deleted', 'expired') and payload['deleted_at'] and not payload['content_base64']:
                if not any(e['event']['event_type'] in ('task.payload_deleted', 'task.payload_expired')
                    and e['event']['payload_ref'] == ref and e['event']['payload_hash'] == payload['payload_sha256']
                    for e in all_events):
                    fail('PAYLOAD_TOMBSTONE_EVENT_MISSING')
                unavailable.append({'payload_ref': ref, 'reason': state})
            else:
                fail('PAYLOAD_MISSING_WITHOUT_TOMBSTONE')
        for index, row in enumerate(all_events, 1):
            event = row['event']
            ref = event['payload_ref']
            if ref and (ref not in refs or refs[ref]['payload_sha256'] != event['payload_hash']):
                fail('EVENT_PAYLOAD_REFERENCE', index)
            value = data.get(ref)
            if isinstance(value, dict):
                for artifact in value.get('evidence_refs', []) + value.get('details', {}).get('evidence_refs', []):
                    if artifact not in refs:
                        fail('MISSING_ARTIFACT_REFERENCE', index)
                private = value.get('private_evidence', {})
                if value.get('kind') in ('tests.run','context.index') and 'evidence' in private:
                    evidence = dict(private['evidence']); evidence_sha = evidence.pop('evidence_sha256')
                    if digest(encoded(evidence)) != evidence_sha or (value['kind']=='tests.run' and value['output']['evidence_sha256'] != evidence_sha):
                        fail('RUNNER_EVIDENCE_HASH')
                    artifacts = private.get('artifacts')
                    if artifacts is None:
                        unavailable.append({'payload_ref': ref, 'reason': 'runner_artifacts_not_exported'})
                    else:
                        from runtime.python_runner_verifier import junit_xml, verify_result
                        from domain.execution_manifest import ExecutionManifest
                        execution=ExecutionManifest(**evidence['manifest'])
                        rebuilt=verify_result(execution,{'native':evidence['native'],'helper_exit_code':0,
                            'stdout':artifacts['stdout.txt'],'stderr':artifacts['stderr.txt']},
                            input_unchanged=evidence['input_unchanged'],work_unchanged=evidence['work_unchanged'],
                            original_scope_unchanged=evidence['original_scope_unchanged'])
                        if any(rebuilt[k]!=evidence[k] for k in ('manifest_sha256','verifier_passed','tests_passed','test_cases','test_report','preflight_passed')):
                            fail('RUNNER_VERDICT_MISMATCH')
                        if (set(artifacts) != set(evidence['artifact_hashes']) or any(digest(text.encode()) !=
                            evidence['artifact_hashes'][name] for name, text in artifacts.items())
                            or encoded(evidence['manifest']) != artifacts['manifest.json'].encode()
                            or junit_xml(evidence) != artifacts['junit.xml'].encode()): fail('RUNNER_ARTIFACT_HASH')
        projections = bundle['projections']
        if digest(encoded(projections)) != manifest['projections_sha256']:
            fail('PROJECTION_HASH_MISMATCH')
        if related_ids != {r['task_id'] for r in projections.get('repository_task_links', [])}:
            fail('RELATED_TASK_PROJECTION_MISMATCH')
        if manifest.get('selected_task_id', root) not in {root, *related_ids}: fail('SELECTED_TASK_NOT_LINKED')
        from services.repository_context_verifier import verify_contexts
        verify_contexts(events,data,projections.get('repository_budget_operations',[]),fail,unavailable)
        # Rebuild budgets, grant lineage and dispatch ordering from actual event
        # payloads. Withheld/deleted evidence yields unavailable, never a pass.
        op_states, op_actual, issued, totals, settlement_refs = {}, {}, {}, None, {}
        for index, row in enumerate(events, 1):
            event = row['event']; value = data.get(event['payload_ref'])
            if not isinstance(value, dict) or 'details' not in value:
                continue
            kind, details = event['event_type'], value['details']
            request = details.get('request_id')
            if kind in ('agent.budget.opened', 'agent.budget.runtime_activated', 'agent.budget.increased'):
                totals = details['limits']
            if kind == 'agent.grant.issued':
                issued[value['grant_id']] = (index, value['grant_version'], details['grant'])
            if kind == 'agent.operation.reserved':
                if request in op_states: fail('DUPLICATE_RESERVATION', index)
                op_states[request] = ('reserved', details['reserved'], value)
            elif kind == 'agent.operation.dispatched':
                prior = op_states.get(request)
                if not prior or prior[0] != 'reserved': fail('DISPATCH_WITHOUT_RESERVATION', index)
                elif details.get('permit_sha256'):
                    grant = issued.get(value['grant_id'])
                    if not grant or grant[0] >= index or grant[1] != value['grant_version']:
                        fail('DISPATCH_WITHOUT_PRIOR_GRANT', index)
                if prior: op_states[request] = ('dispatched', prior[1], prior[2])
            elif kind == 'agent.operation.result':
                if request in settlement_refs: fail('DUPLICATE_RESULT', index)
                settlement_refs[request] = details['evidence_refs']
                for artifact in details['evidence_refs']:
                    result = data.get(artifact)
                    if result is not None and (result.get('request_id') != request or refs[artifact]['payload_sha256'] != details['result_sha256']):
                        fail('RESULT_OPERATION_MISMATCH', index)
                    if result is not None and result.get('kind') in ('tests.run','context.index') and 'evidence' in result.get('private_evidence', {}):
                        execution=result['private_evidence']['evidence']['manifest']
                        prepared=[data.get(e['event']['payload_ref'],{}).get('details',{}) for e in events[:index-1]
                            if e['event']['event_type']=='agent.runner.prepared']
                        journal=next((p for p in prepared if p.get('request_id')==request),None)
                        if (journal is None or journal['run_id']!=execution['run_id'] or
                                (result['kind']=='tests.run' and journal['checkpoint_id']!=result['output']['checkpoint_id'])
                                or journal.get('task_id',root)!=execution['task_id'] or journal['input_hashes']!=execution['input_hashes']
                                or journal['work_hashes']!=execution['work_hashes'] or journal['helper_sha256']!=execution['helper_sha256']
                                or journal['runtime_sha256']!=execution['runtime_sha256']): fail('RUNNER_OPERATION_LINEAGE',index)
            elif kind in ('agent.operation.settled', 'agent.operation.abandoned', 'agent.operation.released', 'agent.operation.unknown'):
                state = kind.rsplit('.', 1)[1]; prior = op_states.get(request)
                allowed = {'settled': {'dispatched', 'unknown'}, 'abandoned': {'unknown'}, 'released': {'reserved'}, 'unknown': {'dispatched'}}
                if not prior or prior[0] not in allowed[state]: fail('ILLEGAL_OPERATION_LINEAGE', index)
                if prior:
                    op_states[request] = (state, prior[1], prior[2])
                    if state in ('settled', 'abandoned'):
                        actual = details.get('actual') or (prior[1] if state == 'abandoned' else None)
                        if actual is None: fail('MISSING_ACTUAL_METER', index)
                        else: op_actual[request] = actual
            elif kind == 'agent.publication.saved':
                prior_approval = any(e['event']['event_type'] == 'agent.publication.authorized' and
                    data.get(e['event']['payload_ref'], {}).get('details', {}).get('publication_id') == details['publication_id']
                    for e in events[:index-1])
                if not prior_approval or details.get('all_files_verified') is not True:
                    fail('PUBLICATION_WITHOUT_INDEPENDENT_APPROVAL', index)
        if not unavailable:
            for operation in projections.get('repository_budget_operations', []):
                request = operation['request_id']; prior = op_states.get(request)
                if not prior or prior[0] != operation['state'] or prior[1] != json.loads(operation['reserved_json']):
                    fail('OPERATION_PROJECTION_MISMATCH')
                actual = json.loads(operation['actual_json']) if operation['actual_json'] else None
                if actual != op_actual.get(request): fail('ACTUAL_PROJECTION_MISMATCH')
            account_rows = projections.get('repository_budget_accounts', [])
            if len(account_rows) != 1 or totals != json.loads(account_rows[0]['limits_json']):
                fail('BUDGET_PROJECTION_MISMATCH')
            recomputed = {d: {'settled': sum(a[d] for a in op_actual.values()),
                'held': sum(r[d] for state, r, _ in op_states.values() if state in ('reserved','dispatched','unknown')),
                'limit': totals[d]} for d in DIMENSIONS if d != 'elapsed_ms'} if totals else {}
            for d, balance in recomputed.items():
                if balance['settled'] + balance['held'] > balance['limit'] and account_rows[0]['blocked_reason'] != 'actual_overrun':
                    fail('BUDGET_EXCEEDED_WITHOUT_FENCE')
            for request in settlement_refs:
                if request not in op_states or op_states[request][0] != 'settled': fail('ORPHAN_RESULT')
        else:
            unavailable.append({'reason': 'lineage_and_budget_not_fully_verifiable'})
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, IndexError, PermissionError):
        fail('MALFORMED_BUNDLE')
    return {'status': 'invalid' if errors else 'unavailable' if unavailable else 'valid', 'errors': errors,
        'unavailable': unavailable, 'completeness': 'not_attested', 'external_authenticity': 'not_attested',
        'trusted_head_checked': trusted_head is not None,
        'recomputed_balances': locals().get('recomputed') if not errors and not unavailable else None}
