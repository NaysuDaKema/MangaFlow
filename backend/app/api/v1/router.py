"""Aggregates every v1 router (mounted at ``/api/v1`` by ``create_app``).

``app/api/v1/plugins.py`` belongs to the plugin-host agent (the plugin sandbox). The
import is therefore **optional**: the backend must start and serve every other endpoint
before the sandbox lands, and picks the ``/plugins*`` router up automatically once the
module exists.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter

from app.api.v1 import (
    auth,
    catalog,
    chapters,
    dedup,
    home,
    library,
    meta,
    metrics,
    opds,
    proxy,
    settings,
    sources,
    subscriptions,
    sync,
    titles,
    translate,
)

logger = logging.getLogger("mangaflow.api.router")

api_router = APIRouter()
api_router.include_router(meta.router)
api_router.include_router(metrics.router)
api_router.include_router(sources.router)
api_router.include_router(catalog.router)
api_router.include_router(titles.router)
api_router.include_router(dedup.router)
api_router.include_router(chapters.router)
api_router.include_router(translate.router)
api_router.include_router(proxy.router)
api_router.include_router(auth.router)
api_router.include_router(library.router)
api_router.include_router(home.router)
api_router.include_router(settings.router)
api_router.include_router(subscriptions.router)
api_router.include_router(sync.router)
api_router.include_router(opds.router)

# --- plugin registry endpoints (owned by plugin-host-agent) -------------------
try:  # pragma: no cover - depends on whether the sandbox module has landed yet
    from app.api.v1 import plugins as plugins_module

    api_router.include_router(plugins_module.router)
except ImportError as exc:  # pragma: no cover - the sandbox is optional by design
    logger.warning(
        "app.api.v1.plugins is not available (%s); the /plugins endpoints are "
        "disabled until the plugin sandbox is installed",
        exc,
    )

__all__ = ["api_router"]
