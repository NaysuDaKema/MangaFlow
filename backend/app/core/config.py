"""Application settings.

Every value is read from the environment with the ``MANGAFLOW_`` prefix; see
``.env.example`` and ``docs/API.md`` section 11 for the documented set.
:func:`get_settings` is cached, so the whole process shares one settings object.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: ``backend/`` directory (the directory that contains ``app/``).
BACKEND_DIR: Path = Path(__file__).resolve().parents[2]
#: ``backend/app/`` directory.
APP_DIR: Path = BACKEND_DIR / "app"


def resolve_path(value: str) -> Path:
    """Resolve ``value`` against the backend directory unless it is absolute.

    Relative paths in ``.env`` are therefore stable regardless of the current
    working directory of the process that launched uvicorn.
    """
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (BACKEND_DIR / path).resolve()


class Settings(BaseSettings):
    """Runtime configuration for the MangaFlow backend."""

    model_config = SettingsConfigDict(
        env_prefix="MANGAFLOW_",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- application -----------------------------------------------------
    app_name: str = "MangaFlow"
    version: str = "1.0.0"
    api_version: int = 2
    env: Literal["dev", "prod", "test"] = "dev"
    host: str = "0.0.0.0"
    port: int = 8000
    docs_enabled: bool = True
    log_level: str = "INFO"
    log_json: bool = False

    # --- database --------------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./data/mangaflow.db"
    db_echo: bool = False
    alembic_autoupgrade: bool = True

    # --- http / cors -----------------------------------------------------
    cors_origins: str = "http://localhost,http://127.0.0.1"
    http_timeout: float = 20.0
    user_agent: str = "MangaFlow/1.0 (+self-hosted)"
    max_connections: int = 32

    # --- auth ------------------------------------------------------------
    secret_key: str = "change-me-in-production"
    token_ttl_seconds: int = 60 * 60 * 24 * 30  # 30 days

    # --- translation worker ---------------------------------------------
    translator_url: str = "http://127.0.0.1:8100"
    translator_enabled: bool = True
    translator_timeout: float = 180.0
    translator_health_timeout: float = 3.0
    translator_retries: int = 2
    translator_batch_concurrency: int = 4

    @field_validator("translator_url")
    @classmethod
    def _normalise_translator_url(cls, value: str) -> str:
        """Дописать схему, если её нет.

        На Render адрес воркера приходит из ``fromService: property: hostport``
        и выглядит как ``mangaflow-translator:10000`` — без схемы. httpx такой
        URL не примет («unknown url type»), поэтому нормализуем здесь, а не
        требуем от пользователя писать схему вручную в Blueprint, где
        интерполяция переменных не поддерживается.
        """
        value = (value or "").strip().rstrip("/")
        if not value:
            return value
        if "://" not in value:
            return f"http://{value}"
        return value

    @field_validator("database_url")
    @classmethod
    def _normalise_database_url(cls, value: str) -> str:
        """Привести URL БД к драйверу, который реально установлен.

        Render (и большинство PaaS) отдают ``DATABASE_URL`` вида
        ``postgresql://user:pass@host/db`` — **без указания драйвера**.
        Приложение асинхронное (``AsyncSession``), поэтому SQLAlchemy нужен
        ``postgresql+asyncpg://``; на голом ``postgresql://`` он выбирает
        синхронный psycopg и падает на старте:

            ModuleNotFoundError: No module named 'psycopg'
            ERROR uvicorn.error: Application startup failed. Exiting.

        Заодно переименовываем ``sslmode`` в ``ssl``: asyncpg не понимает
        libpq-параметр и падает на неизвестном аргументе connect().
        """
        value = (value or "").strip()
        if not value:
            return value
        if value.startswith("postgres://"):
            value = "postgresql" + value[len("postgres"):]
        if value.startswith("postgresql://"):
            value = "postgresql+asyncpg://" + value[len("postgresql://"):]
        if value.startswith("postgresql+asyncpg"):
            value = value.replace("sslmode=", "ssl=")
        return value

    # --- caches ----------------------------------------------------------
    cache_dir: str = "./data/cache"
    cache_ttl_seconds: int = 86400
    cache_max_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GiB
    chapter_cache_ttl_seconds: int = 3600
    image_max_bytes: int = 25 * 1024 * 1024
    image_webp_quality: int = 82

    # --- rate limiting ---------------------------------------------------
    rate_limit_enabled: bool = True
    rate_limit_per_minute: int = 120
    rate_limit_burst: int = 0  # 0 -> derive from per-minute value
    rate_limit_sweep_seconds: float = 300.0
    rate_limit_idle_seconds: float = 600.0
    rate_limit_max_buckets: int = 50000

    # --- sources ---------------------------------------------------------
    sources: str = "mangadex,localfolder"
    #: Where installed plugin packages live. The default matches
    #: ``MANGAFLOW_PLUGINS_DIR=./data/plugins`` from ``docs/CONTRACTS.md`` section 7 and
    #: ``app.plugin_host.config.PluginHostSettings.plugins_dir``; both resolve a relative
    #: value against ``backend/`` via :func:`resolve_path`, so the plugin sandbox and the
    #: backend registry always look at exactly one directory.
    plugins_dir: str = "./data/plugins"
    source_breaker_seconds: int = 60
    source_breaker_failures: int = 3
    allow_private_image_hosts: bool = False

    # --- update worker (v2, docs/CONTRACTS.md section 6) ------------------
    update_enabled: bool = True
    update_interval_minutes: int = 30
    update_max_pages: int = 5
    update_concurrency: int = 2
    update_jitter_seconds: int = 120
    update_lock_ttl_seconds: int = 1800
    source_backoff_max_seconds: int = 3600
    source_request_delay_ms: int = 300
    cf_cookie_jar_enabled: bool = True

    # --- deduplication (D-07) --------------------------------------------
    dedup_enabled: bool = True
    dedup_auto_threshold: float = 0.92
    dedup_review_threshold: float = 0.72

    # --- plugins (section 4) ---------------------------------------------
    plugin_memory_mb: int = 64
    plugin_fuel: int = 500_000_000
    plugin_timeout_seconds: int = 10
    plugin_rpm: int = 60
    plugin_max_response_bytes: int = 8 * 1024 * 1024
    plugin_pool_size: int = 4
    plugin_allow_unsigned: bool = False
    plugin_registry_cache_seconds: int = 300

    # --- synchronization (D-08) ------------------------------------------
    sync_enabled: bool = True
    sync_skew_seconds: int = 300
    sync_transports: str = "http,folder,git,opds"
    sync_folder: str = "./data/sync"
    sync_git_repo: str = ""
    sync_git_token: SecretStr = SecretStr("")
    opds_enabled: bool = True
    opds_page_size: int = 50

    # --- metrics (D-14) ---------------------------------------------------
    metrics_token: SecretStr = SecretStr("")

    # ---------------------------------------------------------------- paths
    @property
    def cache_path(self) -> Path:
        """Absolute path of the on-disk cache directory."""
        return resolve_path(self.cache_dir)

    @property
    def plugins_path(self) -> Path:
        """Directory scanned for user-supplied source plugins."""
        return resolve_path(self.plugins_dir or "./data/plugins")

    @property
    def data_path(self) -> Path:
        """Absolute path of the ``backend/data`` directory."""
        return BACKEND_DIR / "data"

    @property
    def sync_folder_path(self) -> Path:
        """Absolute path of the ``folder`` sync transport directory."""
        return resolve_path(self.sync_folder)

    @property
    def sync_transport_list(self) -> list[str]:
        """``MANGAFLOW_SYNC_TRANSPORTS`` parsed as a comma separated list."""
        return [
            item.strip().lower() for item in self.sync_transports.split(",") if item.strip()
        ]

    @property
    def plugin_runtime_dir(self) -> Path:
        """Directory that holds installed plugin packages (``<id>/<entry>``)."""
        return self.plugins_path

    # ------------------------------------------------------------ derived
    @property
    def is_dev(self) -> bool:
        """True when running in development/test mode."""
        return self.env in {"dev", "test"}

    @property
    def cors_origin_list(self) -> list[str]:
        """``MANGAFLOW_CORS_ORIGINS`` parsed as a comma separated list."""
        raw = self.cors_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def source_id_list(self) -> list[str]:
        """``MANGAFLOW_SOURCES`` parsed as a comma separated list of source ids."""
        return [item.strip().lower() for item in self.sources.split(",") if item.strip()]

    @property
    def effective_burst(self) -> int:
        """Token-bucket capacity (``MANGAFLOW_RATE_LIMIT_BURST`` or derived)."""
        if self.rate_limit_burst > 0:
            return self.rate_limit_burst
        # Allow a short burst of one quarter of the per-minute budget (min 10).
        return max(10, self.rate_limit_per_minute // 4)

    @property
    def rate_per_second(self) -> float:
        """Refill rate of the token bucket in tokens per second."""
        return max(self.rate_limit_per_minute, 1) / 60.0

    @property
    def database_is_sqlite(self) -> bool:
        """True when the configured database URL points at SQLite."""
        return self.database_url.startswith("sqlite")

    @property
    def host_is_loopback(self) -> bool:
        """True when ``MANGAFLOW_HOST`` binds to loopback only."""
        return self.host.strip() in {"127.0.0.1", "::1", "localhost"}

    @property
    def metrics_require_token(self) -> bool:
        """D-14: a non-loopback bind must protect ``GET /metrics`` with a token."""
        return not self.host_is_loopback

    @property
    def metrics_token_value(self) -> str:
        """The metrics bearer token in clear text (never logged)."""
        return self.metrics_token.get_secret_value()

    @property
    def sync_git_token_value(self) -> str:
        """The git transport token in clear text (never logged)."""
        return self.sync_git_token.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings object (cached)."""
    return Settings()
