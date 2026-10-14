"""Acknowledged approval cards; replay-safe denominators and honest empty data."""
import json
import math
from sqlalchemy import select
from infrastructure.task_kernel_schema import task_events, task_payloads
from infrastructure.repository_budget_store import digest


class RepositoryApprovalMetrics:
    KINDS = {'intake', 'scope', 'renewal', 'publish', 'restore'}

    def __init__(self, budget, *, task_id=None):
        self.budget = budget.for_task(task_id) if task_id else budget

    def _facts(self, connection, root):
        result = []
        for row in connection.execute(select(task_events.c.event_type, task_payloads.c.content).join(task_payloads,
                task_payloads.c.payload_ref == task_events.c.payload_ref).where(task_events.c.task_id == self.budget.account_for_task(root),
                task_events.c.event_type.like('approval.%')).order_by(task_events.c.sequence)).mappings():
            if row['content'] is None: raise ValueError('APPROVAL_METRICS_EVIDENCE_UNAVAILABLE')
            details = json.loads(row['content'])['details']
            if details.get('task_id', self.budget.account_for_task(root)) == root:
                result.append((row['event_type'], details))
        return result

    def expire(self, root, *, now_ms):
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            self._expire(connection, root, now_ms)

    def _expire(self, connection, root, now_ms):
        facts = self._facts(connection, root)
        closed = {d['approval_id'] for kind, d in facts if kind in ('approval.decided','approval.expired','approval.revoked')}
        for kind, card in facts:
            if kind == 'approval.presented' and card['approval_id'] not in closed and now_ms >= card['expires_at_ms']:
                self.budget._record(connection, root, 'approval.expired', {'approval_id': card['approval_id'],
                    'kind': card['kind'], 'origin': card['origin'], 'issuer': card['issuer'], 'decision': 'expired',
                    'decided_at_ms': card['expires_at_ms'], 'observed_at_ms': now_ms,
                    'duration_ms': card['expires_at_ms'] - card['presented_at_ms'], 'event': 'approval.expired'})
                closed.add(card['approval_id'])

    def incident(self, root, *, approval_id, incident_id, reason, now_ms):
        body = {'approval_id': approval_id, 'incident_id': incident_id, 'reason': reason}
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            replay = self.budget.replay_command(connection, root, incident_id, 'incident', body)
            if replay is not None: return replay
            facts = self._facts(connection, root)
            card = next((d for k,d in facts if k=='approval.presented' and d['approval_id']==approval_id), None)
            approved = any(k=='approval.decided' and d['approval_id']==approval_id and d['decision']=='approved' for k,d in facts)
            if card is None or not approved: raise ValueError('INCIDENT_REQUIRES_APPROVED_CARD')
            result = {**body, 'origin': card['origin'], 'observed_at_ms': now_ms}
            self.budget._record(connection, root, 'approval.incident', result)
            self.budget.record_command(connection, root, incident_id, 'incident', body, result, now_ms)
            return result

    def revoke(self, root, *, approval_id, user_action_id, now_ms):
        body = {'approval_id': approval_id, 'reason': 'host_authority_revoked'}
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            replay = self.budget.replay_command(connection, root, user_action_id, 'revoke_card', body)
            if replay is not None: return replay
            card = next((d for k,d in self._facts(connection, root) if k=='approval.presented' and d['approval_id']==approval_id), None)
            if card is None: raise ValueError('APPROVAL_CARD_NOT_ACKNOWLEDGED')
            result = {**body,'origin':card['origin'],'kind':card['kind'],'decision':'revoked','event':'approval.revoked',
                'decided_at_ms':now_ms,'duration_ms':now_ms-card['presented_at_ms']}
            self.budget._record(connection,root,'approval.revoked',result)
            self.budget.record_command(connection,root,user_action_id,'revoke_card',body,result,now_ms)
            return result

    def present(self, root, *, kind, summary_sha256, issuer, origin, expires_at_ms, now_ms):
        if kind not in self.KINDS or origin not in ('real', 'synthetic', 'unclassified') or expires_at_ms <= now_ms:
            raise ValueError('INVALID_APPROVAL_PRESENTATION')
        body = {'kind': kind, 'summary_sha256': summary_sha256, 'issuer': issuer, 'origin': origin,
            'expires_at_ms': expires_at_ms}
        approval_id = 'card:' + digest(body)[:48]
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            replay = self.budget.replay_command(connection, root, approval_id, 'present', body)
            if replay is not None:
                return replay
            if expires_at_ms <= now_ms:
                raise ValueError('INVALID_APPROVAL_PRESENTATION')
            self._expire(connection, root, now_ms)
            facts = self._facts(connection, root)
            closed = {d['approval_id'] for k,d in facts if k in ('approval.decided','approval.expired','approval.revoked')}
            for kind_seen, card in facts:
                if (kind_seen == 'approval.presented' and card['approval_id'] not in closed
                        and all(card[k] == body[k] for k in ('kind','summary_sha256','issuer','origin'))):
                    return {k:v for k,v in card.items() if k != 'task_id' and k != 'presentation_meaning'}
            self.budget._record(connection, root, 'approval.presented', {**body, 'approval_id': approval_id,
                'presented_at_ms': now_ms, 'presentation_meaning': 'client_acknowledged_complete_card'})
            result = {'approval_id': approval_id, **body, 'presented_at_ms': now_ms}
            self.budget.record_command(connection, root, approval_id, 'present', body, result, now_ms)
            return result

    def decide(self, root, card, *, decision, issuer, user_action_id, now_ms):
        if decision not in ('approved', 'denied', 'revoked') or issuer != card['issuer']:
            raise ValueError('INVALID_APPROVAL_DECISION')
        with self.budget._transaction(root, now_ms) as connection:
            now_ms = self.budget.transaction_now(connection, now_ms)
            body = {'approval_id': card['approval_id'], 'decision': decision, 'issuer': issuer}
            replay = self.budget.replay_command(connection, root, user_action_id, 'decide', body)
            if replay is not None:
                return replay
            stored = self.budget.replay_command(connection, root, card['approval_id'], 'present',
                {k: card[k] for k in ('kind', 'summary_sha256', 'issuer', 'origin', 'expires_at_ms')})
            if stored is None or stored != card:
                raise ValueError('APPROVAL_CARD_NOT_ACKNOWLEDGED')
            for kind, details in self._facts(connection, root):
                if kind in ('approval.decided','approval.expired','approval.revoked') and details['approval_id'] == card['approval_id']:
                    if kind == 'approval.expired':
                        result = {**details, 'event': kind}
                        self.budget.record_command(connection, root, user_action_id, 'decide', body, result, now_ms)
                        return result
                    raise ValueError('APPROVAL_ALREADY_DECIDED')
            event = 'approval.expired' if now_ms >= card['expires_at_ms'] else (
                'approval.revoked' if decision == 'revoked' else 'approval.decided')
            result = {**body, 'kind': card['kind'], 'origin': card['origin'], 'event': event,
                'decided_at_ms': now_ms, 'duration_ms': now_ms - card['presented_at_ms']}
            self.budget._record(connection, root, event, result)
            self.budget.record_command(connection, root, user_action_id, 'decide', body, result, now_ms)
            return result

    def report(self, root, *, now_ms):
        self.expire(root, now_ms=now_ms)
        self.sync_incidents(root, now_ms=now_ms)
        groups = {origin: {'presented': 0, 'approved': 0, 'denied': 0, 'expired': 0, 'revoked': 0,
            'pending': 0, 'durations': [], 'incident_count': 0} for origin in ('real', 'synthetic', 'unclassified')}
        cards, closed, revoked, approved_cards = {}, set(), set(), []
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if not row.event.event_type.startswith('approval.'):
                continue
            payload = self.budget.store.read_payload(row.event.payload_ref)
            if payload.content is None:
                raise ValueError('APPROVAL_METRICS_EVIDENCE_UNAVAILABLE')
            d = json.loads(payload.content)['details']; origin = d.get('origin', 'unclassified')
            if d.get('task_id', self.budget.account_for_task(root)) != root: continue
            group = groups[origin]
            if row.event.event_type == 'approval.presented':
                if d['approval_id'] not in cards:
                    cards[d['approval_id']] = d; group['presented'] += 1
            elif row.event.event_type in ('approval.decided', 'approval.expired', 'approval.revoked'):
                if row.event.event_type == 'approval.revoked':
                    if d['approval_id'] not in revoked:
                        revoked.add(d['approval_id']); group['revoked'] += 1
                    closed.add(d['approval_id']); continue
                if d['approval_id'] not in closed:
                    closed.add(d['approval_id'])
                    state = d['decision'] if row.event.event_type == 'approval.decided' else row.event.event_type.split('.')[1]
                    group[state] += 1
                    if state == 'approved': approved_cards.append(d['approval_id'])
                    if state in ('approved', 'denied'): group['durations'].append(d['duration_ms'])
            elif row.event.event_type == 'approval.incident':
                group['incident_count'] += 1
        for approval_id, card in cards.items():
            if approval_id not in closed:
                groups[card['origin']]['expired' if now_ms >= card['expires_at_ms'] else 'pending'] += 1
        for group in groups.values():
            denominator = group['approved'] + group['denied']
            durations = sorted(group.pop('durations'))
            group.update(decision_count=denominator, approval_rate=group['approved'] / denominator if denominator else None,
                denial_rate=group['denied'] / denominator if denominator else None,
                p50_ms=durations[math.ceil(.50*len(durations))-1] if durations else None,
                p95_ms=durations[math.ceil(.95*len(durations))-1] if durations else None,
                review_required=bool(denominator and not group['denied'] and group['incident_count']))
            group['trend_interpretable'] = denominator >= 30
        return {'groups': groups, 'empty_value': 'N/A', 'safety_proven': False,
            'approved_cards': [{k: cards[key][k] for k in ('approval_id', 'kind', 'origin')}
                for key in approved_cards if key in cards],
            'legacy_uninstrumented_actions': 'not_in_denominator'}

    def sync_incidents(self, root, *, now_ms):
        """Associate actual host failure facts with the preceding explicit scope."""
        approved = []
        for row in self.budget.store.list_events(self.budget.account_for_task(root)):
            if row.event.event_type not in ('approval.decided','agent.state','agent.operation.result'): continue
            payload = self.budget.store.read_payload(row.event.payload_ref) if row.event.payload_ref else None
            if not payload or not payload.content: continue
            value = json.loads(payload.content)
            if not isinstance(value, dict): continue
            d = value.get('details', {})
            if d.get('task_id', self.budget.account_for_task(root)) != root: continue
            if row.event.event_type == 'approval.decided' and d['decision']=='approved' and d['kind'] in ('scope','renewal'):
                approved.append(d['approval_id'])
            reason = None
            if row.event.event_type == 'agent.state':
                if d.get('to') in ('source_conflict','execution_failed','publish_interrupted','cancelled'):
                    reason = d['to']
                if (d.get('summary') or {}).get('reason') == 'SOURCE_CONFLICT_WITH_HELD_RESERVATION': reason='source_conflict'
            if row.event.event_type == 'agent.operation.result':
                for ref in d.get('evidence_refs', []):
                    result_payload = self.budget.store.read_payload(ref)
                    if not result_payload.content: continue
                    result = json.loads(result_payload.content)
                    if result.get('kind') in ('repo.read','repo.search','repo.patch') and result.get('output', {}).get('status')=='rejected':
                        reason = 'scope_or_checkpoint_rejection'
            if reason and approved:
                self.incident(root, approval_id=approved[-1], incident_id='incident:'+row.event.event_id,
                    reason=reason, now_ms=now_ms)
                if reason=='cancelled':
                    self.revoke(root,approval_id=approved[-1],user_action_id='revoke:'+row.event.event_id,now_ms=now_ms)
