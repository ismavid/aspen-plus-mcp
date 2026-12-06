"""Property analysis (Properties > Analysis): binary Txy/Pxy and pure-component tables.

COM layout, probed on V15 (2026-11-21):

* Create: \\Data\\Properties\\Analysis.Elements.Add("NAME!BINARY") (also !PURE,
  !GENERIC, !RESIDUE). A name without "!TYPE" fails.
* BINARY Input, written in this order: ANALTYPE (TXY, PXY, GIBBS-ENERGY, ...),
  COMP1, COMP2, CVARNAME (MOLEFRAC/MASSFRAC), CCOMP, VARVALUE=RANGE,
  OPT_CPTINCR=POINT, CLOWER, CUPPER, CNPOINT, then the fixed variable:
  PVARVALUE=LIST + PUNITLABEL + PLIST\\#i rows (Txy), or TVARVALUE/TUNITLABEL/
  TLIST (Pxy). Optional OPSETNAME (property method).
* PURE Input: PUREPROP (CP, CPIG, DHVL, PL, ...), COMPS\\#i, TVARVALUE=RANGE with
  TLOWER/TUPPER/TNPOINT, PVARVALUE=LIST with PLIST.
* After a run: Output\\PROP_DATA\\<PROP>\\<phase or comp>\\...\\<row>, rows "1".."n".
  Seen live with several analyses: PROP_DATA empty and the table under
  Output\\"Prop Data"; the reader tries both.
"""

from __future__ import annotations

from typing import Any

from .flowsheeting import SpecError, _child, _set, _insert_row, _remove_on_fail

FOLDER = r"\Data\Properties\Analysis"
BINARY_TYPES = ("TXY", "PXY", "GIBBS-ENERGY", "TXXY", "PXXY", "TXX")


def _clean(name: str) -> str:
    n = str(name or "").strip().upper()
    if not n or len(n) > 8 or not n.replace("-", "").replace("_", "").isalnum():
        raise SpecError("Analysis name must be 1-8 letters/digits (e.g. TXY1).")
    return n


def _values(values: Any, what: str) -> list[float]:
    if isinstance(values, (int, float)):
        values = [values]
    try:
        vals = [float(v) for v in values]
    except (TypeError, ValueError):
        raise SpecError(f"{what} must be a number or a list of numbers.")
    if not vals:
        raise SpecError(f"Give at least one {what}.")
    return vals


def plan_binary(comp1: str, comp2: str, kind: str = "TXY", pressures: Any = None,
                temperatures: Any = None, units: str | None = None, points: int = 11,
                basis: str = "MOLEFRAC", property_method: str | None = None
                ) -> dict[str, Any]:
    """Ordered writes for a binary analysis (pure; no Aspen)."""
    kind = str(kind).upper()
    if kind not in ("TXY", "PXY"):
        raise SpecError("kind must be TXY or PXY.")
    c1, c2 = str(comp1).strip().upper(), str(comp2).strip().upper()
    if not c1 or not c2 or c1 == c2:
        raise SpecError("Give two different components.")
    basis = str(basis).upper()
    if basis not in ("MOLEFRAC", "MASSFRAC"):
        raise SpecError("basis must be MOLEFRAC or MASSFRAC.")
    if not 2 <= int(points) <= 200:
        raise SpecError("points must be between 2 and 200.")
    writes: list[tuple[str, Any]] = [("ANALTYPE", kind), ("COMP1", c1), ("COMP2", c2),
                                     ("CVARNAME", basis), ("CCOMP", c1), ("VARVALUE", "RANGE"),
                                     ("OPT_CPTINCR", "POINT"), ("CLOWER", 0.0), ("CUPPER", 1.0),
                                     ("CNPOINT", int(points))]
    if kind == "TXY":
        fixed = _values(pressures if pressures is not None else 1.0, "pressure")
        writes += [("PVARVALUE", "LIST"), ("PUNITLABEL", units or "atm")]
        rows = ("PLIST", fixed)
    else:
        if temperatures is None:
            raise SpecError("A Pxy analysis needs temperatures.")
        fixed = _values(temperatures, "temperature")
        writes += [("TVARVALUE", "LIST"), ("TUNITLABEL", units or "C")]
        rows = ("TLIST", fixed)
    if property_method:
        writes.append(("OPSETNAME", str(property_method).upper()))
    return {"type": "BINARY", "writes": writes, "rows": [rows]}


