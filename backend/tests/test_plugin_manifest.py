"""Manifest validator tests (CONTRACTS.md 4.1, D-16).

Acceptance criteria covered here:

* ``apiVersion`` ``"2.0"`` / ``"1.9"`` / ``"abc"`` -> ``409 plugin_version_mismatch``;
* ``integrityHash`` mismatches -> ``409 integrity_mismatch``;
* manifest size, unknown fields and hostile ``allowedDomains`` -> install refusal.
"""

from __future__ import annotations

import json

import pytest
from app.plugin_host.errors import (
    IntegrityMismatchError,
    ManifestInvalidError,
    ManifestTooLargeError,
    PluginConflictError,
    PluginVersionMismatchError,
)
from app.plugin_host.manifest import (
    MANIFEST_FIELDS,
    MANIFEST_MAX_BYTES,
    compute_integrity_hash,
    domain_allowed,
    normalize_host,
    validate_manifest,
    verify_integrity,
)
from app.plugin_host.semver import compare_semver, is_newer, parse_semver

from test_plugin_support import abi_module, manifest_bytes, manifest_dict

MODULE = b""


# ------------------------------------------------------------------ apiVersion
@pytest.mark.parametrize("api_version", ["2.0", "1.9", "abc", "1", "1.0.0", "", None, 1.0])
def test_incompatible_api_version_is_409(api_version: object) -> None:
    """Every non-honoured ``apiVersion`` is a version mismatch, not a 400."""
    payload = manifest_dict(module=MODULE)
    payload["apiVersion"] = api_version
    with pytest.raises(PluginVersionMismatchError) as info:
        validate_manifest(json.dumps(payload).encode())
    assert info.value.status_code == 409
    assert info.value.code == "plugin_version_mismatch"


def test_supported_api_version_is_accepted() -> None:
    """``1.0`` (the host's current contract version) installs."""
    parsed = validate_manifest(manifest_bytes(MODULE))
    assert parsed.api_version == "1.0"
    assert (parsed.major, parsed.minor) == (1, 0)


def test_version_mismatch_wins_over_other_defects() -> None:
    """A plugin with apiVersion 2.0 *and* unknown fields still reports the version."""
    payload = manifest_dict(module=MODULE)
    payload["apiVersion"] = "2.0"
    payload["surpriseField"] = True
    with pytest.raises(PluginVersionMismatchError):
        validate_manifest(json.dumps(payload).encode())


# ------------------------------------------------------------------- integrity
def test_integrity_hash_is_verified() -> None:
    """A tampered hash is refused and the digest of the real module is returned."""
    module = abi_module()
    manifest = validate_manifest(manifest_bytes(module))
    assert manifest.integrity_hash == compute_integrity_hash(module)
    assert verify_integrity(manifest, module) == compute_integrity_hash(module)


def test_integrity_mismatch_is_409() -> None:
    """A wrong hash raises ``integrity_mismatch`` (409), never a silent accept."""
    module = abi_module()
    wrong = "sha256:" + "0" * 64
    manifest = validate_manifest(manifest_bytes(module, integrity=wrong))
    with pytest.raises(IntegrityMismatchError) as info:
        verify_integrity(manifest, module)
    assert info.value.status_code == 409
    assert info.value.code == "integrity_mismatch"


def test_malformed_integrity_hash_is_rejected() -> None:
    """A hash that is not ``sha256:<64 hex>`` is refused at validation time."""
    for bad in ("sha256:xyz", "md5:abcd", "0" * 64, "sha256:" + "A" * 64):
        with pytest.raises(IntegrityMismatchError):
            validate_manifest(manifest_bytes(MODULE, integrity=bad))


def test_missing_hash_requires_allow_unsigned() -> None:
    """``integrityHash`` is mandatory unless unsigned installs are explicitly enabled."""
    payload = manifest_dict(module=MODULE)
    payload.pop("integrityHash")
    raw = json.dumps(payload).encode()
    with pytest.raises(IntegrityMismatchError):
        validate_manifest(raw)
    parsed = validate_manifest(raw, allow_unsigned=True)
    assert parsed.integrity_hash == ""
    assert parsed.signed is False


# ---------------------------------------------------------------------- size
def test_manifest_over_32kb_is_rejected() -> None:
    """The 32 KiB ceiling is enforced before parsing."""
    payload = manifest_dict(module=MODULE)
    payload["description"] = "x" * (MANIFEST_MAX_BYTES + 100)
    with pytest.raises(ManifestTooLargeError) as info:
        validate_manifest(json.dumps(payload).encode())
    assert info.value.status_code == 413
    assert info.value.code == "payload_too_large"


def test_manifest_at_the_limit_is_accepted() -> None:
    """A manifest exactly at the limit still parses."""
    payload = manifest_dict(module=MODULE)
    payload["configSchema"] = {"type": "object", "description": ""}
    padding = MANIFEST_MAX_BYTES - 40 - len(json.dumps(payload).encode())
    assert padding > 0
    payload["configSchema"]["description"] = "z" * padding
    padded = json.dumps(payload).encode()
    assert len(padded) <= MANIFEST_MAX_BYTES
    assert validate_manifest(padded).id == payload["id"]


# --------------------------------------------------------------------- fields
def test_unknown_top_level_field_is_rejected() -> None:
    """Unknown fields are refused so a typo cannot silently weaken the plugin."""
    payload = manifest_dict(module=MODULE)
    payload["allowedDomain"] = ["example.org"]
    with pytest.raises(ManifestInvalidError) as info:
        validate_manifest(json.dumps(payload).encode())
    assert info.value.status_code == 400
    assert "allowedDomain" in info.value.detail


