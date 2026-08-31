"""Compatibility entry point for the real local-control backend.

Historically this file contained a separate demonstration API. Starting it on
port 32684 shadowed ``main.py`` and made newer routes appear missing. Keep the
familiar command, but always serve the production application.
"""

import uvicorn

from config import settings


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=bool(settings.debug),
        log_level="info",
    )
