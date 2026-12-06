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

        # A
        A: dict[str, Any] = {}

        def phase_flags(path):
            def impl():
                inp = tree().FindNode(path)
                if inp is None:
                    return None
                keys = [f"{p}_PHASE" for p in pa.PHASES] + ["PUREPROP", "PROPTYPE", "VARVALUE",
                                                           "TUNITLABEL", "TLOWER", "TUPPER"]
                return {k: getattr(pa._child(inp, k), "Value", "<none>") for k in keys}
            return aspen.call(impl)
        step(A, "existing_PURE-1_input", lambda: phase_flags(rf"{pa.FOLDER}\PURE-1\Input"))

        def pure_diff_experiment():
            """Build PURETST from plan_pure, diff it against the file's own PURE-1, then copy
            PURE-1's differing inputs over one at a time, reading HAP_COMPSTATUS after each."""
            def snap_input(inp):
                out = {}
                for c in pa._kids(inp):
                    kids = pa._kids(c)
                    try:
                        val = c.Value
                    except Exception as exc:
                        val = f"<{type(exc).__name__}>"
                    out[c.Name] = {"value": val if isinstance(val, (int, float, str, type(None))) else repr(val)[:40],
                                   "rows": [k.Value for k in kids[:20]] if kids else None,
                                   "row_names": [k.Name for k in kids[:20]] if kids else None}
                return out

            def impl():
                folder = tree().FindNode(pa.FOLDER)
                ref = pa._child(folder, "PURE-1")
                res: dict[str, Any] = {"ref_status": ref.AttributeValue(12)}
                ref_in = snap_input(pa._child(ref, "Input"))
                res["ref_input"] = {k: v for k, v in ref_in.items() if v["value"] not in (None, "") or v["rows"]}
                folder.Elements.Add("PURETST!PURE")
                obj = pa._child(folder, "PURETST")
                inp = pa._child(obj, "Input")
                try:
                    plan = pa.plan_pure("CP", [c1], 300, 400, t_units="K")
                    for node, value in plan["writes"]:
                        if isinstance(node, tuple):
                            node = next((n for n in node if pa._child(inp, n) is not None), None)
                            if node is None:
                                continue
                        pa._set(inp, [node], value)
                    for vector, values in plan["rows"]:
                        for v in values:
                            i = pa._insert_row(inp, vector)
                            pa._set(inp, [vector, i], v)
                    res["tst_status"] = obj.AttributeValue(12)
                    tst_in = snap_input(inp)
                    diff = {k: {"ref": ref_in[k], "tst": tst_in.get(k)} for k in ref_in
                            if ref_in[k] != tst_in.get(k)}
                    res["diff"] = diff
                    steps = []
                    skip = {"COMPS", "TLOWER", "TUPPER", "TUNITLABEL", "TINCR", "DESCRIPTION", "HEADING"}
                    for k, d in diff.items():
                        if k in skip:
                            continue
                        r_ = d["ref"]
                        try:
                            if r_["rows"]:
                                node = pa._child(inp, k)
                                while node.Elements.Count < len(r_["rows"]):
                                    node.Elements.InsertRow(0, node.Elements.Count)
                                for i, v in enumerate(r_["rows"]):
                                    if v is not None:
                                        pa._set(inp, [k, i], v)
                            elif r_["value"] not in (None, ""):
                                pa._set(inp, [k], r_["value"])
                            else:
                                continue
                            steps.append({"set": k, "to": r_["rows"] or r_["value"],
                                          "status": obj.AttributeValue(12)})
                        except Exception as exc:
                            steps.append({"set": k, "error": str(exc)[:200]})
                    res["copy_steps"] = steps
                finally:
                    folder.Elements.Remove("PURETST")
                return res
            return aspen.call(impl)
        step(A, "pure_diff_experiment", pure_diff_experiment)

        step(A, "add_PURE1", lambda: pa.tool_add_pure_analysis("PURE1", "CP", [c1], 300, 400, t_units="K"))
        step(A, "add_PURE2", lambda: pa.tool_add_pure_analysis("PURE2", "PL", [c1, c2], 300, 400,
                                                                t_units="K", phases=["LIQUID", "VAPOR"]))
        step(A, "add_TXY1", lambda: pa.tool_add_binary_analysis("TXY1", c1, c2, "TXY", pressures=[1.0]))
        step(A, "status_after_add", lambda: aspen.call(lambda: {
            n: getattr(tree().FindNode(rf"{pa.FOLDER}\{n}"), "AttributeValue", lambda _: None)(12)
            for n in ("PURE1", "PURE2", "TXY1")}))
        step(A, "run", tool_reinit_and_run)
        ok = True
        for n in ("PURE1", "PURE2", "TXY1"):
            g = pa.tool_get_property_analysis(n)
            A[f"get_{n}"] = {k: (v if k != "columns" else {c: (vals[:3], len(vals))
                                                        for c, vals in list(v.items())[:10]})
                             for k, v in g.items()}
            ok = ok and bool(g.get("rows"))
        passed["A"] = ok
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
