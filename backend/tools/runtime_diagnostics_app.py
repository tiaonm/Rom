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

    # A separate OS thread still fires when synchronous work blocks the event loop.
    # Keep the existing client deadline at five seconds; diagnostics do not retry.
    watchdog = threading.Timer(4.0, stalled_request)
    watchdog.daemon = True
    watchdog.start()
    try:
        return await backend_app(scope, receive, send)
    finally:
        watchdog.cancel()
