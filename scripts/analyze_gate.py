"""Turn ``flutter analyze`` output into a gate: errors fail the build, warnings annotate.

``flutter analyze`` exits non-zero when it finds **warnings** as well as errors
(``--fatal-warnings`` is on by default), so a repository with zero analysis errors but a few
warnings can never produce a green job.  That was the CI defect reported as F-5: the client
job was red regardless of the change under test.

The gate keeps the signal without hiding the problem:

* ``error - …`` lines  -> ``::error`` annotation and exit code 1 (the build goes red);
* ``warning - …`` lines -> ``::warning`` annotation and exit code 0 (recorded, not fatal);
* ``info - …`` lines    -> counted and reported;
* ``flutter analyze`` did not produce a report at all -> exit 1 (a broken tool must not pass).

One implementation, used by ``.github/workflows/ci.yml`` and
``.github/workflows/release.yml`` and covered by ``tests/integration/test_analyze_gate.py``.

Usage::

    python scripts/analyze_gate.py --run                       # runs flutter analyze itself
    python scripts/analyze_gate.py --log analyze.log           # classifies a saved log
    python scripts/analyze_gate.py --log analyze.log --json

CI uses the two-step form (``flutter analyze … > analyze.log 2>&1 || true`` followed by
``analyze_gate.py --log analyze.log``), so the gate never depends on this process being able
to spawn ``flutter``.  On the Windows workspace of this repository ``flutter.BAT`` cannot be
spawned from a Python child at all (it hangs before producing output), which is exactly why
``--log`` is the supported CI path and ``--run`` is a convenience for POSIX hosts.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Issue lines of ``flutter analyze``; ``warning``/``info`` may be unindented.
ISSUE_PATTERNS: dict[str, re.Pattern[str]] = {
    "error": re.compile(r"^[ \t]*error[ \t]+-", re.MULTILINE),
    "warning": re.compile(r"^[ \t]*warning[ \t]+-", re.MULTILINE),
    "info": re.compile(r"^[ \t]*info[ \t]+-", re.MULTILINE),
}

#: "15 issues found." summary line.
ISSUES_FOUND = re.compile(r"(\d+)\s+issues?\s+found")


def classify(text: str) -> dict[str, int]:
    """Count ``error``/``warning``/``info`` issue lines."""
    return {name: len(pattern.findall(text)) for name, pattern in ISSUE_PATTERNS.items()}


def total_from_summary(text: str) -> int | None:
    """Issue count reported by flutter itself (``None`` when the line is absent)."""
    match = ISSUES_FOUND.search(text)
    return int(match.group(1)) if match else None


def run_flutter(
    timeout: float = 900.0, log_path: Path | None = None
) -> tuple[int, str, Path]:
    """Run ``flutter analyze --no-fatal-infos`` in ``client/`` and return its output.

    Output goes to a **file**, not a pipe: on Windows ``flutter.bat`` spawns ``dart.exe``,
    which inherits the pipe handle, so a capturing ``subprocess.run`` can wait forever for
    EOF.  The log file is also what CI publishes.
    """
    # ``which`` honours PATHEXT, so Windows finds flutter.bat (CreateProcess alone does not).
    executable = shutil.which("flutter") or "flutter"
    command = [executable, "analyze", "--no-fatal-infos"]
    target = Path(log_path) if log_path else Path(tempfile.mkstemp(suffix=".analyze.log")[1])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", errors="replace") as handle:
        completed = subprocess.run(
            command,
            cwd=str(REPO_ROOT / "client"),
            stdout=handle,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    return completed.returncode, target.read_text(encoding="utf-8", errors="replace"), target


def annotate(kind: str, message: str) -> None:
    """Emit a GitHub Actions annotation (and a plain line outside Actions)."""
    print(f"::{kind} title=flutter analyze::{message}")


def verdict(flutter_exit: int, text: str, *, annotations: bool = True) -> dict[str, Any]:
    """Decide the gate outcome for one ``flutter analyze`` run."""
    counts = classify(text)
    reported = total_from_summary(text)
    ran = reported is not None or sum(counts.values()) > 0
    result: dict[str, Any] = {
        "flutter_exit_code": flutter_exit,
        "counts": counts,
        "issues_reported_by_flutter": reported,
        "analyze_ran": ran,
    }
    if not ran:
        result["outcome"] = "tool_failed"
        if annotations:
            annotate("error", "flutter analyze не выдал отчёт — сборка не может считаться успешной")
        return result
    if counts["error"]:
        result["outcome"] = "errors"
        if annotations:
            annotate("error", f"найдено ошибок анализа: {counts['error']}")
        return result
    result["outcome"] = "ok"
    if counts["warning"] and annotations:
        annotate(
            "warning",
            f"{counts['warning']} warning(s) при 0 error: критерий G3 ('analyze без "
            "замечаний') не выполнен, сборка не блокируется (docs/QA_REPORT.md, F-5)",
        )
    return result


def exit_code_for(result: dict[str, Any]) -> int:
    """0 for ``ok``, 1 for errors and for a broken tool run."""
    return 0 if result["outcome"] == "ok" else 1


def main(argv: list[str] | None = None) -> int:
    # Deterministic output regardless of the console codepage (Windows cp1251 would mangle
    # the annotations and the log saved by the caller).
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):  # pragma: no cover - depends on the interpreter
        reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="analyze_gate.py")
    parser.add_argument("--run", action="store_true", help="run flutter analyze itself")
    parser.add_argument(
        "--log",
        default=None,
        help="with --run: where to write the output; without --run: the log to classify",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-annotations", action="store_true")
    args = parser.parse_args(argv)

    if args.run:
        flutter_exit, text, target = run_flutter(log_path=Path(args.log) if args.log else None)
    elif args.log:
        text = Path(args.log).read_text(encoding="utf-8", errors="replace")
        flutter_exit = 0
    else:
        parser.error("either --run or --log is required")

    result = verdict(flutter_exit, text, annotations=not args.no_annotations)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        counts = result["counts"]
        print(
            "flutter analyze: "
            f"error={counts['error']} warning={counts['warning']} info={counts['info']} "
            f"(flutter сообщил issues={result['issues_reported_by_flutter']}) -> "
            f"{result['outcome']}"
        )
    return exit_code_for(result)


if __name__ == "__main__":
    raise SystemExit(main())
