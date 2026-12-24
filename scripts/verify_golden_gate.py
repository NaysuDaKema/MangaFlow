"""Run the translation golden gate exactly as CI does, twice, and show it can fail.

The translation worker ships a golden gate (``python -m worker.golden``) that exits
``1`` when a gated threshold is missed.  This script reproduces the CI invocation and then
repeats it with an impossible threshold, so the "the build turns red on a regression"
claim is backed by observation instead of intent.

Without MT credentials the run is explicitly a **mock** run: the report marks every mocked
metric and the script refuses to present the numbers as translation quality.

Usage::

    python scripts/verify_golden_gate.py

Artifacts (all under ``tests/integration/evidence/``)::

    golden_ci_command.log   stdout/stderr of the gated run
    golden-report.json      the report the CI job publishes
    golden_report.diff      unified diff against the committed baseline report
    golden_gate.json        exit codes + metrics of both runs
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
TRANSLATOR_DIR = REPO_ROOT / "translator"
BASELINE_REPORT = TRANSLATOR_DIR / "golden" / "report.json"
EVIDENCE_DIR = REPO_ROOT / "tests" / "integration" / "evidence"

#: Thresholds used by the CI job for the mock run.
DEFAULT_IOU_MIN = 0.70
DEFAULT_CER_MAX = 0.20
#: A threshold no synthetic run can meet: proves the gate is wired to the exit code.
IMPOSSIBLE_IOU_MIN = 0.999999


def translator_python() -> Path:
    """Interpreter used for the golden CLI."""
    override = os.environ.get("MANGAFLOW_TEST_TRANSLATOR_PYTHON")
    candidates = [Path(override)] if override else []
    candidates += [
        TRANSLATOR_DIR / ".venv-verify" / "Scripts" / "python.exe",
        TRANSLATOR_DIR / ".venv-verify" / "bin" / "python",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def golden_command(
    python: Path,
    report: Path,
    *,
    iou_min: float,
    cer_max: float,
) -> list[str]:
    """The CI command line for the golden gate."""
    return [
        str(python),
        "-m",
        "worker.golden",
        "--golden-dir",
        "golden",
        "--report",
        str(report),
        "--ocr-source",
        "mock",
        "--mt-source",
        "mock",
        "--fail-under-iou",
        str(iou_min),
        "--fail-under-cer",
        str(cer_max),
    ]


def run(command: list[str]) -> tuple[int, str]:
    """Run a command in ``translator/`` and return ``(exit_code, combined_output)``."""
    completed = subprocess.run(
        command,
        cwd=str(TRANSLATOR_DIR),
        capture_output=True,
        text=True,
        timeout=900,
    )
    return completed.returncode, completed.stdout + completed.stderr


def summarise(report_path: Path) -> dict[str, Any]:
    """Compact summary of a golden report (metrics, thresholds, mock flag)."""
    if not report_path.is_file():
        return {}
    document = json.loads(report_path.read_text(encoding="utf-8"))
    metrics = document.get("metrics", {})
    return {
        "pages": document.get("pages"),
        "mock": document.get("mock"),
        "passed": document.get("passed"),
        "thresholds": document.get("thresholds"),
        "failed_checks": document.get("failed_checks"),
        "iou": (metrics.get("iou") or {}).get("value"),
        "cer": (metrics.get("cer") or {}).get("value"),
        "bleu": (metrics.get("bleu") or {}).get("value"),
        "cer_mock": (metrics.get("cer") or {}).get("mock"),
        "bleu_mock": (metrics.get("bleu") or {}).get("mock"),
        "coverage_ok": document.get("coverage_ok"),
        "notes": document.get("notes"),
    }


def write_diff(baseline: Path, current: Path, destination: Path) -> bool:
    """Unified diff of the committed baseline report and the fresh run."""
    if not baseline.is_file() or not current.is_file():
        destination.write_text("no baseline report to compare against\n", encoding="utf-8")
        return False
    diff = difflib.unified_diff(
        baseline.read_text(encoding="utf-8").splitlines(),
        current.read_text(encoding="utf-8").splitlines(),
        fromfile=f"a/{baseline.name} (committed)",
        tofile=f"b/{current.name} (this run)",
        lineterm="",
    )
    text = "\n".join(diff) + "\n"
    destination.write_text(text, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_golden_gate.py")
    parser.add_argument("--iou-min", type=float, default=DEFAULT_IOU_MIN)
    parser.add_argument("--cer-max", type=float, default=DEFAULT_CER_MAX)
    parser.add_argument("--report", default=str(EVIDENCE_DIR / "golden-report.json"))
    parser.add_argument("--baseline", default=str(BASELINE_REPORT))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    report_path = Path(args.report)
    python = translator_python()

    pass_command = golden_command(python, report_path, iou_min=args.iou_min, cer_max=args.cer_max)
    pass_code, pass_output = run(pass_command)
    (EVIDENCE_DIR / "golden_ci_command.log").write_text(
        "$ " + " ".join(pass_command) + "\n\n" + pass_output, encoding="utf-8"
    )
    passed_summary = summarise(report_path)

    failing_report = EVIDENCE_DIR / "golden-report-impossible-threshold.json"
    fail_command = golden_command(
        python, failing_report, iou_min=IMPOSSIBLE_IOU_MIN, cer_max=args.cer_max
    )
    fail_code, fail_output = run(fail_command)
    (EVIDENCE_DIR / "golden_negative_control.log").write_text(
        "$ " + " ".join(fail_command) + "\n\n" + fail_output, encoding="utf-8"
    )

    baseline_written = write_diff(
        Path(args.baseline), report_path, EVIDENCE_DIR / "golden_report.diff"
    )

    result = {
        "interpreter": str(python),
        "pass_case": {
            "exit_code": pass_code,
            "expected_exit_code": 0,
            "ok": pass_code == 0,
            "thresholds": {"iou_min": args.iou_min, "cer_max": args.cer_max},
            "summary": passed_summary,
        },
        "negative_control": {
            "exit_code": fail_code,
            "expected_exit_code": 1,
            "ok": fail_code == 1,
            "thresholds": {"iou_min": IMPOSSIBLE_IOU_MIN, "cer_max": args.cer_max},
            "summary": summarise(failing_report),
        },
        "baseline_diff_written": baseline_written,
        "honesty": (
            "The report has mock=true: OCR/MT numbers come from deterministic fixture noise, "
            "not from a translation provider. They are not a translation-quality measurement."
        ),
    }
    (EVIDENCE_DIR / "golden_gate.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"python -m worker.golden (gated)     -> exit {pass_code} (expected 0)")
        print(f"python -m worker.golden (impossible) -> exit {fail_code} (expected 1)")
        print(f"IoU={passed_summary.get('iou')} CER={passed_summary.get('cer')} mock={passed_summary.get('mock')}")
    return 0 if (pass_code == 0 and fail_code == 1) else 1


if __name__ == "__main__":
    raise SystemExit(main())
