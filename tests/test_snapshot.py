"""Results snapshot (SUMXML export) parsing, caching and the tools built on it."""

from __future__ import annotations

import pytest

from aspen_mcp import snapshot

SUMXML = """<Plant xml:lang="en-US">
<Run-status name="RUN-STATUS"><PAMB domain="PRESSURE" unit="PSIA"><Value>14.6959488</Value></PAMB></Run-status>
<BlockRadfrac name="B1">
 <IN_STRMID default="yes"><IN_STR items="1,2"/><Value>1,2</Value></IN_STRMID>
 <BLKSTAT><Value>0</Value></BLKSTAT>
 <TOT_MOLE_ABS domain="MOLE-FLOW" unit="LBMOL/HR"><Value>1600</Value></TOT_MOLE_ABS>
 <BAL_MASG_FLW domain="MASS-FLOW"/>
</BlockRadfrac>
<StreamMaterial name="3">
 <MOLEFRAC><SUBSTREAM items="MIXED"/><COMPONENTS items="TOLUENE,PHENOL,MCH"/><Value>0.0261,0.0014,0.9726</Value></MOLEFRAC>
 <X><COMPONENTS items="TOLUENE,PHENOL,MCH"/><Value>0.0261,0.0014,0.9726</Value></X>
 <MOLEFLMX unit="LBMOL/HR"><Value>200</Value></MOLEFLMX>
 <TEMP_OUT unit="F"><SUBSTREAM items="MIXED"/><Value>218.83</Value></TEMP_OUT>
 <PRES_OUT unit="PSIA"><Value>16</Value></PRES_OUT>
 <RES_TEMP unit="F"><Value>218.83</Value></RES_TEMP>
 <SOURCE><Value>B1</Value></SOURCE>
 <DESTINATION><Value></Value></DESTINATION>
</StreamMaterial>
<Utility name="CW"><PRICE unit="$/GAL"><Value>0.1</Value></PRICE></Utility>
</Plant>"""


def test_parse_splits_streams_blocks_objects():
    snap = snapshot.parse(SUMXML)
    assert list(snap["streams"]) == ["3"]
    b1 = snap["blocks"]["B1"]
    assert b1["type"] == "RADFRAC"
    assert b1["fields"]["TOT_MOLE_ABS"] == {"u": "LBMOL/HR", "v": 1600}
    assert b1["fields"]["IN_STRMID"]["v"] == {"1": 1, "2": 2}
    assert b1["fields"]["BAL_MASG_FLW"] == {"v": None}
    assert snap["run_status"]["PAMB"]["u"] == "PSIA"
    assert snap["objects"]["Utility"]["CW"]["PRICE"]["v"] == 0.1
    s3 = snap["streams"]["3"]["fields"]
    assert s3["MOLEFRAC"]["v"]["MCH"] == 0.9726
    assert s3["SOURCE"]["v"] == "B1" and s3["DESTINATION"]["v"] is None


def test_read_text_handles_utf16_bom(tmp_path):
    p = tmp_path / "s.xml"
    p.write_bytes(SUMXML.encode("utf-16"))
    assert snapshot.parse(snapshot._read_text(str(p)))["blocks"]["B1"]["type"] == "RADFRAC"


def test_memo_caches_until_invalidate(monkeypatch):
    from aspen_mcp.com_bridge import aspen
    monkeypatch.setattr(aspen, "_attached", False, raising=False)
    calls = []
    f = lambda: calls.append(1) or len(calls)
    assert snapshot.memo("x", f) == 1
    assert snapshot.memo("x", f) == 1
    snapshot.invalidate()
    assert snapshot.memo("x", f) == 2


def test_memo_never_caches_gui_documents(monkeypatch):
    from aspen_mcp.com_bridge import aspen
    monkeypatch.setattr(aspen, "_attached", True, raising=False)
    calls = []
    f = lambda: calls.append(1) or len(calls)
    snapshot.memo("x", f)
    assert snapshot.memo("x", f) == 2


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("ASPEN_MCP_SNAPSHOT", "0")
    assert snapshot.get() is None


@pytest.fixture
def with_snapshot(fake_aspen, monkeypatch):
    snap = snapshot.parse(SUMXML)
    monkeypatch.setattr(snapshot, "get", lambda: snap)
    return snap


def test_get_streams_table(with_snapshot):
    from aspen_mcp.tools.streams import tool_get_streams
    r = tool_get_streams()
    assert r["components"] == ["TOLUENE", "PHENOL", "MCH"]
    row = r["streams"]["3"]
    assert row["TEMP_OUT"] == 218.83 and row["MOLEFRAC"] == [0.0261, 0.0014, 0.9726]
    assert r["units"]["TEMP_OUT"] == "F" and r["units"]["MOLEFLMX"] == "LBMOL/HR"
    assert "VFRAC_OUT" in r["unknown_fields"]


def test_get_streams_rejects_bad_basis_and_reports_missing(with_snapshot):
    from aspen_mcp.tools.streams import tool_get_streams
    assert "error" in tool_get_streams(composition="PPM")
    r = tool_get_streams(names=["3", "NOPE"], fields=["TEMP_OUT"], composition=None)
    assert r["not_in_snapshot"] == ["NOPE"] and r["streams"]["3"] == {"TEMP_OUT": 218.83}


