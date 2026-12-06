"""Live check of the server over its direct link (stdin/stdout), without Aspen.

Usage:  .venv\\Scripts\\python scripts\\live_check_stdio.py [--out FILE]

Starts THIS checkout's server as a child process (same Python), speaks MCP to it the
way a page that starts the connector itself does (one JSON message per line), and
stops it again:
  1. initialize, notifications/initialized
  2. tools/list: how many tools, which carry the read-only mark, are the file tools there
  3. tools/call safety_status and get_change_log: the two tools that need no Aspen
No COM tool is called, so no Aspen is started and no file is opened or written.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    child = subprocess.Popen([sys.executable, "-m", "aspen_mcp.server"], cwd=str(ROOT), env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    lines: "queue.Queue[bytes | None]" = queue.Queue()
    err: list[str] = []

    def pump_out():
        for ln in child.stdout:
            lines.put(ln)
        lines.put(None)

    def pump_err():
        for ln in child.stderr:
            err.append(ln.decode("utf-8", "replace").rstrip()[:160])

    threading.Thread(target=pump_out, daemon=True).start()
    threading.Thread(target=pump_err, daemon=True).start()

    seq = [0]
    other: list[str] = []

    def send(obj: dict) -> None:
        child.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        child.stdin.flush()

    def rpc(method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        seq[0] += 1
        mid = seq[0]
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        send(msg)
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                raise TimeoutError(method + " gave no answer in " + str(timeout) + " s")
            try:
                ln = lines.get(timeout=left)
            except queue.Empty:
                raise TimeoutError(method + " gave no answer in " + str(timeout) + " s")
            if ln is None:
                raise RuntimeError("the server closed its output (exit " + str(child.poll()) + ")")
            text = ln.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                got = json.loads(text)
            except ValueError:
                other.append(text[:200])          # anything on stdout that is not MCP breaks a page
                continue
            if got.get("id") == mid:
                if "error" in got:
                    raise RuntimeError(method + ": " + json.dumps(got["error"])[:400])
                return got.get("result") or {}
            other.append(text[:200])

    def call(tool: str, args: dict | None = None) -> dict:
        res = rpc("tools/call", {"name": tool, "arguments": args or {}})
        first = (res.get("content") or [{}])[0]
        return {"isError": bool(res.get("isError")),
                "structured": res.get("structuredContent"),
                "text": str(first.get("text", ""))[:600]}

    r: dict = {"python": sys.version.split()[0], "root": str(ROOT)}
    t0 = time.time()
    try:
        init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "live_check_stdio", "version": "1"}}, 120.0)
        r["init_seconds"] = round(time.time() - t0, 2)
        r["protocol"] = init.get("protocolVersion")
        r["serverInfo"] = init.get("serverInfo")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools: list[dict] = []
        cursor = None
        for _ in range(20):
            page = rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools += page.get("tools") or []
            cursor = page.get("nextCursor")
            if not cursor:
                break
        names = [t.get("name") for t in tools]
        marked = [t["name"] for t in tools if (t.get("annotations") or {}).get("readOnlyHint") is True]
        unmarked_write = [t["name"] for t in tools if (t.get("annotations") or {}).get("readOnlyHint") is False]
        r["tools"] = len(tools)
        r["read_only_marked"] = len(marked)
        r["write_marked"] = len(unmarked_write)
        r["no_mark"] = len(tools) - len(marked) - len(unmarked_write)
        r["has_export_backup"] = "export_backup" in names
        r["has_import_backup"] = "import_backup" in names
        r["export_backup_annotations"] = next((t.get("annotations") for t in tools
                                               if t.get("name") == "export_backup"), None)
        r["sample_read_only"] = sorted(marked)[:8]
        r["safety_status"] = call("safety_status")
        r["get_change_log"] = call("get_change_log", {"limit": 3})
    except Exception as e:  # noqa: BLE001 - the report is the point
        r["error"] = type(e).__name__ + ": " + str(e)[:600]
    finally:
        try:
            child.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            child.wait(timeout=10)
        except Exception:  # noqa: BLE001
            child.kill()                          # only the child this script started
        r["exit"] = child.poll()
        r["stdout_not_mcp"] = other[:5]
        r["stderr_tail"] = err[-6:]

    ok = ("error" not in r and r.get("tools", 0) > 100 and r.get("has_export_backup")
          and r.get("has_import_backup") and not r.get("stdout_not_mcp")
          and not r["safety_status"]["isError"])
    r["ok"] = bool(ok)
    out = json.dumps(r, indent=1, default=str)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(out)
    print(out[:6000])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
