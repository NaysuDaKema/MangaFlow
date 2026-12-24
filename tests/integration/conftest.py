"""Fixtures for the MangaFlow integration suite.

The suite runs the **real** backend application in-process (``httpx.ASGITransport``,
so no socket is opened for the API) against the **real** translation worker, started as
a subprocess in its own virtualenv.  The only content source is a loopback HTTP server
serving synthetic PNG pages (``tests/integration/fakes.py``).

Interpreter used for the worker: ``MANGAFLOW_TEST_TRANSLATOR_PYTHON`` when set, else
``translator/.venv-verify`` (Windows layout first, then POSIX), else the interpreter
running pytest (the CI job installs both dependency sets into one environment).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
TRANSLATOR_DIR = REPO_ROOT / "translator"
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# The environment must be sane before ``app.core.config`` is imported anywhere.
os.environ["MANGAFLOW_ENV"] = "test"
os.environ["MANGAFLOW_HOST"] = "127.0.0.1"
os.environ["MANGAFLOW_SECRET_KEY"] = "integration-secret-key"
os.environ["MANGAFLOW_RATE_LIMIT_ENABLED"] = "false"
os.environ["MANGAFLOW_LOG_LEVEL"] = "WARNING"
os.environ["MANGAFLOW_SOURCES"] = ""
os.environ["MANGAFLOW_UPDATE_ENABLED"] = "false"
os.environ["MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS"] = "true"

from app.core.config import Settings, get_settings
from app.main import create_app
from app.plugin_host.config import reset_plugin_settings_cache
from fakes import PageServer, free_port, install_fake_sources

#: Environment shared by every application built by :func:`make_app`.
DEFAULT_APP_ENV: dict[str, str] = {
    "MANGAFLOW_ENV": "test",
    "MANGAFLOW_HOST": "127.0.0.1",
    "MANGAFLOW_SECRET_KEY": "integration-secret-key",
    "MANGAFLOW_RATE_LIMIT_ENABLED": "false",
    "MANGAFLOW_LOG_LEVEL": "WARNING",
    "MANGAFLOW_SOURCES": "",
    "MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS": "true",
    "MANGAFLOW_TRANSLATOR_ENABLED": "true",
    "MANGAFLOW_UPDATE_ENABLED": "false",
    "MANGAFLOW_DEDUP_ENABLED": "true",
    "MANGAFLOW_DEDUP_AUTO_THRESHOLD": "0.92",
    "MANGAFLOW_DEDUP_REVIEW_THRESHOLD": "0.72",
    "MANGAFLOW_SYNC_ENABLED": "true",
    "MANGAFLOW_SYNC_TRANSPORTS": "http,folder,git,opds",
    "MANGAFLOW_OPDS_ENABLED": "true",
    "MANGAFLOW_API_VERSION": "2",
    "MANGAFLOW_UPDATE_MAX_PAGES": "1",
    "MANGAFLOW_UPDATE_INTERVAL_MINUTES": "60",
}


def _worker_python() -> Path:
    """Interpreter that can import ``worker.main``."""
    override = os.environ.get("MANGAFLOW_TEST_TRANSLATOR_PYTHON")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    candidates.extend(
        [
            TRANSLATOR_DIR / ".venv-verify" / "Scripts" / "python.exe",
            TRANSLATOR_DIR / ".venv-verify" / "bin" / "python",
            Path(sys.executable),
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


@pytest.fixture(scope="session")
def page_server() -> Iterator[PageServer]:
    """Loopback HTTP server with the synthetic pages (the fake content source)."""
    server = PageServer().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="session")
def translator_worker(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Start ``translator/worker`` as a real uvicorn process and yield its base URL."""
    python = _worker_python()
    probe = subprocess.run(
        [str(python), "-c", "import uvicorn, worker.main"],
        cwd=str(TRANSLATOR_DIR),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if probe.returncode != 0:
        pytest.skip(
            f"the translation worker cannot start with {python}: "
            f"{probe.stderr.strip()[-400:]}",
        )

    port = free_port()
    cache_dir = tmp_path_factory.mktemp("translator-cache")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("MANGAFLOW_")}
    env.update(
        {
            "MANGAFLOW_MT_ENGINE": "echo",
            "MANGAFLOW_DEVICE": "cpu",
            "MANGAFLOW_LOG_LEVEL": "WARNING",
            "MANGAFLOW_ALLOW_PRIVATE_IMAGE_HOSTS": "true",
            "MANGAFLOW_CACHE_DIR": str(cache_dir),
            "MANGAFLOW_WORKER_PORT": str(port),
            "PYTHONUNBUFFERED": "1",
        }
    )
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    log_path = EVIDENCE_DIR / "translator-worker.log"
    log_handle = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            str(python),
            "-m",
            "uvicorn",
            "worker.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(TRANSLATOR_DIR),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 90
    ready = False
    with httpx.Client(timeout=3.0) as probe_client:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                if probe_client.get(f"{url}/health").status_code == 200:
                    ready = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
    if not ready:
        log_handle.flush()
        process.terminate()
        with contextlib.suppress(Exception):
            process.wait(timeout=10)
        log_handle.close()
        pytest.fail(f"translation worker never became healthy at {url}; log: {log_path}")
    try:
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:  # pragma: no cover - stubborn process
            process.kill()
        log_handle.close()


