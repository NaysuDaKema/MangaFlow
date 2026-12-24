"""Machine translation engines + the fallback chain, glossary and page memory.

Five implementations behind one protocol:

============  ==================================================================
``echo``      offline passthrough, prefixes the text -- the default, so the app
              works with no keys and no network at all
``yandex``    Yandex Translate v2 REST (API key + folder id)
``google``    Google Cloud Translation v2
``libre``     self-hosted LibreTranslate
``ollama``    local LLM chat completion with a strict JSON prompt
============  ==================================================================

``MANGAFLOW_MT_CHAIN`` (default ``yandex,google,libre,ollama``, D-04) turns those
engines into an **ordered chain**: the requested engine goes first and every 5xx,
timeout, quota or connection failure moves the page to the next member, with the
engine that actually produced the text recorded in ``warnings``.  ``echo`` is
terminal (it never falls back) and stays the offline/lite engine.

Before the text leaves the worker, glossary terms (the title glossary plus the
terms remembered for this title by :mod:`worker.context`) are replaced by
private-use placeholder tokens so providers cannot translate character names;
the tokens are expanded back afterwards (:mod:`worker.glossary`).

Pages are translated in batches (one request per chunk, ``50`` blocks / ``5000``
characters by default); a per-page term memory (plus a process-wide LRU) keeps
character names consistent and avoids re-translating identical strings.  Network
calls retry 3 times with exponential backoff on timeouts/5xx only, and a
permanent failure degrades to the source text plus a warning -- a page never
fails because one engine call did.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol, runtime_checkable

from .. import languages
from ..context import PAGE_MEMORY, CrossPageMemory, compose_context
from ..glossary import Glossary, GlossaryEntry, parse_env_glossary, strip_tokens

log = logging.getLogger("mangaflow.worker.stages.translate")

ENGINE_NAMES: tuple[str, ...] = ("yandex", "google", "libre", "ollama", "echo")
OFFLINE_ENGINE = "echo"

#: Default order frozen by D-04 / ``docs/CONTRACTS.md`` section 7.
DEFAULT_MT_CHAIN: tuple[str, ...] = ("yandex", "google", "libre", "ollama")

DEFAULT_BATCH_ITEMS = 50
DEFAULT_BATCH_CHARS = 5000
DEFAULT_ATTEMPTS = 3
LLM_BATCH_ITEMS = 20
MEMORY_MAXSIZE = 2048
DEFAULT_CONTEXT_TERMS = 12

ECHO_PREFIX_TEMPLATE = "[{target_lang}] {text}"

_JSON_HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}
_JSON_BLOCK_RE = re.compile(r"\[.*\]", re.DOTALL)

try:  # optional, listed in requirements.txt
    from tenacity import (
        AsyncRetrying,
        retry_if_exception_type,
        stop_after_attempt,
        wait_exponential,
    )

    HAVE_TENACITY = True
except ModuleNotFoundError:  # pragma: no cover - degraded install
    HAVE_TENACITY = False


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------
class TranslationError(RuntimeError):
    """Base class for engine failures."""


class TransientTranslateError(TranslationError):
    """Timeout / 5xx / connection reset -- safe to retry."""


class PermanentTranslateError(TranslationError):
    """4xx / bad credentials -- retrying will not help."""


class EngineNotConfigured(TranslationError):
    """The selected engine has no credentials/endpoint configured."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def normalize_engine(name: str | None) -> str:
    value = (name or "").strip().lower()
    return value or OFFLINE_ENGINE


def resolve_engine_name(requested: str | None, default: str | None = None) -> str:
    """Request override > ``MANGAFLOW_MT_ENGINE`` > ``echo``."""
    candidate = normalize_engine(requested or default or os.environ.get("MANGAFLOW_MT_ENGINE"))
    if candidate not in ENGINE_NAMES:
        raise EngineNotConfigured(f"unsupported engine: {candidate}")
    return candidate


def parse_chain(raw: str | Sequence[str] | None, *, default: Sequence[str] = ()) -> list[str]:
    """Parse ``MANGAFLOW_MT_CHAIN`` (``a,b,c``) into known engine names."""
    if raw is None or isinstance(raw, str):
        parts: list[str] = str(raw or "").replace(";", ",").split(",")
    else:
        parts = [str(part) for part in raw]
    out: list[str] = []
    for part in parts:
        name = str(part).strip().lower()
        if not name or name not in ENGINE_NAMES or name in out:
            continue
        out.append(name)
    return out or list(default)


