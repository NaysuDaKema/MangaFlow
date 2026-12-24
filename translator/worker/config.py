"""Configuration for the MangaFlow translation worker.

Settings are read from the environment with the ``MANGAFLOW_`` prefix and from
``translator/.env``.  The variable names in the first block are frozen by
``docs/API.md`` section 11 ("Translation worker"); every one of them is honoured
here.  The remaining variables are worker extensions and are optional.

This module needs ``pydantic-settings``; the CV stages deliberately do not
import it (see ``worker/__init__.py``) so that ``detect``/``ocr``/``render``
stay runnable with just Pillow + numpy.
"""

from __future__ import annotations

import logging
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .glossary import parse_env_glossary

#: ``translator/`` -- the project root of this service.
BASE_DIR: Path = Path(__file__).resolve().parent.parent

VERSION = "1.0.0"

DEVICES: tuple[str, ...] = ("auto", "cpu", "cuda")
RENDER_MODES: tuple[str, ...] = ("replace", "overlay")
ENGINE_NAMES: tuple[str, ...] = ("yandex", "google", "libre", "ollama", "echo")
#: D-04 order, overridable with ``MANGAFLOW_MT_CHAIN``.
DEFAULT_MT_CHAIN: tuple[str, ...] = ("yandex", "google", "libre", "ollama")
#: D-06 order, overridable with ``MANGAFLOW_INPAINT_MODE``.
INPAINT_MODES: tuple[str, ...] = ("opencv", "lama", "diffusion", "overlay")
DEFAULT_TARGET_LANGS: tuple[str, ...] = (
    "ru",
    "en",
    "uk",
    "de",
    "fr",
    "es",
    "it",
    "pt",
    "pl",
    "tr",
    "ja",
    "ko",
    "zh",
)

log = logging.getLogger("mangaflow.worker.config")


