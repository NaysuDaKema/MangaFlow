"""Runner: ``python run.py`` (equivalent to ``uvicorn app.main:app``).

Reads host/port/log level from the ``MANGAFLOW_`` settings and enables auto-reload in
development (``MANGAFLOW_ENV=dev``).
"""

from __future__ import annotations

import sys
from pathlib import Path

import uvicorn
from app.core.config import get_settings


def main() -> int:
    """Start uvicorn with the configured bind address."""
    backend_dir = Path(__file__).resolve().parent
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.env == "dev",
        reload_dirs=[str(backend_dir / "app")] if settings.env == "dev" else None,
        log_level=settings.log_level.lower(),
        access_log=settings.env == "dev",
        proxy_headers=True,
        forwarded_allow_ips="*" if settings.env == "dev" else "127.0.0.1",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
