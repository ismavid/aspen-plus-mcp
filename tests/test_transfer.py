"""Offline tests for export_backup / import_backup (tools/transfer.py) and the tool annotations."""

import base64
import gzip
import os
import random

import pytest

from aspen_mcp import safety
from aspen_mcp.tools import transfer as tr


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    tr._exports.clear()
    tr._imports.clear()
    monkeypatch.setenv("ASPEN_MCP_WORKDIR", str(tmp_path / "work"))
    safety.state.reset()
    safety.state.history.clear()
    yield
    safety.state.reset()


# Random bytes do not compress, so a small part size really gives several parts.
RAW = b";PFSVData\r\n" + random.Random(7).randbytes(60_000) + "Unidad °C\r\n".encode("latin-1")


def _join(first):
    parts = [first["data"]]
    for i in range(1, first["chunks"]):
        nxt = tr.export_part(first["token"], i)
        assert nxt["chunk"] == i and nxt["token"] == first["token"]
        parts.append(nxt["data"])
    return tr.unpack("".join(parts))


def test_pack_round_trip_keeps_every_byte():
    assert tr.unpack(tr.pack(RAW)) == RAW
    assert tr.unpack(base64.b64encode(RAW).decode()) == RAW          # plain base64 is accepted
    assert tr.pack(RAW) == tr.pack(RAW)                              # reproducible


def test_export_in_parts_joins_back_to_the_file():
    first = tr.new_export("plant.bkp", RAW, chunk_chars=20_000, path=r"C:\work\plant.bkp")
    assert first["chunk"] == 0 and first["chunks"] > 1 and first["bytes"] == len(RAW)
    assert all(len(tr.export_part(first["token"], i)["data"]) <= 20_000 for i in range(first["chunks"]))
    assert _join(first) == RAW
    assert first["name"] == "plant.bkp" and first["encoding"] == "gzip+base64"


def test_part_size_is_clamped():
    assert tr.part_size(None) == tr.DEFAULT_PART_CHARS
    assert tr.part_size(5) == tr.MIN_PART_CHARS
    assert tr.part_size(10**9) == tr.MAX_PART_CHARS


def test_export_token_errors_and_only_recent_exports_are_kept():
    a = tr.new_export("a.bkp", b"a" * 10)
    with pytest.raises(tr.TransferError):
        tr.export_part("nope", 0)
    with pytest.raises(tr.TransferError):
        tr.export_part(a["token"], 5)
    tr.new_export("b.bkp", b"b" * 10)
    tr.new_export("c.bkp", b"c" * 10)
    assert a["token"] not in tr._exports and len(tr._exports) == tr.KEEP_EXPORTS


@pytest.mark.parametrize("given, expected", [
    ("plant.bkp", "plant.bkp"),
    (r"C:\Users\x\..\..\Windows\evil.bkp", "evil.bkp"),
    ("../../etc/passwd", "passwd.bkp"),
    ("viewer.txt", "viewer.bkp"),
    ("My Plant v2.APWZ", "My Plant v2.apwz"),
    ("", "imported.bkp"),
    ("CON.bkp", "_CON.bkp"),
    ("a<b>|c?.bkp", "a_b__c_.bkp"),
])
def test_safe_name(given, expected):
    assert tr.safe_name(given) == expected


def test_receive_single_and_multi_part():
    assert tr.receive_part("p.bkp", tr.pack(RAW), 0, 1, None) == ("p.bkp", RAW)
    data = tr.pack(RAW)
    parts = tr.split(data, 7_000)
    n = len(parts)
    assert n > 2
    order = [1, 0] + list(range(2, n))                               # parts may arrive out of order
    out = None
    for i in order:
        out = tr.receive_part("p.bkp", parts[i], i, n, "tok")
        if i != order[-1]:
            assert out is None
    assert out == ("p.bkp", RAW) and "tok" not in tr._imports


def test_receive_rejects_bad_input():
    with pytest.raises(tr.TransferError):
        tr.receive_part("p.bkp", "", 0, 1, None)
    with pytest.raises(tr.TransferError):
        tr.receive_part("p.bkp", "x", 3, 2, "t")
    with pytest.raises(tr.TransferError):
        tr.receive_part("p.bkp", "abcd", 0, 2, None)                 # several parts need a token
    with pytest.raises(tr.TransferError):
        tr.receive_part("p.bkp", "not base64 !!", 0, 1, None)
    tr.receive_part("p.bkp", "abcd", 0, 3, "t2")
    with pytest.raises(tr.TransferError):
        tr.receive_part("p.bkp", "abcd", 1, 4, "t2")                 # part count changed


def test_unpack_refuses_a_gzip_that_expands_past_the_limit(monkeypatch):
    monkeypatch.setattr(tr, "MAX_FILE_BYTES", 1 << 20)
    bomb = base64.b64encode(gzip.compress(b"\0" * (4 << 20))).decode()
    with pytest.raises(tr.TransferError):
        tr.unpack(bomb)


