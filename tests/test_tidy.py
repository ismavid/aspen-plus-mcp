"""Offline tests for tidy_layout (layered left-to-right arrangement of the .bkp drawing).

The drawing is the V15 mch section (tests/data/mch_pfs.bkp.txt) plus a second block
and a stream between blocks written in the real V15 two-half format: junction
"At", ROUTE 0 0 to the source port, ROUTE 1 0 to the destination port.
"""

from pathlib import Path

import pytest

from aspen_mcp.tools import layout as lo
from aspen_mcp.tools import tidy as td

DATA = Path(__file__).parent / "data" / "mch_pfs.bkp.txt"

EXTRA = [
    "BLOCK", "ID: B2", "Version: 1", 'ICON: "HEATER"', "Flag 0", "Section GLOBAL",
    "At -6.000000 3.000000", "Label At 0.1 0.3", "Scale 1.000000 Modifier 0",
    "BLOCK", "ID: CALC", "Version: 1", 'ICON: "BLOCK"', "Flag 0", "Section ",
    "At 0.000000 0.000000", "Label At 0.000000 0.000000",
    "STREAM", "ID: 5", "Version: 2", "Flag 0", "GLOBAL 117", "TYPE 0 TERMINAL 0",
    "At 3.000000 2.000000", "Label At 0.4 0.3",
    "ROUTE 0 0", "r r 3.000000 2.000000 0", "y x 3.000000 0.000000 0", "x 0 -5.500000 0.000000 0",
    "x y -5.500000 3.000000 0", "t r -5.700000 3.000000 0",
    "$ C 1.000000 0.0", "$ $ 0.0 0.0",
    "ROUTE 1 0", "r r 3.000000 2.000000 0", "x x 1.500000 2.000000 0",
    "y y 1.500000 0.000000 0", "t l 1.574038 0.000000 0",
    "$ D 0.0 0.0", "$ C 0.000000 0.0", "$ $ 0.0 0.0",
    "At 0.000000 0.000000", "Label At 0.000000 0.000000", "ROUTE 0 1", "$ $ 0.0 0.0",
    "ROUTE 1 1", "$ $ 0.0 0.0",
    "STREAM", "ID: F0", "Version: 2", "Flag 0", "GLOBAL 117", "TYPE 0 TERMINAL 1",
    "At -9.000000 3.000000", "Label At 0.5 0.0",
    "ROUTE 0 0", "$ $ 0.0 0.0",
    "ROUTE 1 0", "r r -9.000000 3.000000 0", "x x -6.500000 3.000000 0",
    "t l -6.300000 3.000000 0", "$ D 0.0 0.0", "$ C 0.000000 0.0", "$ $ 0.0 0.0",
]
CONN = {"1": {"source": None, "destination": "B1"}, "2": {"source": None, "destination": "B1"},
        "3": {"source": "B1", "destination": None}, "4": {"source": "B1", "destination": None},
        "5": {"source": "B2", "destination": "B1"}, "F0": {"source": None, "destination": "B2"}}


def _text():
    t = DATA.read_bytes().decode("ascii")
    return t.replace("LEGEND", "\r\n".join(EXTRA) + "\r\nLEGEND", 1)


def _orthogonal(r):
    return all(abs(a.x - b.x) < 1e-6 or abs(a.y - b.y) < 1e-6 for a, b in zip(r, r[1:]))


def test_plan_columns_follow_the_process_and_recycles_go_back():
    blocks = {"MIX": (5, 0), "HTR": (0, 0), "RX": (9, 1), "FL": (-3, 2)}
    edges = [("s1", "MIX", "HTR"), ("s2", "HTR", "RX"), ("s3", "RX", "FL"), ("rec", "FL", "MIX")]
    plan = td.plan_layout(blocks, edges, feeds={"MIX"})
    assert plan.recycles == ["rec"]
    assert [plan.columns[b] for b in ("MIX", "HTR", "RX", "FL")] == [0, 1, 2, 3]
    xs = [plan.positions[b][0] for b in ("MIX", "HTR", "RX", "FL")]
    assert xs == sorted(xs) and len(set(xs)) == 4
    ys = {plan.positions[b][1] for b in blocks}
    assert len(ys) == 1                                   # one straight main line


