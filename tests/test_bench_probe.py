"""Offline checks for scripts/bench_probe.py (no Aspen needed)."""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "bench_probe", Path(__file__).resolve().parents[1] / "scripts" / "bench_probe.py")
bp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bp)


def test_timed_catches_errors():
    out, t, err = bp._timed(lambda: 1 / 0)
    assert out is None and t >= 0 and err.startswith("ZeroDivisionError")


def test_summary_tolerates_empty_report():
    text = bp.summary({"copy": "x.bkp"})
    assert "x.bkp" in text and "reinit_and_run" in text


def test_probe_values_without_stream():
    assert bp.probe_values(None, None) == {"error": "no stream"}
