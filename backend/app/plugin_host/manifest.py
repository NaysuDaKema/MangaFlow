"""``manifest.json`` validation (``docs/CONTRACTS.md`` section 4.1, D-16).

The validator is a pure function over untrusted bytes: it never touches the network,
the filesystem or the database. Everything the host later relies on (allowed domains,
permissions, integrity hash) is re-derived here, so a caller cannot smuggle a second
opinion past the sandbox.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.plugin_host.config import (
    MANIFEST_MAX_BYTES,
    SUPPORTED_API_MAJOR,
    SUPPORTED_API_MINOR,
)
from app.plugin_host.errors import (
    IntegrityMismatchError,
    ManifestInvalidError,
    ManifestTooLargeError,
    PluginConflictError,
    PluginVersionMismatchError,
)
from app.plugin_host.semver import parse_semver

#: Exact set of accepted top-level manifest keys; anything else is a hard error.
MANIFEST_FIELDS: frozenset[str] = frozenset(
    {
        "apiVersion",
        "id",
        "name",
        "version",
        "author",
        "description",
        "sourceUrl",
        "allowedDomains",
        "integrityHash",
        "runtime",
        "entry",
        "permissions",
        "languages",
        "contentTypes",
        "configSchema",
        "legalNote",
    }
)

#: Required top-level keys (``integrityHash`` may be absent when unsigned installs are on).
REQUIRED_FIELDS: frozenset[str] = MANIFEST_FIELDS - {"integrityHash", "entry", "configSchema"}

#: Permissions a plugin may request (CONTRACTS.md 4.1).
KNOWN_PERMISSIONS: frozenset[str] = frozenset({"net", "cache", "config"})

#: Content types accepted in ``contentTypes``.
KNOWN_CONTENT_TYPES: frozenset[str] = frozenset({"manga", "manhwa", "manhua"})

#: Runtimes accepted in ``runtime``.
KNOWN_RUNTIMES: frozenset[str] = frozenset({"wasm", "js"})

_ID_RE = re.compile(r"^[a-z0-9_]{3,48}$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[a-z0-9_-]{1,63}(?<!-)(?:\.(?!-)[a-z0-9_-]{1,63}(?<!-))*$"
)
_HOSTILE_DOMAINS = frozenset({"localhost", "localhost.localdomain", "127.0.0.1", "::1"})

MAX_AUTHOR_CHARS = 120
MAX_DESCRIPTION_CHARS = 500
MAX_LEGAL_NOTE_CHARS = 2000
MAX_NAME_CHARS = 120
MAX_DOMAINS = 64
MAX_ALLOWED_DOMAIN_CHARS = 253


def sha256_hex(data: bytes) -> str:
    """Return the bare lowercase SHA-256 hex digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def compute_integrity_hash(data: bytes) -> str:
    """Return ``sha256:<hex>`` for ``data``, the format used by the manifest."""
    return f"sha256:{sha256_hex(data)}"


def normalize_host(host: str) -> str:
    """Lower-case a host, drop brackets/port/trailing dot; ``""`` when unusable."""
    value = (host or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):  # IPv6 literal, e.g. "[::1]:8080"
        end = value.find("]")
        if end != -1:
            return value[1:end]
        return ""
    if value.count(":") == 1:
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def is_ip_literal(host: str) -> bool:
    """True when ``host`` is an IPv4/IPv6 literal."""
    candidate = (host or "").strip().strip("[]")
    if not candidate:
        return False
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return True


