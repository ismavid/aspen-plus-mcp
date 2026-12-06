"""Read-only probe: where Aspen keeps molecular structure and functional groups (lab PC, V15).

Usage:  .venv\\Scripts\\python scripts\\probe_molstruct.py <file.bkp|.apw|.apwz> [--out DIR] [--depth N]

Question it answers: which nodes hold a component's structure (Properties, Molecular
Structure: General, Functional Group, Formula) so a tool can later write UNIFAC,
Joback or Lydersen groups for a component.

What it does: opens ITS OWN copy, lists the children of \\Data\\Properties and
\\Data\\Components, then dumps every branch whose name looks like structure or groups
(names, values, table sizes, row labels) down to --depth levels. It writes nothing to
the simulation and saves nothing. Result: probe_molstruct.json in the output folder.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

LOOKS_RELEVANT = re.compile(r"mol|struct|unif|group|joback|lyder|formula", re.I)
BUDGET = 4000                                    # nodes, so one huge branch cannot run for minutes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    ap.add_argument("--depth", type=int, default=5)
    a = ap.parse_args()
    src = os.path.abspath(a.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(a.out or os.path.join(os.path.dirname(src), "probe_molstruct_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "mol_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"          # the copy above is the working file

    from aspen_mcp.com_bridge import aspen, _COM
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file

    r: dict = {"file": src, "copy": copy, "started": stamp, "depth": a.depth}
    seen = [0]

    def kids(n):
        out = []
        for i in range(10000):
            try:
                c = n.Elements(i)
            except Exception:
                break
            if c is None:
                break
            out.append(c)
        return out

    def attr(n, name):
        try:
            v = getattr(n, name)
            return v() if callable(v) else v
        except Exception:
            return None

    def describe(n, depth):
        seen[0] += 1
        d: dict = {"name": attr(n, "Name")}
        v = attr(n, "Value")
        if v is not None:
            d["value"] = v if isinstance(v, (int, float, bool)) else str(v)[:120]
        dim = attr(n, "Dimension")
        if dim:
            d["dim"] = dim
            rows = []
            for k in range(int(dim)):
                try:
                    rows.append(n.Elements.RowCount(k))
                except Exception:
                    rows.append(None)
            d["rows"] = rows
            labels = []
            try:
                for i in range(min(int(rows[0] or 0), 12)):
                    labels.append(str(n.Elements.Label(0, i)))
            except Exception:
                pass
            if labels:
                d["labels0"] = labels
        if depth <= 0 or seen[0] > BUDGET:
            return d
        ch = kids(n)
        if ch:
            d["children"] = [describe(c, depth - 1) for c in ch[:60]]
            if len(ch) > 60:
                d["more_children"] = len(ch) - 60
        return d

    def probe():
        root = aspen._app.RootModel("")            # same root the tools use; read only from here on
        out: dict = {}
        props = root.FindNode(r"\Data\Properties")
        comps = root.FindNode(r"\Data\Components")
        out["properties_children"] = [attr(c, "Name") for c in kids(props)] if props is not None else None
        out["components_children"] = [attr(c, "Name") for c in kids(comps)] if comps is not None else None
        spec = root.FindNode(r"\Data\Components\Specifications\Input\TYPE")
        out["component_ids"] = [attr(c, "Name") for c in kids(spec)][:40] if spec is not None else None
        branches = {}
        for parent, label in ((props, "Properties"), (comps, "Components")):
            if parent is None:
                continue
            for c in kids(parent):
                nm = str(attr(c, "Name") or "")
                if LOOKS_RELEVANT.search(nm):
                    t0 = time.time()
                    branches[label + "\\" + nm] = describe(c, a.depth)
                    branches[label + "\\" + nm]["seconds"] = round(time.time() - t0, 2)
        out["branches"] = branches
        # the names Aspen's own help uses, in case the list above misses them
        tried = {}
        for p in (r"\Data\Properties\Molec-Struct", r"\Data\Properties\Molecular Structure",
                  r"\Data\Properties\MOLEC-STRUCT", r"\Data\Components\Molec-Struct",
                  r"\Data\Properties\UNIFAC Groups", r"\Data\Components\UNIFAC-Groups",
                  r"\Data\Components\UNIFAC Groups", r"\Data\Properties\Estimation\Input"):
            try:
                n = root.FindNode(p)
            except Exception as e:  # noqa: BLE001
                tried[p] = "error: " + str(e)[:120]
                continue
            tried[p] = None if n is None else describe(n, 2)
        out["tried_paths"] = tried
        out["nodes_read"] = seen[0]
        return out

    try:
        t0 = time.time()
        r["open"] = str(tool_open_file(copy))[:300]
        r["open_seconds"] = round(time.time() - t0, 2)
        t0 = time.time()
        r["probe"] = _COM.submit(probe, 240)        # one call, no retry, no reconnect
        r["probe_seconds"] = round(time.time() - t0, 2)
    except Exception:
        r["exception"] = traceback.format_exc()[-1500:]
    finally:
        try:
            r["close"] = str(tool_close_file())[:200]
        except Exception:
            r["close"] = "exception: " + traceback.format_exc()[-400:]
        path = os.path.join(outdir, "probe_molstruct.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, default=str)
    brief = {"ok": "probe" in r, "out": outdir}
    if "probe" in r:
        p = r["probe"]
        brief.update(properties_children=p.get("properties_children"), components_children=p.get("components_children"),
                     branches=list((p.get("branches") or {}).keys()),
                     tried={k: (v is not None) for k, v in (p.get("tried_paths") or {}).items()},
                     nodes_read=p.get("nodes_read"))
    else:
        brief["exception"] = r.get("exception")
    print(json.dumps(brief, indent=1, default=str)[:5000])
    return 0 if "probe" in r else 1


if __name__ == "__main__":
    sys.exit(main())
