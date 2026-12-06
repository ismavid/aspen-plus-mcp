"""Tidy flowsheet layout: place blocks left to right and re-draw streams orthogonally.

Modelled on the Flowsheet Viewer's "Tidy layout" (an ELK layered graph,
direction RIGHT, orthogonal edges, depth-first cycle breaking, feeds as short
stubs out of the block's port instead of nodes, separate pieces of the
flowsheet kept apart). ELK is JavaScript, so this module implements the same
layered steps in plain Python:

1. recycle streams are found by depth-first walks from the feed blocks (a few
   fixed edge orders; the most compact result wins) and
   treated as backward edges (drawn in a lane under the process);
2. each block gets a column = longest path from a feed block;
3. blocks in a column are ordered by the barycenter of their neighbours
   (a few down/up sweeps), starting from name order, so the result depends
   only on the topology and tidying twice changes nothing;
4. columns and rows get even spacing, each column centred on the main line;
   unconnected pieces are stacked below each other.

Streams are re-drawn from the block ports Aspen already stored in the drawing
(the "t" route point), shifted with their block, so every stream still meets
the icon's real nozzle.

Drawing format (V15, see layout.py): a stream between two blocks has a junction
point "At" and two half-routes from it, "ROUTE 0 0" to the source port and
"ROUTE 1 0" to the destination port. A feed keeps only ROUTE 1 0 (free end at
"At"), a product only ROUTE 0 0.

Units: Aspen flowsheet drawing units (x to the right, y up).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .layout import Layout, LayoutError, _fmt, parse_layout

SIDE_DIR = {"l": (-1.0, 0.0), "r": (1.0, 0.0), "u": (0.0, 1.0), "d": (0.0, -1.0)}
STUB = 0.2              # straight run out of a port before the first bend (as Aspen draws it)
TERMINAL_LEN = 0.8      # length of a feed / product stub (SUPUESTO, calibrate on V15)
LANE_GAP = 0.6          # first recycle lane below the lowest block
LANE_STEP = 0.3         # between recycle lanes
PIECE_GAP = 1.5         # between unconnected pieces of the flowsheet
DEFAULT_EXTENT = 0.4    # reach of a block with no drawn ports (SUPUESTO)
_ROUTE_RE = re.compile(r"^ROUTE (\d+) (\d+)\s*$")


# ── graph layout ─────────────────────────────────────────────────────────
@dataclass
class Plan:
    positions: dict[str, tuple[float, float]]
    columns: dict[str, int]
    recycles: list[str]           # stream ids drawn as backward edges
    piece: dict[str, int]         # block -> index of its connected piece


def plan_layout(blocks: dict[str, tuple[float, float]],
                edges: list[tuple[str, str, str]],
                gap_x: float = 1.4, gap_y: float = 0.8,
                extents: dict[str, tuple[float, float, float, float]] | None = None,
                feeds: set[str] | None = None,
                origin: tuple[float, float] | None = None) -> Plan:
    """Layered left-to-right placement.

    blocks: {id: current (x, y)}; only the top-left corner is used (to keep the drawing in place).
    edges: [(stream, source block, destination block)] between blocks.
    gap_x / gap_y: free space between columns / between blocks in a column.
    extents: {id: (left, right, down, up)} reach of each block from its centre
      (from its port points; default DEFAULT_EXTENT on every side).
    feeds: blocks that take a feed from outside; the walk that finds recycles starts there.
    origin: (left x, top y) of the drawn blocks; default = current top-left corner.
    """
    ext = {b: (extents or {}).get(b) or (DEFAULT_EXTENT,) * 4 for b in blocks}
    if not blocks:
        return Plan({}, {}, [], {})
    ids = sorted(blocks, key=lambda b: (blocks[b][0], -blocks[b][1], b))
    rank0 = {b: i for i, b in enumerate(ids)}
    edges = [(s, a, b) for s, a, b in edges if a in blocks and b in blocks and a != b]
    # 1. cycle breaking. Depth-first walks from the feed blocks, tried with a few
    # fixed edge orders, with and without first marking streams that run back
    # towards the feeds; keep the most compact result (total columns spanned by
    # all streams + number of recycles), then the one with fewer recycles. Nothing here depends on current positions, so tidying an
    # already tidy drawing gives the same columns.
    feeds = feeds or set()
    names = sorted(blocks)
    dist = _feed_distance(names, edges, feeds)
    orders = [lambda e: (e[1], e[0]),                       # by name
              lambda e: (dist[e[1]], e[1], e[0]),           # nearest to the feeds first
              lambda e: (-dist[e[1]], e[1], e[0]),          # farthest first (longest main line)
              lambda e: (tuple(-ord(c) for c in e[1]), e[0])]
    best = None
    runs = [(key, rev, pre) for pre in (False, True) for rev in (False, True) for key in orders]
    for k, (key, rev, pre_on) in enumerate(runs):
        # pre_on: streams that run back towards the feeds are recycles first,
        # then the walk breaks whatever loops remain
        pre = {s_ for s_, a_, b_ in edges if dist[b_] < dist[a_]} if pre_on else set()
        rec = pre | _dfs_recycles(names, [e for e in edges if e[0] not in pre], feeds, dist, key, rev)
        fwd = [(s_, a_, b_) for s_, a_, b_ in edges if s_ not in rec]
        col = _columns(names, fwd)
        span = sum(abs(col[b_] - col[a_]) for _, a_, b_ in edges)
        # a recycle must run back towards the feeds (a reactor is never drawn
        # before the heater that feeds it); then the most compact drawing wins
        forward_rec = sum(1 for s_, a_, b_ in edges if s_ in rec and dist[b_] > dist[a_])
        score = (forward_rec, span + len(rec), len(rec), k)
        if best is None or score < best[0]:
            best = (score, rec, fwd, col)
    _, recycles, fwd, col = best

    # connected pieces (all edges)
    par = {b: b for b in ids}

    def find(x: str) -> str:
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x
    for _, a, b in edges:
        par[find(a)] = find(b)
    pieces: dict[str, list[str]] = {}
    for b in ids:
        pieces.setdefault(find(b), []).append(b)
    piece_list = sorted(pieces.values(), key=lambda p: (-len(p), min(p)))   # biggest piece on top

    preds: dict[str, list[str]] = {b: [] for b in ids}
    succs: dict[str, list[str]] = {b: [] for b in ids}
    for _, a, b in fwd:
        preds[b].append(a)
        succs[a].append(b)

    # 3. ordering inside columns, per piece
    left = origin[0] if origin else min(blocks[b][0] - ext[b][0] for b in blocks)
    top = origin[1] if origin else max(blocks[b][1] + ext[b][3] for b in blocks)
    positions: dict[str, tuple[float, float]] = {}
    piece_of = {b: k for k, p in enumerate(piece_list) for b in p}
    y_cursor = top
    for piece in piece_list:
        ncol = max(col[b] for b in piece) + 1
        layers: list[list[str]] = [[] for _ in range(ncol)]
        for b in sorted(piece):                    # from topology only: same input, same drawing
            layers[col[b]].append(b)
        for _ in range(4):
            for i in range(1, ncol):
                _bary(layers[i], layers[i - 1], preds)
            for i in range(ncol - 2, -1, -1):
                _bary(layers[i], layers[i + 1], succs)
        # column x: widest reach of the previous column + gap + widest reach of this one
        xs, x = [], left + max(ext[b][0] for b in layers[0])
        for i, L in enumerate(layers):
            if i:
                x += max(ext[b][1] for b in layers[i - 1]) + gap_x + max(ext[b][0] for b in L)
            xs.append(x)
        # rows: stack each column, then centre it so the column's middle block
        # (or the middle of the first and last) sits on the piece's main line y = 0
        rel: dict[str, float] = {}
        for L in layers:
            y, ys = 0.0, []
            for j, b in enumerate(L):
                if j:
                    y -= ext[L[j - 1]][2] + gap_y + ext[b][3]
                ys.append(y)
            shift = -(ys[0] + ys[-1]) / 2
            for b, yy in zip(L, ys):
                rel[b] = yy + shift
        top = max(rel[b] + ext[b][3] for b in piece)
        bot = min(rel[b] - ext[b][2] for b in piece)
        for i, L in enumerate(layers):
            for b in L:
                positions[b] = (round(xs[i], 6), round(y_cursor - top + rel[b], 6))
        y_cursor -= (top - bot) + PIECE_GAP
    return Plan(positions, col, sorted(recycles), piece_of)


def _feed_distance(names, edges, feeds):
    """Steps from the nearest block where the process starts."""
    nxt: dict[str, list[str]] = {b: [] for b in names}
    indeg = {b: 0 for b in names}
    for _, a, b in edges:
        nxt[a].append(b)
        indeg[b] += 1
    # where the process starts: fed blocks with no inlet from another block (a reactor
    # that also takes boiler feed water is not a start), else any block without one
    start = [b for b in names if b in feeds and indeg[b] == 0] \
        or [b for b in names if indeg[b] == 0] or [b for b in names if b in feeds] or names[:1]
    dist = {b: 0 for b in start}
    queue = list(start)
    while queue:
        v = queue.pop(0)
        for w in nxt[v]:
            if w not in dist:
                dist[w] = dist[v] + 1
                queue.append(w)
    far = max(dist.values(), default=0) + 1
    return {b: dist.get(b, far) for b in names}


def _dfs_recycles(names, edges, feeds, dist, key, reverse_roots=False) -> set[str]:
    out: dict[str, list[tuple[str, str]]] = {b: [] for b in names}
    indeg = {b: 0 for b in names}
    for s, a, b in edges:
        out[a].append((s, b))
        indeg[b] += 1
    for b in names:
        out[b].sort(key=key)
    roots = sorted(names, key=lambda b: (b not in feeds, indeg[b] > 0, dist[b],
                                         tuple(-ord(c) for c in b) if reverse_roots else b))
    recycles: set[str] = set()
    state: dict[str, int] = {}          # 1 on the walk's path, 2 done
    for r in roots:
        if r in state:
            continue
        stack = [(r, iter(out[r]))]
        state[r] = 1
        while stack:
            node, it = stack[-1]
            for s, w in it:
                if state.get(w) == 1:
                    recycles.add(s)
                elif w not in state:
                    state[w] = 1
                    stack.append((w, iter(out[w])))
                    break
            else:
                state[node] = 2
                stack.pop()
    return recycles


def _columns(names, fwd) -> dict[str, int]:
    """Column = longest path from a block with no forward inlet."""
    preds: dict[str, list[str]] = {b: [] for b in names}
    succs: dict[str, list[str]] = {b: [] for b in names}
    for _, a, b in fwd:
        preds[b].append(a)
        succs[a].append(b)
    col: dict[str, int] = {}
    for v in _topo(names, preds, succs, {b: i for i, b in enumerate(names)}):
        col[v] = max((col[p] + 1 for p in preds[v]), default=0)
    return col


def _topo(ids, preds, succs, rank0):
    indeg = {b: len(preds[b]) for b in ids}
    ready = sorted((b for b in ids if indeg[b] == 0), key=rank0.get)
    seen = []
    while ready:
        v = ready.pop(0)
        seen.append(v)
        for w in succs[v]:
            indeg[w] -= 1
            if indeg[w] == 0:
                ready.append(w)
                ready.sort(key=rank0.get)
    return seen + [b for b in ids if b not in seen]


def _bary(layer: list[str], fixed: list[str], nbrs: dict[str, list[str]]) -> None:
    pos = {b: i for i, b in enumerate(fixed)}
    cur = {b: i for i, b in enumerate(layer)}

    def key(b):
        ps = [pos[n] for n in nbrs[b] if n in pos]
        return (sum(ps) / len(ps) if ps else cur[b], cur[b])
    layer.sort(key=key)


# ── stream routes ────────────────────────────────────────────────────────
@dataclass
class _Slot:
    header: int                  # line of "ROUTE a b"
    points: list[int]            # lines of its route points
    ends: list[int]              # "$" lines


@dataclass
class _StreamText:
    at_line: int | None
    slots: dict[str, _Slot]      # "0 0" (to source) and "1 0" (to destination)


def _stream_texts(layout: Layout) -> dict[str, _StreamText]:
    lines = layout.lines
    start = next(i for i, ln in enumerate(lines) if ln.strip() == "PFSVData")
    out: dict[str, _StreamText] = {}
    cur: _StreamText | None = None
    in_stream = False
    slot: _Slot | None = None
    for i in range(start + 1, len(lines)):
        ln = lines[i].strip()
        if ln.startswith("$_") and ln.endswith("FILE"):
            break
        if ln in ("BLOCK", "STREAM", "LEGEND", "LAYOUT") or ln.startswith("VIEWPORT"):
            in_stream, cur, slot = ln == "STREAM", None, None
            continue
        if not in_stream:
            continue
        if ln.startswith("ID:"):
            cur = _StreamText(None, {})
            out[ln[3:].strip()] = cur
        elif cur is None:
            continue
        elif cur.at_line is None and ln.startswith("At "):
            cur.at_line = i
        elif m := _ROUTE_RE.match(ln):
            key = f"{m[1]} {m[2]}"
            slot = _Slot(i, [], []) if key in ("0 0", "1 0") else None
            if slot:
                cur.slots[key] = slot
        elif slot is not None:
            if ln.startswith("$"):
                slot.ends.append(i)
                if ln.startswith("$ $"):
                    slot = None
            else:
                slot.points.append(i)
    return out


def _parse_point(line: str):
    p = line.split()
    if len(p) < 4:
        return None
    try:
        return p[0], p[1], float(p[2]), float(p[3])
    except ValueError:
        return None


def _port(layout: Layout, slot: _Slot | None):
    """(x, y, side) of the block port that ends a half-route, if Aspen drew one."""
    if slot is None or not slot.points:
        return None
    p = _parse_point(layout.lines[slot.points[-1]])
    if not p or p[0] != "t" or p[1] not in SIDE_DIR:
        return None
    return p[2], p[3], p[1]


def _clean(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for p in pts:
        if out and abs(out[-1][0] - p[0]) < 1e-6 and abs(out[-1][1] - p[1]) < 1e-6:
            continue
        out.append(p)
    i = 1
    while i < len(out) - 1:        # drop middle points of straight runs
        a, b, c = out[i - 1], out[i], out[i + 1]
        if (abs(a[0] - b[0]) < 1e-6 and abs(b[0] - c[0]) < 1e-6) or \
           (abs(a[1] - b[1]) < 1e-6 and abs(b[1] - c[1]) < 1e-6):
            del out[i]
        else:
            i += 1
    return out


def _axis(a, b) -> str:
    return "x" if abs(a[1] - b[1]) < 1e-6 else "y"


def _route_lines(pts: list[tuple[float, float]], side: str, first: str, indent: str) -> list[str]:
    """Route text from the junction / free end (pts[0]) to the port (pts[-1])."""
    out = [f"{indent}{first} {_fmt(pts[0][0])} {_fmt(pts[0][1])} 0"]
    for i in range(1, len(pts) - 1):
        arr = _axis(pts[i - 1], pts[i])
        lea = _axis(pts[i], pts[i + 1]) if i < len(pts) - 2 else arr
        out.append(f"{indent}{arr} {lea} {_fmt(pts[i][0])} {_fmt(pts[i][1])} 0")
    out.append(f"{indent}t {side} {_fmt(pts[-1][0])} {_fmt(pts[-1][1])} 0")
    return out


def _stub(p: tuple[float, float, str], length: float) -> tuple[float, float]:
    d = SIDE_DIR[p[2]]
    return p[0] + d[0] * length, p[1] + d[1] * length


def _extents(layout, texts, connections, blocks):
    """(left, right, down, up) reach of each block: its port points, plus the
    feed / product stubs that stick out of it."""
    ext = {b: [DEFAULT_EXTENT] * 4 for b in blocks}
    for sid, c in connections.items():
        st = texts.get(sid)
        if st is None:
            continue
        for key, blk, other in (("0 0", c.get("source"), c.get("destination")),
                                ("1 0", c.get("destination"), c.get("source"))):
            if blk not in blocks:
                continue
            p = _port(layout, st.slots.get(key))
            if p is None:
                continue
            bx, by = blocks[blk]
            reach = STUB + (TERMINAL_LEN if other not in blocks else 0.0)
            d = SIDE_DIR[p[2]]
            px, py = p[0] - bx + d[0] * reach, p[1] - by + d[1] * reach
            e = ext[blk]
            e[0], e[1] = max(e[0], -px), max(e[1], px)
            e[2], e[3] = max(e[2], -py), max(e[3], py)
    return {b: tuple(e) for b, e in ext.items()}


def tidy(layout: Layout, connections: dict[str, dict[str, Any]],
         gap_x: float = 1.4, gap_y: float = 0.8) -> tuple[Layout, list[str], Plan]:
    """Return a new tidied layout, notes and the plan. *layout* is not changed."""
    # Calculators, design specs and other tools are drawn with an empty Section and
    # no position; only unit-operation blocks (Section GLOBAL or a hierarchy) are placed.
    blocks = {b.id: b.at for b in layout.blocks.values()
              if b.at and b.at_line is not None and (b.section or "").strip()}
    if not blocks:
        raise LayoutError("No blocks on the flowsheet drawing.")
    edges = [(s, c.get("source"), c.get("destination")) for s, c in sorted(connections.items())
             if c.get("source") in blocks and c.get("destination") in blocks]
    texts = _stream_texts(layout)
    ext = _extents(layout, texts, connections, blocks)
    feeds = {c.get("destination") for c in connections.values()
             if c.get("destination") in blocks and c.get("source") not in blocks}
    plan = plan_layout(blocks, edges, gap_x, gap_y, ext, feeds)
    # vertical runs in each gap between columns get their own x, ordered by height,
    # so pipes leaving one column do not overlap each other
    gap_lo: dict[tuple[int, int], float] = {}
    gap_hi: dict[tuple[int, int], float] = {}
    for b, (x, _) in plan.positions.items():
        k = (plan.piece[b], plan.columns[b])
        gap_lo[k] = max(gap_lo.get(k, -1e9), x + ext[b][1])
        gap_hi[k] = min(gap_hi.get(k, 1e9), x - ext[b][0])
    in_gap: dict[tuple[int, int], list[tuple[float, str]]] = {}
    for sid, a, b in edges:
        if sid in plan.recycles:
            continue
        k = (plan.piece[a], plan.columns[a])
        in_gap.setdefault(k, []).append((-plan.positions[a][1], sid))
    lane_x: dict[str, float] = {}
    for (pc, c), items in in_gap.items():
        lo, hi = gap_lo[(pc, c)], gap_hi.get((pc, c + 1), gap_lo[(pc, c)] + gap_x)
        items.sort()
        for j, (_, sid) in enumerate(items):
            lane_x[sid] = round(lo + (hi - lo) * (j + 1) / (len(items) + 1), 6)
    delta = {b: (plan.positions[b][0] - blocks[b][0], plan.positions[b][1] - blocks[b][1])
             for b in blocks}
    lines = list(layout.lines)
    repl: dict[int, list[str]] = {}     # line -> replacement lines ([] deletes)
    notes: list[str] = []

    for b in blocks:
        bl = layout.blocks[b]
        raw = lines[bl.at_line]
        indent = raw[: len(raw) - len(raw.lstrip())]
        x, y = plan.positions[b]
        repl[bl.at_line] = [f"{indent}At {_fmt(x)} {_fmt(y)}"]

    bottom: dict[int, float] = {}
    for b, (_, y) in plan.positions.items():
        k = plan.piece[b]
        bottom[k] = min(bottom.get(k, y), y)
    lane_no: dict[int, int] = {}

    def moved_port(slot, blk):
        p = _port(layout, slot)
        if p is None:
            return None
        dx, dy = delta[blk]
        return p[0] + dx, p[1] + dy, p[2]

    def put_route(slot: _Slot, pts, side, first):
        raw = lines[slot.header]
        indent = raw[: len(raw) - len(raw.lstrip())]
        new = _route_lines(pts, side, first, indent)
        for ln in slot.points:
            repl[ln] = []
        repl[slot.header] = [raw] + new

    def put_at(st: _StreamText, x: float, y: float):
        if st.at_line is None:
            return
        raw = lines[st.at_line]
        indent = raw[: len(raw) - len(raw.lstrip())]
        repl[st.at_line] = [f"{indent}At {_fmt(x)} {_fmt(y)}"]

    for sid, conn in sorted(connections.items()):
        src, dst = conn.get("source"), conn.get("destination")
        st = texts.get(sid)
        if st is None:
            notes.append(f"stream {sid}: not on the drawing, left as is")
            continue
        s0, s1 = st.slots.get("0 0"), st.slots.get("1 0")
        if src in blocks and dst in blocks and src != dst:
            P, Q = moved_port(s0, src), moved_port(s1, dst)
            if P is None or Q is None or s0 is None or s1 is None:
                notes.append(f"stream {sid}: Aspen stored no port point; re-route it in the GUI")
                continue
            P1, Q1 = _stub(P, STUB), _stub(Q, STUB)
            mx = lane_x.get(sid, round((P1[0] + Q1[0]) / 2, 6))
            if not P1[0] < mx < Q1[0]:
                mx = round((P1[0] + Q1[0]) / 2, 6)
            if sid in plan.recycles or Q1[0] <= P1[0] + 1e-6:
                k = plan.piece[src]
                lane = bottom[k] - LANE_GAP - lane_no.get(k, 0) * LANE_STEP
                lane_no[k] = lane_no.get(k, 0) + 1
                M = (mx, lane)
                r0 = [M, (P1[0], lane), P1, P[:2]]
                r1 = [M, (Q1[0], lane), Q1, Q[:2]]
                notes.append(f"stream {sid}: recycle, drawn under the process")
            else:
                M = (mx, P1[1])
                r0 = [M, P1, P[:2]]
                r1 = [M, (mx, Q1[1]), Q1, Q[:2]]
            put_at(st, *M)
            put_route(s0, _clean(r0), P[2], "r r")
            put_route(s1, _clean(r1), Q[2], "r r")
        elif (src in blocks) != (dst in blocks):
            blk = src if src in blocks else dst
            slot = s0 if src in blocks else s1
            P = moved_port(slot, blk)
            if P is None:
                notes.append(f"stream {sid}: Aspen stored no port point; re-route it in the GUI")
                continue
            far = _stub(P, TERMINAL_LEN)
            first = _parse_point(lines[slot.points[0]])
            put_at(st, *far)
            put_route(slot, _clean([far, _stub(P, STUB), P[:2]]), P[2],
                      f"{first[0]} {first[1]}" if first else "r r")

    new_lines: list[str] = []
    for i, ln in enumerate(lines):
        new_lines.extend(repl.get(i, [ln]))
    text = layout.newline.join(new_lines) + (layout.newline if layout.trailing_newline else "")
    out = parse_layout(text)
    _fit_size(out)
    for b in sorted(blocks):
        (x0, y0), (x1, y1) = blocks[b], plan.positions[b]
        notes.insert(0, f"{b}: ({x0:g}, {y0:g}) -> ({x1:g}, {y1:g})")
    return out, notes, plan


def _fit_size(layout: Layout, margin: float = 0.5) -> None:
    if layout.size_line is None:
        return
    pts = [b.at for b in layout.blocks.values() if b.at]
    pts += [(p.x, p.y) for s in layout.streams.values() for r in s.routes for p in r]
    if not pts:
        return
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    layout.lines[layout.size_line] = (f"SIZE {min(xs) - margin:g} {max(xs) + margin:g} "
                                      f"{min(ys) - margin:g} {max(ys) + margin:g}")


# ── COM tool ─────────────────────────────────────────────────────────────
def tool_tidy_layout(gap_x: float = 1.4, gap_y: float = 0.8, preview: bool = False) -> Any:
    """Tidy the working copy's flowsheet drawing (saves, edits the .bkp, reopens)."""
    from ..com_bridge import aspen
    from .. import safety
    from .layout import _connections, _read, _save_working_bkp, _write
    st = safety.state
    if st.attached and not preview:
        return ("Refused: this is your own document open in the Aspen GUI. Tidying needs a "
                "close and reopen; open_file the file to work on a copy instead.")
    try:
        if not (0.2 <= gap_x <= 20 and 0.2 <= gap_y <= 20):
            raise LayoutError("gap_x and gap_y must be between 0.2 and 20 drawing units.")
        conns = _connections()
        path = _save_working_bkp()
        new, notes, plan = tidy(parse_layout(_read(path)), conns, gap_x, gap_y)
    except Exception as exc:
        return "Error: " + str(exc)
    if preview:
        return {"positions": {b: list(p) for b, p in plan.positions.items()},
                "columns": plan.columns, "recycles": plan.recycles, "notes": notes,
                "units": "Aspen flowsheet drawing units (x to the right, y up)"}
    aspen.close_file()
    try:
        _write(path, new.text())
    finally:
        aspen.open_file(path)
        st.working = path
    return ("Tidied the flowsheet drawing (working copy reopened: " + path + ").\n"
            + "\n".join(notes)
            + "\nResults were reloaded from the file; run again if you need fresh results.")
