"""Read-only aggregation of persisted facts; never executes or replays a task."""
from datetime import datetime, timezone
import json
from pathlib import Path
from sqlalchemy import select, func
from infrastructure.task_kernel_schema import tasks, task_events, tool_calls
from services.coding_workspace import CodingWorkspace
from services.report_understanding_service import redact_common_credentials


def stamp(value):
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def text(value):
    return redact_common_credentials(str(value or ''))[:500]


def safe_details(value):
    # Metadata only; callers must not pass source text, chat bodies or tokens.
    return json.loads(redact_common_credentials(json.dumps(value, ensure_ascii=False)))


class ActivityService:
    def __init__(self, task_store_provider, coding_root_provider, data_provider, network_provider=None, registry_provider=None):
        self.task_store_provider = task_store_provider
        self.coding_root_provider = coding_root_provider
        self.data_provider = data_provider
        self.network_provider = network_provider
        self.registry_provider = registry_provider

    def task_history(self, limit=20, page=1):
        from services.task_history_service import task_history
        return task_history(self, limit, page)

    def snapshot(self, limit=100):
        limit = max(1, min(limit, 200))
        items = []; unavailable = []; running = 0
        try:
            store = self.task_store_provider()
            if store is None:
                raise RuntimeError('not ready')
            with store.engine.connect() as connection:
                running += connection.scalar(select(func.count()).select_from(tasks).where(
                    tasks.c.status.in_(['running', 'verifying']))) or 0
                rows = connection.execute(select(task_events).order_by(
                    task_events.c.occurred_at.desc(), task_events.c.event_id.desc()).limit(limit)).mappings()
                for row in rows:
                    items.append({'id': 'event:' + row['event_id'], 'task_id': row['task_id'],
                        'source': 'trusted', 'name': '通用任务 · ' + row['task_id'][:8],
                        'operation': row['event_type'], 'status': 'recorded', 'tool': '',
                        'message': '任务状态事件；不等于工具执行成功',
                        'timestamp': stamp(row['occurred_at'])})
                tool_time = func.coalesce(tool_calls.c.finished_at, tool_calls.c.started_at, tasks.c.updated_at)
                rows = connection.execute(select(tool_calls, tool_time.label('activity_time')).join(
                    tasks, tool_calls.c.task_id == tasks.c.task_id).order_by(tool_time.desc(),
                    tool_calls.c.tool_call_id.desc()).limit(limit)).mappings()
                for row in rows:
                    items.append({'id': 'tool:' + row['tool_call_id'], 'task_id': row['task_id'],
                        'source': 'tool', 'name': row['tool_id'], 'tool': row['tool_id'],
                        'operation': '只读预演' if row['dry_run'] else '工具调用',
                        'status': row['status'], 'timestamp': stamp(row['activity_time']),
                        'details': safe_details({'resource_scope': json.loads(row['resource_scope_json']),
                            'parameter_hash': row['parameter_hash'], 'approval_id': row['approval_id'],
                            'dry_run': bool(row['dry_run']), 'started_at': stamp(row['started_at']),
                            'finished_at': stamp(row['finished_at']), 'error_code': row['error_code'],
                            'command_record': '此工具记录未包含原始命令；不得由任务文本推测'}),
                        'message': text(row['error_code']) or ('尚未执行' if not row['started_at'] else '状态来自工具调用记录')})
        except Exception:
            unavailable.append('V2 任务与工具记录')
        try:
            root = Path(self.coding_root_provider())
            if root.exists():
                store = CodingWorkspace(root)
                for entry in store.list_tasks(include_archived=True):
                    state = store.load(entry['task_id'], include_archived=True)
                    running += int(state['phase'] in {'running', 'cancelling', 'saving'})
                    for event in state['events'][-limit:]:
                        items.append({'id': f'coding:{state["task_id"]}:{event["sequence"]}',
                            'task_id': state['task_id'], 'source': 'coding', 'name': text(state['goal']),
                            'operation': event.get('operation') or '编程任务事件',
                            'tool': event.get('tool', ''), 'status': 'rejected' if event.get('operation') == 'patch.rejected' else event['phase'],
                            'details': safe_details(event.get('details', {'note': '旧事件没有保存操作详情，不追补推测数据'})),
                            'message': text(event['message']), 'timestamp': stamp(event['time'])})
        except Exception:
            unavailable.append('编程任务记录')
        try:
            data = self.data_provider()
            if data is None:
                raise RuntimeError('not ready')
            for row in data.get_automation_history(limit=limit):
                items.append({'id': 'legacy:' + str(row['history_id']), 'task_id': str(row['task_id']),
                    'source': 'legacy', 'name': text(row['task_name']), 'tool': '',
                    'operation': '旧版自动化记录', 'status': row['status'],
                    'message': text(row['message']), 'timestamp': stamp(row['created_at'])})
            for row in data.get_audit_logs(limit=limit, strict=True):
                items.append({'id': 'audit:' + str(row['id']), 'task_id': '', 'source': 'audit',
                    'name': text(row['action']), 'tool': '', 'operation': text(row['event_type']),
                    'status': str(row['result']), 'message': '持久化操作审计；未载入原始参数或隐私内容',
                    'timestamp': stamp(row['created_at'])})
        except Exception:
            unavailable.append('本地操作审计与旧版历史')
        if self.network_provider:
            try:
                for row in self.network_provider().recent_records(limit):
                    running += int(row['status'] == 'running')
                    items.append({'id': 'network:' + row['task_id'], 'task_id': row['task_id'],
                        'source': 'network', 'name': '公开搜索 · ' + row['provider'],
                        'tool': row['tool'], 'operation': '联网读取（不运行项目代码）',
                        'status': row['status'], 'message': text(row['message']),
                        'timestamp': stamp(row['finished_at'] or row['started_at'])})
            except Exception:
                unavailable.append('公开搜索执行记录')
        items.sort(key=lambda x: (x['timestamp'] or '', x['id']), reverse=True)
        return {'items': items[:limit], 'running_count': running if not unavailable else None,
                'unavailable_sources': unavailable, 'updated_at': stamp(datetime.now(timezone.utc)),
                'limit': limit, 'scope': '最近活动；工具行是当前状态，其余行是历史事件，不作为执行次数统计'}