class Settings(BaseSettings):
    """Worker settings.  ``MANGAFLOW_`` prefix, ``translator/.env`` loader."""

    model_config = SettingsConfigDict(
        env_prefix="MANGAFLOW_",
        env_file=(BASE_DIR / ".env",),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ------------------------------------------------------------------
    # docs/API.md section 11 -- Translation worker (translator/.env)
    # ------------------------------------------------------------------
    worker_port: int = 8100
    device: str = "auto"
    detector_weights: str = "models/bubble_yolov8n.pt"
    ocr_ja_backend: str = "manga_ocr"
    ocr_cjk_backend: str = "paddle"
    mt_engine: str = "echo"
    yandex_api_key: str = ""
    yandex_folder_id: str = ""
    google_api_key: str = ""
    libretranslate_url: str = "http://127.0.0.1:5000"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b-instruct"
    font_path: str = "fonts/NotoSans-Regular.ttf"
    cache_dir: str = "./data/cache"

    # ------------------------------------------------------------------
    # Worker extensions (optional)
    # ------------------------------------------------------------------
    env: str = "dev"
    worker_host: str = "0.0.0.0"
    worker_token: str = ""
    log_level: str = "INFO"
    reload: bool = False

    detector_mode: Literal["auto", "yolo", "lite"] = "auto"
    detector_conf: float = 0.25
    lite_threshold: int = 8
    lite_merge_dx: float = 0.9
    lite_merge_dy: float = 1.8
    lite_max_blocks: int = 64

    ocr_upscale: float = 2.0
    ocr_pad_ratio: float = 0.08
    tesseract_cmd: str = ""
    manga_ocr_model: str = "kha-white/manga-ocr-base"

    mt_timeout: float = 45.0
    mt_batch_items: int = 50
    mt_batch_chars: int = 5000
    mt_context: str = ""
    glossary: str = ""
    yandex_endpoint: str = "https://translate.api.cloud.yandex.net/translate/v2/translate"
    google_endpoint: str = "https://translation.googleapis.com/language/translate/v2"
    libre_api_key: str = ""

    render_mode: Literal["replace", "overlay"] = "replace"
    render_padding_ratio: float = 0.10
    render_min_font: int = 9
    render_feather: int = 3
    max_image_side: int = 2400
    supported_target_langs: str = ",".join(DEFAULT_TARGET_LANGS)

    # --- v2 (docs/CONTRACTS.md section 7: translation additions) ---------
    mt_chain: str = ",".join(DEFAULT_MT_CHAIN)
    glossary_enabled: bool = True
    cross_page_context: bool = True
    inpaint_mode: Literal["opencv", "lama", "diffusion", "overlay"] = "opencv"

    # --- v2 worker extensions -------------------------------------------
    cross_page_terms: int = 12
    cross_page_max_titles: int = 64
    cross_page_max_terms: int = 128
    lama_weights: str = "models/lama.onnx"
    inpaint_radius: int = 4
    inpaint_diffusion_steps: int = 20
    golden_dir: str = "golden"
    golden_report: str = "golden/report.json"
    golden_iou_threshold: float = 0.5
    golden_fail_under_cer: float = 0.0
    golden_fail_under_iou: float = 0.0

    max_concurrency: int = 2
    max_upload_bytes: int = 24 * 1024 * 1024
    http_timeout: float = 30.0
    image_fetch_timeout: float = 30.0
    allow_private_image_hosts: bool = False

    cache_ttl_seconds: int = 86400
    cache_max_bytes: int = 2 * 1024 * 1024 * 1024
    cache_enabled: bool = True

    user_agent: str = "MangaFlow-Translator/1.0 (+self-hosted)"

    # ------------------------------------------------------------------
    # validation / normalisation
    # ------------------------------------------------------------------
    @field_validator("device", mode="before")
    @classmethod
    def _check_device(cls, value: Any) -> str:
        text = str(value or "auto").strip().lower()
        if text not in DEVICES:
            log.warning("MANGAFLOW_DEVICE=%r is not one of %s; using 'auto'", value, DEVICES)
            return "auto"
        return text

    @field_validator("mt_engine", mode="before")
    @classmethod
    def _check_engine(cls, value: Any) -> str:
        text = str(value or "echo").strip().lower()
        if text not in ENGINE_NAMES:
            log.warning("MANGAFLOW_MT_ENGINE=%r unknown; using 'echo'", value)
            return "echo"
        return text

    @field_validator("render_mode", mode="before")
    @classmethod
    def _check_render_mode(cls, value: Any) -> str:
        text = str(value or "replace").strip().lower()
        if text not in RENDER_MODES:
            log.warning("MANGAFLOW_RENDER_MODE=%r unknown; using 'replace'", value)
            return "replace"
        return text

    @field_validator("inpaint_mode", mode="before")
    @classmethod
    def _check_inpaint_mode(cls, value: Any) -> str:
        text = str(value or "opencv").strip().lower()
        if text not in INPAINT_MODES:
            log.warning("MANGAFLOW_INPAINT_MODE=%r unknown; using 'opencv'", value)
            return "opencv"
        return text

    @field_validator("mt_chain", mode="before")
    @classmethod
    def _check_mt_chain(cls, value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ",".join(DEFAULT_MT_CHAIN)
        names = [part.strip().lower() for part in raw.replace(";", ",").split(",") if part.strip()]
        known = [name for name in names if name in ENGINE_NAMES]
        if not known:
            log.warning("MANGAFLOW_MT_CHAIN=%r has no known engine; using the default chain", value)
            return ",".join(DEFAULT_MT_CHAIN)
        return ",".join(known)

    @field_validator("ocr_ja_backend", "ocr_cjk_backend", mode="before")
    @classmethod
    def _check_ocr_backend(cls, value: Any) -> str:
        return str(value or "").strip().lower()

    # ------------------------------------------------------------------
    # derived paths / helpers
    # ------------------------------------------------------------------
    def path(self, value: str | Path) -> Path:
        """Resolve a possibly-relative path against ``translator/``."""
        candidate = Path(value).expanduser()
        if candidate.is_absolute():
            return candidate
        return (BASE_DIR / candidate).resolve()

    @property
    def font_file(self) -> Path:
        return self.path(self.font_path)

    @property
    def detector_weights_file(self) -> Path:
        return self.path(self.detector_weights)

    @property
    def cache_path(self) -> Path:
        return self.path(self.cache_dir)

    @property
    def lama_weights_file(self) -> Path:
        return self.path(self.lama_weights)

    @property
    def golden_path(self) -> Path:
        return self.path(self.golden_dir)

    @property
    def golden_report_file(self) -> Path:
        return self.path(self.golden_report)

    @property
    def mt_chain_list(self) -> list[str]:
        """``MANGAFLOW_MT_CHAIN`` as a validated, de-duplicated list."""
        out: list[str] = []
        for part in str(self.mt_chain or "").split(","):
            name = part.strip().lower()
            if name in ENGINE_NAMES and name not in out:
                out.append(name)
        return out or list(DEFAULT_MT_CHAIN)

    @property
    def fonts_dir(self) -> Path:
        return BASE_DIR / "fonts"

    @property
    def target_langs(self) -> tuple[str, ...]:
        items = [part.strip().lower() for part in str(self.supported_target_langs).split(",")]
        return tuple(part for part in items if part)

    @property
    def glossary_map(self) -> dict[str, str]:
        """Parse ``MANGAFLOW_GLOSSARY``.

        Accepts ``a=b,c=d``, newline separated pairs, or a JSON object.
        """
        return parse_env_glossary(self.glossary).as_dict()

    @property
    def glossary_entries(self) -> list[dict[str, Any]]:
        """``MANGAFLOW_GLOSSARY`` with the ``case_sensitive`` flag preserved."""
        return parse_env_glossary(self.glossary).as_payload()

    def summary(self) -> dict[str, Any]:
        """Loggable configuration summary -- never contains secrets."""
        return {
            "env": self.env,
            "version": VERSION,
            "port": self.worker_port,
            "device": self.device,
            "detector_mode": self.detector_mode,
            "detector_weights": str(self.detector_weights_file),
            "ocr_ja_backend": self.ocr_ja_backend,
            "ocr_cjk_backend": self.ocr_cjk_backend,
            "mt_engine": self.mt_engine,
            "mt_chain": self.mt_chain_list,
            "glossary_enabled": self.glossary_enabled,
            "glossary_terms": len(self.glossary_entries),
            "cross_page_context": self.cross_page_context,
            "inpaint_mode": self.inpaint_mode,
            "yandex_key": bool(self.yandex_api_key),
            "google_key": bool(self.google_api_key),
            "libretranslate_url": self.libretranslate_url,
            "ollama_url": self.ollama_url,
            "font_path": str(self.font_file),
            "cache_dir": str(self.cache_path),
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "max_concurrency": self.max_concurrency,
            "target_langs": list(self.target_langs),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()


def setup_logging(level: str | None = None) -> None:
    """Configure structured-ish (key=value) logging for the worker."""
    resolved = (level or get_settings().log_level or "INFO").upper()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s level=%(levelname)s logger=%(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S%z",
        )
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, resolved, logging.INFO))
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
