"""Static checks of the release pipeline (`.github/workflows/**`).

The rules live in `scripts/check_ci_workflows.py` so the CLI and this suite cannot drift.
On top of them this module cross-checks the workflow secret usage against the table in
`docs/ORCHESTRATION.md` §5.2 and against the four build targets the release must cover.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
ORCHESTRATION = REPO_ROOT / "docs" / "ORCHESTRATION.md"
ANALYZE_GATE = SCRIPTS_DIR / "analyze_gate.py"
ANALYZE_LOG = Path(__file__).resolve().parent / "evidence" / "flutter_analyze.log"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

check_ci_workflows = pytest.importorskip(
    "check_ci_workflows", reason="the workflow checker is missing from scripts/"
)


def test_workflow_rules_report_no_problems() -> None:
    """Every rule of `scripts/check_ci_workflows.py` passes for the shipped workflows."""
    results = check_ci_workflows.run_checks()
    assert results == {"build-clients.yml": [], "golden.yml": [], "ci.yml": []}, results


def test_release_covers_all_four_targets() -> None:
    """The release matrix builds APK, Windows, Linux+AppImage and macOS+dmg."""
    document = check_ci_workflows.load_workflow("build-clients.yml")
    problems = check_ci_workflows.check_release(document)
    assert problems == [], problems
    text = check_ci_workflows._haystack(document)
    for target, alternatives in check_ci_workflows.REQUIRED_BUILD_STEPS.items():
        assert any(alternative in text for alternative in alternatives), target


def test_documented_secrets_and_workflow_secrets_agree() -> None:
    """`docs/ORCHESTRATION.md` §5.2 and the workflows list the same secret names."""
    documented = set(
        re.findall(r"`([A-Z][A-Z0-9_]{3,})`", _orchestration_secrets_section())
    )
    documented -= {"GITHUB_TOKEN"}  # provided automatically, documented separately
    referenced: set[str] = set()
    for name in ("build-clients.yml", "golden.yml", "ci.yml"):
        document = check_ci_workflows.load_workflow(name)
        referenced |= set(
            check_ci_workflows._SECRET_REF.findall(
                check_ci_workflows._haystack(document)
            )
        )
    missing_in_allowlist = documented - set(check_ci_workflows.ALLOWED_SECRETS)
    assert not missing_in_allowlist, (
        "secrets documented in docs/ORCHESTRATION.md §5.2 but unknown to the checker: "
        f"{sorted(missing_in_allowlist)}"
    )
    assert referenced <= set(check_ci_workflows.ALLOWED_SECRETS), sorted(
        referenced - set(check_ci_workflows.ALLOWED_SECRETS)
    )
    # The release must at least use the Android signing material and the golden MT keys.
    assert {"ANDROID_KEYSTORE_BASE64", "ANDROID_KEY_ALIAS"} <= set(
        check_ci_workflows.ALLOWED_SECRETS
    )
    assert "YANDEX_API_KEY" in referenced


def test_no_secret_is_interpolated_into_a_shell_command() -> None:
    """Secrets travel through `env:`/`with:`, never through a `run:` command line."""
    for name in ("build-clients.yml", "golden.yml", "ci.yml"):
        document = check_ci_workflows.load_workflow(name)
        for job in document.get("jobs", {}).values():
            if not isinstance(job, dict):
                continue
            for step in job.get("steps", []) or []:
                command = step.get("run")
                if isinstance(command, str):
                    assert "${{ secrets." not in command, (name, step.get("name"))
                    assert not re.search(r"(?<!\$\{\{\s)secrets\.", command), (
                        name,
                        step.get("name"),
                    )


def test_workflow_files_are_valid_yaml() -> None:
    """Each workflow parses and declares at least one job with steps."""
    for name in ("build-clients.yml", "golden.yml", "ci.yml"):
        document: dict[str, Any] = check_ci_workflows.load_workflow(name)
        assert document.get("jobs"), name
        assert check_ci_workflows._steps(document), name


def _run_analyze_gate(log_text: str, tmp_path: Path) -> tuple[int, str]:
    """Run ``scripts/analyze_gate.py`` over a log and return ``(exit_code, output)``."""
    log = tmp_path / "analyze.log"
    log.write_text(log_text, encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(ANALYZE_GATE), "--log", str(log), "--no-annotations"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=120,
    )
    return completed.returncode, completed.stdout + completed.stderr


def test_analyze_gate_lets_warnings_pass_and_blocks_errors(tmp_path: Path) -> None:
    """F-5 regression guard: 0 errors + warnings -> 0, any error -> 1, no report -> 1."""
    warnings_only = (
        "Analyzing client...\n"
        "   info - Dangling library doc comment - lib/a.dart:1:1\n"
        "warning - The '!' will have no effect - lib/b.dart:2:2\n"
        "warning - The '!' will have no effect - lib/c.dart:3:3\n"
        "15 issues found. (ran in 3.6s)\n"
    )
    code, output = _run_analyze_gate(warnings_only, tmp_path)
    assert code == 0, output
    assert "error=0" in output and "warning=2" in output, output

    with_error = warnings_only + "error - Undefined name 'x' - lib/d.dart:4:4\n"
    code, output = _run_analyze_gate(with_error, tmp_path)
    assert code == 1, output
    assert "error=1" in output, output

    code, output = _run_analyze_gate("", tmp_path)
    assert code == 1, output  # a tool that produced no report must not pass


def test_analyze_gate_passes_on_the_real_flutter_output() -> None:
    """The captured ``flutter analyze`` output of this repository has 0 errors."""
    if not ANALYZE_LOG.is_file():  # pragma: no cover - evidence not collected yet
        pytest.skip(f"{ANALYZE_LOG} is missing; run scripts/analyze_gate.py --run first")
    gate = pytest.importorskip("analyze_gate", reason="scripts/analyze_gate.py is missing")
    text = ANALYZE_LOG.read_text(encoding="utf-8", errors="replace")
    result = gate.verdict(0, text, annotations=False)
    assert result["counts"]["error"] == 0, result
    assert result["outcome"] == "ok", result
    assert gate.exit_code_for(result) == 0, result


def _orchestration_secrets_section() -> str:
    """The `### 5.2 Секреты` block of `docs/ORCHESTRATION.md`."""
    text = ORCHESTRATION.read_text(encoding="utf-8")
    start = text.index("### 5.2")
    end = text.index("### 5.3", start)
    return text[start:end]
