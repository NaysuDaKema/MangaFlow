"""Shared helpers for the ``test_plugin_*`` suite.

Everything here is deliberately dependency-light: the fixtures build real WASM modules
from WebAssembly Text with ``wasmtime.wat2wasm``, so the sandbox tests exercise the
actual ABI instead of a Python stand-in.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx
import pytest
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.lifecycle import PluginManager
from app.plugin_host.proxy import NetworkProxy
from app.plugin_host.store import InMemoryPluginStore

REPO_ROOT = BACKEND_DIR.parent
EXAMPLE_WASM_DIR = REPO_ROOT / "plugins" / "example_wasm"
EXAMPLE_JS_DIR = REPO_ROOT / "plugins" / "example_js"


# --------------------------------------------------------------------- wasm ----
def wat_to_wasm(wat: str) -> bytes:
    """Assemble WebAssembly Text into a binary module."""
    wasmtime = pytest.importorskip("wasmtime", reason="the plugin sandbox needs wasmtime")
    return bytes(wasmtime.wat2wasm(wat))


def _wat_string(text: str) -> str:
    """Escape a Python string for a WAT data segment."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def abi_module(
    response: str = '{"ok":true,"data":{"ok":true}}',
    *,
    behavior: str = "static",
    memory_pages: int = 1,
    extra_import: tuple[str, str] | None = None,
    response_offset: int = 1024,
) -> bytes:
    """Build a plugin module that implements the documented ABI.

    Args:
        response: JSON the module returns for ``behavior="static"``.
        behavior: ``static`` | ``trap`` | ``spin`` | ``grow`` | ``echo`` |
            ``alloc_echo``.
        memory_pages: initial linear memory size.
        extra_import: an additional import ``(module, name)`` used to test the
            capability allowlist.
        response_offset: where the response string lives in linear memory.
    """
    extra = (
        f'(import "{extra_import[0]}" "{extra_import[1]}" '
        f"(func $extra (param i32 i32) (result i32)))"
        if extra_import
        else ""
    )
    if behavior == "trap":
        body = "unreachable"
    elif behavior == "spin":
        body = "(loop $l (br $l)) (i32.const 0)"
    elif behavior == "grow":
        body = (
            "(if (i32.eq (memory.grow (i32.const 4096)) (i32.const -1)) "
            "(then (unreachable))) (i32.const 0)"
        )
    elif behavior == "alloc_echo":
        # Ask for far more linear memory than the host limit allows: the host must
        # classify this as out-of-memory instead of trapping the backend.
        body = "(drop (memory.grow (i32.const 4096))) (i32.const 0)"
    elif behavior == "grow_result":
        # Report whether a large `memory.grow` succeeded: the guest must see -1 rather
        # than a trap when the host's StoreLimits refuse the growth.
        body = """
        (if (i32.eq (memory.grow (i32.const 1024)) (i32.const -1))
          (then
            (global.set $result_len (call $strlen (i32.const 8192)))
            (return (i32.const 8192))))
        (global.set $result_len (call $strlen (i32.const 8448)))
        (i32.const 8448)
        """
    elif behavior == "echo":
        body = """
        (local.set $plen (call $strlen (i32.const 2048)))
        (local.set $slen (call $strlen (i32.const 4096)))
        (local.set $len (i32.add (i32.add (local.get $plen) (local.get $req_len))
                                 (local.get $slen)))
        (local.set $out (call $mf_alloc_local (local.get $len)))
        (if (i32.eqz (local.get $out)) (then (unreachable)))
        (memory.copy (local.get $out) (i32.const 2048) (local.get $plen))
        (memory.copy (i32.add (local.get $out) (local.get $plen))
                     (local.get $req_ptr) (local.get $req_len))
        (memory.copy (i32.add (i32.add (local.get $out) (local.get $plen))
                              (local.get $req_len))
                     (i32.const 4096) (local.get $slen))
        (global.set $result_len (local.get $len))
        (local.get $out)
        """
    else:
        body = (
            "(global.set $result_len (call $strlen (i32.const "
            f"{response_offset}))) (i32.const {response_offset})"
        )
    # Locals must be declared before any instruction, so the echo variant gets its
    # declarations injected at the top of the function body.
    locals_decl = (
        "(local $len i32) (local $out i32) (local $plen i32) (local $slen i32)"
        if behavior == "echo"
        else ""
    )

    wat = f"""
(module
  (import "mangaflow" "log" (func $log (param i32 i32 i32)))
  {extra}
  (memory (export "memory") {memory_pages})
  (global $bump (mut i32) (i32.const 65536))
  (global $result_len (mut i32) (i32.const 0))
  (data (i32.const {response_offset}) "{_wat_string(response)}\\00")
  (data (i32.const 8192) "{{\\"ok\\":true,\\"data\\":{{\\"grew\\":false}}}}\\00")
  (data (i32.const 8448) "{{\\"ok\\":true,\\"data\\":{{\\"grew\\":true}}}}\\00")
  (data (i32.const 2048) "{{\\"ok\\":true,\\"data\\":{{\\"request\\":")
  (data (i32.const 4096) "}}}}")

  (func $strlen (param $ptr i32) (result i32)
    (local $n i32)
    (block $done
      (loop $loop
        (br_if $done (i32.eqz (i32.load8_u (i32.add (local.get $ptr) (local.get $n)))))
        (local.set $n (i32.add (local.get $n) (i32.const 1)))
        (br $loop)))
    local.get $n)

  (func $mf_alloc_local (param $len i32) (result i32)
    (local $ptr i32) (local $need i32) (local $have i32)
    global.get $bump
    local.set $ptr
    local.get $ptr
    local.get $len
    i32.add
    local.set $need
    memory.size
    i32.const 65536
    i32.mul
    local.set $have
    (if (i32.gt_u (local.get $need) (local.get $have))
      (then
        (drop (memory.grow
          (i32.div_u
            (i32.add (i32.sub (local.get $need) (local.get $have)) (i32.const 65535))
            (i32.const 65536))))))
    memory.size
    i32.const 65536
    i32.mul
    local.set $have
    (if (i32.gt_u (local.get $need) (local.get $have))
      (then (return (i32.const 0))))
    local.get $need
    global.set $bump
    local.get $ptr)

  (func (export "mf_alloc") (param $len i32) (result i32)
    (call $mf_alloc_local (local.get $len)))
  (func (export "mf_free") (param i32 i32))
  (func (export "mf_result_len") (result i32) (global.get $result_len))
  (func (export "mf_call") (param $req_ptr i32) (param $req_len i32) (result i32)
    {locals_decl}
    (call $log (i32.const 1) (local.get $req_ptr) (local.get $req_len))
    {body})
)
"""
    return wat_to_wasm(wat)