def resolve_chain(
    requested: str | None = None,
    default: str | None = None,
    chain: str | Sequence[str] | None = None,
) -> list[str]:
    """Ordered engine chain: requested engine first, then ``MANGAFLOW_MT_CHAIN``.

    ``echo`` is terminal: the offline engine never falls back to a provider (and
    a provider request never silently degrades into prefixed text).
    """
    primary = resolve_engine_name(requested, default)
    if primary == OFFLINE_ENGINE:
        return [OFFLINE_ENGINE]
    raw = chain if chain is not None else os.environ.get("MANGAFLOW_MT_CHAIN", ",".join(DEFAULT_MT_CHAIN))
    ordered = [primary]
    for name in parse_chain(raw):
        if name != OFFLINE_ENGINE and name not in ordered:
            ordered.append(name)
    return ordered


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def chunk_texts(
    texts: Sequence[str],
    *,
    max_items: int = DEFAULT_BATCH_ITEMS,
    max_chars: int = DEFAULT_BATCH_CHARS,
) -> list[list[tuple[int, str]]]:
    """Split ``(index, text)`` pairs into API-sized chunks."""
    max_items = max(1, int(max_items))
    max_chars = max(1, int(max_chars))
    chunks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    size = 0
    for index, text in enumerate(texts):
        length = len(text or "")
        if current and (len(current) >= max_items or size + length > max_chars):
            chunks.append(current)
            current = []
            size = 0
        current.append((index, text))
        size += length
    if current:
        chunks.append(current)
    return chunks


def build_context_prompt(
    *,
    context: str | None = None,
    glossary: dict[str, str] | None = None,
    memory: dict[str, str] | None = None,
    source_lang: str = "auto",
    target_lang: str = "ru",
) -> str:
    """Short prompt/context so names and tone stay consistent across a page."""
    source_name = languages.LANGUAGE_NAMES.get(languages.normalize_lang(source_lang), source_lang)
    target_name = languages.LANGUAGE_NAMES.get(languages.normalize_lang(target_lang), target_lang)
    lines = [
        "You translate comic (manga/manhwa/manhua) dialogue and sound effects.",
        f"Source language: {source_name}. Target language: {target_name}.",
        "Keep it short, natural and colloquial; preserve the speaker's tone.",
        "Never add explanations, translator notes or romanisation.",
        "Keep character names, honorifics and onomatopoeia consistent with the glossary.",
    ]
    if context:
        lines.append(f"Story context: {context.strip()}")
    pairs = dict(glossary or {})
    for key, value in (memory or {}).items():
        pairs.setdefault(key, value)
    if pairs:
        rendered = "; ".join(f"{key} -> {value}" for key, value in list(pairs.items())[:40])
        lines.append(f"Glossary (use exactly): {rendered}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
async def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 45.0,
) -> Any:
    """POST JSON, returning the parsed body.  Raises transient/permanent errors."""
    merged = dict(_JSON_HEADERS)
    if headers:
        merged.update(headers)
    try:  # pragma: no cover - depends on install
        import httpx
    except ModuleNotFoundError:
        return await asyncio.to_thread(_post_json_urllib, url, payload, merged, timeout)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.post(url, json=payload, headers=merged)
    except Exception as exc:  # httpx.HTTPError and friends
        raise TransientTranslateError(f"request to {_safe_host(url)} failed: {type(exc).__name__}") from exc
    return _handle_response(response.status_code, response.text, url)


