"""Test-only ASGI wrapper: retain all-thread stacks before an HTTP smoke timeout.

Production still starts main:app. This wrapper is selected only by the temporary
runtime test harness; it logs neither headers, request bodies nor response bodies.
"""
import asyncio
import faulthandler
import os
import sys
import threading
import time
import json
import traceback
import weakref

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

# Test-only lifetimes distinguish a retained reader from a slow commit.
# Weak references never keep a cursor/connection alive. No SQL or parameters.
import sqlite3
_records = weakref.WeakSet()
_cursors = weakref.WeakSet()
_diagnostic_lock = threading.Lock()


class DiagnosticCursor(sqlite3.Cursor):
    pending_rows = False
    frames = ()

    def execute(self, *args, **kwargs):
        result = super().execute(*args, **kwargs)
        self.pending_rows = self.description is not None
        if self.pending_rows:
            self.frames = [(frame.filename.rsplit('backend', 1)[-1], frame.lineno, frame.name)
                for frame in traceback.extract_stack() if 'backend' in frame.filename
                and 'runtime_diagnostics_app' not in frame.filename][-6:]
            with _diagnostic_lock:
                _cursors.add(self)
        return result

    def fetchone(self):
        row = super().fetchone()
        if row is None:
            self.pending_rows = False
        return row

    def fetchall(self):
        rows = super().fetchall()
        self.pending_rows = False
        return rows

    def fetchmany(self, *args, **kwargs):
        rows = super().fetchmany(*args, **kwargs)
        if not rows:
            self.pending_rows = False
        return rows

    def close(self):
        result = super().close()
        self.pending_rows = False
        return result


class DiagnosticConnection(sqlite3.Connection):
    def cursor(self, *args, **kwargs):
        kwargs.setdefault('factory', DiagnosticCursor)
        return super().cursor(*args, **kwargs)


@event.listens_for(Engine, 'do_connect')
def track_factory(dialect, record, args, kwargs):
    if dialect.name == 'sqlite':
        kwargs.setdefault('factory', DiagnosticConnection)


@event.listens_for(Pool, 'connect')
def track_connection(connection, record):
    with _diagnostic_lock:
        _records.add(record)


@event.listens_for(Pool, 'checkout')
def track_checkout(connection, record, proxy):
    record.info['diagnostic_checkout'] = (time.monotonic(), threading.get_ident())


@event.listens_for(Pool, 'checkin')
def track_checkin(connection, record):
    record.info.pop('diagnostic_checkout', None)


def dump_database_state():
    with _diagnostic_lock:
        records, cursors = list(_records), list(_cursors)
    connections = []
    for record in records:
        connection = record.dbapi_connection
        if connection is not None:
            connections.append({'id': id(connection), 'in_transaction': getattr(connection, 'in_transaction', None),
                                'checkout': record.info.get('diagnostic_checkout')})
    readers = [{'connection_id': id(cursor.connection), 'frames': cursor.frames}
               for cursor in cursors if cursor.pending_rows]
    print('RUNTIME_SMOKE_DATABASE_STATE', json.dumps({'connections': connections, 'open_results': readers}),
          file=sys.stderr, flush=True)


if os.environ.get("ASTRACORE_TEST_DIAGNOSTIC_APP") == "p0":
    from tools.p0_fixture_app import app as backend_app
else:
    from main import app as backend_app


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        stopped = threading.Event()
        last_tick = [time.monotonic()]

        async def heartbeat():
            while True:
                last_tick[0] = time.monotonic()
                await asyncio.sleep(0.2)

        def event_loop_watchdog():
            while not stopped.wait(4):
                if time.monotonic() - last_tick[0] >= 4:
                    print("RUNTIME_SMOKE_EVENT_LOOP_STALLED", file=sys.stderr, flush=True)
                    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)

        pulse = asyncio.create_task(heartbeat())
        monitor = threading.Thread(target=event_loop_watchdog, daemon=True)
        monitor.start()
        try:
            return await backend_app(scope, receive, send)
        finally:
            stopped.set()
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
    if scope["type"] != "http":
        return await backend_app(scope, receive, send)

    def stalled_request():
        print("RUNTIME_SMOKE_SLOW_REQUEST", scope.get("method"), scope.get("path"),
              file=sys.stderr, flush=True)
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        dump_database_state()

    # A separate OS thread still fires when synchronous work blocks the event loop.
    # Keep the existing client deadline at five seconds; diagnostics do not retry.
    watchdog = threading.Timer(2.0, stalled_request)
    watchdog.daemon = True
    watchdog.start()
    try:
        return await backend_app(scope, receive, send)
    finally:
        watchdog.cancel()
