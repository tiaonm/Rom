"""Packaged desktop entry point for the local FastAPI sidecar.

The Tauri bundle installs application files in a location that should be
treated as read-only.  Keep all relative runtime files and early startup
diagnostics under the current user's local application data directory.
"""

from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path


def _runtime_directory() -> Path:
    local_app_data = Path(
        os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    )
    runtime_directory = local_app_data / "AstraCoreControl" / "runtime"
    runtime_directory.mkdir(parents=True, exist_ok=True)
    return runtime_directory


def _write_startup_failure(runtime_directory: Path) -> None:
    log_directory = runtime_directory.parent / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / "sidecar-startup.log"
    with log_path.open("a", encoding="utf-8") as log_file:
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        log_file.write(f"\n[{timestamp}] FastAPI sidecar startup failed\n")
        traceback.print_exc(file=log_file)


def _ensure_output_streams(runtime_directory: Path) -> None:
    """Give console-oriented libraries a valid stream in windowless builds."""
    if sys.stdout is not None and sys.stderr is not None:
        return

    log_directory = runtime_directory.parent / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    console_log = (log_directory / "sidecar-console.log").open(
        "a", encoding="utf-8", buffering=1
    )
    if sys.stdout is None:
        sys.stdout = console_log
    if sys.stderr is None:
        sys.stderr = console_log


def main() -> None:
    runtime_directory = _runtime_directory()
    os.chdir(runtime_directory)
    _ensure_output_streams(runtime_directory)

    try:
        import uvicorn
        import main as backend_main

        uvicorn.run(
            backend_main.app,
            host=backend_main.settings.host,
            port=backend_main.settings.port,
            reload=False,
            log_level="info",
        )
    except BaseException:
        _write_startup_failure(runtime_directory)
        raise


if __name__ == "__main__":
    main()