def _post_json_urllib(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> Any:
    import urllib.error
    import urllib.request

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # explicit provider endpoint from configuration (never user input)
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return _handle_response(response.status, response.read().decode("utf-8", "replace"), url)
    except urllib.error.HTTPError as exc:  # pragma: no cover - host dependent
        detail = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return _handle_response(exc.code, detail, url)
    except Exception as exc:  # pragma: no cover - host dependent
        raise TransientTranslateError(f"request to {_safe_host(url)} failed: {type(exc).__name__}") from exc


def _handle_response(status: int, body: str, url: str) -> Any:
    if status >= 500:
        raise TransientTranslateError(f"{_safe_host(url)} returned HTTP {status}")
    if status == 429:
        raise TransientTranslateError(f"{_safe_host(url)} rate limited (429)")
    if status >= 400:
        raise PermanentTranslateError(f"{_safe_host(url)} returned HTTP {status}: {body[:200]}")
    if not body:
        return {}
    try:
        return json.loads(body)
    except ValueError as exc:
        raise PermanentTranslateError(f"{_safe_host(url)} returned non-JSON payload") from exc


def _safe_host(url: str) -> str:
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:  # pragma: no cover - defensive
        return "upstream"


async def _with_retries(factory: Any, *, attempts: int = DEFAULT_ATTEMPTS) -> Any:
    """3 attempts, exponential backoff, transient failures only."""
    attempts = max(1, int(attempts))
    if HAVE_TENACITY:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(multiplier=0.5, min=0.5, max=8.0),
            retry=retry_if_exception_type(TransientTranslateError),
            reraise=True,
        ):
            with attempt:
                return await factory()
        raise TransientTranslateError("retry loop exhausted")  # pragma: no cover - tenacity reraises
    last: Exception | None = None
    for index in range(attempts):
        try:
            return await factory()
        except TransientTranslateError as exc:
            last = exc
            if index == attempts - 1:
                break
            await asyncio.sleep(min(8.0, 0.5 * (2**index)))
    raise last or TransientTranslateError("translation failed")


async def _batch_call(
    engine: TranslationEngine,
    texts: Sequence[str],
    source_lang: str,
    target_lang: str,
    *,
    context: str | None = None,
    glossary: dict[str, str] | None = None,
) -> list[str]:
    """One engine call (module level, so partial() keeps it loop-safe)."""
    return await engine.translate_batch(texts, source_lang, target_lang, context=context, glossary=glossary)


# ---------------------------------------------------------------------------
# engine protocol + implementations
# ---------------------------------------------------------------------------
@runtime_checkable
class TranslationEngine(Protocol):
    """Everything the pipeline needs from a translation provider."""

    name: str

    def available(self) -> bool:
        """True when credentials/endpoint are configured."""

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        """Translate a batch, returning one string per input string."""


class EchoEngine:
    """Offline passthrough: prefixes the source text (default engine)."""

    name = "echo"

    def available(self) -> bool:
        return True

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        prefix = ECHO_PREFIX_TEMPLATE.format(target_lang=target_lang or "ru", text="")
        return [f"{prefix}{text}" if text else "" for text in texts]


