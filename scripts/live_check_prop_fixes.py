"""Live check of the three property-tool fixes on a copy (lab PC, Aspen V15).

Usage:  .venv\\Scripts\\python scripts\\live_check_prop_fixes.py <file.bkp> [--out DIR]
Env DEBUG_EST_COMP picks the estimation component (default: first component).

  A. get_property_analysis with three analyses (two PURE, one TXY) returns rows
  B. set_estimation_method on a row that already holds a method, called twice
  C. add_regression_data: columns call, points call, then the points call again
Works on its own copy and saves nothing. Regression numbers written in C are
placeholders that only test the table writes in the copy (not data).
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


def walk(node: Any, depth: int, limit: int = 6) -> Any:
    """Bounded dump that reaches children by position, then by row label."""
    from aspen_mcp.tools.prop_analysis import _kids
    if node is None:
        return None
    out: dict[str, Any] = {"name": getattr(node, "Name", "?")}
    for attr in ("ValueType", "Value"):
        try:
            v = getattr(node, attr)
            out[attr] = v if isinstance(v, (int, float, str, type(None))) else repr(v)[:60]
        except Exception as exc:
            out[attr] = f"<{type(exc).__name__}>"
    try:
        els = node.Elements
        out["count"] = els.Count
        out["labels"] = [str(els.Label(0, i)) for i in range(min(els.Count, limit))]
    except Exception:
        pass
    if depth > 0:
        out["children"] = [walk(c, depth - 1, limit) for c in _kids(node)[:limit]]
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
    outdir = os.path.abspath(a.out or os.path.join(os.path.dirname(src), "check_prop_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "chk_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"

    from aspen_mcp.com_bridge import aspen
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file, tool_reinit_and_run
    from aspen_mcp.tools.components import tool_list_components
    from aspen_mcp.tools import prop_analysis as pa
    from aspen_mcp.tools import prop_estimation as pe

    def tree():
        return aspen._app.RootModel("")

    def find(path, depth=4, limit=6):
        return aspen.call(lambda: walk(tree().FindNode(path), depth, limit))

    r: dict[str, Any] = {"copy": copy}
    passed: dict[str, bool] = {}
    r["open"] = tool_open_file(copy)
    try:
        comps = tool_list_components()
        r["components"] = comps
        c1, c2 = comps[0], comps[1]
        want = os.environ.get("DEBUG_EST_COMP")
        est_comp = want if want in comps else c1

        def probe_analysis(n):
            """Where the analysis results are: several routes into Output\\Prop Data."""
            def impl():
                obj = tree().FindNode(rf"{pa.FOLDER}\{n}")
                res: dict[str, Any] = {}
                for label, fn in (
                    ("compstatus", lambda: obj.AttributeValue(12)),
                    ("output", lambda: walk(obj.Elements("Output"), 2, 10)),
                    ("find_proptab", lambda: walk(obj.FindNode(r"Output\Prop Data\PROPTAB"), 4)),
                    ("item0", lambda: walk(obj.Elements("Output").Elements("Prop Data").Elements.Item(0), 4)),
                    ("item_name", lambda: walk(obj.Elements("Output").Elements("Prop Data").Elements.Item("PROPTAB"), 4)),
                    ("node_find", lambda: walk(obj.Elements("Output").Elements("Prop Data").FindNode("PROPTAB"), 4)),
                    ("prop_data_dims", lambda: (lambda e: {"dim": e.Dimension, "rows": [e.RowCount(d) for d in range(int(e.Dimension or 0))]})(obj.Elements("Output").Elements("PROP_DATA").Elements)),
                    ("input", lambda: walk(obj.Elements("Input"), 1, 40)),
                ):
                    try:
                        v = fn()
                        res[label] = v if v is not None else "None"
                    except Exception as exc:
                        res[label] = f"{type(exc).__name__}: {exc}"[:300]
                return res
            out = aspen.call(impl)
            try:
                from aspen_mcp import snapshot
                snap = snapshot.get()
                if snap is None:
                    out["snapshot"] = f"no snapshot: {snapshot.last_error}"
                else:
                    hits = {tag: {k: str(v)[:600] for k, v in objs.items() if n in str(k).upper()}
                            for tag, objs in snap["objects"].items()}
                    out["snapshot_tags"] = sorted(snap["objects"])
                    out["snapshot_hits"] = {t: h for t, h in hits.items() if h}
            except Exception as exc:
                out["snapshot"] = f"{type(exc).__name__}: {exc}"
            return out

        # A
        A: dict[str, Any] = {}
        step(A, "add_PURE1", lambda: pa.tool_add_pure_analysis("PURE1", "CP", [c1], 300, 400))
        step(A, "add_PURE2", lambda: pa.tool_add_pure_analysis("PURE2", "PL", [c1, c2], 300, 400))
        step(A, "add_TXY1", lambda: pa.tool_add_binary_analysis("TXY1", c1, c2, "TXY", pressures=[1.0]))
        step(A, "run", tool_reinit_and_run)
        ok = True
        for n in ("PURE1", "PURE2", "TXY1"):
            g = pa.tool_get_property_analysis(n)
            A[f"get_{n}"] = {k: (v if k != "columns" else {c: (vals[:3], len(vals))
                                                        for c, vals in list(v.items())[:10]})
                             for k, v in g.items()}
            ok = ok and bool(g.get("rows"))
            if not g.get("rows"):
                step(A, f"probe_{n}", lambda n=n: probe_analysis(n))
        passed["A"] = ok
        if not ok:
            # Hypothesis: an analysis with incomplete input stops the others from running.
            # (find_incomplete_inputs(thorough=True) crashed Aspen here in check 3: not called.)
            step(A, "pure1_input_full", lambda: find(rf"{pa.FOLDER}\PURE1\Input", 1, 120))
            for v in ("PLIST", "COMPS"):
                step(A, f"pure1_{v}", lambda v=v: find(rf"{pa.FOLDER}\PURE1\Input\{v}", 1, 10))

            def remove_pure():
                def impl():
                    folder = tree().FindNode(pa.FOLDER)
                    for n in ("PURE1", "PURE2"):
                        folder.Elements.Remove(n)
                    return [c.Name for c in pa._kids(folder)]
                return aspen.call(impl)
            step(A, "remove_pure_left", remove_pure)
            step(A, "run2", tool_reinit_and_run)
            g = pa.tool_get_property_analysis("TXY1")
            A["get_TXY1_alone"] = {k: (v if k != "columns" else {c: (vals[:3], len(vals))
                                                              for c, vals in list(v.items())[:10]})
                                   for k, v in g.items()}
            step(A, "txy1_compstatus_alone",
                 lambda: aspen.call(lambda: tree().FindNode(rf"{pa.FOLDER}\TXY1").AttributeValue(12)))
            passed["A_txy_alone"] = bool(g.get("rows"))
        r["A_analysis"] = A

        # B
        B: dict[str, Any] = {}
        path = pe.EST + r"\Input\METHODU\ZC"
        step(B, "row_before", lambda: find(path + "\\" + est_comp, 2))
        step(B, "call1", lambda: pe.tool_set_estimation_method(est_comp, "ZC", "DEFINITI"))
        step(B, "call2", lambda: pe.tool_set_estimation_method(est_comp, "ZC", "DEFINITI"))
        step(B, "row_after", lambda: find(path + "\\" + est_comp, 2))
        cells = [c.get("Value") for c in (B.get("row_after") or {}).get("children") or []]
        passed["B"] = (not str(B.get("call1", "")).startswith("Error")
                       and not str(B.get("call2", "")).startswith("Error")
                       and cells[:1] == ["DEFINITI"] and len(cells) == 1)
        r["B_estimation"] = B

        # C
        C: dict[str, Any] = {}
        step(C, "run_class", lambda: pe.tool_set_run_class("DRS"))
        step(C, "call1_columns", lambda: pe.tool_add_regression_data("DSET1", [c1, c2]))
        ncols = len((C.get("call1_columns") or {}).get("columns") or []) or 4
        # placeholders in range for the TPXY columns (T, P, x1, x2, y1, y2); not data
        base = [[80.0, 1.0, 0.30, 0.70, 0.40, 0.60], [82.0, 1.0, 0.20, 0.80, 0.30, 0.70],
                [85.0, 1.0, 0.10, 0.90, 0.20, 0.80]]
        pts = [row[:ncols] + [0.5] * max(0, ncols - len(row)) for row in base]
        step(C, "call2_points", lambda: pe.tool_add_regression_data("DSET1", [c1, c2], points=pts))
        step(C, "call3_again", lambda: pe.tool_add_regression_data("DSET1", [c1, c2], points=pts[:2]))

        def table():
            def impl():
                inp = tree().FindNode(pe.DATA + r"\DSET1\Input")
                els = inp.Elements("VALUE").Elements
                dims = [els.RowCount(d) for d in range(3)]
                vals = [[els.Item(i, c, c).Value for c in range(dims[1])] for i in range(dims[0])]
                use = [u.Value for u in pa._kids(inp.Elements("USE"))]
                return {"dims": dims, "values": vals, "use": use,
                        "statespec": inp.Elements("STATESPEC").Value}
            return aspen.call(impl)
        step(C, "table", table)
        t = C.get("table") or {}
        passed["C"] = (all("error" not in (C.get(k) or {}) for k in ("call2_points", "call3_again"))
                       and [[float(v) for v in row] for row in (t.get("values") or [[]])[1:3]]
                       == [[float(v) for v in p] for p in pts[:2]]
                       and (t.get("use") or [None])[0] == "STD-DEV")
        r["C_regression"] = C
    finally:
        r["close"] = tool_close_file()

    r["passed"] = passed
    path = os.path.join(outdir, "check_prop_" + stamp + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1, default=str)
    print("passed:", passed)
    print("results:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
