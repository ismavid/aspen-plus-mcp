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


def test_sumxml_parse_reads_utf16(tmp_path):
    xml = ('<Plant xml:lang="en-US"><StreamMaterial name="S1">'
           '<TEMP_OUT domain="TEMPERATURE" unit="F"><Value>100</Value></TEMP_OUT>'
           '</StreamMaterial><BlockRadfrac name="B1"/></Plant>')
    p = tmp_path / "x.xml"
    p.write_bytes(xml.encode("utf-16"))  # writes a BOM, like Aspen
    assert bp._head(str(p)).startswith("<Plant")
    out = bp.probe_sumxml_parse(str(p))
    assert out["elements"] == {"StreamMaterial": ["S1"], "BlockRadfrac": ["B1"]}
    assert out["stream_sample"]["fields"] == [("TEMP_OUT", "F", "100")]
