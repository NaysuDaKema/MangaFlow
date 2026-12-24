"""Cross-page term memory (D-04): an LRU map ``title -> {source: target}``.

Reading a chapter is a sequence of independent ``/translate-page`` calls, so the
worker has no natural place to keep "who is who" between pages.  This module
gives the process a small bounded memory:

* after every page, short confident pairs (glossary hits plus short
  source/translation pairs that look like names or terms) are remembered under
  the request's ``title_id``,
* on the next page those pairs act as a **dynamic glossary** -- the term is
  masked before MT and expanded afterwards exactly like a table entry, which is
  what keeps a name stable from page 1 to page 3,
* the same pairs are rendered into the optional ``context`` line handed to LLM
  engines, with the caller's own ``context`` string taking precedence.

The memory is per-process, thread-safe and bounded on both axes (titles and
terms per title); ``MANGAFLOW_CROSS_PAGE_CONTEXT=false`` disables it entirely
while still accepting the request field.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from typing import Any

from . import languages
from .glossary import Glossary, GlossaryEntry

log = logging.getLogger("mangaflow.worker.context")

DEFAULT_MAX_TITLES = 64
DEFAULT_MAX_TERMS = 128
MAX_TERM_CHARS = 32
MAX_TERM_TOKENS = 4

#: Characters we never want to remember as a "term" (punctuation, digits, kana
#: particles are filtered by the language checks below instead).
_SKIP = frozenset("。、！？「」『』（）…‥・ー〜～—–―«»“”‘’,.!?()[]{}<>:;/\\|@#$%^&*_+=~`\"'0123456789")

#: Markers that mean "the engine did not really translate this" -- never a term.
_TARGET_SKIP = frozenset("?!()[]{}<>/\\|@#$%^&*_+=~`\"'")


def is_term_candidate(source: str | None, target: str | None) -> bool:
    """Heuristic: does this pair look like a name/term worth remembering?"""
    src = str(source or "").strip()
    tgt = str(target or "").strip()
    if not src or not tgt or src == tgt:
        return False
    if len(src) > MAX_TERM_CHARS or len(tgt) > MAX_TERM_CHARS * 3:
        return False
    if sum(1 for char in src if char.isspace()) + 1 > MAX_TERM_TOKENS:
        return False
    if any(char in _SKIP for char in src):
        return False
    if any(char in _TARGET_SKIP for char in tgt):
        return False
    if not languages.looks_translatable(src) or not languages.looks_translatable(tgt):
        return False
    # A whole sentence is context, not a term.
    return not (len(src) > 12 and languages.detect_language(src) in ("ru", "en", "unknown"))


class CrossPageMemory:
    """Bounded, thread-safe LRU of per-title terms."""

    def __init__(
        self,
        max_titles: int = DEFAULT_MAX_TITLES,
        max_terms: int = DEFAULT_MAX_TERMS,
        *,
        enabled: bool = True,
    ) -> None:
        self.enabled = bool(enabled)
        self.max_titles = max(1, int(max_titles))
        self.max_terms = max(1, int(max_terms))
        self._titles: OrderedDict[str, OrderedDict[str, str]] = OrderedDict()
        self._lock = threading.RLock()
        self.hits = 0
        self.stores = 0

    # -- reads -----------------------------------------------------------
    def terms(self, title_id: str | None, limit: int | None = None) -> dict[str, str]:
        """Terms remembered for ``title_id`` (most recent last)."""
        key = self._key(title_id)
        if key is None or not self.enabled:
            return {}
        with self._lock:
            bucket = self._titles.get(key)
            if not bucket:
                return {}
            self._titles.move_to_end(key)
            items = list(bucket.items())
        if limit is not None and limit >= 0:
            items = items[-int(limit) :]
        return dict(items)

    def glossary(self, title_id: str | None, limit: int | None = None) -> Glossary:
        """The remembered terms of a title as a ready-to-use :class:`Glossary`."""
        pairs = self.terms(title_id, limit)
        if not pairs:
            return Glossary(())
        return Glossary(GlossaryEntry(source, target, False) for source, target in pairs.items())

    def context_line(self, title_id: str | None, limit: int = 12) -> str:
        """A short ``term -> translation`` line for LLM prompts."""
        pairs = self.terms(title_id, limit)
        if not pairs:
            return ""
        return "Known terms: " + "; ".join(f"{source} -> {target}" for source, target in pairs.items())

    def known_titles(self) -> list[str]:
        with self._lock:
            return list(self._titles.keys())

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.enabled,
                "titles": len(self._titles),
                "terms": sum(len(bucket) for bucket in self._titles.values()),
                "max_titles": self.max_titles,
                "max_terms": self.max_terms,
            }

    # -- writes ----------------------------------------------------------
    def remember(
        self,
        title_id: str | None,
        pairs: Mapping[str, str] | Iterable[tuple[str, str]] | None,
        *,
        trusted: bool = False,
    ) -> int:
        """Store pairs for a title; returns how many new terms were kept.

        ``trusted=True`` (glossary entries) skips the "looks like a term"
        heuristic -- an explicit glossary is always remembered.
        """
        key = self._key(title_id)
        if key is None or not self.enabled or not pairs:
            return 0
        items = pairs.items() if isinstance(pairs, Mapping) else pairs
        added = 0
        with self._lock:
            bucket = self._titles.get(key)
            if bucket is None:
                bucket = OrderedDict()
                self._titles[key] = bucket
            for source, target in items:
                src, tgt = str(source or "").strip(), str(target or "").strip()
                if not src or not tgt:
                    continue
                if not trusted and not is_term_candidate(src, tgt):
                    continue
                if bucket.get(src) != tgt:
                    added += 1
                bucket[src] = tgt
                bucket.move_to_end(src)
            while len(bucket) > self.max_terms:
                bucket.popitem(last=False)
            self._titles.move_to_end(key)
            while len(self._titles) > self.max_titles:
                self._titles.popitem(last=False)
            self.stores += 1
        if added:
            log.info("context: title=%s remembered %d new term(s)", key, added)
        return added

    def forget(self, title_id: str | None) -> int:
        key = self._key(title_id)
        if key is None:
            return 0
        with self._lock:
            bucket = self._titles.pop(key, None)
            return len(bucket) if bucket else 0

    def clear(self) -> int:
        with self._lock:
            count = sum(len(bucket) for bucket in self._titles.values())
            self._titles.clear()
            self.hits = 0
            self.stores = 0
            return count

    # -- internals -------------------------------------------------------
    def _key(self, title_id: str | None) -> str | None:
        if not title_id:
            return None
        text = str(title_id).strip()
        return text or None

    def __len__(self) -> int:
        with self._lock:
            return sum(len(bucket) for bucket in self._titles.values())


#: Process-wide memory ("LRU in the process", D-04).
PAGE_MEMORY = CrossPageMemory()


def merge_terms(*sources: Mapping[str, str] | None) -> dict[str, str]:
    """Left-to-right union; the first mapping wins on conflicts."""
    out: dict[str, str] = {}
    for source in sources:
        if not source:
            continue
        for key, value in source.items():
            out.setdefault(str(key), str(value))
    return out


def compose_context(request_context: str | None, memory_line: str | None = None) -> str:
    """Join the caller's ``context`` with the remembered terms."""
    parts = [str(request_context).strip()] if request_context and str(request_context).strip() else []
    if memory_line and memory_line.strip():
        parts.append(str(memory_line).strip())
    return "\n".join(parts)


__all__ = [
    "DEFAULT_MAX_TERMS",
    "DEFAULT_MAX_TITLES",
    "PAGE_MEMORY",
    "CrossPageMemory",
    "compose_context",
    "is_term_candidate",
    "merge_terms",
]
