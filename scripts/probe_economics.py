"""Find where Aspen Economics (APEA) results live after a GUI evaluation (lab PC, V15).

Usage:  .venv\\Scripts\\python scripts\\probe_economics.py <folder or file> [--out DIR]

Read-only on the originals: every Aspen file is copied to the out folder first.
1. Lists the folder (recursive): names, sizes, dates (economics scenario files
   such as .izp/.ccp/.xml/.mdb may sit next to the simulation).
2. For each .apwz copy: lists the zip members.
3. For each .bkp copy: counts text markers (ICARUS, ECONOMIC, APEA, CAPITAL,
   $_APWNSHELL_SETTINGS) and saves the lines around the first hits.
4. Opens each .bkp/.apwz copy through COM (no run, no save) and dumps
   \\Data\\Results Summary (depth 4) plus any node under \\Data (depth 3) whose
   name mentions ECON, COST, ICARUS, CAPITAL or APEA.
Nothing is saved back; Economics itself is never driven.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

MARKERS = ("ICARUS", "ECONOMIC", "APEA", "CAPITAL", "$_APWNSHELL_SETTINGS", "IPE", "EQUIPCOST")
NAME_HITS = re.compile(r"ECON|COST|ICARUS|CAPITAL|APEA", re.I)


def list_folder(root: Path) -> list[dict]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out.append({"path": str(p.relative_to(root)), "bytes": st.st_size,
                        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    return out[:400]


def bkp_markers(path: Path) -> dict:
    text = path.read_bytes().decode("latin-1", errors="replace")
    res: dict[str, Any] = {}
    lines = text.splitlines()
    for m in MARKERS:
        idx = [i for i, ln in enumerate(lines) if m in ln.upper()]
        if idx:
            i = idx[0]
            res[m] = {"count": len(idx), "first_line": i,
                      "context": [ln[:200] for ln in lines[max(0, i - 3): i + 12]]}
    return res


def walk(node: Any, depth: int, limit: int = 40) -> Any:
    from aspen_mcp.tools.prop_analysis import _kids
    if node is None:
        return None
    out: dict[str, Any] = {"name": getattr(node, "Name", "?")}
    try:
        v = node.Value
        out["value"] = v if isinstance(v, (int, float, str, type(None))) else repr(v)[:60]
    except Exception:
        pass
    try:
        u = node.UnitString
        if u:
            out["unit"] = u
    except Exception:
        pass
    if depth > 0:
        kids = _kids(node)
        if kids:
            out["n"] = len(kids)
            out["children"] = [walk(c, depth - 1, limit) for c in kids[:limit]]
    return out


def name_hits(node: Any, depth: int, path: str = "") -> list[str]:
    from aspen_mcp.tools.prop_analysis import _kids
    hits = []
    if depth < 0 or node is None:
        return hits
    for c in _kids(node)[:300]:
        p = path + "\\" + c.Name
        if NAME_HITS.search(c.Name):
            hits.append(p)
        hits += name_hits(c, depth - 1, p)
    return hits[:200]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    target = Path(a.target).resolve()
    root = target if target.is_dir() else target.parent
    files = [target] if target.is_file() else [p for p in root.iterdir()
                                              if p.suffix.lower() in (".bkp", ".apwz", ".apw")]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = Path(a.out or (root / ("probe_econ_" + stamp))).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"

    r: dict[str, Any] = {"root": str(root), "listing": list_folder(root), "files": {}}
    from aspen_mcp.com_bridge import aspen, _COM
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file

    for f in files:
        rec: dict[str, Any] = {}
        copy = outdir / ("econ_" + stamp + "_" + f.name)
        shutil.copy2(f, copy)
        rec["copy"] = str(copy)
        if f.suffix.lower() == ".apwz":
            try:
                with zipfile.ZipFile(copy) as z:
                    rec["zip"] = [{"name": i.filename, "bytes": i.file_size} for i in z.infolist()][:200]
            except Exception as exc:
                rec["zip"] = f"{type(exc).__name__}: {exc}"
        if f.suffix.lower() == ".bkp":
            rec["markers"] = bkp_markers(copy)
        rec["open"] = tool_open_file(str(copy))
        try:
            def impl():
                tree = aspen._app.RootModel("")
                return {"results_summary": walk(tree.FindNode(r"\Data\Results Summary"), 4),
                        "name_hits": name_hits(tree.FindNode(r"\Data"), 3, "\\Data")}
            rec["com"] = _COM.submit(impl, 300)      # one long read; no retry/reconnect
        except Exception as exc:
            rec["com"] = f"{type(exc).__name__}: {exc}"[:400]
        finally:
            rec["close"] = tool_close_file()
        r["files"][f.name] = rec

    path = outdir / ("probe_econ_" + stamp + ".json")
    path.write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
    print("files:", list(r["files"]), "listing:", len(r["listing"]))
    print("results:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
