"""The actual HTTP audit middleware must await persistence without blocking its loop."""
import ast
import asyncio
import sys
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from starlette.requests import Request


class AuditResponsivenessTests(unittest.TestCase):
    def exercise(self, error):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / 'audit.db')
            with closing(sqlite3.connect(database)) as setup:
                setup.execute('CREATE TABLE audit (value INTEGER)')
                setup.commit()
            with closing(sqlite3.connect(database)) as reader:
                reader.execute('BEGIN')
                reader.execute('SELECT * FROM audit').fetchall()
                entered, committed = threading.Event(), threading.Event()
                threads = []
                records = []
                def persist(*args):
                    threads.append(threading.get_ident())
                    with closing(sqlite3.connect(database, timeout=2)) as writer:
                        writer.execute('INSERT INTO audit VALUES (1)')
                        entered.set()
                        writer.commit()
                        records.append(args)
                        committed.set()
                # Load exactly the production functions without starting main's global services.
                tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
                functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name in {'audit_program_requests', 'describe_request_client', 'describe_program_operation'}]
                for node in functions:
                    node.decorator_list = []
                namespace = {'Request': Request, 'time': time, 'security_sandbox': SimpleNamespace(audit_operation=persist)}
                exec(compile(ast.Module(body=functions, type_ignores=[]), '<actual audit middleware>', 'exec'), namespace)
                request = Request({'type': 'http', 'method': 'POST', 'path': '/api/v2/repository-evaluations',
                    'scheme': 'http', 'server': ('127.0.0.1', 80), 'query_string': b'', 'headers': []})
                class HandlerFailure(RuntimeError):
                    pass
                async def handler(request):
                    if error:
                        raise HandlerFailure('synthetic handler failure')
                    return SimpleNamespace(status_code=200)
                async def run():
                    task = asyncio.create_task(namespace['audit_program_requests'](request, handler))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        self.assertFalse(committed.is_set())
                        self.assertFalse(task.done(), 'response must await audit commit')
                        self.assertNotEqual(threading.get_ident(), threads[0])
                        await asyncio.wait_for(asyncio.sleep(0), timeout=.5)
                    finally:
                        reader.rollback()
                        result = await asyncio.gather(task, return_exceptions=True)
                    self.assertTrue(committed.is_set())
                    self.assertEqual(1, len(records))
                    self.assertEqual(not error, records[0][1])
                    if error:
                        self.assertIsInstance(result[0], HandlerFailure)
                    else:
                        self.assertEqual(200, result[0].status_code)
                asyncio.run(run())

    def test_success_audit_commit_keeps_event_loop_responsive(self):
        self.exercise(False)

    def test_error_audit_commit_keeps_event_loop_responsive(self):
        self.exercise(True)


class EmptyLeaseAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_host_confirmed_empty_poll_skips_audit(self):
        # Use the production route + middleware together: client headers/body
        # cannot set request.state, and rejected polls must still be recorded.
        from fastapi import FastAPI
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from api.v2 import execution_jobs

        records = []
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
        functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in {'audit_program_requests', 'describe_request_client', 'describe_program_operation'}]
        for node in functions:
            node.decorator_list = []
        namespace = {'Request': Request, 'time': time,
            'security_sandbox': SimpleNamespace(audit_operation=lambda *args: records.append(args))}
        exec(compile(ast.Module(body=functions, type_ignores=[]), '<actual audit middleware>', 'exec'), namespace)
        leased = [None]
        service = SimpleNamespace(lease_next=lambda *args, **kwargs: leased[0], execution_envelope=lambda _: {})
        app = FastAPI()
        app.include_router(execution_jobs.create_execution_job_router(service_provider=lambda: service,
            journal_service_provider=lambda: None, process_journal_service_provider=lambda: None))
        app.middleware('http')(namespace['audit_program_requests'])
        async def post(path, *, headers, json):
            import json as codec
            messages, finished = [], asyncio.Event()
            delivered = False
            async def receive():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type': 'http.request', 'body': codec.dumps(json).encode(), 'more_body': False}
                await finished.wait()
                return {'type': 'http.disconnect'}
            async def send(message):
                messages.append(message)
                if message['type'] == 'http.response.body' and not message.get('more_body', False):
                    finished.set()
            await app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
                'method': 'POST', 'path': path, 'raw_path': path.encode(), 'root_path': '',
                'scheme': 'http', 'query_string': b'', 'server': ('test', 80), 'client': ('127.0.0.1', 1),
                'headers': [(b'content-type', b'application/json'),
                    *((k.lower().encode(), v.encode()) for k, v in headers.items())]}, receive, send)
            body = codec.loads(b''.join(m.get('body', b'') for m in messages))
            return SimpleNamespace(status_code=messages[0]['status'], json=lambda: body)

        headers = {'X-Worker-ID': 'fixture', 'X-Worker-Profile': 'read_only'}
        path = '/api/v2/execution-jobs/lease'
        body = {'worker_profile': 'read_only'}
        response = await post(path, headers=headers, json=body)
        self.assertEqual(200, response.status_code)
        self.assertIsNone(response.json()['data'])
        self.assertEqual([], records)

        response = await post(path, headers=headers, json={'worker_profile': 'other'})
        self.assertEqual(403, response.status_code)
        self.assertEqual(1, len(records))
        self.assertFalse(records[-1][1])

        leased[0] = SimpleNamespace(job=object(), lease_token='fixture-token')
        with patch.object(execution_jobs, '_job_data', return_value={'job_id': 'fixture-job'}):
            response = await post(path, headers={**headers, 'empty_execution_lease': 'true'},
                json={**body, 'empty_execution_lease': True})
        self.assertEqual(200, response.status_code)
        self.assertEqual('fixture-job', response.json()['data']['job']['job_id'])
        self.assertEqual(2, len(records), 'client-supplied flags must not suppress a real lease audit')
        self.assertTrue(records[-1][1])

        def fail(*args, **kwargs):
            raise execution_jobs.TaskStoreError('synthetic queue failure')
        service.lease_next = fail
        response = await post(path, headers=headers, json=body)
        self.assertGreaterEqual(response.status_code, 400)
        self.assertEqual(3, len(records))
        self.assertFalse(records[-1][1])
