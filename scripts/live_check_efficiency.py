"""Live check of the efficiency changes (lab PC only, Aspen Plus V15).

Usage, from the repo root:
    .venv\\Scripts\\python scripts\\live_check_efficiency.py <simulation.bkp> [--out DIR]

Works on its own copy of the file and never saves it. For each change it
measures old vs new and checks that the new path returns the same numbers:
  1. get_stream for every stream: node-by-node COM (ASPEN_MCP_SNAPSHOT=0)
     vs results snapshot; values and units compared stream by stream
  2. get_streams: one table for all streams
  3. get_block: detail="full" vs detail="summary"
  4. reinit_and_run: time and report text
  5. find_incomplete_inputs: default vs thorough, before and after adding an
     empty HEATER block to the copy (it must be reported)
  6. an ordinary COM error: how long it takes to fail
Writes live_check_<timestamp>.json next to the copy and prints a summary.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

COMPARE_KEYS = ("res_temp", "res_pres", "res_vfrac", "res_moleflow", "res_massflow", "res_volflow")


def _timed(fn: Callable[[], Any]) -> tuple[Any, float, str | None]:
    t0 = time.perf_counter()
    try:
        return fn(), round(time.perf_counter() - t0, 4), None
    except Exception as exc:
        return None, round(time.perf_counter() - t0, 4), f"{type(exc).__name__}: {exc}"


def _size(obj: Any) -> int:
    return len(json.dumps(obj, default=str))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))
    return a == b


def compare_streams(old: dict, new: dict) -> list[str]:
    diffs = []
    for name, o in old.items():
        n = new.get(name) or {}
        for k in COMPARE_KEYS:
            if k in o and not _same(o.get(k), n.get(k)):
                diffs.append(f"{name}.{k}: COM={o.get(k)!r} snapshot={n.get(k)!r}")
            uo, un = (o.get("units") or {}).get(k), (n.get("units") or {}).get(k)
            if uo and (un or "").upper() != uo.upper():
                diffs.append(f"{name}.{k} unit: COM={uo!r} snapshot={un!r}")
        for key in ("mole_frac_liq",):
            for comp, v in (o.get(key) or {}).items():
                if not _same(v, (n.get(key) or {}).get(comp)):
                    diffs.append(f"{name}.{key}.{comp}: COM={v!r} snapshot={(n.get(key) or {}).get(comp)!r}")
        if o.get("connections") != n.get("connections"):
            diffs.append(f"{name}.connections differ")
    return diffs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    src = os.path.abspath(args.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(args.out or os.path.join(os.path.dirname(src), "live_check_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "check_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"

    from aspen_mcp import snapshot
    from aspen_mcp.com_bridge import aspen
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file, tool_reinit_and_run
    from aspen_mcp.tools.streams import tool_list_all_streams, tool_get_stream, tool_get_streams
    from aspen_mcp.tools.blocks import tool_list_all_blocks, tool_get_block, tool_add_block
    from aspen_mcp.tools.analysis import tool_find_incomplete_inputs

    r: dict[str, Any] = {"copy": copy}
    out, t, err = _timed(lambda: tool_open_file(copy))
    r["open"] = {"s": t, "error": err}
    try:
        streams = tool_list_all_streams()
        blocks = tool_list_all_blocks()
        r["size"] = {"streams": len(streams), "blocks": len(blocks)}

        def read_streams():
            return {n: tool_get_stream(n) for n in streams}

        # 1. old path vs snapshot
        os.environ["ASPEN_MCP_SNAPSHOT"] = "0"
        snapshot.invalidate()
        old, t_old, e1 = _timed(read_streams)
        os.environ["ASPEN_MCP_SNAPSHOT"] = "1"
        snapshot.invalidate()
        new, t_new, e2 = _timed(read_streams)
        r["snapshot_error_before_run"] = snapshot.last_error
        # Direct export attempt, to see exactly what Aspen says before a run
        def raw_export():
            import tempfile
            p = os.path.join(tempfile.gettempdir(), "live_check_raw.xml")
            aspen.call(lambda: aspen._app.Export(snapshot.HAPEXP_SUMXML, p))
            return {"exists": os.path.exists(p), "bytes": os.path.getsize(p) if os.path.exists(p) else 0,
                    "head": snapshot._read_text(p)[:600] if os.path.exists(p) else ""}
        r["raw_export_before_run"], _, r["raw_export_before_run_error"] = _timed(raw_export)
        r["engine_is_running_before_run"], _, _ = _timed(lambda: aspen.call(lambda: aspen._app.Engine.IsRunning))
        _, t_warm, _ = _timed(read_streams)
        r["get_stream_all"] = {
            "old_s": t_old, "old_bytes": _size(old), "new_cold_s": t_new, "new_warm_s": t_warm,
            "new_bytes": _size(new), "errors": [e1, e2],
            "snapshot_used": sum(1 for v in (new or {}).values() if v.get("read_from")),
            "diffs": compare_streams(old or {}, new or {})[:60]}

        # 2. table
        tab, t, err = _timed(tool_get_streams)
        r["get_streams"] = {"s": t, "bytes": _size(tab), "error": err or (tab or {}).get("error"),
                            "rows": len((tab or {}).get("streams", {})),
                            "read_from": (tab or {}).get("read_from")}

        # 3. blocks
        full, t_full, e1 = _timed(lambda: {b: tool_get_block(b, "full") for b in blocks})
        summ, t_sum, e2 = _timed(lambda: {b: tool_get_block(b) for b in blocks})
        r["get_block_all"] = {"full_s": t_full, "full_bytes": _size(full),
                              "summary_s": t_sum, "summary_bytes": _size(summ), "errors": [e1, e2],
                              "summary_errors": [b for b, v in (summ or {}).items() if "error" in v]}

        # 4. run (the server invalidates before a run; do the same here)
        snapshot.invalidate()
        rep, t, err = _timed(tool_reinit_and_run)
        r["reinit_and_run"] = {"s": t, "report": str(rep)[:1500], "error": err}
        snapshot.invalidate()
        new_after, t, _ = _timed(read_streams)
        r["get_stream_all_after_run_s"] = t
        os.environ["ASPEN_MCP_SNAPSHOT"] = "0"
        old_after, t_o, _ = _timed(read_streams)
        os.environ["ASPEN_MCP_SNAPSHOT"] = "1"
        r["get_stream_after_run_compare"] = {
            "old_s": t_o, "snapshot_s": t, "old_bytes": _size(old_after), "snapshot_bytes": _size(new_after),
            "snapshot_used": sum(1 for v in (new_after or {}).values() if v.get("read_from")),
            "diffs": compare_streams(old_after or {}, new_after or {})[:60]}
        # get_streams after the run: snapshot vs COM per-field fallback, same numbers?
        snap_tab, t_s, _ = _timed(tool_get_streams)
        os.environ["ASPEN_MCP_SNAPSHOT"] = "0"
        com_tab, t_c, _ = _timed(tool_get_streams)
        os.environ["ASPEN_MCP_SNAPSHOT"] = "1"
        tdiffs = []
        for n, row in ((snap_tab or {}).get("streams") or {}).items():
            crow = ((com_tab or {}).get("streams") or {}).get(n, {})
            for k, v in row.items():
                cv = crow.get(k)
                if isinstance(v, list) and isinstance(cv, list):
                    if len(v) != len(cv) or not all(_same(a, b) for a, b in zip(v, cv)):
                        tdiffs.append(f"{n}.{k}")
                elif not _same(v, cv):
                    tdiffs.append(f"{n}.{k}: snapshot={v!r} COM={cv!r}")
        r["get_streams_after_run"] = {
            "snapshot_s": t_s, "snapshot_bytes": _size(snap_tab), "com_s": t_c,
            "com_bytes": _size(com_tab), "units_snapshot": (snap_tab or {}).get("units"),
            "units_com": (com_tab or {}).get("units"), "diffs": tdiffs[:40],
            "com_read_from": (com_tab or {}).get("read_from")}

        # 5. incomplete inputs
        a, t_a, _ = _timed(tool_find_incomplete_inputs)
        b, t_b, _ = _timed(lambda: tool_find_incomplete_inputs(thorough=True))
        add, _, e_add = _timed(lambda: tool_add_block("ZZCHK", "Heater"))
        snapshot.invalidate()
        c, t_c, _ = _timed(tool_find_incomplete_inputs)
        r["find_incomplete"] = {
            "default_s": t_a, "default_bytes": _size(a), "default_text": str(a)[:800],
            "thorough_s": t_b, "thorough_bytes": _size(b),
            "added_block": str(add)[:200], "add_error": e_add,
            "after_add_s": t_c, "after_add_mentions_new_block": "ZZCHK" in str(c),
            "after_add_text": str(c)[:800]}

        # 6. an ordinary COM error (Aspen rejects the value), through the retry wrapper
        _, t, err = _timed(lambda: aspen.call(
            lambda: setattr(aspen._app.Tree.FindNode(r"\Data\Blocks\ZZCHK\Input\TEMP"), "Value", "not-a-number")))
        r["ordinary_error"] = {"s": t, "error": err}
    finally:
        _, t, err = _timed(tool_close_file)
        r["close"] = {"s": t, "error": err}

    path = os.path.join(outdir, "live_check_" + stamp + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1, default=str)
    g, bl, fi = r.get("get_stream_all", {}), r.get("get_block_all", {}), r.get("find_incomplete", {})
    print(f"streams={r.get('size')}")
    print(f"get_stream all: old {g.get('old_s')} s / snapshot cold {g.get('new_cold_s')} s / warm {g.get('new_warm_s')} s; "
          f"bytes {g.get('old_bytes')} -> {g.get('new_bytes')}; snapshot used {g.get('snapshot_used')}; diffs {len(g.get('diffs') or [])}")
    print(f"snapshot before run: error={r.get('snapshot_error_before_run')} raw={r.get('raw_export_before_run_error') or (r.get('raw_export_before_run') or {}).get('bytes')} engine_running={r.get('engine_is_running_before_run')}")
    print(f"get_streams before run: {r.get('get_streams')}")
    ga = r.get("get_stream_after_run_compare", {})
    print(f"get_stream after run: COM {ga.get('old_s')} s {ga.get('old_bytes')} B / snapshot {ga.get('snapshot_s')} s {ga.get('snapshot_bytes')} B; used {ga.get('snapshot_used')}; diffs {len(ga.get('diffs') or [])}")
    gs = r.get("get_streams_after_run", {})
    print(f"get_streams after run: snapshot {gs.get('snapshot_s')} s {gs.get('snapshot_bytes')} B / COM {gs.get('com_s')} s; diffs {len(gs.get('diffs') or [])}")
    print(f"get_block all: full {bl.get('full_s')} s {bl.get('full_bytes')} B / summary {bl.get('summary_s')} s {bl.get('summary_bytes')} B")
    print(f"reinit_and_run: {r.get('reinit_and_run', {}).get('s')} s; after-run stream reads {r.get('get_stream_all_after_run_s')} s")
    print(f"find_incomplete: default {fi.get('default_s')} s / thorough {fi.get('thorough_s')} s; "
          f"after adding ZZCHK {fi.get('after_add_s')} s, reported={fi.get('after_add_mentions_new_block')}")
    print(f"ordinary error: {r.get('ordinary_error')}")
    print("results:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