def test_get_stream_uses_snapshot_and_keeps_connections(with_snapshot):
    from aspen_mcp.tools.streams import tool_get_stream
    r = tool_get_stream("3")
    assert r["read_from"] == "results snapshot"
    assert r["res_temp"] == 218.83 and r["units"]["res_temp"] == "F"
    assert r["mole_frac_liq"]["MCH"] == 0.9726
    assert r["connections"]["source"] == {"block": "B1", "port": "LD(OUT)"}
    assert r["unit_set"] == {"input": "ENG", "output": "ENG"}


def test_get_stream_falls_back_when_not_in_snapshot(with_snapshot):
    from aspen_mcp.tools.streams import tool_get_stream
    r = tool_get_stream("1")  # only in the COM tree
    assert "read_from" not in r and r["res_temp"] == 220.0


def test_block_summary_from_snapshot(with_snapshot):
    from aspen_mcp.tools.blocks import tool_get_block
    r = tool_get_block("B1")
    assert r["detail"] == "summary" and r["read_from"] == "results snapshot"
    assert r["input"] == {"NSTAGE": 22, "BASIS_RR": 8.0}
    assert r["output"]["TOT_MOLE_ABS"] == 1600 and "BAL_MASG_FLW" not in r["output"]
    assert r["units"]["output"] == {"TOT_MOLE_ABS": "LBMOL/HR"}


def test_block_full_detail_keeps_old_shape(fake_aspen):
    from aspen_mcp.tools.blocks import tool_get_block
    r = tool_get_block("B1", detail="full")
    assert set(r) >= {"input", "output", "ports", "units", "connections"}


def test_ports_walk_is_cached(fake_aspen, monkeypatch):
    from aspen_mcp.tools import streams
    monkeypatch.setattr(fake_aspen, "_attached", False, raising=False)
    calls = []
    real = streams._get_block_ports_on_com
    monkeypatch.setattr(streams, "_get_block_ports_on_com", lambda: calls.append(1) or real())
    streams.tool_get_stream("3")
    streams.tool_get_stream("4")
    assert len(calls) == 1
    snapshot.invalidate()
    streams.tool_get_stream("3")
    assert len(calls) == 2


def test_write_tools_invalidate(monkeypatch):
    from aspen_mcp import server
    gens = []
    monkeypatch.setattr(snapshot, "invalidate", lambda: gens.append(1))

    def set_param():
        return "ok"
    def run():
        return "ran"
    assert server._invalidating(set_param)() == "ok" and len(gens) == 2
    gens.clear()
    assert server._invalidating(run)() == "ran" and len(gens) == 1  # before only


def test_connection_error_codes_are_compared_unsigned():
    from aspen_mcp.com_bridge import _is_connection_error

    class E(Exception):
        def __init__(self, hresult):
            self.hresult = hresult
    assert _is_connection_error(E(-2147023174))      # 0x800706BA RPC server unavailable
    assert not _is_connection_error(E(-2147467259))  # 0x80004005 E_FAIL: ordinary error
    assert not _is_connection_error(E(-2147352567))  # DISP_E_EXCEPTION


def test_input_complete_bits():
    from aspen_mcp.tools.analysis import _input_complete

    class Node:
        def __init__(self, v):
            self.v = v
        def AttributeValue(self, n):
            assert n == 12
            if isinstance(self.v, Exception):
                raise self.v
            return self.v
    assert _input_complete(Node(9345))          # ENABLED+UNRECONCILED+INPUT_COMPLETE+SUCCESS
    assert not _input_complete(Node(8192 + 64))  # INPUT_INCOMPLETE
    assert not _input_complete(Node(RuntimeError("no attr")))


def test_get_streams_falls_back_to_com_fields(fake_aspen, monkeypatch):
    from aspen_mcp.tools.streams import tool_get_streams
    monkeypatch.setattr(snapshot, "get", lambda: None)
    r = tool_get_streams(fields=["RES_TEMP", "RES_PRES"], composition=None)
    assert r["read_from"].startswith("COM")
    assert r["streams"]["3"] == {"RES_TEMP": 218.83, "RES_PRES": 16.0}
    assert r["units"] == {"RES_TEMP": "F", "RES_PRES": "psia"}


def test_com_table_reads_substream_indexed_fields(monkeypatch):
    """TEMP_OUT and MOLEFRAC sit under MIXED in the COM tree; the indexed node's
    own Value (seen live as 1) must not be reported."""
    from conftest import G, N, _FakeApp
    from aspen_mcp.com_bridge import aspen
    from aspen_mcp.tools.streams import tool_get_streams
    temp = G("TEMP_OUT", N("MIXED", 180.5, "C"), value=1)
    frac = G("MOLEFRAC", G("MIXED", N("A", 0.25), N("B", 0.75)), value=1)
    tree = G("root", G("Data", G("Streams", G("S1", G("Output", temp, frac))), G("Blocks")))
    monkeypatch.setattr(aspen, "_app", _FakeApp(tree), raising=False)
    monkeypatch.setattr(aspen, "call", lambda fn: fn())
    monkeypatch.setattr(snapshot, "get", lambda: None)
    r = tool_get_streams(fields=["TEMP_OUT"])
    assert r["streams"]["S1"] == {"TEMP_OUT": 180.5, "MOLEFRAC": [0.25, 0.75]}
    assert r["units"]["TEMP_OUT"] == "C" and r["components"] == ["A", "B"]
