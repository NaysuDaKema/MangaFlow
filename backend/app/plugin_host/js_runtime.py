"""QuickJS-in-WASM loader for ``runtime: "js"`` plugins (D-01, CONTRACTS.md 4.5).

There is **no JavaScript engine in the Python process**: a JS plugin is executed by a
QuickJS build compiled to WebAssembly, inside exactly the same ``wasmtime`` sandbox as
a Rust/C/AssemblyScript plugin. The host's only involvement is

1. static scrutiny of ``index.js`` (an early, cheap rejection of code that has no
   business in a plugin),
2. copying the script bytes into the guest's linear memory through
   ``mf_set_source`` - a byte copy, never an evaluation.

The WASM runtime itself must be supplied as an artifact (``quickjs.wasm``); it is not
vendored in this repository because it is a large third-party build. When the artifact
is missing the host reports ``503 sandbox_unavailable`` instead of silently falling back
to executing JavaScript in Python.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.core.logging import get_logger
from app.plugin_host.config import PluginHostSettings
from app.plugin_host.errors import AbiViolationError, SandboxUnavailableError
from app.plugin_host.sandbox import (
    ALLOWED_RUNTIME_IMPORT_MODULES,
    PluginEngine,
    SandboxInstance,
    SandboxLimits,
)

logger = get_logger("plugin_host.js")

#: Name of the JS entry point file (CONTRACTS.md 4.5).
JS_ENTRY_FILE = "index.js"

#: The runtime artifact a JS plugin needs.
QUICKJS_ARTIFACT_NAME = "quickjs.wasm"

#: The guest export a JS runtime must provide to receive the plugin script.
SOURCE_UPLOAD_EXPORT = "mf_set_source"

#: The global the plugin script must define (CONTRACTS.md 4.5).
REQUIRED_JS_GLOBAL = "mangaflow_handlers"

#: Constructs the engine is built without; their presence is treated as hostile code.
#: This is defence in depth - the real boundary is that those capabilities simply do
#: not exist in the WASM runtime - but it turns a confusing runtime error into an
#: actionable install-time rejection.
FORBIDDEN_JS_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\brequire\s*\(", "CommonJS require()"),
    (r"\bprocess\s*\.", "process object"),
    (r"\beval\s*\(", "eval()"),
    (r"\bnew\s+Function\b", "Function constructor"),
    (r"\bimportScripts\s*\(", "importScripts()"),
    (r"\bimport\s*\(", "dynamic import()"),
    (r"\bXMLHttpRequest\b", "XMLHttpRequest"),
    (r"\bWebSocket\b", "WebSocket"),
    (r"\bglobalThis\s*\.\s*fetch\b", "global fetch (use mangaflow.fetch)"),
    (r"(?<![.\w])fetch\s*\(", "global fetch (use mangaflow.fetch)"),
    (r"\bsetTimeout\s*\(", "setTimeout (timers are unavailable)"),
    (r"\bsetInterval\s*\(", "setInterval (timers are unavailable)"),
    (r"\b(?:fs|child_process|net|http|https|os)\s*\.", "node built-in module"),
    (r"\bWebAssembly\b", "WebAssembly (nested modules are not allowed)"),
)

#: ``mangaflow.*`` surface exposed to JS (CONTRACTS.md 4.5).
JS_HOST_API: tuple[str, ...] = (
    "fetch",
    "log",
    "now",
    "cache",
    "config",
    "random",
)

#: Handler names a JS plugin must implement.
JS_HANDLERS: tuple[str, ...] = (
    "search",
    "getTitle",
    "getChapters",
    "getPages",
    "latest",
    "newTitles",
)


@dataclass(frozen=True, slots=True)
class JsRuntime:
    """A located QuickJS-in-WASM runtime."""

    path: Path
    wasm_bytes: bytes

    @property
    def size(self) -> int:
        """Artifact size in bytes."""
        return len(self.wasm_bytes)

    def new_engine(self, limits: SandboxLimits) -> PluginEngine:
        """Compile the runtime module and check its import surface."""
        engine = PluginEngine(self.wasm_bytes, limits)
        engine.validate_imports(allowed_modules=ALLOWED_RUNTIME_IMPORT_MODULES)
        missing = [
            name
            for name in ("memory", "mf_alloc", "mf_free", "mf_call", "mf_result_len")
            if name not in engine.export_names()
        ]
        if missing:
            raise SandboxUnavailableError(
                f"QuickJS runtime {self.path} does not implement the plugin ABI "
                f"(missing: {', '.join(missing)})"
            )
        if SOURCE_UPLOAD_EXPORT not in engine.export_names():
            raise SandboxUnavailableError(
                f"QuickJS runtime {self.path} does not export {SOURCE_UPLOAD_EXPORT!r}, "
                "so the plugin script cannot be handed to it"
            )
        return engine


def candidate_runtime_paths(
    settings: PluginHostSettings, plugins_dir: Path | None = None
) -> tuple[Path, ...]:
    """Places the QuickJS artifact is looked for, in order of precedence."""
    candidates: list[Path] = []
    if settings.quickjs_wasm:
        candidates.append(Path(settings.quickjs_wasm).expanduser())
    if plugins_dir is not None:
        candidates.append(Path(plugins_dir) / "runtime" / QUICKJS_ARTIFACT_NAME)
    candidates.append(Path(__file__).resolve().parent / "runtime" / QUICKJS_ARTIFACT_NAME)
    candidates.append(
        Path(__file__).resolve().parent / "runtime" / "quickjs-ng.wasm"
    )
    return tuple(candidates)


def locate_quickjs_wasm(
    settings: PluginHostSettings, plugins_dir: Path | None = None
) -> Path | None:
    """Return the first existing QuickJS artifact, or ``None``."""
    for candidate in candidate_runtime_paths(settings, plugins_dir):
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:  # pragma: no cover - permission problems
            continue
    return None


def load_js_runtime(
    settings: PluginHostSettings, plugins_dir: Path | None = None
) -> JsRuntime:
    """Load the QuickJS-in-WASM artifact.

    Raises:
        SandboxUnavailableError: the artifact is missing (503 ``sandbox_unavailable``).
            The message tells the operator exactly how to obtain it; the host never
            falls back to a non-sandboxed JS engine.
    """
    path = locate_quickjs_wasm(settings, plugins_dir)
    if path is None:
        searched = ", ".join(str(item) for item in candidate_runtime_paths(settings, plugins_dir))
        raise SandboxUnavailableError(
            "the QuickJS-in-WASM runtime is not installed, so runtime='js' plugins "
            "cannot run. Build quickjs-ng for wasm32-wasi and place the result at "
            f"{QUICKJS_ARTIFACT_NAME}, or set MANGAFLOW_PLUGIN_QUICKJS_WASM. "
            f"Searched: {searched}"
        )
    try:
        wasm_bytes = path.read_bytes()
    except OSError as exc:  # pragma: no cover - unreadable artifact
        raise SandboxUnavailableError(
            f"QuickJS runtime {path} could not be read: {exc}"
        ) from exc
    logger.info("loaded QuickJS-in-WASM runtime %s (%d bytes)", path, len(wasm_bytes))
    return JsRuntime(path=path, wasm_bytes=wasm_bytes)


def blank_out_literals(source: str) -> str:
    """Replace comments and string literals with spaces, preserving offsets.

    Scanning raw text produces false positives (the word "require" inside a comment or
    a URL inside a string) and false negatives (a forbidden call hidden after a URL on
    the same line). Blanking literals keeps line/column numbers exact while scanning
    only *code*. This is a heuristic, not a parser - the real boundary remains the WASM
    runtime, which simply does not contain those capabilities.
    """
    chars = list(source)
    index = 0
    length = len(chars)
    while index < length:
        current = chars[index]
        following = chars[index + 1] if index + 1 < length else ""
        if current == "/" and following == "/":
            while index < length and chars[index] != "\n":
                chars[index] = " "
                index += 1
            continue
        if current == "/" and following == "*":
            chars[index] = chars[index + 1] = " "
            index += 2
            while index < length and not (
                chars[index] == "*" and index + 1 < length and chars[index + 1] == "/"
            ):
                if chars[index] != "\n":
                    chars[index] = " "
                index += 1
            if index < length:
                chars[index] = " "
                if index + 1 < length:
                    chars[index + 1] = " "
                index += 2
            continue
        if current in {"'", '"', "`"}:
            quote = current
            chars[index] = " "
            index += 1
            while index < length:
                if chars[index] == "\\":
                    chars[index] = " "
                    if index + 1 < length and chars[index + 1] != "\n":
                        chars[index + 1] = " "
                    index += 2
                    continue
                if chars[index] == quote:
                    chars[index] = " "
                    index += 1
                    break
                if chars[index] != "\n":
                    chars[index] = " "
                index += 1
            continue
        index += 1
    return "".join(chars)


def verify_js_source(source: str, *, plugin_id: str = "<unknown>") -> None:
    """Statically reject a JS plugin that expects capabilities the sandbox lacks.

    Raises:
        AbiViolationError: a forbidden construct is present or the required handlers
            object is missing.
    """
    if not source.strip():
        raise AbiViolationError(f"plugin {plugin_id!r} has an empty JS entry point")
    scannable = blank_out_literals(source)
    for pattern, label in FORBIDDEN_JS_PATTERNS:
        match = re.search(pattern, scannable)
        if match is not None:
            line = scannable[: match.start()].count("\n") + 1
            raise AbiViolationError(
                f"plugin {plugin_id!r} uses {label} (line {line}); plugin JavaScript "
                "runs inside the WASM sandbox and has no access to it. "
                f"Available API: mangaflow.{{{', '.join(JS_HOST_API)}}}"
            )
    if REQUIRED_JS_GLOBAL not in scannable:
        raise AbiViolationError(
            f"plugin {plugin_id!r} must define globalThis.{REQUIRED_JS_GLOBAL}"
        )
    for handler in JS_HANDLERS:
        if not re.search(rf"\b{handler}\b", scannable):
            logger.debug("plugin %s does not implement handler %s", plugin_id, handler)


def prepare_js_instance(
    instance: SandboxInstance, source: str, *, plugin_id: str = "<unknown>"
) -> None:
    """Validate ``source`` and hand it to the QuickJS runtime inside ``instance``."""
    verify_js_source(source, plugin_id=plugin_id)
    if not instance.supports_source_upload():
        raise SandboxUnavailableError(
            f"plugin {plugin_id!r} needs the QuickJS-in-WASM runtime, which must export "
            f"{SOURCE_UPLOAD_EXPORT!r}"
        )
    instance.set_source(source.encode("utf-8"))
    logger.debug("uploaded %d bytes of JS to the sandbox for %s", len(source), plugin_id)


def read_js_entry(plugin_dir: Path, entry: str = JS_ENTRY_FILE) -> str:
    """Read a plugin's JS entry point from disk.

    Raises:
        SandboxUnavailableError: the file is missing or unreadable.
    """
    path = Path(plugin_dir) / entry
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SandboxUnavailableError(
            f"JS entry point {path} could not be read: {exc}"
        ) from exc
