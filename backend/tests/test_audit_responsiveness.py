"""The actual HTTP audit middleware must await persistence without blocking its loop."""
import ast
import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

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