def test_plan_branches_stack_without_overlap():
    blocks = {"F": (0, 0), "A": (1, 1), "B": (1, -1), "M": (2, 0)}
    edges = [("1", "F", "A"), ("2", "F", "B"), ("3", "A", "M"), ("4", "B", "M")]
    ext = {"A": (0.3, 0.3, 0.9, 0.9), "B": (0.3, 0.3, 0.5, 0.5)}
    plan = td.plan_layout(blocks, edges, gap_x=1.0, gap_y=0.8, extents=ext)
    (ax, ay), (bx, by) = plan.positions["A"], plan.positions["B"]
    assert ax == bx and ay > by                           # kept top-to-bottom order
    assert ay - 0.9 - (by + 0.5) == pytest.approx(0.8)    # exactly gap_y between them


def test_unconnected_pieces_are_stacked():
    plan = td.plan_layout({"A": (0, 0), "B": (1, 0), "C": (0, -1)}, [("1", "A", "B")])
    assert plan.piece["A"] == plan.piece["B"] != plan.piece["C"]
    assert plan.positions["C"][1] < plan.positions["A"][1]


def test_tidy_rewrites_drawing_consistently():
    lay = lo.parse_layout(_text())
    new, notes, plan = td.tidy(lay, CONN)
    assert "CALC" not in plan.positions                   # tools (empty Section) untouched
    assert new.blocks["CALC"].at == (0.0, 0.0)
    assert plan.columns == {"B2": 0, "B1": 1}
    b2, b1 = new.blocks["B2"].at, new.blocks["B1"].at
    assert b2[0] < b1[0] and b2[1] == pytest.approx(b1[1])
    for sid, s in new.streams.items():
        for r in s.routes:
            assert _orthogonal(r), (sid, [(p.x, p.y) for p in r])
            assert r[-1].codes[0] == "t"
    s5 = new.streams["5"]
    assert len(s5.routes) == 2
    assert (s5.routes[0][0].x, s5.routes[0][0].y) == (s5.routes[1][0].x, s5.routes[1][0].y) == s5.at
    # ports moved with their block (offset from the block centre unchanged)
    src_port, dst_port = s5.routes[0][-1], s5.routes[1][-1]
    assert (src_port.x - b2[0], src_port.y - b2[1]) == pytest.approx((0.3, 0.0))
    assert (dst_port.x - b1[0], dst_port.y - b1[1]) == pytest.approx((-0.225962, 0.0))
    assert b2[0] + 0.3 < s5.at[0] < b1[0] - 0.225962       # junction in the gap
    # feed: free end straight out of the port, on its side
    f0 = new.streams["F0"].routes[0]
    assert f0[0].x == pytest.approx(f0[-1].x - td.TERMINAL_LEN) and f0[0].y == f0[-1].y
    assert new.streams["F0"].at == (f0[0].x, f0[0].y)
    assert lo.parse_layout(new.text()).text() == new.text()
    assert "At 9.000000 9.000000" in new.text()           # nothing after PFSVData touched
    assert "\n" not in new.text().replace("\r\n", "")
    assert any(n.startswith("B1: (1.8, 0) -> ") for n in notes)


def test_recycle_is_drawn_under_the_process():
    conn = dict(CONN)
    conn["6"] = {"source": "B1", "destination": "B2"}
    text = _text().replace("LEGEND", "\r\n".join([
        "STREAM", "ID: 6", "Version: 2", "Flag 0", "GLOBAL 117", "TYPE 0 TERMINAL 0",
        "At 0.000000 -2.000000", "Label At 0 0",
        "ROUTE 0 0", "r r 0.000000 -2.000000 0", "x y 2.400000 -2.000000 0", "t d 2.400000 -1.000000 0",
        "$ $ 0.0 0.0",
        "ROUTE 1 0", "r r 0.000000 -2.000000 0", "x y -6.000000 -2.000000 0", "t d -6.000000 2.600000 0",
        "$ $ 0.0 0.0"]) + "\r\nLEGEND", 1)
    new, notes, plan = td.tidy(lo.parse_layout(text), conn)
    assert "6" in plan.recycles or "5" in plan.recycles
    rec = new.streams[plan.recycles[0]]
    lowest = min(b.at[1] for k, b in new.blocks.items() if k in plan.positions)
    assert rec.at[1] < lowest
    for r in rec.routes:
        assert _orthogonal(r)


def test_tidy_layout_is_a_logged_write_tool():
    from aspen_mcp import safety
    assert "tidy_layout" in safety.WRITE_TOOLS
