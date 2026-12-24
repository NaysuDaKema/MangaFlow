"""Refresh/verify ``plugins/example_js/manifest.json``.

The JS plugin needs no compilation - QuickJS runs it inside the WASM sandbox - but its
``integrityHash`` must match ``index.js`` byte for byte, because the host verifies the
hash at install **and** at every enable.

    python plugins/example_js/build.py --hash    # print the sha256:<hex> value
    python plugins/example_js/build.py --check   # static checks only
    python plugins/example_js/build.py --write   # store the hash into manifest.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

JS_PATH = HERE / "index.js"
MANIFEST_PATH = HERE / "manifest.json"


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hash", action="store_true", help="print the integrity hash")
    parser.add_argument(
        "--check", action="store_true", help="run the host's static JS checks"
    )
    parser.add_argument(
        "--write", action="store_true", help="store the hash into manifest.json"
    )
    args = parser.parse_args(argv)

    source = JS_PATH.read_text(encoding="utf-8")
    digest = "sha256:" + hashlib.sha256(JS_PATH.read_bytes()).hexdigest()
    print(f"{JS_PATH.name}: {len(source)} chars")
    print(f"integrityHash: {digest}")

    if args.check or args.write:
        from app.plugin_host.js_runtime import verify_js_source

        try:
            verify_js_source(source, plugin_id="example_js")
        except Exception as exc:  # noqa: BLE001 - report and fail the build
            print(f"static check FAILED: {exc}")
            return 1
        print("static check: ok (no fs/require/process/timers/eval, handlers defined)")

    if args.write:
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        manifest["integrityHash"] = digest
        MANIFEST_PATH.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"updated {MANIFEST_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