# ----------------------------------------------------------------- manifest ----
def manifest_dict(
    *,
    plugin_id: str = "test_plugin",
    version: str = "1.0.0",
    api_version: str = "1.0",
    runtime: str = "wasm",
    entry: str | None = None,
    module: bytes = b"",
    integrity: str | None = None,
    domains: list[str] | None = None,
    permissions: list[str] | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Build a manifest dict; ``integrity`` defaults to the real module hash."""
    payload: dict[str, Any] = {
        "apiVersion": api_version,
        "id": plugin_id,
        "name": "Test Plugin",
        "version": version,
        "author": "Test Author",
        "description": "A plugin used by the plugin-host tests.",
        "sourceUrl": "https://example.org",
        "allowedDomains": domains if domains is not None else ["example.org", "*.example.org"],
        "integrityHash": integrity
        if integrity is not None
        else "sha256:" + hashlib.sha256(module).hexdigest(),
        "runtime": runtime,
        "entry": entry or ("index.js" if runtime == "js" else "module.wasm"),
        "permissions": permissions if permissions is not None else ["net", "cache", "config"],
        "languages": ["en"],
        "contentTypes": ["manga"],
        "configSchema": {},
        "legalNote": "Test fixture; example.org only.",
    }
    payload.update(overrides)
    return payload


def manifest_bytes(module: bytes, **kwargs: Any) -> bytes:
    """JSON-encode :func:`manifest_dict`."""
    return json.dumps(manifest_dict(module=module, **kwargs)).encode("utf-8")


def module_and_manifest(
    response: str = '{"ok":true,"data":{"ok":true}}', **kwargs: Any
) -> tuple[bytes, bytes]:
    """Return ``(module_bytes, manifest_bytes)`` for a synthetic plugin."""
    module = abi_module(response, **{k: v for k, v in kwargs.items() if k in {"behavior", "memory_pages", "extra_import"}})
    manifest_kwargs = {k: v for k, v in kwargs.items() if k not in {"behavior", "memory_pages", "extra_import"}}
    return module, manifest_bytes(module, **manifest_kwargs)


# -------------------------------------------------------------------- host ----
class RecordingTransport(httpx.MockTransport):
    """``MockTransport`` that records every request it is asked to send.

    The proxy tests assert on ``transport.calls``: a blocked domain must leave this
    list empty, which proves the request never reached the transport (and therefore
    never reached the network).
    """

    def __init__(self, handler: Any = None) -> None:
        self.calls: list[httpx.Request] = []
        self.bodies: list[dict[str, Any]] = []

        def default_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"ok": True})

        def wrapped(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return (handler or default_handler)(request)

        super().__init__(wrapped)


def make_manager(
    tmp_path: Path,
    *,
    transport: RecordingTransport | None = None,
    **setting_overrides: Any,
) -> tuple[PluginManager, RecordingTransport, httpx.AsyncClient]:
    """Build a manager with an in-memory store and a recording HTTP transport."""
    settings = PluginHostSettings(
        plugins_dir=str(tmp_path / "plugins"),
        memory_mb=setting_overrides.pop("memory_mb", 16),
        fuel=setting_overrides.pop("fuel", 200_000_000),
        timeout_seconds=setting_overrides.pop("timeout_seconds", 5),
        rpm=setting_overrides.pop("rpm", 1000),
        max_response_bytes=setting_overrides.pop("max_response_bytes", 1024 * 1024),
        pool_size=setting_overrides.pop("pool_size", 4),
        allow_unsigned=setting_overrides.pop("allow_unsigned", False),
        **setting_overrides,
    )
    transport = transport or RecordingTransport()
    client = httpx.AsyncClient(transport=transport)
    manager = PluginManager(
        settings=settings,
        store=InMemoryPluginStore(),
        proxy=NetworkProxy(settings, client=client),
        plugins_dir=Path(settings.plugins_dir),
    )
    return manager, transport, client


def rss_bytes() -> int:
    """Current resident set size of this process in bytes (best effort)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel32.K32GetProcessMemoryInfo
        query.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        query.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if query(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return int(counters.WorkingSetSize)
    statm = Path("/proc/self/statm")
    if statm.exists():
        pages = int(statm.read_text(encoding="utf-8").split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    try:  # pragma: no cover - non-Linux fallback
        import resource

        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    except (ImportError, AttributeError):  # pragma: no cover - exotic platforms
        return 0


@pytest.fixture()
def plugin_root(tmp_path: Path) -> Path:
    """Root directory that holds installed plugins for one test."""
    root = tmp_path / "plugins"
    root.mkdir(parents=True, exist_ok=True)
    return root
