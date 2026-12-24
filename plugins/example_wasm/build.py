"""Build ``plugins/example_wasm/module.wasm`` from ``module.wat``.

This is the zero-toolchain build path: the plugin is authored in WebAssembly Text and
assembled with the ``wat2wasm`` that ships inside the ``wasmtime`` Python wheel, so no
Rust/C toolchain is needed.

    python plugins/example_wasm/build.py

The result is ``module.wasm`` next to this file. Two extra conveniences:

* ``--hash`` prints the ``sha256:<hex>`` string to copy into ``manifest.json``;
* ``--check`` assembles the module, prints its imports/exports and verifies that the
  module obeys the ABI from ``docs/CONTRACTS.md`` section 4.2/4.3 without writing
  anything to disk.

An AssemblyScript port of the same plugin lives in ``assembly/index.ts``; see
``README.md`` for the ``npx asc`` build (it produces the same ABI).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WAT_PATH = HERE / "module.wat"
WASM_PATH = HERE / "module.wasm"

REQUIRED_EXPORTS = (
    "memory",
    "mf_alloc",
    "mf_free",
    "mf_call",
    "mf_result_len",
)
ALLOWED_IMPORTS = {"mangaflow"}


def load_wasmtime():
    """Import wasmtime, with an actionable message when it is missing."""
    try:
        import wasmtime
    except ModuleNotFoundError:  # pragma: no cover - build-time only
        raise SystemExit(
            "wasmtime is required to build the example plugin:\n"
            "    pip install wasmtime"
        ) from None
    return wasmtime


def assemble() -> bytes:
    """Assemble ``module.wat`` into WASM bytes."""
    wasmtime = load_wasmtime()
    return bytes(wasmtime.wat2wasm(WAT_PATH.read_text(encoding="utf-8")))


def verify(wasm_bytes: bytes) -> tuple[list[tuple[str, str]], list[str]]:
    """Return the module's imports and exports after checking the ABI."""
    wasmtime = load_wasmtime()
    module = wasmtime.Module(wasmtime.Engine(), wasm_bytes)
    imports = [(item.module, item.name) for item in module.imports]
    exports = [item.name for item in module.exports]

    offenders = [pair for pair in imports if pair[0] not in ALLOWED_IMPORTS]
    if offenders:
        raise SystemExit(f"module imports functions outside the sandbox: {offenders}")
    missing = [name for name in REQUIRED_EXPORTS if name not in exports]
    if missing:
        raise SystemExit(f"module does not export: {missing}")
    return imports, exports


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="assemble and verify without writing module.wasm",
    )
    parser.add_argument(
        "--hash",
        action="store_true",
        help="print the sha256:<hex> value for manifest.json",
    )
    args = parser.parse_args(argv)

    wasm_bytes = assemble()
    imports, exports = verify(wasm_bytes)
    digest = "sha256:" + hashlib.sha256(wasm_bytes).hexdigest()

    print(f"assembled {WAT_PATH.name} -> {len(wasm_bytes)} bytes")
    print(f"imports: {imports}")
    print(f"exports: {exports}")
    print(f"integrityHash: {digest}")

    if args.check:
        print("check only: nothing written")
        return 0

    WASM_PATH.write_bytes(wasm_bytes)
    print(f"wrote {WASM_PATH}")
    if args.hash:
        print(f"put this into manifest.json: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
