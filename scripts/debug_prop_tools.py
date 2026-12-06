"""Reproduce the three known property-tool bugs on a copy and dump the COM nodes involved.

Usage (lab PC):  .venv\\Scripts\\python scripts\\debug_prop_tools.py <file.bkp> [--out DIR]

Bugs (live retest of PR 7):
  A. get_property_analysis returns an empty table when two analyses exist
  B. set_estimation_method: "no node METHODU/ZC/<comp>/#0"
  C. add_regression_data: second call (with points) fails with
     "Insert is not allowed in this dimension"
Works on its own copy, saves nothing. The regression points written in C are
placeholder numbers used only to test row insertion in the copy (not data).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def dump(node: Any, depth: int = 3, limit: int = 8) -> Any:
    """Names, ValueType, Value and children of a COM node (bounded)."""
    if node is None:
        return None
    out: dict[str, Any] = {"name": getattr(node, "Name", "?")}
    for attr in ("ValueType", "Value", "Dimension"):
        try:
            v = getattr(node, attr)
            out[attr] = v if isinstance(v, (int, float, str, type(None))) else repr(v)[:80]
        except Exception as exc:
            out[attr] = f"<{type(exc).__name__}>"
    try:
        els = node.Elements
        out["count"] = els.Count
        try:
            out["rowcount_dims"] = [els.RowCount(d) for d in range(int(els.Dimension or 0))]
        except Exception:
            pass
        if depth > 0:
            kids = []
            for i in range(min(els.Count, limit)):
                try:
                    kids.append(dump(els.Item(i), depth - 1, limit))
                except Exception as exc:
                    kids.append(f"<item {i}: {exc}>")
            out["children"] = kids
    except Exception:
        pass
    return out


def step(rec: dict, name: str, fn):
    try:
        rec[name] = fn()
    except Exception:
        rec[name] = {"exception": traceback.format_exc()[-1500:]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    src = os.path.abspath(a.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(a.out or os.path.join(os.path.dirname(src), "debug_prop_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "dbg_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"

    from aspen_mcp.com_bridge import aspen
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file, tool_reinit_and_run
    from aspen_mcp.tools.components import tool_list_components
    from aspen_mcp.tools import prop_analysis as pa
    from aspen_mcp.tools import prop_estimation as pe

    def tree():
        return aspen._app.RootModel("")

    def find(path):
        return aspen.call(lambda: dump(tree().FindNode(path), 4, 10))

    r: dict[str, Any] = {"copy": copy}
    r["open"] = tool_open_file(copy)
    try:
        comps = tool_list_components()
        r["components"] = comps
        c1, c2 = comps[0], comps[1]
        want = os.environ.get("DEBUG_EST_COMP")
        est_comp = want if want in comps else c1

        # A. two pure analyses + one binary
        A: dict[str, Any] = {}
        step(A, "add_PURE1", lambda: pa.tool_add_pure_analysis("PURE1", "CP", [c1], 300, 400))
        step(A, "add_PURE2", lambda: pa.tool_add_pure_analysis("PURE2", "PL", [c1, c2], 300, 400))
        step(A, "add_TXY1", lambda: pa.tool_add_binary_analysis("TXY1", c1, c2, "TXY", pressures=[1.0]))
        step(A, "run", tool_reinit_and_run)
        for n in ("PURE1", "PURE2", "TXY1"):
            def summary(n=n):
                g = pa.tool_get_property_analysis(n)
                return {k: (v if k != "columns" else {c: (vals[:3], len(vals)) for c, vals in list(v.items())[:12]})
                        for k, v in g.items()}
            step(A, f"get_{n}", summary)
            step(A, f"tree_{n}_input", lambda n=n: find(rf"{pa.FOLDER}\{n}\Input"))
            step(A, f"tree_{n}_output", lambda n=n: find(rf"{pa.FOLDER}\{n}\Output"))
        r["A_analysis"] = A

        # B. estimation method
        B: dict[str, Any] = {}
        step(B, "est_input_before", lambda: find(pe.EST + r"\Input\METHODU\ZC"))
        step(B, "est_switches", lambda: aspen.call(lambda: {
            k: getattr(tree().FindNode(pe.EST + "\\Input\\" + k), "Value", None)
            for k in ("UNCHOICE", "TCHOICE", "BINCHOICE", "GRPCHOICE", "ALLONLY")}))
        step(B, "set_estimation_method", lambda: pe.tool_set_estimation_method(est_comp, "ZC", "DEFINITI"))
        step(B, "est_input_after", lambda: find(pe.EST + r"\Input\METHODU\ZC"))

        def try_direct():
            def impl():
                vec = tree().FindNode(pe.EST + r"\Input\METHODU\ZC")
                row = vec.Elements(est_comp) if vec is not None else None
                res = {"row": dump(row, 2, 10)}
                for label, fn in (
                    ("row.Value=", lambda: setattr(row, "Value", "DEFINITI")),
                    ("row.Elements.InsertRow(0,0)", lambda: row.Elements.InsertRow(0, 0)),
                    ("row.Elements.Add('#0')", lambda: row.Elements.Add("#0")),
                    ("vec.Elements.Item(c1,0).Value=", lambda: setattr(vec.Elements.Item(est_comp, 0), "Value", "DEFINITI")),
                ):
                    try:
                        fn()
                        res[label] = "ok"
                    except Exception as exc:
                        res[label] = f"{type(exc).__name__}: {exc}"
                res["row_after"] = dump(vec.Elements(est_comp), 2, 10)
                return res
            return aspen.call(impl)
        step(B, "direct_attempts", try_direct)
        r["B_estimation"] = B

        # C. regression data set, two calls
        C: dict[str, Any] = {}
        step(C, "run_class", lambda: pe.tool_set_run_class("DRS"))
        step(C, "call1_columns", lambda: pe.tool_add_regression_data("DSET1", [c1, c2]))
        step(C, "tree_after_call1", lambda: find(pe.DATA + r"\DSET1\Input"))
        ncols = len((C.get("call1_columns") or {}).get("columns") or []) or 4
        pts = [[float(10 * (i + 1) + j) for j in range(ncols)] for i in range(3)]  # placeholders
        step(C, "call2_points", lambda: pe.tool_add_regression_data("DSET1", [c1, c2], points=pts))
        step(C, "tree_after_call2", lambda: find(pe.DATA + r"\DSET1\Input\VALUE"))

        def try_refill():
            def impl():
                inp = tree().FindNode(pe.DATA + r"\DSET1\Input")
                res = {}
                ss = inp.Elements("STATESPEC")
                res["statespec_before"] = ss.Value
                val = inp.Elements("VALUE").Elements
                res["value_dims_before"] = [val.RowCount(d) for d in range(int(val.Dimension or 0))]
                for label, fn in (
                    ("insert_row_0_without_refill", lambda: val.InsertRow(0, 0)),
                    ("refill_statespec", lambda: setattr(ss, "Value", ss.Value)),
                    ("insert_row_0_after_refill", lambda: inp.Elements("VALUE").Elements.InsertRow(0, 0)),
                    ("insert_row_end_after_refill", lambda: inp.Elements("VALUE").Elements.InsertRow(
                        0, inp.Elements("VALUE").Elements.RowCount(0))),
                ):
                    try:
                        fn()
                        res[label] = "ok"
                    except Exception as exc:
                        res[label] = f"{type(exc).__name__}: {exc}"
                v2 = inp.Elements("VALUE").Elements
                res["value_dims_after"] = [v2.RowCount(d) for d in range(int(v2.Dimension or 0))]
                return res
            return aspen.call(impl)
        step(C, "refill_attempts", try_refill)
        r["C_regression"] = C
    finally:
        r["close"] = tool_close_file()

    path = os.path.join(outdir, "debug_prop_" + stamp + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1, default=str)
    print("results:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
