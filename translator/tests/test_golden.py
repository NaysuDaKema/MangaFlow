"""Golden set + CLI gate: fixtures, metrics, report and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from worker import golden
from worker.config import Settings

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "golden"


def lite_settings(tmp_path: Path) -> Settings:
    """A laptop install: lite detector, stub OCR, offline echo engine."""
    return Settings(
        cache_dir=str(tmp_path / "cache"),
        mt_engine="echo",
        device="cpu",
        detector_mode="lite",
        ocr_ja_backend="stub",
        ocr_cjk_backend="stub",
        max_concurrency=1,
    )


def test_golden_set_is_at_least_twelve_pages_with_full_coverage() -> None:
    pages = golden.load_golden_set(GOLDEN_DIR)
    assert len(pages) >= 12, f"the golden set must hold at least 12 pages, found {len(pages)}"
    assert golden.coverage_gaps(pages) == [], golden.coverage_of(pages)
    for page in pages:
        assert page.png_path.is_file(), page.png_path
        assert page.ref_path is not None, f"{page.page_id} has no *.ref.ru.txt"
        assert page.blocks, f"{page.page_id} has no annotated blocks"
        for block in page.blocks:
            x, y, width, height = block.bbox
            assert width > 0 and height > 0
            assert block.source_text, f"{page.page_id} block {block.id} has no source text"
            assert block.ref_ru, f"{page.page_id} block {block.id} has no Russian reference"


def test_every_reference_file_parses_to_the_same_blocks() -> None:
    for page in golden.load_golden_set(GOLDEN_DIR):
        references = golden.parse_ref_ru(page.ref_path)
        assert len(references) == len(page.blocks), page.page_id
        for block in page.blocks:
            assert references[block.id] == block.ref_ru, page.page_id


def test_metrics_reach_the_report(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    options = golden.GoldenOptions(
        golden_dir=GOLDEN_DIR,
        report_path=report_path,
        fail_under_cer=0.15,
        fail_under_iou=0.70,
        limit=3,
    )
    report = golden.run_golden(options, settings=lite_settings(tmp_path))

    assert report_path.is_file()
    written = json.loads(report_path.read_text(encoding="utf-8"))
    assert set(written["metrics"]) == {"iou", "cer", "bleu", "comet"}
    assert set(written["metrics"]["iou"]) >= {"value", "status", "mock"}

    # IoU always comes from the real detector; CER/BLEU are mocked in this tier.
    assert report["metrics"]["iou"]["status"] == "measured"
    assert report["metrics"]["iou"]["mock"] is False
    assert 0.0 < report["metrics"]["iou"]["value"] <= 1.0
    assert report["metrics"]["cer"]["status"] == "measured"
    assert report["metrics"]["cer"]["mock"] is True
    assert report["metrics"]["bleu"]["status"] == "measured"
    # COMET needs torch + unbabel-comet; skipping is a documented outcome.
    assert report["metrics"]["comet"]["status"] in {"skipped", "measured"}
    assert report["mock"] is True
    assert report["passed"] is True
    assert report["per_page"] and len(report["per_page"]) == 3


def test_comet_without_torch_is_skipped_with_a_reason() -> None:
    from worker.metrics import comet

    if _torch_installed():  # pragma: no cover - full tier only
        pytest.skip("torch is installed; COMET would actually run")
    value = comet(["источник"], ["гипотеза"], ["эталон"])
    assert value.status == "skipped"
    assert "torch" in (value.note or "")


def _torch_installed() -> bool:
    try:
        import torch  # noqa: F401

        return True
    except Exception:
        return False


def test_full_golden_run_passes_the_documented_thresholds(tmp_path: Path) -> None:
    """The exact CI command from the brief, over the whole set."""
    exit_code = golden.main(
        [
            "--golden-dir",
            str(GOLDEN_DIR),
            "--report",
            str(tmp_path / "report.json"),
            "--fail-under-cer",
            "0.15",
            "--fail-under-iou",
            "0.70",
            "--quiet",
        ]
    )
    assert exit_code == 0


def test_golden_cli_fails_when_a_threshold_is_missed(tmp_path: Path) -> None:
    """Acceptance: a missed threshold must return a non-zero exit code."""
    exit_code = golden.main(
        [
            "--golden-dir",
            str(GOLDEN_DIR),
            "--report",
            str(tmp_path / "report-fail.json"),
            "--fail-under-iou",
            "0.99",
            "--limit",
            "2",
            "--quiet",
        ]
    )
    assert exit_code == 1
    report = json.loads((tmp_path / "report-fail.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert "iou" in report["failed_checks"]


def test_golden_cli_strict_refuses_mock_metrics(tmp_path: Path) -> None:
    exit_code = golden.main(
        [
            "--golden-dir",
            str(GOLDEN_DIR),
            "--report",
            str(tmp_path / "report-strict.json"),
            "--limit",
            "1",
            "--strict",
            "--quiet",
        ]
    )
    assert exit_code == 1


def test_golden_cli_engine_ocr_without_an_engine_is_a_clear_error(tmp_path: Path, capsys) -> None:
    """The lite tier skips cleanly (exit 2 + message) instead of crashing."""
    exit_code = golden.main(
        [
            "--golden-dir",
            str(GOLDEN_DIR),
            "--report",
            str(tmp_path / "report-engine.json"),
            "--ocr-source",
            "engine",
            "--limit",
            "1",
        ]
    )
    if _ocr_engine_installed():  # pragma: no cover - full tier only
        pytest.skip("a real OCR engine is installed")
    assert exit_code == 2
    assert "no OCR engine is installed" in capsys.readouterr().err


def _ocr_engine_installed() -> bool:
    from worker.stages import ocr

    return any(ocr.backend_availability().values()) or ocr.tesseract_available()


def test_missing_golden_directory_is_reported(tmp_path: Path) -> None:
    exit_code = golden.main(["--golden-dir", str(tmp_path / "nope"), "--report", str(tmp_path / "r.json")])
    assert exit_code == 2


def test_unwritable_report_path_is_reported(tmp_path: Path, capsys) -> None:
    """A directory in place of the report file is a clear exit 2, not a traceback."""
    exit_code = golden.main(
        ["--golden-dir", str(GOLDEN_DIR), "--report", str(tmp_path), "--limit", "1", "--quiet"]
    )
    assert exit_code == 2
    assert "cannot write the golden report" in capsys.readouterr().err


def test_mock_helpers_are_deterministic() -> None:
    import random

    first = golden.mock_ocr_text("おはようございます", 0.5, random.Random(1))
    second = golden.mock_ocr_text("おはようございます", 0.5, random.Random(1))
    assert first == second
    assert golden.mock_ocr_text("текст", 0.0, random.Random(1)) == "текст"
    assert golden.mock_translation("Привет мир", 0.0, random.Random(1)) == "Привет мир"


def test_health_exposes_the_last_golden_run(client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = {
        "generated_at": "2026-12-24T10:00:00+00:00",
        "pages": 12,
        "mock": True,
        "metrics": {"iou": {"value": 0.77, "status": "measured", "mock": False}},
        "thresholds": {"iou_min": 0.7},
        "passed": True,
        "notes": ["synthetic golden set"],
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    client.app.state.settings.golden_report = str(path)
    body = client.get("/health").json()
    assert body["golden"]["pages"] == 12
    assert body["golden"]["passed"] is True
    assert body["golden"]["report"] == str(path)

    raw = client.get("/golden/report")
    assert raw.status_code == 200
    assert raw.json()["pages"] == 12


def test_golden_report_endpoint_is_404_without_a_run(client, tmp_path: Path) -> None:
    client.app.state.settings.golden_report = str(tmp_path / "missing.json")
    response = client.get("/golden/report")
    assert response.status_code == 404
    assert "python -m worker.golden" in response.json()["detail"]
