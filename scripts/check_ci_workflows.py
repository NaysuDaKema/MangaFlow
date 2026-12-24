"""Static checks for the GitHub Actions workflows (``.github/workflows/**``).

The checks are deliberately readable rules over the parsed YAML, not a schema validator:
they answer the acceptance questions directly - does the release matrix cover the four
targets, do the quality gates run, is the APK signed from secrets (with a debug fallback),
and does no secret value leak into a shell command line?

Usage::

    python scripts/check_ci_workflows.py            # human readable report
    python scripts/check_ci_workflows.py --json     # machine readable report

The same functions back ``tests/integration/test_ci_workflows.py``, so the rules cannot
drift between the CLI and the test suite.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SCRIPTS_DIR = REPO_ROOT / "scripts"

#: Secrets the release workflow is allowed to reference (docs/ORCHESTRATION.md 5.2).
ALLOWED_SECRETS: frozenset[str] = frozenset(
    {
        "ANDROID_KEYSTORE_BASE64",
        "ANDROID_KEYSTORE_PASSWORD",
        "ANDROID_KEY_ALIAS",
        "ANDROID_KEY_PASSWORD",
        "MANGAFLOW_SECRET_KEY",
        "YANDEX_API_KEY",
        "YANDEX_FOLDER_ID",
        "GOOGLE_API_KEY",
        "BLOB_SIGNING_CERT_PFX",
        "BLOB_SIGNING_CERT_PASSWORD",
        "GITHUB_TOKEN",
    }
)

#: ``(runner, target)`` pairs the release matrix has to build.
REQUIRED_TARGETS: tuple[tuple[str, str], ...] = (
    ("ubuntu-latest", "apk"),
    ("windows-latest", "windows"),
    ("ubuntu-latest", "linux"),
    ("macos-latest", "macos"),
)

#: For every target: acceptable build invocations (the documented wrapper scripts count).
REQUIRED_BUILD_STEPS: dict[str, tuple[str, ...]] = {
    "apk": ("flutter build apk --release --split-per-abi",),
    "windows": ("flutter build windows --release", "build_desktop.ps1"),
    "linux": ("flutter build linux --release", "build_desktop.sh --appimage"),
    "macos": ("flutter build macos --release", "build_desktop.sh --dmg"),
}

_SECRET_REF = re.compile(r"\$\{\{\s*secrets\.([A-Za-z0-9_]+)\s*\}\}")
_BARE_SECRET = re.compile(r"(?<!\$\{\{\s)secrets\.[A-Za-z0-9_]+")
_BASE64_BLOB = re.compile(r"[A-Za-z0-9+/]{120,}={0,2}")
_LITERAL_PROPERTY = re.compile(r"storePassword=(?!\$\{|%s|\$)\S+")


def load_workflow(name: str) -> dict[str, Any]:
    """Parse one workflow file (``name`` is a file name inside ``.github/workflows``)."""
    path = WORKFLOWS / name
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a mapping")
    return document


def triggers(document: dict[str, Any]) -> dict[str, Any]:
    """The ``on:`` mapping (PyYAML parses the bare key ``on`` as ``True``)."""
    value = document.get("on", document.get(True))
    if isinstance(value, str):
        return {value: {}}
    if isinstance(value, list):
        return {item: {} for item in value}
    return value or {}


def _strings(value: Any) -> list[str]:
    """Every string nested anywhere in ``value``."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [item for key, item in value.items() for item in _strings(key) + _strings(item)]
    if isinstance(value, list):
        return [item for entry in value for item in _strings(entry)]
    return []


def _steps(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        step
        for job in document.get("jobs", {}).values()
        for step in job.get("steps", []) or []
    ]


def _haystack(document: dict[str, Any]) -> str:
    return "\n".join(_strings(document))


