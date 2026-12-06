"""Live check of economics_status on saved files (lab PC). Read-only: no Aspen, no writes.

Usage:  .venv\\Scripts\\python scripts\\live_check_economics.py <file.bkp> [<file.bkp> ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main() -> int:
    from aspen_mcp.tools.economics import tool_economics_status
    out = {f: tool_economics_status(f) for f in sys.argv[1:]}
    print(json.dumps(out, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
