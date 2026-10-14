"""A real SQLite reader blocks commit while HTTP must still make progress."""
import asyncio
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest

from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.v2.orchestrations import create_orchestration_router


class OrchestrationResponsivenessTests(unittest.TestCase):
    def exercise(self, approval):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / 'busy.db')
            with closing(sqlite3.connect(database)) as setup:
                setup.execute('CREATE TABLE test_value (value INTEGER)')
                setup.execute('INSERT INTO test_value VALUES (0)')
                setup.commit()
            reader = sqlite3.connect(database)
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM test_value').fetchall()
            entered, committed = threading.Event(), threading.Event()
            worker_threads = []

            class Service:
                def start(self, **kwargs):
                    worker_threads.append(threading.get_ident())
                    with closing(sqlite3.connect(database, timeout=1)) as writer:
                        writer.execute('UPDATE test_value SET value=1')
                        entered.set()
                        # Real rollback-journal commit waits for the held reader.
                        writer.commit()
                        committed.set()
                    return {'committed': True}

                def approve(self, task_id, **kwargs):
                    return self.start(**kwargs)

            app = FastAPI()
            app.include_router(create_orchestration_router(service_provider=lambda: Service()))

            @app.get('/test/pulse')
            async def pulse():
                return {'alive': True}

            async def request(method, path, body=None):
                messages = []
                encoded = json.dumps(body).encode() if body is not None else b''

                async def receive():
                    return {'type': 'http.request', 'body': encoded, 'more_body': False}

                async def send(message):
                    messages.append(message)

                await app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
                    'method': method, 'path': path, 'raw_path': path.encode(), 'root_path': '',
                    'scheme': 'http', 'query_string': b'', 'server': ('test', 80), 'client': ('127.0.0.1', 1),
                    'headers': [(b'content-type', b'application/json'),
                                (b'idempotency-key', b'test-lock-competition'),
                                (b'x-local-control-session', b'test-session')]}, receive, send)
                return messages[0]['status'], json.loads(b''.join(m.get('body', b'') for m in messages))

            async def run():
                path = '/api/v2/tasks/test/orchestration/approve' if approval else '/api/v2/orchestrations'
                body = {} if approval else {'goal': 'test', 'template_id': 'project.inspect', 'intent': {}}
                task = asyncio.create_task(request('POST', path, body))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.assertFalse(committed.is_set())
                    self.assertFalse(task.done(), 'commit must still wait for the independent reader')
                    response = await asyncio.wait_for(request('GET', '/test/pulse'), timeout=0.5)
                    self.assertEqual((200, {'alive': True}), response)
                    self.assertNotEqual(threading.get_ident(), worker_threads[0])
                finally:
                    reader.rollback()
                    result = await asyncio.gather(task, return_exceptions=True)
                self.assertFalse(isinstance(result[0], Exception), result[0])
                self.assertEqual(200, result[0][0])
                self.assertTrue(committed.is_set())
            try:
                asyncio.run(run())
                with closing(sqlite3.connect(database)) as check:
                    self.assertEqual(1, check.execute('SELECT value FROM test_value').fetchone()[0])
            finally:
                reader.close()

    def test_create_commit_does_not_block_event_loop(self):
        self.exercise(False)

    def test_approval_commit_does_not_block_event_loop(self):
        self.exercise(True)
