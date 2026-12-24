"""Title glossary (D-04): term pairs applied *before* machine translation.

Providers translate proper nouns badly -- ``アリス`` comes back as "Alice",
"Алис" or a transliterated mess depending on the engine.  The glossary therefore
never lets the provider see the term at all:

1. every matched source term is replaced by a **placeholder token** built only
   from Unicode's private use area (``U+E000 ... U+E001`` with PUA digits);
   PUA code points are not letters in any script, so MT engines pass them
   through untouched instead of translating or romanising them,
2. the masked text goes to the MT chain,
3. the tokens are expanded back into the configured Russian term afterwards
   (:meth:`Glossary.restore`).

Matching honours ``case_sensitive`` from the ``glossaries`` table
(``docs/CONTRACTS.md`` section 5): insensitive entries compare case-folded and
sensitive ones compare byte-exact.  Longer terms win over shorter ones, so
``モンキー・D・ルフィ`` beats a stray ``D``.

The module is dependency free (stdlib only) and never raises on bad input --
a malformed glossary degrades to "no glossary" with a log line.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("mangaflow.worker.glossary")

#: Placeholder delimiters + PUA digits (see the module docstring).
MASK_OPEN = "\ue000"
MASK_CLOSE = "\ue001"
DIGIT_BASE = 0xE030
_TOKEN_RE = re.compile("[\ue000]([\ue030-\ue039]+)[\ue001]")

MAX_TERM_LENGTH = 64
MAX_ENTRIES = 512

#: Accepted keys for the ``source`` side of a payload entry.
_SOURCE_KEYS = ("source", "original", "term", "source_term", "from")
#: Accepted keys for the ``target`` side of a payload entry.
_TARGET_KEYS = ("target", "translation", "translated", "target_term", "to")
#: Accepted keys for the case-sensitivity flag.
_CASE_KEYS = ("case_sensitive", "caseSensitive", "match_case")


def _encode_digits(index: int) -> str:
    """``7`` -> ``"\\ue037"`` (PUA digits, so the token stays symbol-only)."""
    return "".join(chr(DIGIT_BASE + int(digit)) for digit in str(max(0, int(index))))


def _decode_digits(token_body: str) -> int:
    return int("".join(str(ord(char) - DIGIT_BASE) for char in token_body))


def make_token(index: int) -> str:
    """A PUA placeholder for the glossary entry ``index``."""
    return f"{MASK_OPEN}{_encode_digits(index)}{MASK_CLOSE}"


def is_token(text: str) -> bool:
    """True when ``text`` is exactly one placeholder token."""
    return bool(_TOKEN_RE.fullmatch(text or ""))


def strip_tokens(text: str | None) -> tuple[str, int]:
    """Remove leftover placeholders (engines sometimes echo them back)."""
    raw = "" if text is None else str(text)
    found = _TOKEN_RE.findall(raw)
    if not found:
        return raw, 0
    return _TOKEN_RE.sub("", raw), len(found)


@dataclass(frozen=True)
class GlossaryEntry:
    """One ``source -> target`` pair from the ``glossaries`` table."""

    source: str
    target: str
    case_sensitive: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"source": self.source, "target": self.target, "case_sensitive": self.case_sensitive}


class Glossary:
    """An ordered, case-aware term dictionary.

    ``enabled=False`` (``MANGAFLOW_GLOSSARY_ENABLED=false``) keeps the object but
    makes every operation a no-op, which is what the backend contract wants: the
    field is still accepted, it just does not influence the translation.
    """

    def __init__(self, entries: Iterable[GlossaryEntry] = (), *, enabled: bool = True) -> None:
        self.enabled = bool(enabled)
        cleaned: list[GlossaryEntry] = []
        seen: set[tuple[str, bool]] = set()
        for entry in entries:
            source = str(entry.source or "").strip()
            if not source or len(source) > MAX_TERM_LENGTH:
                continue
            key = (source, bool(entry.case_sensitive))
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(GlossaryEntry(source, str(entry.target or "").strip(), bool(entry.case_sensitive)))
        # Longest first: a 6-character name must win over a 1-character particle.
        cleaned.sort(key=lambda item: (-len(item.source), item.source, item.case_sensitive))
        self._entries: tuple[GlossaryEntry, ...] = tuple(cleaned[:MAX_ENTRIES])

    # -- construction ----------------------------------------------------
    @classmethod
    def from_payload(cls, payload: Any, *, enabled: bool = True) -> Glossary:
        """Build a glossary from the loose shape accepted by ``/translate-page``.

        Accepts ``{"source": "target"}``, ``[{"source": ..., "target": ...}]``,
        ``[["source", "target"]]`` and ``{"entries": [...]}``.  Unknown shapes are
        ignored (with a log line) rather than rejected.
        """
        entries: list[GlossaryEntry] = []
        if payload is None:
            return cls((), enabled=enabled)
        items: Any = payload
        if isinstance(payload, Mapping):
            nested = payload.get("entries")
            if isinstance(nested, list | tuple):
                items = nested
            else:
                for source, target in payload.items():
                    if isinstance(target, Mapping):
                        continue
                    entries.append(GlossaryEntry(str(source), str(target), False))
                return cls(entries, enabled=enabled)
        if isinstance(items, list | tuple):
            for item in items:
                entry = _entry_from_item(item)
                if entry is not None:
                    entries.append(entry)
        else:
            log.warning("glossary: unsupported payload of type %s ignored", type(payload).__name__)
        return cls(entries, enabled=enabled)

    @classmethod
    def merge(cls, *glossaries: Glossary | None, enabled: bool = True) -> Glossary:
        """Union of several glossaries; earlier ones win on conflicts."""
        out: list[GlossaryEntry] = []
        seen: set[tuple[str, bool]] = set()
        for glossary in glossaries:
            if glossary is None:
                continue
            for entry in glossary.entries:
                key = (entry.source, entry.case_sensitive)
                if key in seen:
                    continue
                seen.add(key)
                out.append(entry)
        return cls(out, enabled=enabled)

    # -- introspection ---------------------------------------------------
    @property
    def entries(self) -> tuple[GlossaryEntry, ...]:
        return self._entries

    def as_dict(self) -> dict[str, str]:
        """Flat ``source -> target`` view (case-sensitive entries win)."""
        out: dict[str, str] = {}
        for entry in reversed(self._entries):
            out[entry.source] = entry.target
        return out

    def as_payload(self) -> list[dict[str, Any]]:
        return [entry.as_dict() for entry in self._entries]

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self.enabled and self._entries)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"<Glossary entries={len(self._entries)} enabled={self.enabled}>"

    # -- lookup ----------------------------------------------------------
    def direct(self, text: str | None) -> str | None:
        """Whole-string hit: ``"アリス" -> "Алиса"`` (or ``None``)."""
        if not self.enabled or not text:
            return None
        candidate = str(text).strip()
        if not candidate:
            return None
        for entry in self._entries:
            if entry.case_sensitive:
                if candidate == entry.source:
                    return entry.target
            elif candidate.casefold() == entry.source.casefold():
                return entry.target
        return None

    def _match_at(self, text: str, index: int) -> GlossaryEntry | None:
        for entry in self._entries:
            end = index + len(entry.source)
            if end > len(text):
                continue
            window = text[index:end]
            if entry.case_sensitive:
                if window == entry.source:
                    return entry
            elif window.casefold() == entry.source.casefold():
                return entry
        return None

    # -- masking / restoring ---------------------------------------------
    def mask(self, text: str | None) -> tuple[str, dict[str, str]]:
        """Replace every glossary term with a placeholder token.

        Returns ``(masked_text, {token: target_term})``.
        """
        raw = "" if text is None else str(text)
        if not self.enabled or not raw or not self._entries:
            return raw, {}
        out: list[str] = []
        mapping: dict[str, str] = {}
        by_term: dict[tuple[str, bool], str] = {}
        index = 0
        length = len(raw)
        while index < length:
            entry = self._match_at(raw, index)
            if entry is None:
                out.append(raw[index])
                index += 1
                continue
            key = (entry.source, entry.case_sensitive)
            token = by_term.get(key)
            if token is None:
                token = make_token(len(mapping))
                mapping[token] = entry.target
                by_term[key] = token
            out.append(token)
            index += len(entry.source)
        return "".join(out), mapping

    def restore(self, text: str | None, mapping: Mapping[str, str]) -> tuple[str, list[str]]:
        """Expand placeholders back into the Russian terms.

        Returns ``(restored_text, missing_tokens)`` where ``missing_tokens`` are
        the tokens the engine dropped or mangled -- the caller turns those into a
        warning and keeps the (still masked) text, never an exception.
        """
        raw = "" if text is None else str(text)
        if not mapping:
            return raw, []
        used: set[str] = set()

        def _substitute(match: re.Match[str]) -> str:
            token = match.group(0)
            value = mapping.get(token)
            if value is None:
                return token
            used.add(token)
            return value

        restored = _TOKEN_RE.sub(_substitute, raw)
        missing = [token for token in mapping if token not in used]
        return restored, missing

    def apply(self, text: str | None) -> str:
        """Mask and immediately restore -- a plain in-place term substitution."""
        masked, mapping = self.mask(text)
        if not mapping:
            return masked
        restored, _missing = self.restore(masked, mapping)
        return restored

    def apply_direct(self, text: str | None) -> str | None:
        """Whole-string replacement: ``direct(text)`` or the masked variant."""
        hit = self.direct(text)
        if hit is not None:
            return hit
        return None


def _entry_from_item(item: Any) -> GlossaryEntry | None:
    if isinstance(item, GlossaryEntry):
        return item
    if isinstance(item, Mapping):
        source = _first(item, _SOURCE_KEYS)
        target = _first(item, _TARGET_KEYS)
        if source is None or target is None:
            return None
        flag = _first(item, _CASE_KEYS)
        case_sensitive = bool(flag) if isinstance(flag, bool) else str(flag or "").strip().lower() in {"1", "true", "yes", "on"}
        return GlossaryEntry(str(source), str(target), case_sensitive)
    if isinstance(item, list | tuple) and len(item) >= 2:
        source, target = item[0], item[1]
        case_sensitive = bool(item[2]) if len(item) > 2 and isinstance(item[2], bool) else False
        return GlossaryEntry(str(source), str(target), case_sensitive)
    return None


def _first(item: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in item:
            return item[key]
    return None


def parse_env_glossary(raw: str | None) -> Glossary:
    """Parse ``MANGAFLOW_GLOSSARY``: JSON object, ``a=b,c=d`` or newlines."""
    text = str(raw or "").strip()
    if not text:
        return Glossary(())
    if text.startswith("{") or text.startswith("["):
        try:
            return Glossary.from_payload(json.loads(text))
        except ValueError:
            log.warning("MANGAFLOW_GLOSSARY looks like JSON but did not parse")
            return Glossary(())
    entries: list[GlossaryEntry] = []
    for chunk in text.replace("\n", ",").split(","):
        if "=" in chunk:
            source, _, target = chunk.partition("=")
            source, target = source.strip(), target.strip()
            if source and target:
                entries.append(GlossaryEntry(source, target, False))
    return Glossary(entries)


__all__ = [
    "DIGIT_BASE",
    "MASK_CLOSE",
    "MASK_OPEN",
    "MAX_ENTRIES",
    "Glossary",
    "GlossaryEntry",
    "is_token",
    "make_token",
    "parse_env_glossary",
    "strip_tokens",
]