@pytest_asyncio.fixture
async def make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    page_server: PageServer,
    translator_worker: str,
) -> AsyncIterator[Any]:
    """Factory building a fully started application with isolated storage."""

    stack = contextlib.AsyncExitStack()
    created: list[Any] = []

    async def _factory(**overrides: Any) -> Any:
        index = len(created)
        env = dict(DEFAULT_APP_ENV)
        env.update({key: str(value) for key, value in overrides.items()})
        monkeypatch.setenv(
            "MANGAFLOW_DATABASE_URL",
            f"sqlite+aiosqlite:///{(tmp_path / f'app{index}.db').as_posix()}",
        )
        monkeypatch.setenv("MANGAFLOW_CACHE_DIR", str(tmp_path / f"cache{index}"))
        monkeypatch.setenv("MANGAFLOW_PLUGINS_DIR", str(tmp_path / f"plugins{index}"))
        monkeypatch.setenv("MANGAFLOW_SYNC_FOLDER", str(tmp_path / f"sync{index}"))
        monkeypatch.setenv("MANGAFLOW_TRANSLATOR_URL", translator_worker)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        # ``app.api.deps`` resolves Settings through the process-wide cache.
        get_settings.cache_clear()
        reset_plugin_settings_cache()
        application = create_app(Settings())
        await stack.enter_async_context(application.router.lifespan_context(application))
        created.append(application)
        return application

    try:
        yield _factory
    finally:
        await stack.aclose()
        get_settings.cache_clear()
        reset_plugin_settings_cache()


@pytest_asyncio.fixture
async def app(make_app: Any, page_server: PageServer) -> Any:
    """A started application with the two fixture sources registered."""
    application = await make_app()
    application.state.fake_sources = install_fake_sources(application, page_server)
    return application


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[AsyncClient]:
    """Async HTTP client bound to the application through ``ASGITransport``."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test/api/v1") as http:
        yield http


@pytest_asyncio.fixture
async def open_client() -> AsyncIterator[Any]:
    """Factory opening an ``ASGITransport`` client for a custom application."""
    opened: list[AsyncClient] = []

    async def _open(application: Any) -> AsyncClient:
        http = AsyncClient(
            transport=ASGITransport(app=application), base_url="http://test/api/v1"
        )
        opened.append(http)
        return http

    try:
        yield _open
    finally:
        for http in opened:
            await http.aclose()


@pytest_asyncio.fixture
async def update_app(make_app: Any, page_server: PageServer) -> Any:
    """An application with the update worker enabled and both fixture sources."""
    application = await make_app(MANGAFLOW_UPDATE_ENABLED="true")
    application.state.fake_sources = install_fake_sources(application, page_server)
    return application


@pytest_asyncio.fixture
async def update_client(update_app: Any, open_client: Any) -> AsyncClient:
    """Client bound to :func:`update_app`."""
    return await open_client(update_app)


@pytest_asyncio.fixture
async def upsert_secret() -> Any:
    """Insert a row into ``secrets`` and return the plaintext marker."""

    async def _insert(application: Any, marker: str = "PLAINTEXT-SECRET-MARKER") -> str:
        from app.core.timeutil import utcnow
        from app.db.models_v2 import Secret

        async with application.state.database.session() as session:
            session.add(
                Secret(
                    scope="profile",
                    key="api_key",
                    value_encrypted=marker.encode("utf-8"),
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
            )
        return marker

    return _insert


@pytest_asyncio.fixture
async def token(client: AsyncClient) -> str:
    """A real local bearer token (``POST /auth/local``)."""
    response = await client.post("/auth/local", json={"device_id": "integration-device"})
    assert response.status_code == 200, response.text
    return str(response.json()["token"])
