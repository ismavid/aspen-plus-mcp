"""Pass the open simulation between Aspen and a client as text: export_backup / import_backup.

A client that cannot read this PC's disk (a page shown beside Aspen, a remote
chat) needs the simulation itself, not a path. These two tools carry a full
.bkp backup inside tool calls:

* ``export_backup`` saves the working copy as .bkp (the same step ``get_layout``
  uses), gzips the file and returns it as base64, split into parts so no single
  answer is too large. The first call returns part 0 and a token; the client
  asks for the other parts with that token.
* ``import_backup`` receives a backup the same way, part by part, writes it into
  the working-copy folder and opens it through the normal ``open_file`` path, so
  it is a working copy with its own change log.

The packing functions are pure and tested offline; only ``tool_*`` touch COM.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

MIN_PART_CHARS = 20_000
MAX_PART_CHARS = 900_000
DEFAULT_PART_CHARS = 400_000
MAX_FILE_BYTES = 200 * 1024 * 1024      # a .bkp past this is not something to pass through tool calls
MAX_PARTS = 4000
KEEP_EXPORTS = 2                        # packed files kept in memory for follow-up parts
IMPORT_TTL_S = 600                      # an unfinished import is dropped after this long
_ALLOWED_EXT = (".bkp", ".apw", ".apwz")

_exports: dict[str, dict[str, Any]] = {}
_imports: dict[str, dict[str, Any]] = {}


class TransferError(ValueError):
    pass


# ── pure packing ─────────────────────────────────────────────────────────
def pack(raw: bytes) -> str:
    """gzip + base64 (ASCII) of *raw*. mtime=0 keeps the result reproducible."""
    return base64.b64encode(gzip.compress(raw, compresslevel=6, mtime=0)).decode("ascii")


def unpack(data: str) -> bytes:
    """Inverse of pack(). Plain (not gzipped) base64 is accepted too."""
    try:
        blob = base64.b64decode(data, validate=True)
    except Exception as exc:
        raise TransferError("the data is not valid base64") from exc
    if blob[:2] == b"\x1f\x8b":
        try:
            # Read in bounded steps so a small gzip cannot expand without limit.
            out = bytearray()
            with gzip.GzipFile(fileobj=io.BytesIO(blob)) as f:
                while True:
                    piece = f.read(1 << 20)
                    if not piece:
                        break
                    out += piece
                    if len(out) > MAX_FILE_BYTES:
                        raise TransferError("the file is larger than %d MB" % (MAX_FILE_BYTES >> 20))
            return bytes(out)
        except TransferError:
            raise
        except Exception as exc:
            raise TransferError("the data is not a valid gzip stream") from exc
    if len(blob) > MAX_FILE_BYTES:
        raise TransferError("the file is larger than %d MB" % (MAX_FILE_BYTES >> 20))
    return blob


def part_size(chunk_chars: int | None) -> int:
    n = DEFAULT_PART_CHARS if not chunk_chars else int(chunk_chars)
    return max(MIN_PART_CHARS, min(MAX_PART_CHARS, n))


def split(data: str, size: int) -> list[str]:
    return [data[i:i + size] for i in range(0, len(data), size)] or [""]


def safe_name(name: str | None) -> str:
    """A bare file name with an Aspen extension, safe to create in the work folder."""
    base = re.split(r"[\\/]", name or "")[-1].strip()
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"[^A-Za-z0-9._ -]", "_", stem).strip(" .")[:80] or "imported"
    if stem.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)[1-9]", stem):
        stem = "_" + stem
    return stem + (ext.lower() if ext.lower() in _ALLOWED_EXT else ".bkp")


def new_export(name: str, raw: bytes, chunk_chars: int | None = None, path: str | None = None) -> dict[str, Any]:
    """Pack *raw*, remember it under a fresh token and return part 0."""
    if len(raw) > MAX_FILE_BYTES:
        raise TransferError("the file is larger than %d MB" % (MAX_FILE_BYTES >> 20))
    parts = split(pack(raw), part_size(chunk_chars))
    token = secrets.token_hex(8)
    _exports[token] = {"name": name, "path": path, "parts": parts, "bytes": len(raw),
                       "sha256": hashlib.sha256(raw).hexdigest(), "at": time.time()}
    for old in sorted(_exports, key=lambda t: _exports[t]["at"])[:-KEEP_EXPORTS]:
        del _exports[old]
    return export_part(token, 0)


def export_part(token: str, chunk: int) -> dict[str, Any]:
    e = _exports.get(token)
    if e is None:
        raise TransferError("unknown or expired token; call export_backup() again without a token")
    if not 0 <= chunk < len(e["parts"]):
        raise TransferError("part %d does not exist; this file has %d part(s)" % (chunk, len(e["parts"])))
    return {"name": e["name"], "path": e["path"], "token": token, "chunk": chunk, "chunks": len(e["parts"]),
            "bytes": e["bytes"], "sha256": e["sha256"], "encoding": "gzip+base64", "data": e["parts"][chunk]}


def receive_part(name: str, data: str, chunk: int, chunks: int, token: str | None) -> tuple[str, bytes] | None:
    """Store one part. Returns (safe name, file bytes) when the last part arrived, else None."""
    if not isinstance(data, str) or not data:
        raise TransferError("data is empty")
    if not 1 <= int(chunks) <= MAX_PARTS or not 0 <= int(chunk) < int(chunks):
        raise TransferError("chunk must be between 0 and chunks-1, with at most %d parts" % MAX_PARTS)
    now = time.time()
    for t in [t for t, v in _imports.items() if now - v["at"] > IMPORT_TTL_S]:
        del _imports[t]
    if chunks == 1:
        return safe_name(name), unpack(data)
    if not token:
        raise TransferError("a file sent in several parts needs the same token on every part")
    key = str(token)[:64]
    cur = _imports.setdefault(key, {"chunks": int(chunks), "parts": {}, "at": now, "name": name})
    if cur["chunks"] != int(chunks):
        del _imports[key]
        raise TransferError("the number of parts changed during the transfer; start again")
    cur["parts"][int(chunk)] = data
    cur["at"] = now
    if sum(len(p) for p in cur["parts"].values()) > MAX_FILE_BYTES * 2:
        del _imports[key]
        raise TransferError("the file is larger than %d MB" % (MAX_FILE_BYTES >> 20))
    if len(cur["parts"]) < cur["chunks"]:
        return None
    del _imports[key]
    return safe_name(name), unpack("".join(cur["parts"][i] for i in range(int(chunks))))


def import_dir() -> Path:
    """Folder for received files: ASPEN_MCP_WORKDIR when set, else ~/aspen_mcp_work/imports."""
    from .. import safety
    env = os.environ.get("ASPEN_MCP_WORKDIR")
    d = (Path(env) if env else Path.home() / safety.WORK_DIR_NAME) / "imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_import(name: str, raw: bytes, stamp: str | None = None) -> str:
    stem, ext = os.path.splitext(safe_name(name))
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    path = import_dir() / f"{stem}__in_{stamp}{ext}"
    n = 1
    while path.exists():
        n += 1
        path = import_dir() / f"{stem}__in_{stamp}_{n}{ext}"
    path.write_bytes(raw)
    return str(path)


# ── COM tools ────────────────────────────────────────────────────────────
def tool_export_backup(chunk: int = 0, token: str | None = None, chunk_chars: int | None = None) -> dict | str:
    """Return the open simulation as a gzip+base64 .bkp, in parts."""
    from .. import safety
    from .layout import _save_working_bkp
    try:
        if token:
            return export_part(str(token), int(chunk))
        if chunk:
            return "Error: part %d needs the token that part 0 returned." % chunk
        st = safety.state
        note = None
        if st.attached:
            # The user's own GUI document: never SaveAs it. Only a file already on disk can be sent.
            if not (st.working and st.working.lower().endswith(".bkp") and os.path.isfile(st.working)):
                return ("Error: this is your own document open in the Aspen GUI. It can only be sent from a .bkp "
                        "on disk: save it as .bkp in Aspen, or open_file it to work on a copy.")
            path = st.working
            note = "Read from the file on disk (state of its last save in Aspen)."
        else:
            path = _save_working_bkp()
        with open(path, "rb") as f:
            raw = f.read()
        out = new_export(os.path.basename(path), raw, chunk_chars, path)
        if note:
            out["note"] = note
        return out
    except Exception as exc:
        return "Error: " + str(exc)


def tool_import_backup(name: str, data: str, chunk: int = 0, chunks: int = 1, token: str | None = None) -> str:
    """Receive a .bkp in parts, save it in the work folder and open a working copy of it."""
    from .. import safety, snapshot
    from .simulation import tool_open_file
    try:
        done = receive_part(name, data, int(chunk), int(chunks), token)
    except Exception as exc:
        return "Error: " + str(exc)
    if done is None:
        return "Received part %d of %d." % (int(chunk) + 1, int(chunks))
    fname, raw = done
    args = {"name": fname, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    try:
        path = write_import(fname, raw)
    except Exception as exc:
        return "Error: could not write the file: " + str(exc)
    result = tool_open_file(path)
    snapshot.invalidate()
    # Logged here, not through the write-tool wrapper, so the log holds the size and hash, never the data.
    safety.state.log("import_backup", args, result,
                     error=result if str(result).startswith(("Error", "COM Error")) else None)
    if str(result).startswith(("Error", "COM Error")):
        return result if str(result).startswith("Error") else "Error: " + str(result)
    return "Received %s (%d bytes) as %s\n%s" % (fname, len(raw), path, result)
