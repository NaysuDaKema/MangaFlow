"""Console entry point: ``python run.py`` (equivalently ``uvicorn worker.main:app``).

Reads ``MANGAFLOW_WORKER_HOST`` / ``MANGAFLOW_WORKER_PORT`` (default ``8100``,
see ``docs/API.md`` section 11) and ``MANGAFLOW_LOG_LEVEL``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn

from worker.config import VERSION, get_settings, setup_logging


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    print(
        f"MangaFlow translation worker {VERSION} -> http://{settings.worker_host}:{settings.worker_port} "
        f"(device={settings.device}, mt_engine={settings.mt_engine}, cache={settings.cache_path})",
        file=sys.stderr,
    )
    uvicorn.run(
        "worker.main:app",
        host=settings.worker_host or "0.0.0.0",
        port=int(settings.worker_port or 8100),
        log_level=(settings.log_level or "info").lower(),
        reload=bool(settings.reload),
        workers=1,
        access_log=False,
    )


if __name__ == "__main__":
    main()
