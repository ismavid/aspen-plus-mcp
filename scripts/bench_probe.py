"""Benchmark the connector and probe faster Aspen Plus routes (lab PC only).

Usage (Windows, Aspen Plus V15, from the repo root):
    .venv\\Scripts\\python scripts\\bench_probe.py <simulation.bkp|.apw|.apwz> [--out DIR]

What it does, always on a fresh copy of the file (the original is never opened):
  1. Baseline: times the connector's own tool functions on a typical task
     (list streams, read every stream, read every block, find incomplete
     inputs, reinit_and_run, read every stream again) and records reply sizes.
  2. Probes, each isolated and timed, through Aspen's documented automation
     interface (happ type library):
       typelib   - enum values and member lists of IHapp / IHNode / IHNodeCol
       export    - IHapp.Export with SUMMARY, SUMXML, REPORT, RUNMSG
       incomplete- IHNode.NextIncomplete and HAP_COMPSTATUS
       values    - IHNodeCol.Values / RowCount vs an element-by-element loop
       reinit    - Engine.Reinit for one block vs a full reinit
       binding   - late-bound vs early-bound (makepy) property reads
       metadata  - Engine\\Dat\\Block<Type>.xml files present in the install

Writes bench_probe_<timestamp>.json (full results) next to the copy, prints a
short summary, saves nothing back to the simulation and starts or stops no
process other than the Aspen server the connector itself starts.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

N_READS = 300  # property reads per binding test


def _timed(fn: Callable[[], Any]) -> tuple[Any, float, str | None]:
    t0 = time.perf_counter()
    try:
        out = fn()
        err = None
    except Exception as exc:  # probes must never stop the run
        out, err = None, f"{type(exc).__name__}: {exc}"
    return out, round(time.perf_counter() - t0, 4), err


def _size(obj: Any) -> int:
    try:
        return len(json.dumps(obj, default=str))
    except Exception:
        return len(str(obj))


def _encoding(path: str) -> str:
    with open(path, "rb") as f:
        bom = f.read(2)
    return "utf-16" if bom in (b"\xff\xfe", b"\xfe\xff") else "utf-8"


def _head(path: str, n: int = 4000) -> str:
    try:
        with open(path, "r", encoding=_encoding(path), errors="replace") as f:
            return f.read(n)
    except Exception as exc:
        return f"<unreadable: {exc}>"


# ── baseline ─────────────────────────────────────────────────────────────

def baseline(report: dict) -> None:
    from aspen_mcp.tools.streams import tool_list_all_streams, tool_get_stream
    from aspen_mcp.tools.blocks import tool_list_all_blocks, tool_get_block
    from aspen_mcp.tools.analysis import tool_find_incomplete_inputs
    from aspen_mcp.tools.simulation import tool_reinit_and_run

    b: dict[str, Any] = {}
    streams, t, err = _timed(tool_list_all_streams)
    b["list_all_streams"] = {"s": t, "n": len(streams or []), "bytes": _size(streams), "error": err}
    blocks, t, err = _timed(tool_list_all_blocks)
    b["list_all_blocks"] = {"s": t, "n": len(blocks or []), "bytes": _size(blocks), "error": err}

    def read_all(fn, names):
        per, total_bytes = [], 0
        t0 = time.perf_counter()
        for n in names or []:
            out, t, err = _timed(lambda: fn(n))
            total_bytes += _size(out)
            per.append({"name": n, "s": t, "bytes": _size(out), "error": err})
        return {"s": round(time.perf_counter() - t0, 3), "bytes": total_bytes,
                "n": len(per), "per": per}

    b["get_stream_all_before_run"] = read_all(tool_get_stream, streams)
    b["get_block_all"] = read_all(tool_get_block, blocks)
    out, t, err = _timed(tool_find_incomplete_inputs)
    b["find_incomplete_inputs"] = {"s": t, "bytes": _size(out), "error": err}
    out, t, err = _timed(tool_reinit_and_run)
    b["reinit_and_run"] = {"s": t, "bytes": _size(out), "head": str(out)[:600], "error": err}
    b["get_stream_all_after_run"] = read_all(tool_get_stream, streams)
    report["baseline"] = b
    report["_streams"], report["_blocks"] = streams or [], blocks or []


# ── probes (run on the connector's COM thread) ──────────────────────────

def probe_typelib(app) -> dict:
    import pythoncom
    tl = app._oleobj_.GetTypeInfo().GetContainingTypeLib()[0]
    enums: dict[str, dict[str, int]] = {}
    members: dict[str, list[str]] = {}
    for i in range(tl.GetTypeInfoCount()):
        ti = tl.GetTypeInfo(i)
        name = tl.GetDocumentation(i)[0]
        attr = ti.GetTypeAttr()
        if attr.typekind == pythoncom.TKIND_ENUM:
            vals = {}
            for v in range(attr.cVars):
                vd = ti.GetVarDesc(v)
                vals[ti.GetNames(vd.memid)[0]] = vd.value
            enums[name] = vals
        elif name in ("IHapp", "IHNode", "IHNodeCol", "IHAPEngine"):
            funcs = []
            for f in range(attr.cFuncs):
                fd = ti.GetFuncDesc(f)
                funcs.append(" ".join(ti.GetNames(fd.memid)) + f" [invkind={fd.invkind}]")
            members[name] = funcs
    return {"enums": enums, "members": members}


def probe_export(app, outdir: str, enums: dict) -> dict:
    exp = enums.get("HAPEXPType", {})
    res = {}
    for key, ext in (("HAPEXP_SUMMARY", ".sum"), ("HAPEXP_SUMXML", ".xml"),
                     ("HAPEXP_REPORT", ".rep"), ("HAPEXP_RUNMSG", ".msg")):
        if key not in exp:
            res[key] = {"error": "enum value not found in type library"}
            continue
        path = os.path.join(outdir, "export_" + key.lower() + ext)
        _, t, err = _timed(lambda: app.Export(exp[key], path))
        found = path if os.path.exists(path) else None
        if not found:  # Aspen may append its own extension
            cands = glob.glob(os.path.splitext(path)[0] + "*")
            found = cands[0] if cands else None
        res[key] = {"value": exp[key], "s": t, "error": err, "file": found,
                    "bytes": os.path.getsize(found) if found else 0,
                    "head": _head(found) if found else ""}
    return res


def probe_incomplete(app, enums: dict) -> dict:
    root = app.Tree
    attrs = enums.get("HAPAttributeNumber", {})
    res: dict[str, Any] = {"codes": enums.get("HAPCompStatusCode", {})}
    codes = sorted(set((enums.get("HAPCompStatusCode") or {}).values())) or [0]
    for code in codes:
        paths, t0 = [], time.perf_counter()
        try:
            node = root.NextIncomplete(code)
            for _ in range(50):
                if node is None:
                    break
                try:
                    paths.append(node.AttributeValue(attrs.get("HAP_FULLNAME", 65)) or node.Name)
                except Exception:
                    paths.append(getattr(node, "Name", "?"))
                node = node.NextIncomplete(code)
            res[f"next_incomplete_{code}"] = {"s": round(time.perf_counter() - t0, 4), "found": paths}
        except Exception as exc:
            res[f"next_incomplete_{code}"] = {"error": f"{type(exc).__name__}: {exc}", "found": paths}
    cs = attrs.get("HAP_COMPSTATUS")
    if cs is not None:
        out, t, err = _timed(lambda: root.FindNode(r"\Data\Blocks").AttributeValue(cs))
        res["compstatus_blocks"] = {"s": t, "value": out, "error": err}
    return res


def probe_values(app, stream: str | None) -> dict:
    if not stream:
        return {"error": "no stream"}
    node = app.Tree.FindNode(rf"\Data\Streams\{stream}\Output")
    if node is None:
        return {"error": "no Output node"}
    col = node.Elements
    res: dict[str, Any] = {}
    def loop():
        vals = {}
        for i in range(col.Count):
            c = col.Item(i)
            vals[c.Name] = c.Value
        return vals
    out, t, err = _timed(loop)
    res["loop"] = {"s": t, "n": len(out or {}), "error": err}
    out, t, err = _timed(lambda: col.Values)
    res["Values"] = {"s": t, "type": type(out).__name__, "n": len(out or ()), "repr": repr(out)[:400], "error": err}
    out, t, err = _timed(lambda: col.RowCount(0))
    res["RowCount"] = {"s": t, "value": out, "error": err}
    # names + Values: what a fast reader would actually do
    def names_then_values():
        names = [col.ItemName(i, 0) for i in range(col.Count)]
        return dict(zip(names, col.Values))
    out, t, err = _timed(names_then_values)
    res["names_ItemName_plus_Values"] = {"s": t, "n": len(out or {}), "error": err}
    return res


def probe_reinit(app, block: str | None, enums: dict) -> dict:
    rt = enums.get("IAP_REINIT_TYPE", {})
    res: dict[str, Any] = {"enum": rt}
    eng = app.Engine
    if block and "IAP_REINIT_BLOCK" in rt:
        _, t, err = _timed(lambda: eng.Reinit(rt["IAP_REINIT_BLOCK"], block))
        res["reinit_block"] = {"block": block, "s": t, "error": err}
    _, t, err = _timed(lambda: eng.Reinit(rt.get("IAP_REINIT_SIMULATION", 0)))
    res["reinit_simulation"] = {"s": t, "error": err}
    return res


def probe_binding(app, stream: str | None) -> dict:
    import win32com.client
    path = rf"\Data\Streams\{stream}\Output" if stream else r"\Data"
    res: dict[str, Any] = {"reads": N_READS, "path": path}
    late = app.Tree.FindNode(path)
    _, t, err = _timed(lambda: [late.Name for _ in range(N_READS)])
    res["late_s"] = t
    res["late_error"] = err
    try:
        early_app = win32com.client.gencache.EnsureDispatch(app)
        early = early_app.Tree.FindNode(path)
        _, t, err = _timed(lambda: [early.Name for _ in range(N_READS)])
        res["early_s"], res["early_error"] = t, err
    except Exception as exc:
        res["early_error"] = f"{type(exc).__name__}: {exc}"
    return res


def probe_sumxml_parse(path: str | None) -> dict:
    """Parse the SUMXML export locally: time it and list what it contains."""
    import xml.etree.ElementTree as ET
    if not path or not os.path.exists(path):
        return {"error": "no SUMXML file"}
    t0 = time.perf_counter()
    with open(path, "r", encoding=_encoding(path)) as f:
        root = ET.fromstring(f.read())
    t_parse = round(time.perf_counter() - t0, 4)
    kinds: dict[str, list[str]] = {}
    for el in root:
        kinds.setdefault(el.tag, []).append(el.get("name", ""))
    sample = {}
    for el in root:
        if el.tag.startswith("Stream"):
            sample = {"tag": el.tag, "name": el.get("name"),
                      "fields": [(c.tag, c.get("unit"), (c.findtext("Value") or "")[:60])
                                 for c in list(el)[:40]]}
            break
    return {"parse_s": t_parse, "elements": {k: v[:30] for k, v in kinds.items()},
            "stream_sample": sample}


def probe_metadata() -> dict:
    roots = [os.environ.get("ASPEN_PLUS_ENGINE", ""),
             r"C:\Program Files\AspenTech\Aspen Plus V15.0\Engine",
             r"C:\Program Files (x86)\AspenTech\Aspen Plus V15.0\Engine"]
    for r in roots:
        dat = os.path.join(r, "Dat") if r else ""
        if dat and os.path.isdir(dat):
            files = sorted(os.path.basename(p) for p in glob.glob(os.path.join(dat, "Block*.xml")))
            return {"dat": dat, "block_files": len(files), "sample": files[:10]}
    return {"error": "Engine\\Dat not found in the usual places"}


def run_probes(report: dict, outdir: str) -> None:
    from aspen_mcp.com_bridge import aspen
    p: dict[str, Any] = {}
    stream = (report.get("_streams") or [None])[0]
    block = (report.get("_blocks") or [None])[0]

    tl, t, err = _timed(lambda: aspen.call(lambda: probe_typelib(aspen._app)))
    p["typelib"] = {"s": t, "error": err, **(tl or {})}
    enums = (tl or {}).get("enums", {})

    # Export needs results: run once more so the export reflects a converged state.
    p["export"], p["export_s"], p["export_error"] = _timed(
        lambda: aspen.call(lambda: probe_export(aspen._app, outdir, enums)))
    p["sumxml_parse"] = probe_sumxml_parse(
        ((p.get("export") or {}).get("HAPEXP_SUMXML") or {}).get("file"))
    p["incomplete"], _, p["incomplete_error"] = _timed(
        lambda: aspen.call(lambda: probe_incomplete(aspen._app, enums)))
    p["values"], _, p["values_error"] = _timed(
        lambda: aspen.call(lambda: probe_values(aspen._app, stream)))
    p["binding"], _, p["binding_error"] = _timed(
        lambda: aspen.call(lambda: probe_binding(aspen._app, stream)))
    p["reinit"], _, p["reinit_error"] = _timed(
        lambda: aspen.call(lambda: probe_reinit(aspen._app, block, enums)))
    p["metadata"] = probe_metadata()
    report["probes"] = p


def summary(report: dict) -> str:
    b, p = report.get("baseline", {}), report.get("probes", {})
    lines = [f"file: {report['copy']}"]
    for k in ("list_all_streams", "get_stream_all_before_run", "get_block_all",
              "find_incomplete_inputs", "reinit_and_run", "get_stream_all_after_run"):
        v = b.get(k, {})
        lines.append(f"  {k:28s} {v.get('s')} s  {v.get('bytes')} B  n={v.get('n', '')} {v.get('error') or ''}")
    for k, v in (p.get("export") or {}).items():
        lines.append(f"  export {k:20s} {v.get('s')} s  {v.get('bytes')} B  {v.get('error') or ''}")
    for k, ni in (p.get("incomplete") or {}).items():
        if k.startswith("next_incomplete"):
            lines.append(f"  {k:27s} {ni.get('s')} s  found={len(ni.get('found') or [])} {ni.get('error') or ''}")
    sx = p.get("sumxml_parse") or {}
    lines.append(f"  SUMXML parse                {sx.get('parse_s')} s  kinds={list((sx.get('elements') or {}).keys())} {sx.get('error') or ''}")
    v = p.get("values") or {}
    lines.append(f"  Values loop/bulk/names+bulk {v.get('loop', {}).get('s')} s / {v.get('Values', {}).get('s')} s / {v.get('names_ItemName_plus_Values', {}).get('s')} s")
    bd = p.get("binding") or {}
    lines.append(f"  binding late/early          {bd.get('late_s')} s / {bd.get('early_s')} s for {bd.get('reads')} reads {bd.get('early_error') or ''}")
    r = p.get("reinit") or {}
    lines.append(f"  reinit block/full           {r.get('reinit_block', {}).get('s')} s / {r.get('reinit_simulation', {}).get('s')} s")
    lines.append(f"  metadata                    {p.get('metadata')}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file")
    ap.add_argument("--out", default=None, help="folder for the copy and results")
    ap.add_argument("--skip-baseline", action="store_true")
    args = ap.parse_args()

    src = os.path.abspath(args.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(args.out or os.path.join(os.path.dirname(src), "bench_probe_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "bench_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"  # we already work on our own copy

    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file
    from aspen_mcp import safety

    report: dict[str, Any] = {"original": src, "copy": copy, "started": stamp,
                              "python": sys.version}
    try:
        import fastmcp
        report["fastmcp"] = getattr(fastmcp, "__version__", "?")
    except Exception:
        report["fastmcp"] = None

    out, t, err = _timed(lambda: tool_open_file(copy))
    report["open"] = {"s": t, "result": str(out)[:300], "error": err}
    try:
        if not args.skip_baseline:
            baseline(report)
        else:
            from aspen_mcp.tools.streams import tool_list_all_streams
            from aspen_mcp.tools.blocks import tool_list_all_blocks
            report["_streams"], report["_blocks"] = tool_list_all_streams(), tool_list_all_blocks()
        run_probes(report, outdir)
    finally:
        _, t, err = _timed(tool_close_file)
        report["close"] = {"s": t, "error": err}

    res_path = os.path.join(outdir, "bench_probe_" + stamp + ".json")
    with open(res_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, default=str)
    print(summary(report))
    print("results:", res_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
