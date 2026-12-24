"""Tiny semver helper (parse + compare).

Only the subset the plugin lifecycle needs: ``MAJOR.MINOR.PATCH`` with optional
``-prerelease``/``+build`` suffixes. Pre-release versions order **below** the matching
release, which is what ``POST /plugins/{id}/update`` needs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z.-]+))?(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)


@dataclass(frozen=True, slots=True)
class SemVer:
    """A parsed semantic version."""

    major: int
    minor: int
    patch: int
    prerelease: str = ""
    build: str = ""

    @property
    def core(self) -> tuple[int, int, int]:
        """The ``(major, minor, patch)`` tuple."""
        return (self.major, self.minor, self.patch)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += f"-{self.prerelease}"
        if self.build:
            text += f"+{self.build}"
        return text


def parse_semver(value: str) -> SemVer | None:
    """Parse ``value`` or return ``None`` when it is not a valid semver."""
    match = _SEMVER_RE.match((value or "").strip())
    if match is None:
        return None
    return SemVer(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        prerelease=match.group("prerelease") or "",
        build=match.group("build") or "",
    )


def _prerelease_key(prerelease: str) -> tuple[int, tuple[tuple[int, int | str], ...]]:
    """Ordering key for a pre-release group (release > any pre-release)."""
    if not prerelease:
        return (1, ())
    parts: list[tuple[int, int | str]] = []
    for chunk in prerelease.split("."):
        if chunk.isdigit():
            parts.append((0, int(chunk)))
        else:
            parts.append((1, chunk))
    return (0, tuple(parts))


def compare_semver(left: SemVer, right: SemVer) -> int:
    """Return -1, 0 or 1 for ``left`` vs ``right`` (build metadata ignored)."""
    if left.core != right.core:
        return -1 if left.core < right.core else 1
    left_key = _prerelease_key(left.prerelease)
    right_key = _prerelease_key(right.prerelease)
    if left_key == right_key:
        return 0
    return -1 if left_key < right_key else 1


def is_newer(candidate: str, current: str) -> bool:
    """True when ``candidate`` is a strictly higher semver than ``current``."""
    new = parse_semver(candidate)
    old = parse_semver(current)
    if new is None or old is None:
        return False
    return compare_semver(new, old) > 0