def parse_api_version(value: Any) -> tuple[int, int] | None:
    """Parse ``"MAJOR.MINOR"``; return ``None`` when it is not that shape."""
    if not isinstance(value, str):
        return None
    match = re.match(r"^(\d+)\.(\d+)$", value.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def check_api_version(value: Any) -> tuple[int, int]:
    """Validate ``apiVersion`` against the host (D-16).

    Any value that is not an honoured ``MAJOR.MINOR`` - including a malformed one such
    as ``"abc"`` - raises :class:`PluginVersionMismatchError` (409).
    """
    parsed = parse_api_version(value)
    if parsed is None:
        raise PluginVersionMismatchError(
            f"Malformed apiVersion {value!r}; expected 'MAJOR.MINOR' "
            f"(host supports {SUPPORTED_API_MAJOR}.{SUPPORTED_API_MINOR})"
        )
    major, minor = parsed
    if major != SUPPORTED_API_MAJOR or minor > SUPPORTED_API_MINOR:
        raise PluginVersionMismatchError(
            f"Plugin apiVersion {major}.{minor} is not supported by this host "
            f"(expected MAJOR={SUPPORTED_API_MAJOR}, MINOR<={SUPPORTED_API_MINOR})"
        )
    return parsed


def validate_allowed_domain(entry: Any) -> str:
    """Normalize and validate one ``allowedDomains`` entry.

    Rejects ``*`` (bare), ``localhost``, IP literals, schemes, paths and ports.
    ``*.suffix`` wildcards are accepted and require at least two suffix labels.
    """
    if not isinstance(entry, str):
        raise ManifestInvalidError("allowedDomains entries must be strings")
    raw = entry.strip().lower()
    if not raw:
        raise ManifestInvalidError("allowedDomains entries must not be empty")
    if len(raw) > MAX_ALLOWED_DOMAIN_CHARS:
        raise ManifestInvalidError(f"allowedDomains entry too long: {raw[:40]!r}...")
    if any(char in raw for char in ("/", "?", "#", "@", " ", "\\")):
        raise ManifestInvalidError(
            f"allowedDomains entry must be a bare host name, got {entry!r}"
        )
    if raw == "*":
        raise ManifestInvalidError("allowedDomains must not contain the bare wildcard '*'")

    wildcard = raw.startswith("*.")
    host = raw[2:] if wildcard else raw
    if "*" in host:
        raise ManifestInvalidError(
            f"allowedDomains wildcard is only allowed as a leading '*.': {entry!r}"
        )
    if is_ip_literal(host) or host in _HOSTILE_DOMAINS:
        raise ManifestInvalidError(
            f"allowedDomains must not contain localhost or IP literals: {entry!r}"
        )
    if not _DOMAIN_RE.match(host):
        raise ManifestInvalidError(f"allowedDomains entry is not a valid host: {entry!r}")
    if wildcard and host.count(".") < 1:
        raise ManifestInvalidError(
            f"allowedDomains wildcard needs a registrable suffix: {entry!r}"
        )
    return f"*.{host}" if wildcard else host


def validate_allowed_domains(value: Any) -> list[str]:
    """Validate the whole ``allowedDomains`` array (non-empty, deduplicated)."""
    if not isinstance(value, list) or not value:
        raise ManifestInvalidError("allowedDomains must be a non-empty array")
    if len(value) > MAX_DOMAINS:
        raise ManifestInvalidError(f"allowedDomains accepts at most {MAX_DOMAINS} entries")
    seen: list[str] = []
    for entry in value:
        normalized = validate_allowed_domain(entry)
        if normalized not in seen:
            seen.append(normalized)
    return seen


def domain_allowed(host: str, allowed_domains: list[str] | tuple[str, ...]) -> bool:
    """True when ``host`` matches an entry exactly or through ``*.suffix``.

    ``*.example.org`` matches ``a.example.org`` and ``a.b.example.org`` but **not**
    ``example.org`` itself and not ``notexample.org``. IP literals only ever match
    exactly (they cannot appear in a manifest, but the check stays total).
    """
    candidate = normalize_host(host)
    if not candidate:
        return False
    for entry in allowed_domains or ():
        pattern = normalize_host(entry) if not str(entry).startswith("*.") else str(entry).lower()
        if pattern.startswith("*."):
            suffix = pattern[2:].rstrip(".")
            if suffix and candidate.endswith("." + suffix) and candidate != suffix:
                return True
        elif candidate == pattern:
            return True
    return False


@dataclass(frozen=True, slots=True)
class Manifest:
    """A validated manifest; constructing one by hand does not validate it."""

    api_version: str
    id: str
    name: str
    version: str
    author: str
    description: str
    source_url: str
    allowed_domains: tuple[str, ...]
    integrity_hash: str
    runtime: str
    entry: str
    permissions: tuple[str, ...]
    languages: tuple[str, ...]
    content_types: tuple[str, ...]
    config_schema: dict[str, Any] = field(default_factory=dict)
    legal_note: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def major(self) -> int:
        """MAJOR part of ``apiVersion``."""
        return int(self.api_version.split(".", 1)[0])

    @property
    def minor(self) -> int:
        """MINOR part of ``apiVersion``."""
        return int(self.api_version.split(".", 1)[1])

    @property
    def signed(self) -> bool:
        """True when the manifest carried an ``integrityHash``."""
        return bool(self.integrity_hash)

    def allows_domain(self, host: str) -> bool:
        """Delegate to :func:`domain_allowed` for convenience."""
        return domain_allowed(host, self.allowed_domains)

    def needs_network(self) -> bool:
        """True when the plugin declared the ``net`` permission."""
        return "net" in self.permissions

    def to_dict(self) -> dict[str, Any]:
        """Serializable form stored in ``plugins.manifest`` (JSONB)."""
        payload = dict(self.raw)
        payload.update(
            {
                "apiVersion": self.api_version,
                "id": self.id,
                "name": self.name,
                "version": self.version,
                "author": self.author,
                "description": self.description,
                "sourceUrl": self.source_url,
                "allowedDomains": list(self.allowed_domains),
                "runtime": self.runtime,
                "entry": self.entry,
                "permissions": list(self.permissions),
                "languages": list(self.languages),
                "contentTypes": list(self.content_types),
                "configSchema": dict(self.config_schema),
                "legalNote": self.legal_note,
            }
        )
        if self.integrity_hash:
            payload["integrityHash"] = self.integrity_hash
        return payload


def _require_str(payload: dict[str, Any], key: str, *, max_chars: int, code: str = "bad_request") -> str:
    """Read a required non-empty bounded string field."""
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ManifestInvalidError(f"manifest field {key!r} must be a non-empty string")
    text = value.strip()
    if len(text) > max_chars:
        raise ManifestInvalidError(
            f"manifest field {key!r} exceeds {max_chars} characters"
        )
    return text


def validate_manifest(
    payload: bytes | str | dict[str, Any],
    *,
    builtin_ids: frozenset[str] | set[str] | tuple[str, ...] = (),
    allow_unsigned: bool = False,
    source: str = "manifest.json",
) -> Manifest:
    """Validate a manifest and return the typed view used by the rest of the host.

    Args:
        payload: raw manifest bytes, text, or an already decoded mapping.
        builtin_ids: built-in source ids a plugin must not shadow.
        allow_unsigned: when true a missing ``integrityHash`` is tolerated.
        source: label used in error messages (typically the uploaded file name).

    Raises:
        ManifestTooLargeError: payload above 32 KiB.
        ManifestInvalidError: shape/field violations (400).
        PluginVersionMismatchError: unsupported ``apiVersion`` (409).
        IntegrityMismatchError: malformed or missing ``integrityHash`` (409).
        PluginConflictError: the id shadows a built-in source (409).
    """
    if isinstance(payload, bytes | bytearray):
        raw_bytes = bytes(payload)
    elif isinstance(payload, str):
        raw_bytes = payload.encode("utf-8")
    else:
        raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    if len(raw_bytes) > MANIFEST_MAX_BYTES:
        raise ManifestTooLargeError(
            f"{source} is {len(raw_bytes)} bytes; the limit is {MANIFEST_MAX_BYTES} bytes"
        )

    try:
        decoded: Any = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestInvalidError(f"{source} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(decoded, dict):
        raise ManifestInvalidError(f"{source} must contain a JSON object")

    # 1) apiVersion first: an incompatible plugin is rejected as such, even when the
    #    rest of the manifest is also wrong (CONTRACTS.md section 8 invariant 3).
    check_api_version(decoded.get("apiVersion"))

    # 2) No unknown top-level fields (typos must not silently weaken the plugin).
    unknown = sorted(set(decoded) - MANIFEST_FIELDS)
    if unknown:
        raise ManifestInvalidError(
            f"unknown manifest field(s): {', '.join(unknown)}"
        )

    missing = sorted(key for key in REQUIRED_FIELDS if not decoded.get(key))
    if missing:
        raise ManifestInvalidError(f"missing manifest field(s): {', '.join(missing)}")

    plugin_id = _require_str(decoded, "id", max_chars=48)
    if not _ID_RE.match(plugin_id):
        raise ManifestInvalidError(
            f"manifest id {plugin_id!r} must match [a-z0-9_]{{3,48}}"
        )
    if plugin_id in set(builtin_ids):
        raise PluginConflictError(
            f"plugin id {plugin_id!r} collides with a built-in source", plugin_id=plugin_id
        )

    version = _require_str(decoded, "version", max_chars=64)
    if parse_semver(version) is None:
        raise ManifestInvalidError(f"manifest version {version!r} is not valid semver")

    runtime = _require_str(decoded, "runtime", max_chars=16)
    if runtime not in KNOWN_RUNTIMES:
        raise ManifestInvalidError(
            f"manifest runtime {runtime!r} must be one of {sorted(KNOWN_RUNTIMES)}"
        )

    entry = decoded.get("entry")
    if entry is None:
        entry = "index.js" if runtime == "js" else "module.wasm"
    if not isinstance(entry, str) or not entry.strip():
        raise ManifestInvalidError("manifest field 'entry' must be a non-empty string")
    entry = entry.strip()
    if "/" in entry or "\\" in entry or entry.startswith("."):
        raise ManifestInvalidError(
            f"manifest entry {entry!r} must be a plain file name inside the plugin directory"
        )
    expected_suffix = ".js" if runtime == "js" else ".wasm"
    if not entry.endswith(expected_suffix):
        raise ManifestInvalidError(
            f"manifest entry {entry!r} must end with {expected_suffix} for runtime {runtime!r}"
        )

    integrity = decoded.get("integrityHash")
    if integrity in (None, ""):
        if not allow_unsigned:
            raise IntegrityMismatchError(
                "manifest must declare 'integrityHash' (sha256:<hex>); "
                "set MANGAFLOW_PLUGIN_ALLOW_UNSIGNED=true to override"
            )
        integrity = ""
    elif not isinstance(integrity, str) or not _SHA256_RE.match(integrity.strip()):
        raise IntegrityMismatchError(
            "manifest field 'integrityHash' must look like 'sha256:<64 hex chars>'"
        )
    else:
        integrity = integrity.strip()

    name = _require_str(decoded, "name", max_chars=MAX_NAME_CHARS)
    author = _require_str(decoded, "author", max_chars=MAX_AUTHOR_CHARS)
    description = _require_str(decoded, "description", max_chars=MAX_DESCRIPTION_CHARS)
    legal_note = _require_str(decoded, "legalNote", max_chars=MAX_LEGAL_NOTE_CHARS)

    source_url = _require_str(decoded, "sourceUrl", max_chars=512)
    if not source_url.startswith("https://"):
        raise ManifestInvalidError("manifest field 'sourceUrl' must be an https:// URL")

    allowed_domains = validate_allowed_domains(decoded.get("allowedDomains"))

    permissions = decoded.get("permissions")
    if not isinstance(permissions, list) or not permissions:
        raise ManifestInvalidError("manifest field 'permissions' must be a non-empty array")
    unknown_permissions = sorted(set(permissions) - KNOWN_PERMISSIONS)
    if unknown_permissions:
        raise ManifestInvalidError(
            f"unknown permission(s): {', '.join(map(str, unknown_permissions))}"
        )
    if len(set(permissions)) != len(permissions):
        raise ManifestInvalidError("manifest field 'permissions' must not repeat entries")

    languages = decoded.get("languages", [])
    if not isinstance(languages, list) or any(
        not isinstance(item, str) or not item.strip() for item in languages
    ):
        raise ManifestInvalidError("manifest field 'languages' must be an array of strings")

    content_types = decoded.get("contentTypes", [])
    if not isinstance(content_types, list):
        raise ManifestInvalidError("manifest field 'contentTypes' must be an array")
    unknown_types = sorted(set(content_types) - KNOWN_CONTENT_TYPES)
    if unknown_types:
        raise ManifestInvalidError(
            f"unknown content type(s): {', '.join(map(str, unknown_types))}"
        )

    config_schema = decoded.get("configSchema", {})
    if not isinstance(config_schema, dict):
        raise ManifestInvalidError("manifest field 'configSchema' must be an object")

    return Manifest(
        api_version=str(decoded["apiVersion"]).strip(),
        id=plugin_id,
        name=name,
        version=version,
        author=author,
        description=description,
        source_url=source_url,
        allowed_domains=tuple(allowed_domains),
        integrity_hash=integrity,
        runtime=runtime,
        entry=entry,
        permissions=tuple(permissions),
        languages=tuple(str(item).strip() for item in languages),
        content_types=tuple(content_types),
        config_schema=dict(config_schema),
        legal_note=legal_note,
        raw=dict(decoded),
    )


def verify_integrity(manifest: Manifest, module_bytes: bytes) -> str:
    """Check ``module_bytes`` against ``manifest.integrity_hash``.

    Returns the hex digest that was verified. Raises
    :class:`IntegrityMismatchError` (409) when the hash differs; callers must not
    persist the module in that case.
    """
    actual = compute_integrity_hash(module_bytes)
    if not manifest.integrity_hash:
        # Unsigned install: the host pins the hash it computed itself.
        return actual
    expected = manifest.integrity_hash.strip().lower()
    if actual != expected:
        raise IntegrityMismatchError(
            f"integrityHash mismatch for plugin {manifest.id!r}: "
            f"manifest says {expected}, module hashes to {actual}",
            plugin_id=manifest.id,
        )
    return actual
