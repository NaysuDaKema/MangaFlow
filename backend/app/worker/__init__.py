"""Update worker package (D-10).

``app.worker.scheduler`` runs the periodic crawl inside the API process;
``python -m app.worker`` (``app/worker/__main__.py``) runs it as a separate process that
shares the same business logic and uses ``job_locks`` so replicas never double-crawl.
"""

from __future__ import annotations

from app.worker.scheduler import UpdateScheduler, start_scheduler, stop_scheduler

__all__ = ["UpdateScheduler", "start_scheduler", "stop_scheduler"]
