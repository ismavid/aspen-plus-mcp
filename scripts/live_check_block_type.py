"""Live check for the block model type and incomplete-analysis fixes (lab PC, V15).

Usage:  .venv\\Scripts\\python scripts\\live_check_block_type.py <file.bkp> [--out DIR]

Opens the file through the connector's own copy-on-open (the original is never
touched), reads every block's raw HAP_RECORDTYPE (AttributeValue 6) and icon
(Value), calls get_block (summary) and find_incomplete_inputs, closes without
saving and writes one JSON report. Runs nothing and saves nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    src = os.path.abspath(a.file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = os.path.abspath(a.out or os.path.dirname(src))
    os.makedirs(outdir, exist_ok=True)
    report_path = os.path.join(outdir, f"live_check_block_type_{stamp}.json")

    from aspen_mcp.com_bridge import aspen
    from aspen_mcp.tools.simulation import tool_open_file, tool_close_file
    from aspen_mcp.tools import analysis as an
    from aspen_mcp.tools import blocks as bl
    from aspen_mcp.tools.blocktype import HAP_RECORDTYPE, model_type
    from aspen_mcp.tools.prop_analysis import _kids

    report: dict = {"file": src, "started": stamp, "checks": {}}
    try:
        report["open"] = str(tool_open_file(src))[:400]

        def raw():
            out = []
            for b in _kids(aspen._app.RootModel("").FindNode(r"\Data\Blocks")):
                try:
                    rt = b.AttributeValue(HAP_RECORDTYPE)
                except Exception as exc:
                    rt = f"<error {exc}>"
                out.append({"name": b.Name, "icon": b.Value, "record_type": repr(rt),
                            "model_type": model_type(b)})
            return out
        blocks = aspen.call(raw)
        report["blocks"] = blocks
        icons = sum(1 for b in blocks if b["model_type"] == str(b["icon"] or "").upper())
        report["checks"]["A_record_type_read"] = {
            "pass": icons < len(blocks), "from_record_type": len(blocks) - icons, "icon_fallback": icons}

        summaries = {}
        for b in blocks:
            r = bl.tool_get_block(b["name"])
            summaries[b["name"]] = {k: r.get(k) for k in ("type", "icon", "error")}
        report["get_block"] = summaries
        report["checks"]["B_get_block_type_is_model"] = {
            "pass": all(summaries[b["name"]]["type"] == b["model_type"] for b in blocks)}

        t0 = time.perf_counter()
        text = an.tool_find_incomplete_inputs()
        report["find_incomplete_inputs"] = {"seconds": round(time.perf_counter() - t0, 1),
                                            "text": text[:4000]}
        report["checks"]["C_scan_ok"] = {"pass": not text.startswith("Error")}
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            report["close"] = str(tool_close_file())[:200]
        except Exception as exc:
            report["close"] = f"error: {exc}"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
    print(json.dumps({"report": report_path, "checks": report["checks"],
                      "error": report.get("error")}, indent=2))
    return 0 if all(c.get("pass") for c in report["checks"].values()) and "error" not in report else 1


if __name__ == "__main__":
    raise SystemExit(main())
