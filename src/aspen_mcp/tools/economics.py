"""Aspen Economics (APEA) handoff: the user evaluates in the Aspen window, the connector reads.

Economics cannot be driven through COM on V15 (the Icarus adapter crashes the
caller in-process and hangs on a hidden dialog out-of-process), so these tools
never start it. What the saved files show, read on the lab PC (2026-12-06):

* .bkp text: a line ``economics_active <0|1>`` among the global settings.
* .bkp ``$_APWNSHELL_SETTINGS`` (one HTML-escaped XML line, closed by
  ``$_END_APWNSHELL_SETTINGS``) holds the Activated Analysis dashboard, with an
  ``AspenTech.ActivationDashboard.EconomicAnalysis.DashboardItem`` whose fields
  include ``_incompleteButActivated`` and ``_isResetDashboardButLeaveItOn``.
* Economics scenarios live outside the .bkp, in an ASI project folder:
  ``<project>\\<scenario>\\<scenario>.izp`` and ``.szp`` (AspenTech containers).
Where evaluated costs are stored after a GUI round is not probed yet.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

ECON_ITEM = "AspenTech.ActivationDashboard.EconomicAnalysis.DashboardItem"

GUI_STEPS = [
    "Open the file named below in Aspen Plus (a working copy, never the original).",
    "Home > Run (F5); it should converge without errors.",
    "Economics tab (or the Economics switch in the Activated Analysis bar) > Activate Economic Analysis.",
    "Economics tab > Evaluate (maps, sizes and costs in one go); accept the default mapping if asked.",
    "Check Economics > Investment Analysis / Equipment Summary shows numbers.",
    "File > Save As > Aspen Plus Compound File (.apwz) next to it, then tell Claude it is done.",
]


def _bool(v: str | None) -> bool | None:
    if v is None:
        return None
    return {"true": True, "false": False}.get(v.strip().lower())


def parse_bkp_economics(text: str) -> dict[str, Any]:
    """Economics switches from .bkp text: economics_active and the dashboard item."""
    out: dict[str, Any] = {"economics_active": None, "dashboard": None}
    m = re.search(r"^\s*economics_active\s+(-?\d+)\s*$", text, re.M)
    if m:
        out["economics_active"] = int(m.group(1))
    s = text.find("$_APWNSHELL_SETTINGS")
    if s >= 0:
        e = text.find("$_END_APWNSHELL_SETTINGS", s)
        block = html.unescape(text[s: e if e > 0 else len(text)])
        i = block.find(ECON_ITEM)
        if i >= 0:
            j = block.find("<Item Type=", i + len(ECON_ITEM))
            item = block[i: j if j > 0 else len(block)]

            def field(name: str) -> bool | None:
                f = re.search(re.escape(name) + r'[^>]*?Value="([^"]*)"', item)
                return _bool(f.group(1)) if f else None
            out["dashboard"] = {"incomplete_but_activated": field("_incompleteButActivated"),
                                "reset_but_leave_on": field("_isResetDashboardButLeaveItOn")}
    return out


def find_scenarios(folder: str | os.PathLike, max_depth: int = 4) -> list[dict[str, Any]]:
    """Economics scenarios (<scenario>.izp / .szp) under *folder*, newest first."""
    root = Path(folder)
    found: dict[Path, dict[str, Any]] = {}
    if not root.is_dir():
        return []
    for p in root.rglob("*"):
        if p.suffix.lower() not in (".izp", ".szp") or not p.is_file():
            continue
        if len(p.relative_to(root).parts) > max_depth + 1:
            continue
        st = p.stat()
        rec = found.setdefault(p.parent, {"scenario": p.parent.name, "project": p.parent.parent.name,
                                          "folder": str(p.parent), "files": {}, "modified": None})
        rec["files"][p.suffix.lower()[1:]] = st.st_size
        mod = datetime.fromtimestamp(st.st_mtime)
        if rec["modified"] is None or mod > rec["modified"]:
            rec["modified"] = mod
    out = sorted(found.values(), key=lambda r: r["modified"], reverse=True)
    for r in out:
        r["modified"] = r["modified"].isoformat(timespec="seconds")
    return out


def _default_file() -> str | None:
    from .. import safety
    st = safety.state
    for p in (st.working, st.original):
        if p and os.path.isfile(p):
            return p
    return None


def tool_economics_status(file_path: str | None = None) -> dict[str, Any]:
    """Economics state of a saved simulation file (default: the open working copy as saved)."""
    path = file_path or _default_file()
    if not path:
        return {"error": "No file given and no working copy open. Pass file_path (.bkp)."}
    p = Path(path)
    if not p.is_file():
        return {"error": f"File not found: {path}"}
    res: dict[str, Any] = {"file": str(p),
                           "file_saved": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
    if p.suffix.lower() == ".bkp":
        res.update(parse_bkp_economics(p.read_bytes().decode("latin-1", errors="replace")))
    else:
        res["note"] = "Switches are read from .bkp text only; this file type is not parsed yet."
    scen = find_scenarios(p.parent)
    res["scenarios"] = scen
    for r in scen:
        r["older_than_file"] = r["modified"] < res["file_saved"]
    if res.get("economics_active") == 0:
        res["summary"] = "Economics is not activated in this saved file."
    elif res.get("economics_active"):
        res["summary"] = "Economics is activated in this saved file."
    return res


def tool_prepare_economics() -> dict[str, Any]:
    """Hand Economics to the Aspen window: which file to open and the clicks (changes nothing)."""
    from .. import safety
    st = safety.state.status()
    if not st.get("working"):
        return {"error": "No simulation open. open_file first, run it, then call prepare_economics."}
    edits = [e for e in safety.state.read_log(500) if not e.get("error")]
    last_save = max((i for i, e in enumerate(edits) if e.get("tool") == "save"), default=-1)
    unsaved = sum(1 for e in edits[last_save + 1:] if e.get("tool") not in ("save", "run", "reinit_and_run"))
    res: dict[str, Any] = {"open_in_aspen_window": st["working"], "original_untouched": st["original"],
                           "steps": GUI_STEPS}
    if unsaved:
        res["warning"] = (f"{unsaved} change(s) since the last save are not in the file on disk. "
                          "Call save() first, or the Aspen window will open the older version.")
    if st.get("attached_to_gui"):
        res["note"] = "This is your own document open in the Aspen GUI: evaluate there directly."
    return res
