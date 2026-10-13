"""Host review reconstruction. Never trusts the live model's candidate summary."""
import json
from sqlalchemy import select

from domain.repository_snapshot import digest, encoded, replacement_diff
from infrastructure.task_kernel_schema import repository_budget_operations as operations, task_payloads, task_events


def settled_results(connection, root, *, task_id=None):
    order = {}
    for event in connection.execute(select(task_events.c.sequence, task_payloads.c.content).join(task_payloads,
            task_payloads.c.payload_ref == task_events.c.payload_ref).where(task_events.c.task_id == root,
            task_events.c.event_type == 'agent.operation.reserved')).mappings():
        if event['content'] is None:
            raise ValueError('CANDIDATE_ORDER_EVIDENCE_UNAVAILABLE')
        order[json.loads(event['content'])['details']['request_id']] = event['sequence']
    rows = connection.execute(select(operations).where(operations.c.root_task_id == root)).mappings().all()
    for row in sorted(rows, key=lambda row: order.get(row['request_id'], -1)):
        if task_id is not None and json.loads(row['binding_json']).get('task_id', root) != task_id:
            continue
        if row['state'] not in ('settled', 'abandoned'):
            continue
        if row['request_id'] not in order:
            raise ValueError('CANDIDATE_ORDER_EVIDENCE_UNAVAILABLE')
        ref = 'result:' + digest(encoded({'root': root, 'request': row['request_id']}))[:56]
        payload = connection.execute(select(task_payloads).where(task_payloads.c.payload_ref == ref)).mappings().one_or_none()
        if row['state'] == 'abandoned' and payload is None:
            continue
        if payload is None or payload['content'] is None or payload['status'] != 'available':
            raise ValueError('CANDIDATE_EVIDENCE_UNAVAILABLE')
        if digest(payload['content']) != payload['payload_hash']:
            raise ValueError('CANDIDATE_EVIDENCE_CORRUPT')
        result = json.loads(payload['content'])
        if row['state'] == 'abandoned' and result.get('manual_adopted') is not True:
            continue
        yield dict(row), ref, result


def reconstruct_candidate(budget, intake, root, *, require_tests=True):
    original, source, binding = intake.load(root)
    with budget.store.engine.connect() as connection:
        connection.exec_driver_sql('BEGIN')
        results = list(settled_results(connection, budget.account_for_task(root), task_id=root))
    candidate = original
    remaining = [(row, ref, result) for row, ref, result in results if result.get('kind') == 'repo.patch'
        and result.get('output', {}).get('status') == 'succeeded' and not result.get('late_discarded')]
    while remaining:
        matches = [item for item in remaining if json.loads(item[0]['binding_json'])['checkpoint_id'] == candidate.checkpoint_id]
        if len(matches) != 1:
            raise ValueError('CANDIDATE_LINEAGE_INVALID')
        item = matches[0]
        private = item[2]['private_evidence']
        candidate, _ = candidate.patch(candidate.checkpoint_id, [
            {'file_id': edit['file_id'], 'base_sha256': edit['base_sha256'], 'content': edit['proposed_content']}
            for edit in private['edits']])
        if candidate.checkpoint_id != item[2]['output']['checkpoint_id']:
            raise ValueError('CANDIDATE_LINEAGE_INVALID')
        remaining.remove(item)
    baselines = [result['output'] for _, _, result in results if result.get('kind') == 'tests.run'
        and result.get('output', {}).get('checkpoint_id') == original.checkpoint_id and not result.get('late_discarded')]
    if not baselines or not baselines[0].get('verified') or baselines[0].get('truncated'):
        if not require_tests and not remaining:
            return original, candidate, source, binding, None
        raise ValueError('INDEPENDENT_BASELINE_UNAVAILABLE')
    baseline_ids = sorted(case['name'] for case in baselines[0]['cases'])
    if len(baseline_ids) != len(set(baseline_ids)) or sum(case['status'] in ('failure', 'error')
            for case in baselines[0]['cases']) != 1:
        raise ValueError('INDEPENDENT_BASELINE_INVALID')
    proofs = [(ref, result) for _, ref, result in results if result.get('kind') == 'tests.run'
        and result.get('output', {}).get('checkpoint_id') == candidate.checkpoint_id and not result.get('late_discarded')]
    if not require_tests:
        return original, candidate, source, binding, proofs[-1][0] if proofs else None
    if not proofs:
        raise ValueError('MATCHING_TEST_PROOF_REQUIRED')
    ref, proof = proofs[-1]
    output = proof['output']
    if (not output.get('verified') or not output.get('tests_passed') or output.get('truncated') is not False
            or sorted(case['name'] for case in output['cases']) != baseline_ids
            or any(case['status'] != 'passed' for case in output['cases'])):
        raise ValueError('MATCHING_TEST_PROOF_REQUIRED')
    return original, candidate, source, binding, ref


def review_value(budget, intake, root):
    original, candidate, source, binding, ref = reconstruct_candidate(budget, intake, root)
    changes = [{'file_id': f.file_id, 'path': f.name, 'before_sha256': original.file(f.file_id).sha256,
        'after_sha256': f.sha256, 'diff': replacement_diff(f.name, original.file(f.file_id).raw.decode(), f.raw.decode())}
        for f in candidate.files if f.raw != original.file(f.file_id).raw]
    if not changes or any(f['file_id'] not in original.writable for f in changes):
        raise ValueError('PUBLICATION_SCOPE_INVALID')
    value = {'task_id': root, 'checkpoint_id': candidate.checkpoint_id,
        'resource_manifest_sha256': original.manifest_sha256, 'acceptance_sha256': binding['acceptance_sha256'],
        'source_identity_sha256': digest(encoded({'root': source['root_identity'], 'files': source['identities'],
            'inventory': source['inventory'], 'hashes': source['source_hashes']})),
        'changes': changes, 'test_evidence_ref': ref, 'independent_tests_passed': True,
        'user_accepted': False, 'published': False, 'claim': 'listed_tests_only', 'timeout_ms': 30000}
    return {**value, 'review_sha256': digest(encoded(value))}
