"""Sync transports (D-08): ``http`` (reference), ``folder``, ``git`` and ``opds``.

All transports exchange the *same* JSON envelope; only the carrier differs:

* ``http`` - the backend itself (``/sync/state``, ``/sync/push``, ``/sync/pull``) with
  ETag and op-log semantics. It performs no I/O here, it is the reference transport;
* ``folder`` - ``mangaflow-sync.json`` inside ``MANGAFLOW_SYNC_FOLDER`` (Syncthing,
  WebDAV client, shared drive ...);
* ``git`` - branch ``mangaflow-sync`` in ``MANGAFLOW_SYNC_GIT_REPO``, a commit per push;
* ``opds`` - catalog import/export only. **Never** used for progress synchronization;
  OPDS cannot express progress, bookmarks or conflicts (D-08).

The git token is only ever passed to the ``git`` process, never logged.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import BadRequestError, ConflictError, ServiceUnavailableError
from app.core.logging import get_logger
from app.schemas.sync import SyncEnvelope

logger = get_logger("sync.transport")

#: File name used by the ``folder`` and ``git`` transports.
SYNC_FILE_NAME = "mangaflow-sync.json"

#: Branch used by the ``git`` transport.
GIT_BRANCH = "mangaflow-sync"

#: Every transport name understood by the backend.
TRANSPORT_NAMES: tuple[str, ...] = ("http", "folder", "git", "opds")


@dataclass
class HttpTransport:
    """Reference transport: this very API (ETag + op-log)."""

    settings: Settings

    name: str = "http"

    def describe(self) -> dict[str, Any]:
        """Endpoints a client uses for the reference transport."""
        return {
            "transport": self.name,
            "state": "/api/v1/sync/state",
            "push": "/api/v1/sync/push",
            "pull": "/api/v1/sync/pull",
            "resolve": "/api/v1/sync/resolve",
            "notes": "ETag + op-log; If-Match/If-None-Match are honoured.",
        }


@dataclass
class FolderTransport:
    """Reads and writes the envelope as a JSON file in a shared directory."""

    settings: Settings

    name: str = "folder"

    def directory(self) -> Path:
        """Directory that holds the shared envelope."""
        return self.settings.sync_folder_path

    def location(self, target: str | None = None) -> Path:
        """Resolve ``target`` (a file or directory) into an absolute path."""
        if not target:
            return self.directory() / SYNC_FILE_NAME
        candidate = Path(target).expanduser()
        if not candidate.is_absolute():
            candidate = self.directory() / candidate
        if candidate.is_dir():
            candidate = candidate / SYNC_FILE_NAME
        return candidate

    async def write(self, envelope: SyncEnvelope, target: str | None = None) -> str:
        """Write the envelope atomically; returns the file path."""
        path = self.location(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(envelope.model_dump(), ensure_ascii=False, indent=2)
        temporary = path.with_suffix(path.suffix + ".tmp")
        await asyncio.to_thread(temporary.write_text, payload, "utf-8")
        await asyncio.to_thread(os.replace, temporary, path)
        logger.info("sync envelope exported to %s (%d records)", path, len(envelope.records))
        return str(path)

    async def read(self, source: str | None = None) -> dict[str, Any]:
        """Read the envelope back; raises ``404``-style errors as ``BadRequestError``."""
        path = self.location(source)
        if not path.is_file():
            raise BadRequestError(f"Sync envelope not found at {path}")
        raw = await asyncio.to_thread(path.read_text, "utf-8")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BadRequestError(f"Sync envelope at {path} is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise BadRequestError(f"Sync envelope at {path} must be a JSON object")
        return parsed


@dataclass
class GitTransport:
    """Commits the envelope to ``MANGAFLOW_SYNC_GIT_REPO`` on branch ``mangaflow-sync``."""

    settings: Settings

    name: str = "git"

    def workdir(self) -> Path:
        """Local clone used by this transport."""
        return self.settings.sync_folder_path / "git"

    def remote(self) -> str:
        """Configured remote (may be a local path); empty when not configured."""
        return self.settings.sync_git_repo.strip()

    async def _git(self, *args: str, cwd: Path | None = None) -> str:
        """Run a git command and return stdout (raises on failure)."""
        command = ["git", *args]
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(cwd or self.workdir()),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (FileNotFoundError, NotImplementedError) as exc:
            raise ServiceUnavailableError(
                "git executable is not available on this host"
            ) from exc
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            message = stderr.decode("utf-8", "replace").strip() or "git failed"
            raise ConflictError(f"git {args[0]} failed: {message}")
        return stdout.decode("utf-8", "replace")

    async def ensure_repo(self) -> Path:
        """Clone (or verify) the working copy and check out the sync branch."""
        remote = self.remote()
        if not remote:
            raise BadRequestError(
                "MANGAFLOW_SYNC_GIT_REPO is not configured; the git transport is off"
            )
        workdir = self.workdir()
        if not (workdir / ".git").is_dir():
            workdir.parent.mkdir(parents=True, exist_ok=True)
            await self._git("clone", "--quiet", remote, str(workdir), cwd=workdir.parent)
        await self._git("checkout", "-B", GIT_BRANCH)
        return workdir

    async def write(self, envelope: SyncEnvelope, target: str | None = None) -> str:
        """Write the envelope, commit it and push the sync branch."""
        workdir = await self.ensure_repo()
        path = Path(target) if target else workdir / SYNC_FILE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(
            path.write_text,
            json.dumps(envelope.model_dump(), ensure_ascii=False, indent=2),
            "utf-8",
        )
        await self._git("add", str(path.name))
        await self._git(
            "-c",
            "user.name=MangaFlow",
            "-c",
            "user.email=mangaflow@localhost",
            "commit",
            "--quiet",
            "-m",
            f"sync: revision {envelope.revision} ({len(envelope.records)} records)",
        )
        token = self.settings.sync_git_token_value
        if token:
            # The token is only handed to git (as a header), never logged, never stored.
            await self._git(
                "-c",
                f"http.extraheader=Authorization: Bearer {token}",
                "push",
                "--quiet",
                "origin",
                GIT_BRANCH,
            )
        else:
            await self._git("push", "--quiet", "origin", GIT_BRANCH)
        logger.info("sync envelope committed to %s (%s)", workdir, GIT_BRANCH)
        return str(path)

    async def read(self, source: str | None = None) -> dict[str, Any]:
        """Read the envelope from the working copy (fetching the branch first)."""
        workdir = await self.ensure_repo()
        await self._git("fetch", "--quiet", "origin", GIT_BRANCH)
        await self._git("checkout", "--quiet", "FETCH_HEAD")
        path = Path(source) if source else workdir / SYNC_FILE_NAME
        if not path.is_file():
            raise BadRequestError(f"Sync envelope not found at {path}")
        raw = await asyncio.to_thread(path.read_text, "utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise BadRequestError("Sync envelope must be a JSON object")
        return parsed


@dataclass
class OpdsTransport:
    """Catalog-only transport; deliberately *not* a progress transport (D-08)."""

    settings: Settings

    name: str = "opds"

    def describe(self) -> dict[str, Any]:
        """Explain the read-only catalog role of OPDS."""
        return {
            "transport": self.name,
            "catalog": "/api/v1/opds",
            "catalog_atom": "/api/v1/opds/1.2",
            "search": "/api/v1/opds/search",
            "notes": "Catalog import/export only; progress sync is impossible by design.",
        }


def build_transport(name: str, settings: Settings) -> Any:
    """Instantiate a transport by name."""
    key = (name or "").strip().lower()
    if key == "http":
        return HttpTransport(settings=settings)
    if key == "folder":
        return FolderTransport(settings=settings)
    if key == "git":
        return GitTransport(settings=settings)
    if key == "opds":
        return OpdsTransport(settings=settings)
    raise BadRequestError(
        f"Unknown sync transport {name!r}; available: {', '.join(TRANSPORT_NAMES)}"
    )


def enabled_transports(settings: Settings) -> list[str]:
    """Configured transports, intersected with what this build implements."""
    configured = settings.sync_transport_list or list(TRANSPORT_NAMES)
    return [name for name in configured if name in TRANSPORT_NAMES]