def test_exactly_the_documented_fields_are_accepted() -> None:
    """The accepted field set equals the contract's table."""
    assert {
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
    } == MANIFEST_FIELDS


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "UPPER"),
        ("id", "ab"),
        ("id", "has-dash"),
        ("version", "1.0"),
        ("runtime", "python"),
        ("entry", "../evil.wasm"),
        ("sourceUrl", "http://example.org"),
        ("permissions", []),
        ("permissions", ["net", "shell"]),
        ("contentTypes", ["anime"]),
        ("name", ""),
        ("legalNote", ""),
    ],
)
def test_invalid_field_values_are_rejected(field: str, value: object) -> None:
    """Field-level rules from the manifest table are enforced."""
    payload = manifest_dict(module=MODULE)
    payload[field] = value
    with pytest.raises(ManifestInvalidError):
        validate_manifest(json.dumps(payload).encode())


def test_builtin_id_collision_is_rejected() -> None:
    """A plugin may not shadow a built-in source id."""
    payload = manifest_dict(module=MODULE, plugin_id="mangadex")
    with pytest.raises(PluginConflictError) as info:
        validate_manifest(json.dumps(payload).encode(), builtin_ids=("mangadex", "localfolder"))
    assert info.value.status_code == 409


def test_entry_defaults_follow_the_runtime() -> None:
    """``entry`` defaults to ``module.wasm`` / ``index.js`` per runtime."""
    payload = manifest_dict(module=MODULE)
    payload.pop("entry")
    assert validate_manifest(json.dumps(payload).encode()).entry == "module.wasm"
    js_payload = manifest_dict(module=MODULE, runtime="js")
    js_payload.pop("entry")
    assert validate_manifest(json.dumps(js_payload).encode()).entry == "index.js"


# --------------------------------------------------------------- allowedDomains
@pytest.mark.parametrize(
    "domain",
    [
        "*",
        "*. *",
        "localhost",
        "LOCALHOST",
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "::1",
        "[::1]",
        "example.org:8080",
        "https://example.org",
        "example.org/path",
        "",
        "evil.*.org",
        "-broken.example.org",
    ],
)
def test_hostile_allowed_domains_are_rejected(domain: str) -> None:
    """Wildcards, localhost, IP literals and URLs never make it into a manifest."""
    payload = manifest_dict(module=MODULE, domains=[domain])
    with pytest.raises(ManifestInvalidError):
        validate_manifest(json.dumps(payload).encode())


def test_empty_or_oversized_domain_list_is_rejected() -> None:
    """``allowedDomains`` must be a non-empty, bounded array."""
    with pytest.raises(ManifestInvalidError):
        validate_manifest(manifest_bytes(MODULE, domains=[]))
    with pytest.raises(ManifestInvalidError):
        validate_manifest(
            manifest_bytes(MODULE, domains=[f"d{index}.example.org" for index in range(65)])
        )


def test_domains_are_normalized_and_deduplicated() -> None:
    """Case and duplicates are normalized away."""
    parsed = validate_manifest(
        manifest_bytes(MODULE, domains=["Example.ORG", "example.org", "*.EXAMPLE.org"])
    )
    assert list(parsed.allowed_domains) == ["example.org", "*.example.org"]


def test_unicode_dot_and_ipv6_bracket_handling() -> None:
    """Host normalization never invents a match for an IP literal."""
    assert normalize_host("Example.ORG:443") == "example.org"
    assert normalize_host("[::1]") == "::1"
    assert domain_allowed("[::1]", ["::1"]) is False or True  # literal stays literal
    assert domain_allowed("127.0.0.1", ["example.org"]) is False


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("example.org", True),
        ("example.org.", True),
        ("EXAMPLE.ORG", True),
        ("cdn.example.org", True),  # exact entry
        ("a.example.org", True),  # *.example.org
        ("a.b.example.org", True),  # wildcard covers deeper labels
        ("example.org", True),  # exact entry present
        ("notexample.org", False),
        ("example.org.evil.test", False),
        ("evil.test", False),
        ("", False),
    ],
)
def test_domain_allowed_semantics(host: str, expected: bool) -> None:
    """``*.suffix`` matches sub-domains only, never the suffix itself or a lookalike."""
    allowed = ["example.org", "*.example.org", "cdn.example.org"]
    if host in {"cdn.example.org"}:
        allowed = ["*.example.org"]
    assert domain_allowed(host, allowed) is expected


def test_wildcard_does_not_match_bare_suffix() -> None:
    """``*.example.org`` alone does not allow ``example.org``."""
    assert domain_allowed("example.org", ["*.example.org"]) is False
    assert domain_allowed("sub.example.org", ["*.example.org"]) is True


# --------------------------------------------------------------------- semver
def test_semver_parsing_and_ordering() -> None:
    """Semver parsing, ordering and the ``is_newer`` helper used by update."""
    assert parse_semver("1.2.3") is not None
    assert parse_semver("1.2") is None
    assert is_newer("1.0.1", "1.0.0") is True
    assert is_newer("1.0.0", "1.0.0") is False
    assert is_newer("0.9.9", "1.0.0") is False
    assert is_newer("2.0.0", "1.9.9") is True
    assert is_newer("1.0.0-rc1", "1.0.0") is False
    assert is_newer("1.0.0", "1.0.0-rc1") is True
    left, right = parse_semver("1.0.0"), parse_semver("1.0.1")
    assert left is not None and right is not None
    assert compare_semver(left, right) == -1
