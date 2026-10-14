"""Repository profile states. Root Task transitions retain their original meaning."""
from domain.task_kernel import TaskStatus

ROOT_STATUS = {
    'preparing': TaskStatus.PLANNING, 'awaiting_scope': TaskStatus.AWAITING_APPROVAL,
    'running': TaskStatus.RUNNING, 'cancelling': TaskStatus.RUNNING,
    'cancelled': TaskStatus.CANCELLED, 'budget_exhausted': TaskStatus.PAUSED,
    'needs_clarification': TaskStatus.PAUSED, 'needs_authorization': TaskStatus.AWAITING_APPROVAL,
    'source_conflict': TaskStatus.PAUSED, 'needs_verification': TaskStatus.PAUSED,
    'verification_failed': TaskStatus.PAUSED, 'execution_failed': TaskStatus.FAILED,
    'awaiting_review': TaskStatus.VERIFYING, 'publishing': TaskStatus.VERIFYING,
    'publish_interrupted': TaskStatus.PAUSED, 'saved': TaskStatus.SUCCEEDED,
}
WAITING = {'budget_exhausted', 'needs_clarification', 'needs_authorization',
           'needs_verification', 'verification_failed'}
TERMINAL = {'cancelled', 'execution_failed', 'saved'}
TRANSITIONS = {
    'preparing': {'awaiting_scope', 'needs_clarification', 'needs_verification', 'execution_failed', 'cancelled'},
    'awaiting_scope': {'running', 'needs_authorization', 'needs_verification', 'cancelled'},
    'running': WAITING | {'cancelling', 'cancelled', 'source_conflict', 'execution_failed', 'awaiting_review'},
    'cancelling': {'cancelled', 'needs_verification', 'execution_failed'},
    'awaiting_review': {'publishing', 'source_conflict', 'needs_authorization', 'needs_verification', 'cancelled'},
    'publishing': {'saved', 'publish_interrupted'},
    'publish_interrupted': {'publishing', 'awaiting_review'},
    'source_conflict': {'cancelled'},
    **{s: {'running', 'needs_authorization', 'needs_clarification', 'needs_verification',
           'source_conflict', 'budget_exhausted', 'cancelled', 'execution_failed', 'awaiting_review'} - {s} for s in WAITING},
}


def root_route(current, target):
    """Only lifecycle-specific bridging; never bypass domain transition checks."""
    if current == target:
        return ()
    if target is TaskStatus.VERIFYING and current is TaskStatus.PAUSED:
        return (TaskStatus.PLANNING, TaskStatus.RUNNING, target)
    if target is TaskStatus.VERIFYING and current is TaskStatus.AWAITING_APPROVAL:
        return (TaskStatus.RUNNING, target)
    if target is TaskStatus.AWAITING_APPROVAL:
        if current is TaskStatus.VERIFYING:
            return (TaskStatus.PAUSED, TaskStatus.PLANNING, target)
        if current is TaskStatus.PAUSED:
            return (TaskStatus.PLANNING, target)
    if current is TaskStatus.PAUSED and target is TaskStatus.FAILED:
        return (TaskStatus.PLANNING, target)
    return (target,)