def analyze_steps(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Steps that run (or should run) the ``flutter analyze`` gate."""
    return [
        step
        for step in _steps(document)
        if "flutter analyze" in str(step.get("run", ""))
        or "analyze_gate.py" in str(step.get("run", ""))
    ]


def _analyze_gate_rule(document: dict[str, Any], name: str, problems: list[str]) -> None:
    """``flutter analyze`` must go through the error/warning gate, not fail on warnings.

    Registers the F-5 defect: ``flutter analyze`` exits 1 on warnings, so a bare call can
    never produce a green job even when there are zero errors.
    """
    steps = analyze_steps(document)
    if not steps:
        problems.append(f"{name} does not run flutter analyze")
        return
    if not any("analyze_gate.py" in str(step.get("run", "")) for step in steps):
        problems.append(
            f"{name} runs flutter analyze without the error/warning gate "
            "(scripts/analyze_gate.py), so warnings would fail the job"
        )
    script = SCRIPTS_DIR / "analyze_gate.py"
    if not script.is_file():
        problems.append("scripts/analyze_gate.py is missing")
        return
    text = script.read_text(encoding="utf-8")
    for token in ("error", "warning", "exit_code_for"):
        if token not in text:
            problems.append(f"scripts/analyze_gate.py does not handle {token!r}")


def _secret_hygiene(document: dict[str, Any], problems: list[str]) -> None:
    """Only ``secrets.*`` references, never inside a ``run`` command line."""
    for name in sorted(set(_SECRET_REF.findall(_haystack(document)))):
        if name not in ALLOWED_SECRETS:
            problems.append(f"undeclared secret referenced: secrets.{name}")
    for job in document.get("jobs", {}).values():
        for step in job.get("steps", []) or []:
            command = step.get("run")
            if isinstance(command, str) and ("${{ secrets." in command or _BARE_SECRET.search(command)):
                problems.append(
                    f"step {step.get('name', step.get('uses', '?'))!r} interpolates a secret "
                    "into the shell; pass it through env: instead"
                )
            blob = step.get("with", {}).get("keystore_base64") if isinstance(step.get("with"), dict) else None
            if isinstance(blob, str) and _BASE64_BLOB.search(blob) and "${{" not in blob:
                problems.append("a keystore looks hard-coded in the workflow")
    if _LITERAL_PROPERTY.search(_haystack(document)):
        problems.append("key.properties is written with a literal password")


def check_release(document: dict[str, Any]) -> list[str]:
    """Rules for ``.github/workflows/build-clients.yml``."""
    problems: list[str] = []
    on = triggers(document)
    push = on.get("push")
    tags = (push or {}).get("tags") if isinstance(push, dict) else None
    if not tags or "v*" not in tags:
        problems.append("build-clients.yml does not trigger on push tags 'v*'")

    text = _haystack(document)
    matrix_jobs = [
        job
        for job in document.get("jobs", {}).values()
        if isinstance(job, dict)
        and isinstance(job.get("strategy"), dict)
        and job["strategy"].get("matrix")
    ]
    includes: list[dict[str, Any]] = []
    for job in matrix_jobs:
        matrix = job["strategy"]["matrix"]
        if isinstance(matrix, dict) and isinstance(matrix.get("include"), list):
            includes.extend(item for item in matrix["include"] if isinstance(item, dict))
        elif isinstance(matrix, dict):
            keys = sorted(matrix)
            for index in range(len(matrix[keys[0]])):
                includes.append({key: matrix[key][index] for key in keys})
    pairs = {(str(item.get("os")), str(item.get("target"))) for item in includes}
    for os_name, target in REQUIRED_TARGETS:
        # Сравниваем по СЕМЕЙСТВУ раннера, а не по точному образу.
        # GitHub периодически переносит `-latest` на новую ОС: `windows-latest`
        # уже несёт Visual Studio 2026, которую Flutter 3.24 не знает, поэтому
        # сборка пинится на `windows-2022`. Проверка, требующая точного имени
        # образа, ломала бы CI при каждом таком обновлении.
        family = os_name.split("-")[0]
        if not any(
            actual_target == target and actual_os.startswith(f"{family}-")
            for actual_os, actual_target in pairs
        ):
            problems.append(
                f"release matrix has no {family} runner for target {target!r}"
            )

    for target, alternatives in REQUIRED_BUILD_STEPS.items():
        if not any(alternative in text for alternative in alternatives):
            problems.append(
                f"build-clients.yml has no build step for target {target!r} "
                f"(expected one of {alternatives})"
            )
    for gate in ("flutter analyze", "flutter test", "pytest", "ruff check", "compileall -q worker"):
        if gate not in text:
            problems.append(f"build-clients.yml never runs the quality gate {gate!r}")
    _analyze_gate_rule(document, "build-clients.yml", problems)
    if "python -m worker.golden" not in text and "golden.yml" not in text:
        problems.append("build-clients.yml does not run the translation golden gate")
    for fragment in ("--appimage", "--dmg", "key.properties"):
        if fragment not in text:
            problems.append(f"build-clients.yml never mentions {fragment!r}")
    if "debug" not in text:
        problems.append("build-clients.yml documents no debug-signing fallback for PR builds")

    uploads = [
        step
        for step in _steps(document)
        if "upload-artifact" in str(step.get("uses", ""))
    ]
    if not uploads:
        problems.append("build-clients.yml never uploads a build artifact")
    for step in uploads:
        settings = step.get("with") or {}
        if settings.get("if-no-files-found") != "error":
            problems.append(
                f"artifact {settings.get('name')!r} is uploaded without "
                "if-no-files-found: error"
            )
    if not any(
        token in text
        for token in ("softprops/action-gh-release", "gh release create", "action-gh-release")
    ):
        problems.append("build-clients.yml does not publish a GitHub Release")
    _secret_hygiene(document, problems)
    return problems


def check_golden(document: dict[str, Any]) -> list[str]:
    """Rules for ``.github/workflows/golden.yml`` (translation golden set)."""
    problems: list[str] = []
    on = triggers(document)
    if "workflow_dispatch" not in on:
        problems.append("golden.yml has no workflow_dispatch trigger")
    if "pull_request" not in on:
        problems.append("golden.yml does not run on pull_request")
    elif isinstance(on["pull_request"], dict):
        paths = on["pull_request"].get("paths") or []
        if not any("translator" in str(item) for item in paths):
            problems.append("golden.yml does not filter pull_request paths to translator/**")
    text = _haystack(document)
    if "python -m worker.golden" not in text:
        problems.append("golden.yml never runs 'python -m worker.golden'")
    if "--fail-under-" not in text:
        problems.append("golden.yml gates on no threshold (--fail-under-*)")
    if "upload-artifact" not in text:
        problems.append("golden.yml does not publish the report as an artifact")
    if "MOCK" not in text.upper():
        problems.append("golden.yml does not state that mock metrics are not quality evidence")
    return problems


def check_ci(document: dict[str, Any]) -> list[str]:
    """Rules for ``.github/workflows/ci.yml``."""
    problems: list[str] = []
    text = _haystack(document)
    if "test_contract_parity.py" not in text:
        problems.append("ci.yml does not run the contract parity gate explicitly")
    if "mangaflow.golden" not in text and "golden.yml" not in text:
        problems.append("ci.yml does not run the translation golden job")
    if "tests/integration" not in text:
        problems.append("ci.yml does not run the integration suite")
    if "pytest" not in text:
        problems.append("ci.yml does not run pytest")
    _analyze_gate_rule(document, "ci.yml", problems)
    return problems


def run_checks() -> dict[str, list[str]]:
    """Every rule, keyed by workflow file name."""
    checks = {
        "build-clients.yml": check_release,
        "golden.yml": check_golden,
        "ci.yml": check_ci,
    }
    return {name: check(load_workflow(name)) for name, check in checks.items()}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    results = run_checks()
    if "--json" in args:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for name, problems in results.items():
            status = "OK" if not problems else f"{len(problems)} problem(s)"
            print(f"{name}: {status}")
            for problem in problems:
                print(f"  - {problem}")
    return 0 if not any(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
