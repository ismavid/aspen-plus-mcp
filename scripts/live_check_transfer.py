"""Live check of export_backup / import_backup on a copy (lab PC, Aspen V15).

Usage:  .venv\\Scripts\\python scripts\\live_check_transfer.py <file.bkp|.apw|.apwz> [--out DIR]

  A. export_backup on the open copy: parts join back to a .bkp; does it hold the
     drawing section (PFSVData) and results?
  B. import_backup of that same file, sent in several parts: opens as a working copy
  C. the reopened file answers: same blocks and streams as before
  D. export_backup again and compare with A (block and stream ids)
Works on its own copy in the output folder. The original is only read.
"""

from __future__ import annotations

import argparse
import hashlib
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


def step(rec: dict, name: str, fn):
    t0 = time.time()
    try:
        rec[name] = fn()
    except Exception:
        rec[name] = {"exception": traceback.format_exc()[-1500:]}
    rec.setdefault("seconds", {})[name] = round(time.time() - t0, 2)


def describe(raw: bytes) -> dict:
    """What a .bkp holds, from its text: sections the viewer needs."""
    text = raw.decode("latin-1")
    return {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "first_line": text[:80].splitlines()[0] if text else "",
        "has_PFSVData": bool(re.search(r"^\s*PFSVData\s*$", text, re.M)),
        "has_GRAPHICS_BACKUP": "GRAPHICS_BACKUP" in text,
        "crlf": text.count("\r\n"),
        "lines": text.count("\n"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    src = os.path.abspath(a.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(a.out or os.path.join(os.path.dirname(src), "check_transfer_" + stamp))
    os.makedirs(outdir, exist_ok=True)
    copy = os.path.join(outdir, "chk_" + stamp + "_" + os.path.basename(src))
    shutil.copy2(src, copy)
    os.environ["ASPEN_MCP_COPY_ON_OPEN"] = "0"          # the copy above is the working file
    os.environ["ASPEN_MCP_WORKDIR"] = outdir            # imports land in <out>\imports

    from aspen_mcp import safety
    from aspen_mcp.tools import transfer as tr
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file
    from aspen_mcp.tools.blocks import tool_list_all_blocks
    from aspen_mcp.tools.streams import tool_list_all_streams

    r: dict = {"file": src, "copy": copy, "out": outdir, "started": stamp}

    def names():
        return {"blocks": sorted(map(str, tool_list_all_blocks() or [])),
                "streams": sorted(map(str, tool_list_all_streams() or []))}

    def export(part_chars):
        first = tr.tool_export_backup(chunk_chars=part_chars)
        if isinstance(first, str):
            raise RuntimeError(first)
        parts = [first["data"]]
        for i in range(1, first["chunks"]):
            nxt = tr.tool_export_backup(i, first["token"])
            if isinstance(nxt, str):
                raise RuntimeError(nxt)
            parts.append(nxt["data"])
        raw = tr.unpack("".join(parts))
        info = {k: first[k] for k in ("name", "path", "chunks", "bytes", "sha256", "encoding")}
        info["packed_chars"] = sum(len(p) for p in parts)
        info["joined_matches_sha256"] = hashlib.sha256(raw).hexdigest() == first["sha256"]
        info["content"] = describe(raw)
        return info, raw

    try:
        step(r, "open", lambda: tool_open_file(copy))
        step(r, "safety_before", lambda: safety.state.status())
        step(r, "names_before", names)

        box: dict = {}

        def a_export():
            info, raw = export(60_000)
            box["raw"] = raw
            with open(os.path.join(outdir, "exported_A.bkp"), "wb") as f:
                f.write(raw)
            return info
        step(r, "A_export", a_export)

        def b_import():
            raw = box["raw"]
            data = tr.pack(raw)
            parts = tr.split(data, 150_000)
            out = []
            for i, p in enumerate(parts):
                out.append(str(tr.tool_import_backup("roundtrip.bkp", p, i, len(parts), "live"))[:300])
            return {"parts": len(parts), "answers": out[-2:], "safety": safety.state.status(),
                    "log_tail": safety.state.read_log(2)}
        if "raw" in box:
            step(r, "B_import", b_import)
            step(r, "C_names_after_import", names)
            r["C_same_names"] = r.get("C_names_after_import") == r.get("names_before")

            def d_export():
                info, raw = export(400_000)
                with open(os.path.join(outdir, "exported_D.bkp"), "wb") as f:
                    f.write(raw)
                return info
            step(r, "D_export_again", d_export)
    finally:
        step(r, "close", tool_close_file)
        with open(os.path.join(outdir, "live_check_transfer.json"), "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, default=str)
    ok = (isinstance(r.get("A_export"), dict) and r["A_export"].get("joined_matches_sha256")
          and r.get("C_same_names") is True)
    print(json.dumps({"ok": bool(ok), "out": outdir,
                      "A": r.get("A_export"), "B": r.get("B_import"), "C_same_names": r.get("C_same_names"),
                      "D": r.get("D_export_again"), "seconds": r.get("seconds")}, indent=1, default=str)[:6000])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
