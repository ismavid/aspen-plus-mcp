"""Results snapshot: all simulation results from one Aspen export.

Reading results node by node over COM costs about 1.3 s per stream and
4.4 s per block on the lab PC (V15, 15-block flowsheet). Aspen's documented
IHapp.Export(HAPEXP_SUMXML, path) writes every stream and block result, with
units, in about 1.7 s. This module runs that export once, parses the file
locally and keeps the result until something may have changed it.

Cache rules
  - key: a generation counter; ``invalidate()`` bumps it. The server calls it
    after every write tool (safety.WRITE_TOOLS: edits, run, reinit, open,
    close, save, ...).
  - documents attached from the GUI are never cached: the user can change
    them in the Aspen window at any time.
  - ``ASPEN_MCP_SNAPSHOT=0`` turns the snapshot off (tools fall back to the
    node-by-node COM reads).

``memo(name, fn)`` caches other derived facts (block ports) on the same key.
"""

from __future__ import annotations

import os
import tempfile
import threading
import xml.etree.ElementTree as ET
from typing import Any, Callable

HAPEXP_SUMXML = 12  # HAPEXPType enum value, read from happ.tlb on V15

_lock = threading.Lock()
_gen = 0
_memo: dict[str, tuple[int, Any]] = {}
last_error: str | None = None  # why the last export failed, for tool messages


def enabled() -> bool:
    return os.environ.get("ASPEN_MCP_SNAPSHOT", "1") != "0"


def invalidate() -> None:
    """Forget the snapshot and every memoized fact."""
    global _gen
    with _lock:
        _gen += 1
        _memo.clear()


def _cacheable() -> bool:
    from .com_bridge import aspen
    return not getattr(aspen, "_attached", False)


def memo(name: str, fn: Callable[[], Any]) -> Any:
    """Return fn() cached under *name* until the next invalidate()."""
    if not _cacheable():
        return fn()
    with _lock:
        hit = _memo.get(name)
        gen = _gen
    if hit is not None and hit[0] == gen:
        return hit[1]
    value = fn()
    with _lock:
        if gen == _gen:
            _memo[name] = (gen, value)
    return value


# ── parsing ──────────────────────────────────────────────────────────────

def _num(text: str | None) -> Any:
    if text is None or text == "":
        return None
    try:
        f = float(text)
    except ValueError:
        return text
    return int(f) if f.is_integer() and "." not in text and "E" not in text.upper() else f


def parse_field(el: ET.Element) -> dict[str, Any]:
    """One result field -> {"v": value, "u": unit}.

    A field indexed by one dimension (components, stages...) becomes a dict
    {item: value}; several dimensions give {"index", "items", "values"}.
    """
    indexes = [c for c in el if c.tag != "Value" and c.get("items") is not None]
    # A substream index with only MIXED (the usual case) adds nothing: drop it,
    # so TEMP_OUT is a number and MOLEFRAC a {component: value} dict.
    indexes = [c for c in indexes if c.get("items") != "MIXED"] if indexes else indexes
    text = el.findtext("Value")
    out: dict[str, Any] = {}
    if el.get("unit"):
        out["u"] = el.get("unit")
    if not indexes:
        out["v"] = _num(text)
        return out
    values = [_num(x) for x in text.split(",")] if text else []
    items = [c.get("items", "").split(",") for c in indexes]
    if len(indexes) == 1 and len(items[0]) == len(values):
        out["v"] = dict(zip(items[0], values))
    else:
        out["v"] = {"index": [c.tag for c in indexes], "items": items, "values": values}
    return out


def parse(xml_text: str) -> dict[str, Any]:
    """Parse a SUMXML export into streams, blocks, other objects and run status."""
    root = ET.fromstring(xml_text)
    snap: dict[str, Any] = {"streams": {}, "blocks": {}, "objects": {}, "run_status": {}}
    for el in root:
        tag, name = el.tag, el.get("name", "")
        fields = {c.tag: parse_field(c) for c in el}
        if tag == "StreamMaterial" or tag.startswith("Stream") and tag != "Stream-price":
            snap["streams"][name] = {"class": tag, "fields": fields}
        elif tag.startswith("Block"):
            snap["blocks"][name] = {"type": tag[5:].upper(), "fields": fields}
        elif tag == "Run-status":
            snap["run_status"].update(fields)
        else:
            snap["objects"].setdefault(tag, {})[name] = fields
    return snap


def _read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig", errors="replace")


# ── export ───────────────────────────────────────────────────────────────

def _export() -> dict[str, Any]:
    from .com_bridge import aspen
    path = os.path.join(tempfile.gettempdir(), f"aspen_mcp_snapshot_{os.getpid()}.xml")
    if os.path.exists(path):
        os.remove(path)

    def export():
        if aspen._app.Engine.IsRunning:
            raise RuntimeError("engine is running; results are not final")
        aspen._app.Export(HAPEXP_SUMXML, path)
    aspen.call(export)
    try:
        return parse(_read_text(path))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def get() -> dict[str, Any] | None:
    """The current results snapshot, or None when it is off or unavailable."""
    global last_error
    if not enabled():
        last_error = "ASPEN_MCP_SNAPSHOT=0"
        return None
    try:
        snap = memo("snapshot", _export)
        last_error = None
        return snap
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
        return None


# ── helpers for tools ────────────────────────────────────────────────────

def scalars(fields: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Split fields into ({name: scalar value}, {name: unit}); indexed fields skipped."""
    values, units = {}, {}
    for k, f in fields.items():
        v = f.get("v")
        if isinstance(v, dict):
            continue
        values[k] = v
        if f.get("u"):
            units[k] = f["u"]
    return values, units
