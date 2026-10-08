"""Test-only ASGI wrapper: retain all-thread stacks before an HTTP smoke timeout.

Production still starts main:app. This wrapper is selected only by the temporary
runtime test harness; it logs neither headers, request bodies nor response bodies.
"""
import faulthandler
import sys
import threading

from main import app as backend_app


async def app(scope, receive, send):
    if scope["type"] != "http":
        return await backend_app(scope, receive, send)

    def stalled_request():
        print("RUNTIME_SMOKE_SLOW_REQUEST", scope.get("method"), scope.get("path"),
              file=sys.stderr, flush=True)
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)

    # A separate OS thread still fires when synchronous work blocks the event loop.
    # Keep the existing client deadline at five seconds; diagnostics do not retry.
    watchdog = threading.Timer(4.0, stalled_request)
    watchdog.daemon = True
    watchdog.start()
    try:
        return await backend_app(scope, receive, send)
    finally:
        watchdog.cancel()