class YandexEngine:
    """Yandex Translate v2 (``texts`` array -> one request per chunk)."""

    name = "yandex"

    def __init__(
        self,
        api_key: str | None = None,
        folder_id: str | None = None,
        endpoint: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("MANGAFLOW_YANDEX_API_KEY", "")
        self.folder_id = folder_id if folder_id is not None else os.environ.get("MANGAFLOW_YANDEX_FOLDER_ID", "")
        self.endpoint = endpoint or os.environ.get(
            "MANGAFLOW_YANDEX_ENDPOINT", "https://translate.api.cloud.yandex.net/translate/v2/translate"
        )
        self.timeout = float(timeout or os.environ.get("MANGAFLOW_MT_TIMEOUT", 45))

    def available(self) -> bool:
        return bool(self.api_key and self.folder_id)

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        payload: dict[str, Any] = {
            "folderId": self.folder_id,
            "targetLanguageCode": target_lang,
            "texts": list(texts),
            "format": "PLAIN_TEXT",
        }
        if source_lang and source_lang != "auto":
            payload["sourceLanguageCode"] = source_lang
        headers = {"Authorization": f"Api-Key {self.api_key}"}
        data = await _post_json(self.endpoint, payload, headers=headers, timeout=self.timeout)
        items = (data or {}).get("translations") or []
        out = [str(item.get("text", "")) for item in items]
        return _pad(out, texts)


class GoogleEngine:
    """Google Cloud Translation v2 (``q`` array)."""

    name = "google"

    def __init__(self, api_key: str | None = None, endpoint: str | None = None, timeout: float | None = None) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("MANGAFLOW_GOOGLE_API_KEY", "")
        self.endpoint = endpoint or os.environ.get(
            "MANGAFLOW_GOOGLE_ENDPOINT", "https://translation.googleapis.com/language/translate/v2"
        )
        self.timeout = float(timeout or os.environ.get("MANGAFLOW_MT_TIMEOUT", 45))

    def available(self) -> bool:
        return bool(self.api_key)

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        payload: dict[str, Any] = {"q": list(texts), "target": target_lang, "format": "text"}
        if source_lang and source_lang != "auto":
            payload["source"] = source_lang
        url = f"{self.endpoint}?key={self.api_key}"
        data = await _post_json(url, payload, timeout=self.timeout)
        items = ((data or {}).get("data") or {}).get("translations") or []
        out = [html.unescape(str(item.get("translatedText", ""))) for item in items]
        return _pad(out, texts)


class LibreEngine:
    """Self-hosted LibreTranslate (``q`` array)."""

    name = "libre"

    def __init__(
        self,
        url: str | None = None,
        api_key: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.url = (url or os.environ.get("MANGAFLOW_LIBRETRANSLATE_URL", "http://127.0.0.1:5000")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("MANGAFLOW_LIBRE_API_KEY", "")
        self.timeout = float(timeout or os.environ.get("MANGAFLOW_MT_TIMEOUT", 45))

    def available(self) -> bool:
        return bool(self.url)

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        payload: dict[str, Any] = {
            "q": list(texts),
            "source": source_lang or "auto",
            "target": target_lang,
            "format": "text",
        }
        if self.api_key:
            payload["api_key"] = self.api_key
        data = await _post_json(f"{self.url}/translate", payload, timeout=self.timeout)
        raw = (data or {}).get("translatedText")
        if isinstance(raw, str):
            out = [raw]
        elif isinstance(raw, list | tuple):
            out = [str(item) for item in raw]
        else:
            out = []
        return _pad(out, texts)


class OllamaEngine:
    """Local LLM chat completion with a strict JSON-only prompt."""

    name = "ollama"

    def __init__(
        self,
        url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        batch_items: int = LLM_BATCH_ITEMS,
    ) -> None:
        self.url = (url or os.environ.get("MANGAFLOW_OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.model = model or os.environ.get("MANGAFLOW_OLLAMA_MODEL", "qwen2.5:7b-instruct")
        self.timeout = float(timeout or os.environ.get("MANGAFLOW_MT_TIMEOUT", 120))
        self.batch_items = int(batch_items)

    def available(self) -> bool:
        return bool(self.url and self.model)

    async def translate_batch(
        self,
        texts: Sequence[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None = None,
        glossary: dict[str, str] | None = None,
    ) -> list[str]:
        out: list[str] = []
        for start in range(0, len(texts), max(1, self.batch_items)):
            window = list(texts[start : start + self.batch_items])
            out.extend(
                await self._translate_window(window, source_lang, target_lang, context=context, glossary=glossary)
            )
        return _pad(out, texts)

    async def _translate_window(
        self,
        window: list[str],
        source_lang: str,
        target_lang: str,
        *,
        context: str | None,
        glossary: dict[str, str] | None,
    ) -> list[str]:
        system = build_context_prompt(
            context=context,
            glossary=glossary,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        numbered = "\n".join(f"{index + 1}. {text}" for index, text in enumerate(window))
        user = (
            "Translate each numbered line into "
            f"{languages.LANGUAGE_NAMES.get(languages.normalize_lang(target_lang), target_lang)}.\n"
            'Answer with JSON only: {"translations": ["...", "..."]} in the same order, '
            "one string per input line, no extra keys, no commentary.\n\n"
            f"Input:\n{numbered}"
        )
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.2},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        data = await _post_json(f"{self.url}/api/chat", payload, timeout=self.timeout)
        content = ((data or {}).get("message") or {}).get("content") or (data or {}).get("response") or ""
        parsed = _parse_llm_translations(content, expected=len(window))
        if parsed is None:
            raise PermanentTranslateError("ollama returned a payload that is not a translation list")
        return parsed


def _parse_llm_translations(content: str, *, expected: int) -> list[str] | None:
    text = (content or "").strip()
    if not text:
        return None
    candidates: list[Any] = []
    try:
        candidates.append(json.loads(text))
    except ValueError:
        match = _JSON_BLOCK_RE.search(text)
        if match:
            try:
                candidates.append(json.loads(match.group(0)))
            except ValueError:
                pass
    for candidate in candidates:
        items: Any = candidate
        if isinstance(candidate, dict):
            items = candidate.get("translations") or candidate.get("result") or candidate.get("output")
        if isinstance(items, list) and items and all(isinstance(item, str) for item in items):
            return [str(item) for item in items]
    lines = [line.strip(" -\t") for line in text.splitlines() if line.strip()]
    if expected == 1 and lines:
        return [lines[0]]
    return None


def _pad(values: list[str], texts: Sequence[str]) -> list[str]:
    """Guarantee one result per input (missing entries fall back to source)."""
    out = list(values[: len(texts)])
    while len(out) < len(texts):
        out.append(str(texts[len(out)]))
    return out


# ---------------------------------------------------------------------------
# term memory
# ---------------------------------------------------------------------------
class TermMemory:
    """LRU cache of ``(engine, source, target, text) -> translated text``."""

    def __init__(self, maxsize: int = MEMORY_MAXSIZE) -> None:
        self.maxsize = max(1, int(maxsize))
        self._data: OrderedDict[tuple[str, str, str, str], str] = OrderedDict()
        self._lock = threading.RLock()
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple[str, str, str, str]) -> str | None:
        with self._lock:
            value = self._data.get(key)
            if value is None:
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return value

    def put(self, key: tuple[str, str, str, str], value: str) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def snapshot(self, source_lang: str, target_lang: str, engine: str, limit: int = 40) -> dict[str, str]:
        with self._lock:
            return {
                key[3]: value
                for key, value in list(self._data.items())[-limit:]
                if key[0] == engine and key[1] == source_lang and key[2] == target_lang
            }

    def clear(self) -> int:
        with self._lock:
            count = len(self._data)
            self._data.clear()
            return count

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


#: Process-wide term memory ("across the process LRU").
GLOBAL_MEMORY = TermMemory()


# ---------------------------------------------------------------------------
# engines registry
# ---------------------------------------------------------------------------
def get_engine(name: str | None = None, *, timeout: float | None = None) -> TranslationEngine:
    """Instantiate an engine by name (env-driven defaults)."""
    resolved = resolve_engine_name(name)
    if resolved == "echo":
        return EchoEngine()
    if resolved == "yandex":
        return YandexEngine(timeout=timeout)
    if resolved == "google":
        return GoogleEngine(timeout=timeout)
    if resolved == "libre":
        return LibreEngine(timeout=timeout)
    if resolved == "ollama":
        return OllamaEngine(timeout=timeout)
    raise EngineNotConfigured(f"unsupported engine: {resolved}")  # pragma: no cover - guarded above


def engine_names() -> list[str]:
    """Engines the worker can use right now (health payload order)."""
    names = [name for name in ENGINE_NAMES if name != OFFLINE_ENGINE and get_engine(name).available()]
    names.append(OFFLINE_ENGINE)
    return names


def all_engine_names() -> list[str]:
    """Contract order: yandex, google, libre, ollama, echo."""
    return list(ENGINE_NAMES)


# ---------------------------------------------------------------------------
# stage entry point
# ---------------------------------------------------------------------------
@dataclass
class TranslationResult:
    translations: list[str]
    engine: str
    cached: list[bool] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_ms: int = 0
    #: The full chain that was tried, in order (``MANGAFLOW_MT_CHAIN``).
    chain: list[str] = field(default_factory=list)
    #: True when ``engine`` is not the engine the request asked for.
    fallback: bool = False


class Translator:
    """Batching + retries + chain fallback + glossary + term memory.

    The glossary is applied as *placeholders before* the MT call and expanded
    after it; the cross-page memory of the title contributes extra terms, which
    is what keeps a character name identical on page 3 and page 1.
    """

    def __init__(
        self,
        engine_name: str | None = None,
        *,
        memory: TermMemory | None = None,
        context: str | None = None,
        glossary: dict[str, str] | Glossary | None = None,
        glossary_enabled: bool | None = None,
        chain: str | Sequence[str] | None = None,
        batch_items: int | None = None,
        batch_chars: int | None = None,
        attempts: int = DEFAULT_ATTEMPTS,
        cross_page: CrossPageMemory | None = None,
        title_id: str | None = None,
        use_cross_page: bool | None = None,
        context_terms: int = DEFAULT_CONTEXT_TERMS,
    ) -> None:
        self.engine_name = resolve_engine_name(engine_name)
        self.chain = resolve_chain(self.engine_name, None, chain)
        self._engines: dict[str, TranslationEngine] = {}
        self.memory = memory if memory is not None else GLOBAL_MEMORY
        self.glossary_enabled = (
            _env_flag("MANGAFLOW_GLOSSARY_ENABLED", True) if glossary_enabled is None else bool(glossary_enabled)
        )
        self.glossary = _coerce_glossary(glossary)
        if not len(self.glossary):
            self.glossary = parse_env_glossary(os.environ.get("MANGAFLOW_GLOSSARY"))
        self.cross_page = cross_page if cross_page is not None else PAGE_MEMORY
        self.title_id = str(title_id).strip() if title_id else None
        self.use_cross_page = (
            _env_flag("MANGAFLOW_CROSS_PAGE_CONTEXT", True) if use_cross_page is None else bool(use_cross_page)
        )
        self.context_terms = max(0, int(context_terms))
        self.batch_items = int(batch_items or os.environ.get("MANGAFLOW_MT_BATCH_ITEMS", DEFAULT_BATCH_ITEMS))
        self.batch_chars = int(batch_chars or os.environ.get("MANGAFLOW_MT_BATCH_CHARS", DEFAULT_BATCH_CHARS))
        self.attempts = max(1, int(attempts))
        memory_line = ""
        if self.use_cross_page and self.cross_page is not None:
            memory_line = self.cross_page.context_line(self.title_id, self.context_terms)
        base_context = context if context is not None else os.environ.get("MANGAFLOW_MT_CONTEXT", "")
        self.context = compose_context(base_context, memory_line) or None

    # -- public API -----------------------------------------------------
    @property
    def engine(self) -> TranslationEngine:
        """The engine the request asked for (first member of the chain)."""
        return self._engine(self.engine_name)

    def _engine(self, name: str) -> TranslationEngine:
        cached = self._engines.get(name)
        if cached is None:
            cached = get_engine(name)
            self._engines[name] = cached
        return cached

    def available_engines(self) -> list[str]:
        """Chain members that have credentials/endpoints configured right now."""
        out: list[str] = []
        for name in self.chain:
            try:
                if self._engine(name).available():
                    out.append(name)
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("translate: engine '%s' availability check failed: %s", name, exc)
                continue
        return out

    def ensure_available(self) -> None:
        # A *missing credential* is a configuration error, not a runtime failure:
        # it stays a clear 400 (docs/API.md contract, kept from v1) instead of
        # silently sending the page to a different provider.  The chain handles
        # 5xx / timeouts / quota, which is what D-04 asks for.
        if self.engine.available():
            return
        raise EngineNotConfigured(
            f"engine '{self.engine_name}' is not configured on this worker and no engine in the chain "
            f"[{', '.join(self.chain)}] is (set the matching MANGAFLOW_* credentials or use engine=echo)"
        )

    def effective_glossary(self) -> Glossary:
        """Request glossary + the terms remembered for this title."""
        if not self.glossary_enabled:
            return Glossary((), enabled=False)
        remembered: Glossary | None = None
        if self.use_cross_page and self.cross_page is not None and self.title_id:
            remembered = self.cross_page.glossary(self.title_id)
        return Glossary.merge(self.glossary, remembered, enabled=True)

    async def translate(
        self,
        texts: Sequence[str],
        source_lang: str = "auto",
        target_lang: str = "ru",
    ) -> TranslationResult:
        started = time.perf_counter()
        source = languages.normalize_lang(source_lang, default="auto")
        target = languages.normalize_lang(target_lang, default="ru")
        originals = ["" if text is None else str(text) for text in texts]
        if not originals:
            return TranslationResult([], self.engine_name, [], [], 0, chain=list(self.chain))

        self.ensure_available()
        glossary = self.effective_glossary()
        glossary_dict = glossary.as_dict()
        results: list[str | None] = [None] * len(originals)
        cached: list[bool] = [False] * len(originals)
        warnings: list[str] = []
        state = {"index": 0}
        engines_used: list[str] = []

        # -- direct hits, placeholders and memory lookups -----------------
        pending: OrderedDict[str, list[int]] = OrderedDict()
        mapping_of: dict[str, dict[str, str]] = {}
        source_of: dict[str, str] = {}
        for index, text in enumerate(originals):
            if not text.strip():
                results[index] = text
                cached[index] = True
                continue
            fixed = glossary.direct(text)
            if fixed is not None:
                results[index] = fixed
                cached[index] = True
                continue
            masked, mapping = glossary.mask(text)
            mapping_of[masked] = mapping
            source_of[masked] = text
            key = self._key(masked, source, target)
            remembered = self.memory.get(key)
            if remembered is not None:
                restored, _missing = glossary.restore(remembered, mapping)
                results[index] = restored or remembered
                cached[index] = True
                continue
            pending.setdefault(masked, []).append(index)

        if pending:
            for chunk in chunk_texts(list(pending.keys()), max_items=self.batch_items, max_chars=self.batch_chars):
                chunk_text = [text for _index, text in chunk]
                translated, engine_used = await self._run_chain(
                    chunk_text, source, target, warnings, state, glossary_dict
                )
                if engine_used not in engines_used:
                    engines_used.append(engine_used)
                translated = _pad([str(item or "") for item in translated], chunk_text)
                for masked, value in zip(chunk_text, translated, strict=False):
                    mapping = mapping_of.get(masked, {})
                    restored, missing = glossary.restore(value or masked, mapping)
                    if missing:
                        restored, _leftover = strip_tokens(restored)
                        warnings.append(
                            f"translate: engine '{engine_used}' lost {len(missing)} glossary placeholder(s); "
                            "a term may be missing on this page"
                        )
                    final = restored or source_of.get(masked, masked)
                    for index in pending.get(masked, ()):  # every occurrence on this page
                        results[index] = final
                        cached[index] = False
                    self.memory.put(self._key(masked, source, target), final)

        final_texts = [
            results[index] if results[index] is not None else originals[index] for index in range(len(originals))
        ]
        elapsed = int((time.perf_counter() - started) * 1000)
        actual = engines_used[-1] if engines_used else self.engine_name
        if self.engine_name == OFFLINE_ENGINE:
            warnings.append(
                "translate: offline 'echo' engine is active (text is prefixed, not translated); "
                "set MANGAFLOW_MT_ENGINE to yandex/google/libre/ollama for real translation"
            )
        if actual != self.engine_name:
            warnings.append(
                f"translate: chain [{', '.join(self.chain)}] degraded from '{self.engine_name}' to "
                f"'{actual}'; the page was translated by '{actual}'"
            )
        self.remember_terms(originals, final_texts, cached)
        log.info(
            "translate engine=%s actual=%s chain=%s src=%s tgt=%s items=%d unique=%d hits=%d glossary=%d elapsed_ms=%d",
            self.engine_name,
            actual,
            ",".join(self.chain),
            source,
            target,
            len(originals),
            len(pending),
            sum(1 for flag in cached if flag),
            len(glossary),
            elapsed,
        )
        return TranslationResult(
            final_texts,
            actual,
            cached,
            warnings,
            elapsed,
            chain=list(self.chain),
            fallback=actual != self.engine_name,
        )

    # -- internals ------------------------------------------------------
    def _key(self, text: str, source: str, target: str) -> tuple[str, str, str, str]:
        return (self.engine_name, source, target, text)

    async def _run_chain(
        self,
        texts: list[str],
        source: str,
        target: str,
        warnings: list[str],
        state: dict[str, int],
        glossary: dict[str, str],
    ) -> tuple[list[str], str]:
        """Try every chain member from the current position on (D-04).

        A member that fails pays for the *whole page*: the position is advanced
        and every later chunk goes straight to the working engine.
        """
        start = max(0, int(state.get("index", 0)))
        for offset in range(start, len(self.chain)):
            name = self.chain[offset]
            engine = self._engine(name)
            if name != OFFLINE_ENGINE and not engine.available():
                if offset == start:
                    warnings.append(
                        f"translate: engine '{name}' is not configured; trying the next engine in the chain "
                        f"[{', '.join(self.chain)}]"
                    )
                else:
                    warnings.append(f"translate: engine '{name}' is not configured either; skipping it")
                state["index"] = offset + 1
                continue
            factory = partial(
                _batch_call,
                engine,
                list(texts),
                source,
                target,
                context=self.context,
                glossary=glossary,
            )
            try:
                translated = await _with_retries(factory, attempts=self.attempts)
            except TranslationError as exc:
                last = f"{exc}"
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("translate engine=%s crashed", name)
                last = f"{type(exc).__name__}: {exc}"
            else:
                state["index"] = offset
                values = [str(item or "") for item in (translated or [])]
                if name != self.engine_name:
                    warnings.append(
                        f"translate: engine '{name}' was used for this page (requested '{self.engine_name}', "
                        f"chain {','.join(self.chain)})"
                    )
                return values, name

            log.warning("translate chain engine=%s failed: %s", name, last)
            next_name = self._next_usable(offset)
            if next_name is not None:
                warnings.append(
                    f"translate: engine '{name}' failed ({last}); falling back to '{next_name}' "
                    f"(MANGAFLOW_MT_CHAIN={','.join(self.chain)})"
                )
                state["index"] = offset + 1
                continue
            warnings.append(
                f"translate: engine '{name}' failed ({last}); kept the source text for {len(texts)} block(s)"
            )
            state["index"] = offset
            return list(texts), name
        warnings.append(
            f"translate: no engine in the chain [{', '.join(self.chain)}] was available; "
            f"kept the source text for {len(texts)} block(s)"
        )
        return list(texts), self.engine_name

    def _next_usable(self, after: int) -> str | None:
        """Next chain member after ``after`` that has credentials configured."""
        for offset in range(int(after) + 1, len(self.chain)):
            name = self.chain[offset]
            if name == OFFLINE_ENGINE or self._engine(name).available():
                return name
        return None

    def remember_terms(
        self,
        originals: Sequence[str],
        translations: Sequence[str],
        cached: Sequence[bool],
    ) -> int:
        """Feed the title's cross-page memory (glossary first, then short pairs)."""
        if not (self.use_cross_page and self.cross_page is not None and self.title_id):
            return 0
        trusted = {entry.source: entry.target for entry in self.glossary.entries if entry.target}
        kept = self.cross_page.remember(self.title_id, trusted, trusted=True)
        pairs = [
            (originals[index], translations[index])
            for index in range(min(len(originals), len(translations)))
            if translations[index] and not (index < len(cached) and cached[index])
        ]
        kept += self.cross_page.remember(self.title_id, pairs)
        return kept


def _coerce_glossary(glossary: dict[str, str] | Glossary | None) -> Glossary:
    if glossary is None:
        return Glossary(())
    if isinstance(glossary, Glossary):
        return glossary
    if isinstance(glossary, dict):
        return Glossary(GlossaryEntry(str(key), str(value)) for key, value in glossary.items())
    return Glossary.from_payload(glossary)


async def translate_texts(
    texts: Sequence[str],
    *,
    source_lang: str = "auto",
    target_lang: str = "ru",
    engine: str | None = None,
    memory: TermMemory | None = None,
    context: str | None = None,
    glossary: dict[str, str] | Glossary | None = None,
    glossary_enabled: bool | None = None,
    chain: str | Sequence[str] | None = None,
    cross_page: CrossPageMemory | None = None,
    title_id: str | None = None,
    use_cross_page: bool | None = None,
) -> TranslationResult:
    """Convenience wrapper used by ``POST /translate-text``."""
    translator = Translator(
        engine,
        memory=memory,
        context=context,
        glossary=glossary,
        glossary_enabled=glossary_enabled,
        chain=chain,
        cross_page=cross_page,
        title_id=title_id,
        use_cross_page=use_cross_page,
    )
    return await translator.translate(texts, source_lang, target_lang)


__all__ = [
    "DEFAULT_ATTEMPTS",
    "DEFAULT_BATCH_CHARS",
    "DEFAULT_BATCH_ITEMS",
    "DEFAULT_CONTEXT_TERMS",
    "DEFAULT_MT_CHAIN",
    "ECHO_PREFIX_TEMPLATE",
    "ENGINE_NAMES",
    "GLOBAL_MEMORY",
    "HAVE_TENACITY",
    "OFFLINE_ENGINE",
    "CrossPageMemory",
    "EchoEngine",
    "EngineNotConfigured",
    "Glossary",
    "GoogleEngine",
    "LibreEngine",
    "OllamaEngine",
    "PermanentTranslateError",
    "TermMemory",
    "TransientTranslateError",
    "TranslationEngine",
    "TranslationError",
    "TranslationResult",
    "Translator",
    "YandexEngine",
    "all_engine_names",
    "build_context_prompt",
    "chunk_texts",
    "engine_names",
    "get_engine",
    "normalize_engine",
    "parse_chain",
    "resolve_chain",
    "resolve_engine_name",
    "translate_texts",
]
