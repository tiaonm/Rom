"""Task-centric persisted history. Background HTTP audits never consume task slots."""
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import select
from infrastructure.task_kernel_schema import tasks, task_payloads, tool_calls, task_events, repository_task_projections
from services.coding_workspace import CodingWorkspace
from services.activity_service import text, stamp, safe_details


def readable(value):
    return re.sub(r'app-[0-9a-f]{32,64}', '所选应用', text(value), flags=re.I)


def task_history(service, limit, page):
    limit = max(1, min(limit, 200)); page = max(1, page)
    end = page * limit
    candidates = []; unavailable = []; registry_names = {}
    if service.registry_provider:
        try:
            registry = service.registry_provider()
            for name, path in registry.get_index().items():
                registry_names[registry.application_id(name, path)] = (text(name), text(path))
            for name, entry in registry.load_preferences().get('allowed_apps', {}).items():
                if isinstance(entry, dict) and entry.get('path'):
                    registry_names[registry.application_id(name, entry['path'])] = (text(name), text(entry['path']))
        except Exception:
            unavailable.append('软件名称索引')
    store = None
    try:
        store = service.task_store_provider()
        if store is None: raise RuntimeError('not ready')
        with store.engine.connect() as con:
            rows = con.execute(select(tasks, task_payloads.c.content, task_payloads.c.status.label('payload_status'),
                repository_task_projections.c.state.label('repository_state'))
                .outerjoin(task_payloads, tasks.c.goal_payload_ref == task_payloads.c.payload_ref)
                .outerjoin(repository_task_projections, tasks.c.task_id == repository_task_projections.c.task_id)
                .order_by(tasks.c.updated_at.desc(), tasks.c.task_id.desc()).limit(end + 1)).mappings()
            for row in rows:
                goal = row['content'].decode('utf-8', errors='replace') if row['content'] and row['payload_status'] == 'available' else '任务目标已移除'
                candidates.append({'id': 'trusted:' + row['task_id'], 'task_id': row['task_id'], 'source': 'trusted',
                    'name': readable(goal), 'status': row['repository_state'] or row['status'], 'timestamp': stamp(row['updated_at'])})
    except Exception:
        unavailable.append('通用任务')
    coding = None
    try:
        coding = CodingWorkspace(service.coding_root_provider())
        for row in coding.list_tasks(include_archived=True):
            candidates.append({'id': 'coding:' + row['task_id'], 'task_id': row['task_id'], 'source': 'coding',
                'name': readable(row['goal']), 'status': row['phase'], 'timestamp': stamp(row['updated_at'])})
    except Exception:
        unavailable.append('编程任务')
    network = {}
    if service.network_provider:
        try:
            for row in service.network_provider().recent_records(end + 1):
                network[row['task_id']] = row
                candidates.append({'id': 'network:' + row['task_id'], 'task_id': row['task_id'], 'source': 'network',
                    'name': '公开新闻搜索 · ' + row['provider'], 'status': row['status'],
                    'timestamp': stamp(row['finished_at'] or row['started_at'])})
        except Exception:
            unavailable.append('新闻搜索任务')
    candidates.sort(key=lambda r: (r['timestamp'] or '', r['id']), reverse=True)
    selected = candidates[(page - 1) * limit:end]
    for group in selected:
        group.update(events=[], tools=[], locations=[], saved_files=[], storage_note='未记录项目文件保存；不能将执行成功等同于生成文件')
        try:
            if group['source'] == 'coding':
                state = coding.load(group['task_id'], include_archived=True)
                group['locations'] = [text(state['target_path'])]
                group['tools'] = sorted({text(e['tool']) for e in state['events'] if e.get('tool')})
                group['saved_files'] = (state.get('publish_journal') or {}).get('completed', [])
                group['storage_note'] = '工作副本：' + str(coding.directory(group['task_id'])) + '；目标目录须确认保存后才写入'
                group['events_truncated'] = len(state['events']) > 200
                for e in state['events'][-200:]:
                    group['events'].append({'id': f'{group["id"]}:{e["sequence"]}', 'task_id': group['task_id'],
                        'source': 'coding', 'name': group['name'], 'tool': e.get('tool', ''),
                        'operation': e.get('operation', ''), 'status': 'rejected' if e.get('operation') == 'patch.rejected' else e['phase'],
                        'message': text(e['message']), 'timestamp': stamp(e['time']), 'details': safe_details(e.get('details', {}))})
            elif group['source'] == 'network':
                row = network[group['task_id']]
                group['tools'] = ['公开新闻搜索（' + row['provider'] + '）']
                group['storage_note'] = '搜索结果与执行记录：' + str(Path(service.network_provider().root_provider()) / (row['task_id'] + '.json'))
                group['result_titles'] = [text(r['title']) for r in row.get('items', [])]
                group['events'] = [{'id': group['id'] + ':start', 'source': 'network', 'status': 'running',
                    'message': '已开始向授权的公开新闻源查询', 'timestamp': stamp(row['started_at'])}]
                if row.get('finished_at') or row['status'] != 'running':
                    group['events'].append({'id': group['id'] + ':result', 'source': 'network', 'status': row['status'],
                        'message': text(row['message']), 'timestamp': group['timestamp']})
            else:
                with store.engine.connect() as con:
                    events = list(con.execute(select(task_events).where(task_events.c.task_id == group['task_id'])
                        .order_by(task_events.c.sequence.desc()).limit(201)).mappings())
                    group['events_truncated'] = len(events) > 200
                    for e in reversed(events[:200]):
                        group['events'].append({'id': e['event_id'], 'task_id': group['task_id'], 'source': 'trusted',
                            'operation': e['event_type'], 'status': 'recorded', 'timestamp': stamp(e['occurred_at']),
                            'message': {'task.created': '任务已创建', 'task.completed': '任务已完成', 'task.cancelled': '任务已停止'}.get(e['event_type'], '任务阶段已更新；具体操作见同任务的工具步骤')})
                    for call in con.execute(select(tool_calls).where(tool_calls.c.task_id == group['task_id'])
                            .order_by(tool_calls.c.started_at, tool_calls.c.tool_call_id)).mappings():
                        scopes = json.loads(call['resource_scope_json'])
                        app = next((registry_names.get(s.split(':', 1)[1]) for s in scopes if s.startswith('application:')), None)
                        tool_label = ('打开 ' + app[0] if app else '打开所选软件') if call['tool_id'] == 'application.launch' else {
                            'file.organize': '文件整理', 'materials.digest': '资料汇总', 'project.inspect': '项目检查'}.get(call['tool_id'], call['tool_id'])
                        group['tools'].append(tool_label)
                        if app: group['locations'].append(app[1])
                        group['locations'] += [text(s.split(':', 1)[1]) for s in scopes if s.startswith(('directory:', 'file:'))]
                        group['events'].append({'id': call['tool_call_id'], 'task_id': group['task_id'], 'source': 'tool',
                            'name': tool_label, 'tool': tool_label, 'operation': '只读预演' if call['dry_run'] else '工具调用',
                            'status': call['status'], 'timestamp': stamp(call['finished_at'] or call['started_at']) or group['timestamp'],
                            'message': tool_label + ('：仅预演，未执行正式操作' if call['dry_run'] else '：尚未开始执行' if not call['started_at'] else '：执行结果见本步骤状态'),
                            'details': safe_details({'resource_scope': scopes, 'application_name': app[0] if app else None,
                                'dry_run': bool(call['dry_run']), 'approval_id': call['approval_id'], 'error_code': call['error_code'],
                                'started_at': stamp(call['started_at']), 'finished_at': stamp(call['finished_at'])})})
                database = str(store.engine.url.database) if store.engine.url.get_backend_name() == 'sqlite' else '本地任务数据库'
                group['storage_note'] = '任务和审批记录：' + database + '；本记录未提供输出文件位置，不能据此认定已生成文件'
            group['tools'] = list(dict.fromkeys(group['tools']))
            group['locations'] = list(dict.fromkeys(group['locations']))
            group['events'].sort(key=lambda r: (r.get('timestamp') or '', r['id']))
        except Exception:
            group['detail_error'] = '该任务部分详情读取失败，已有记录仍保留'
    return {'items': selected, 'has_more': len(candidates) > end, 'page': page,
        'unavailable_sources': unavailable, 'updated_at': stamp(datetime.now(timezone.utc))}
