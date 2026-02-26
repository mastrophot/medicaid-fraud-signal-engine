from pathlib import Path
import json

import polars as pl

from src.main import run_pipeline


def _run_fixture(tmp_path: Path):
    fixture_dir = Path(__file__).parent / "fixtures"
    medicaid_csv = fixture_dir / "medicaid_fixture.csv"
    leie_csv = fixture_dir / "leie_fixture.csv"
    nppes_csv = fixture_dir / "nppes_fixture.csv"

    medicaid_parquet = tmp_path / "medicaid.parquet"
    pl.read_csv(medicaid_csv).write_parquet(medicaid_parquet)

    out = tmp_path / "fraud_signals.json"
    report = run_pipeline(
        medicaid=str(medicaid_parquet),
        leie=str(leie_csv),
        nppes=str(nppes_csv),
        output=str(out),
        no_gpu=True,
        tool_version="test",
    )
    assert out.exists()
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["tool_version"] == "test"
    return report


def test_signal_1_excluded_provider(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["excluded_provider"] >= 1


def test_signal_2_billing_outlier(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["billing_outlier"] >= 1


def test_signal_3_rapid_escalation(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["rapid_escalation"] >= 1


def test_signal_4_workforce_impossibility(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["workforce_impossibility"] >= 1


def test_signal_5_shared_official(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["shared_official"] >= 1


def test_signal_6_geographic_implausibility(tmp_path: Path):
    report = _run_fixture(tmp_path)
    assert report["signal_counts"]["geographic_implausibility"] >= 1