def test_write_import_stays_in_the_work_folder(tmp_path):
    p1 = tr.write_import(r"..\..\evil.bkp", b"one", stamp="S")
    p2 = tr.write_import("evil.bkp", b"two", stamp="S")
    root = os.path.realpath(tmp_path / "work" / "imports")
    assert os.path.dirname(os.path.realpath(p1)) == root and os.path.dirname(os.path.realpath(p2)) == root
    assert p1 != p2 and open(p1, "rb").read() == b"one" and open(p2, "rb").read() == b"two"


def test_import_tool_opens_the_file_and_logs_without_the_data(monkeypatch):
    from aspen_mcp.tools import simulation
    opened = []
    monkeypatch.setattr(simulation, "tool_open_file", lambda path: opened.append(path) or "Opened a working copy: X")
    data = tr.pack(RAW)
    parts = tr.split(data, len(data) // 2 + 1)
    assert tr.tool_import_backup("plant.bkp", parts[0], 0, 2, "t") == "Received part 1 of 2."
    assert not opened
    out = tr.tool_import_backup("plant.bkp", parts[1], 1, 2, "t")
    assert out.startswith("Received plant.bkp (%d bytes)" % len(RAW)) and len(opened) == 1
    assert open(opened[0], "rb").read() == RAW
    entry = safety.state.history[-1]
    assert entry["tool"] == "import_backup" and entry["args"]["bytes"] == len(RAW)
    assert "data" not in entry["args"] and data[:40] not in str(entry)


def test_import_tool_reports_errors_as_text(monkeypatch):
    from aspen_mcp.tools import simulation
    assert tr.tool_import_backup("p.bkp", "???", 0, 1).startswith("Error: ")
    monkeypatch.setattr(simulation, "tool_open_file", lambda path: "Error: Aspen is busy")
    assert tr.tool_import_backup("p.bkp", tr.pack(b"x"), 0, 1) == "Error: Aspen is busy"
    assert safety.state.history[-1]["error"] == "Error: Aspen is busy"


def test_export_tool_saves_the_working_copy_and_refuses_gui_documents(tmp_path, monkeypatch):
    from aspen_mcp.tools import layout
    bkp = tmp_path / "plant__work_1.bkp"
    bkp.write_bytes(RAW)
    monkeypatch.setattr(layout, "_save_working_bkp", lambda: str(bkp))
    first = tr.tool_export_backup(chunk_chars=20_000)
    assert first["name"] == "plant__work_1.bkp" and first["path"] == str(bkp)
    second = tr.tool_export_backup(1, first["token"])
    assert second["chunk"] == 1
    assert _join(first) == RAW
    assert tr.tool_export_backup(1).startswith("Error: ")            # part > 0 needs the token
    assert tr.tool_export_backup(0, "nope").startswith("Error: ")

    def boom():
        raise AssertionError("an attached GUI document must never be saved")
    monkeypatch.setattr(layout, "_save_working_bkp", boom)
    safety.state.mark_attached(str(tmp_path / "mine.apw"))
    assert "your own document" in tr.tool_export_backup()
    safety.state.mark_attached(str(bkp))
    out = tr.tool_export_backup()
    assert out["note"].startswith("Read from the file on disk") and _join(out) == RAW


def test_annotations_are_consistent():
    assert not (safety.READ_ONLY_TOOLS & safety.WRITE_TOOLS)
    assert safety.annotations_for("get_stream") == {"readOnlyHint": True}
    assert safety.annotations_for("set_param") == {"readOnlyHint": False}
    assert safety.annotations_for("import_backup") == {"readOnlyHint": False}
    assert safety.annotations_for("export_backup")["readOnlyHint"] is False
    assert safety.annotations_for("get_layout") is None             # saves the working copy: not classified
    assert safety.annotations_for("find_incomplete_inputs") is None


def test_server_registers_the_tools_with_annotations():
    pytest.importorskip("fastmcp")
    import asyncio
    from aspen_mcp import server

    async def listed():
        tools = server.mcp_server.list_tools()
        return await tools if asyncio.iscoroutine(tools) else tools
    try:
        tools = asyncio.run(listed())
    except AttributeError:
        pytest.skip("this FastMCP has no list_tools()")
    by_name = {t.name: t for t in tools}
    assert {"export_backup", "import_backup"} <= set(by_name)
    assert set(safety.READ_ONLY_TOOLS) <= set(by_name)               # every listed name is a real tool

    def read_only(tool):                                             # the field name differs between SDK versions
        a = tool.annotations
        return getattr(a, "read_only_hint", None) if hasattr(a, "read_only_hint") else a.readOnlyHint
    assert read_only(by_name["get_stream"]) is True
    assert read_only(by_name["set_param"]) is False
    assert read_only(by_name["export_backup"]) is False
    assert by_name["get_layout"].annotations is None