def plan_pure(prop: str, components: list[str], t_lower: float, t_upper: float,
              points: int = 11, t_units: str | None = None, pressure: float = 1.0,
              p_units: str | None = None, property_method: str | None = None) -> dict[str, Any]:
    comps = [str(c).strip().upper() for c in (components or []) if str(c).strip()]
    if not comps:
        raise SpecError("Give at least one component.")
    if float(t_lower) >= float(t_upper):
        raise SpecError("t_lower must be below t_upper.")
    # PURE uses VARVALUE for the temperature selector (TVARVALUE exists only in BINARY).
    # Bound names are given as alternatives; the first one Aspen has is written.
    writes: list[tuple[Any, Any]] = [("PUREPROP", str(prop).strip().upper()),
                                     (("TVARNAME",), "TEMP"), ("VARVALUE", "RANGE"),
                                     (("TLOWER", "LOWER"), float(t_lower)),
                                     (("TUPPER", "UPPER"), float(t_upper)),
                                     (("OPT_TPTINCR", "OPT_PTINCR", "OPT_CPTINCR"), "POINT"),
                                     (("TNPOINT", "NPOINT"), int(points))]
    if t_units:
        writes.append((("TUNITLABEL", "UNITLABEL"), t_units))
    writes += [("PVARVALUE", "LIST"), ("PUNITLABEL", p_units or "atm")]
    if property_method:
        writes.append(("OPSETNAME", str(property_method).upper()))
    return {"type": "PURE", "writes": writes, "rows": [("COMPS", comps), ("PLIST", [float(pressure)])]}


# ── results ──────────────────────────────────────────────────────────────
def _row_key(name: str) -> int | None:
    try:
        return int(str(name))
    except ValueError:
        return None


def _kids(n: Any) -> list:
    """Children of a COM node by position; falls back to the row label when
    Elements(i) gives nothing (seen on V15 Output folders such as "Prop Data")."""
    out = []
    try:
        els = n.Elements
    except Exception:
        return out
    try:
        count = int(els.Count)
    except Exception:
        count = None
    for i in range(count if count is not None else 10000):
        c = None
        try:
            c = els(i)
        except Exception:
            if count is None:
                break
        if c is None:
            try:
                c = els(els.Label(0, i))
            except Exception:
                c = None
        if c is None:
            if count is None:
                break
            continue
        out.append(c)
    return out


RESULT_NODES = ("PROP_DATA", "Prop Data")


def find_results(output: Any) -> tuple[Any, dict[str, list]]:
    """First Output child among RESULT_NODES whose table has rows: (node, table)."""
    for name in RESULT_NODES:
        try:
            node = output.Elements(name)
        except Exception:
            node = None
        if node is None:
            continue
        table = flatten_table(node)
        if table:
            return node, table
    return None, {}


def flatten_table(prop_data: Any) -> dict[str, list]:
    """PROP_DATA subtree -> {"TEMP TOTAL": [...], "KVL TOTAL TOLUENE": [...], ...}.

    A node whose children are all numbered rows is a column; its path is the name.
    """
    cols: dict[str, dict[int, Any]] = {}

    kids = _kids

    def walk(n, path):
        ch = kids(n)
        if not ch:
            return
        if all(_row_key(c.Name) is not None for c in ch) and not any(kids(c) for c in ch[:2]):
            cols[" ".join(path)] = {_row_key(c.Name): c.Value for c in ch}
            return
        for c in ch:
            walk(c, path + [c.Name])

    for c in kids(prop_data):
        walk(c, [c.Name])
    rows = sorted({r for col in cols.values() for r in col})
    return {name: [col.get(r) for r in rows] for name, col in cols.items()}


