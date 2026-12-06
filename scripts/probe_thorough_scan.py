"""Find what makes find_incomplete_inputs(thorough=True) crash Aspen (lab PC, V15).

Usage:  .venv\\Scripts\\python scripts\\probe_thorough_scan.py <file.bkp> [--out DIR]

Check 3 of the property fixes (2026-12-06): on a PMClean copy holding two
incomplete PURE analyses, the thorough scan ran past the 55 s COM timeout, the
bridge force-reconnected, and aspenplus.exe crashed in simdll.dll.

This script scans block by block straight on the COM thread (300 s per block,
no retry, no reconnect) and appends one line per block to a log file BEFORE and
AFTER each block, so a crash leaves the culprit on disk. Phases:
  1. plain copy, after a run
  2. same copy with one incomplete PURE analysis added (raw, as the old tool did)
Works on its own copy and saves nothing.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    ap.add_argument("--tool-only", action="store_true",
                    help="skip the per-block phases; add the incomplete analysis and call the tool")
    a = ap.parse_args()
    src = os.path.abspath(a.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(a.out or os.path.join(os.path.dirname(src), "probe_scan_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "scan_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    log_path = os.path.join(outdir, "probe_scan_" + stamp + ".log")
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"

    from aspen_mcp.com_bridge import aspen, _COM
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file, tool_reinit_and_run
    from aspen_mcp.tools import analysis as an
    from aspen_mcp.tools import prop_analysis as pa

    def log(msg: str) -> None:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
            f.flush()
            os.fsync(f.fileno())

    def direct(fn, timeout=300):
        return _COM.submit(fn, timeout)          # no retry, no reconnect

    def block_names():
        def impl():
            blks = aspen._app.RootModel("").FindNode(r"\Data\Blocks")
            return [b.Name for b in pa._kids(blks)]
        return direct(impl)

    def scan(phase: str) -> dict:
        res = {}
        for name in block_names():
            log(f"{phase} START {name}")
            t0 = time.perf_counter()

            def impl(name=name):
                tree = aspen._app.RootModel("")
                btype = an._get_block_type(tree, name)
                crit, irr, opt, mode = an._categorize_block_params(tree, name)
                return {"type": btype, "critical": len(crit), "irrelevant": len(irr),
                        "optional": len(opt), "mode": mode}
            try:
                r = direct(impl)
            except Exception as exc:
                r = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            r["s"] = round(time.perf_counter() - t0, 2)
            log(f"{phase} END   {name} {json.dumps(r, default=str)}")
            res[name] = r
        log(f"{phase} START utilities")
        t0 = time.perf_counter()
        try:
            u = direct(lambda: an._check_utilities_completeness(aspen._app.RootModel("")))
            res["_utilities"] = {"lines": len(u or []), "s": round(time.perf_counter() - t0, 2)}
        except Exception as exc:
            res["_utilities"] = {"error": str(exc)[:300]}
        log(f"{phase} END   utilities {json.dumps(res['_utilities'], default=str)}")
        return res

    r: dict = {"copy": copy, "log": log_path}
    log(f"open {copy}")
    r["open"] = tool_open_file(copy)
    try:
        r["run"] = tool_reinit_and_run()
        log("run done")
        if not a.tool_only:
            r["phase1"] = scan("P1")
            r["phase1_total_s"] = round(sum(v.get("s", 0) for v in r["phase1"].values()), 1)

        def add_incomplete():
            folder = aspen._app.RootModel("").FindNode(pa.FOLDER)
            folder.Elements.Add("PUREBAD!PURE")
            inp = pa._child(pa._child(folder, "PUREBAD"), "Input")
            pa._set(inp, ["PUREPROP"], "CP")              # old tool: no UNITS row -> incomplete
            i = pa._insert_row(inp, "COMPS")
            pa._set(inp, ["COMPS", i], pa._kids(aspen._app.RootModel("").FindNode(
                r"\Data\Components\Specifications\Input\TYPE"))[0].Name)
            return pa.input_state(pa._child(folder, "PUREBAD"))
        try:
            r["phase2_added"] = direct(add_incomplete)
        except Exception as exc:
            r["phase2_added"] = f"{type(exc).__name__}: {exc}"[:300]
        log(f"phase2 added {r['phase2_added']}")
        if not a.tool_only:
            r["phase2"] = scan("P2")
            r["phase2_total_s"] = round(sum(v.get("s", 0) for v in r["phase2"].values()), 1)
        for thorough in (False, True):
            key = f"tool_thorough_{thorough}"
            log(f"{key} START")
            t0 = time.perf_counter()
            out = an.tool_find_incomplete_inputs(thorough=thorough)
            r[key] = {"s": round(time.perf_counter() - t0, 1), "error": out.startswith("Error"),
                      "head": out[:400], "lines": out.count("\n") + 1}
            log(f"{key} END {json.dumps(r[key])}")
            r[key + "_alive"] = direct(lambda: aspen._app.RootModel("").FindNode(r"\Data\Blocks") is not None, 30)
    finally:
        r["close"] = tool_close_file()
        log("closed")

    path = os.path.join(outdir, "probe_scan_" + stamp + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1, default=str)
    slow = sorted(((k, v.get("s", 0)) for k, v in r.get("phase1", {}).items()), key=lambda x: -x[1])[:5]
    print("phase1 total s:", r.get("phase1_total_s"), "slowest:", slow)
    print("phase2 total s:", r.get("phase2_total_s"))
    for k in ("tool_thorough_False", "tool_thorough_True"):
        print(k, {x: r.get(k, {}).get(x) for x in ("s", "error", "lines")}, "alive:", r.get(k + "_alive"))
    print("results:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