def add_vapor_fractions(table: dict[str, list], comps: list[str]) -> None:
    """Binary y from K*x. comps[0] is the composition variable (CCOMP); x2 = 1 - x1.

    Aspen's MOLEFRAC(P,C,N) LIQUID columns are mostly empty, so x comes from the
    MOLEFRAC(C,N) column of the first component.
    """
    if not comps:
        return
    c1 = comps[0]
    x1 = table.get(f"MOLEFRAC(C,N) {c1}") or next(
        (v for n, v in table.items() if n.startswith("MOLEFRAC(C") and n.endswith(" " + c1)), None)
    if not x1:
        return
    xs = {c1: x1}
    if len(comps) > 1:
        xs[comps[1]] = [None if a is None else 1.0 - a for a in x1]
    for comp, x in xs.items():
        k = next((v for n, v in table.items() if n.startswith("KVL") and n.endswith(" " + comp)), None)
        if k:
            table[f"y {comp} (K*x)"] = [None if a is None or b is None else a * b for a, b in zip(k, x)]


# ── COM tools ────────────────────────────────────────────────────────────
def _create(name: str, plan: dict[str, Any]) -> str:
    from ..com_bridge import aspen

    def impl():
        root = aspen._app.RootModel("")
        folder = root.FindNode(FOLDER)
        if folder is None:
            raise SpecError("This simulation has no Properties\\Analysis folder.")
        if _child(folder, name) is not None:
            raise SpecError(f"Analysis '{name}' already exists.")
        folder.Elements.Add(f"{name}!{plan['type']}")
        inp = _child(_child(folder, name), "Input")
        if inp is None:
            raise SpecError(f"Aspen did not create analysis '{name}'.")
        try:
            for node, value in plan["writes"]:
                if isinstance(node, tuple):          # alternatives: first that exists
                    hit = next((n for n in node if _child(inp, n) is not None), None)
                    if hit is None:
                        if len(node) == 1:
                            continue                 # optional node
                        raise SpecError(f"Aspen has none of the input nodes {', '.join(node)}")
                    node = hit
                _set(inp, [node], value)
            for vector, values in plan["rows"]:
                for v in values:
                    i = _insert_row(inp, vector)
                    _set(inp, [vector, i], v)
        except Exception:
            _remove_on_fail(folder, name)
            raise
        return f"{plan['type'].title()} analysis '{name}' created. Run the simulation, then get_property_analysis('{name}')."
    return aspen.call(impl)


def tool_add_binary_analysis(name: str, comp1: str, comp2: str, kind: str = "TXY",
                             pressures: Any = None, temperatures: Any = None,
                             units: str | None = None, points: int = 11,
                             basis: str = "MOLEFRAC", property_method: str | None = None) -> str:
    try:
        return _create(_clean(name), plan_binary(comp1, comp2, kind, pressures, temperatures,
                                                 units, points, basis, property_method))
    except Exception as exc:
        return f"Error: {exc}"


def tool_add_pure_analysis(name: str, prop: str, components: list[str], t_lower: float,
                           t_upper: float, points: int = 11, t_units: str | None = None,
                           pressure: float = 1.0, p_units: str | None = None,
                           property_method: str | None = None) -> str:
    try:
        return _create(_clean(name), plan_pure(prop, components, t_lower, t_upper, points,
                                               t_units, pressure, p_units, property_method))
    except Exception as exc:
        return f"Error: {exc}"


def tool_get_property_analysis(name: str) -> dict:
    from ..com_bridge import aspen
    from .units import node_unit

    def impl():
        root = aspen._app.RootModel("")
        obj = root.FindNode(rf"{FOLDER}\{name.upper()}")
        if obj is None:
            return {"error": f"No analysis '{name}'."}
        inp = _child(obj, "Input")
        info = {}
        for k in ("ANALTYPE", "COMP1", "COMP2", "PUREPROP", "OPSETNAME"):
            n = _child(inp, k) if inp is not None else None
            if n is not None and n.Value is not None:
                info[k] = n.Value
        out = _child(obj, "Output")
        pd, table = find_results(out) if out is not None else (None, {})
        if pd is None:
            return {**info, "error": "No results for this analysis. Run the simulation first; "
                                     "if it ran, check get_run_messages."}
        comps = [info[k] for k in ("COMP1", "COMP2") if k in info]
        add_vapor_fractions(table, comps)
        units = {}
        for col in list(table)[:40]:
            try:
                node = pd.FindNode(col.split(" (")[0].replace(" ", "\\") + "\\1")
                u = node_unit(node) if node is not None else None
                if u:
                    units[col] = u
            except Exception:
                pass
        return {**info, "rows": len(next(iter(table.values()), [])), "columns": table, "units": units}
    try:
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}
