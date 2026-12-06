"""Property analysis (Properties > Analysis): binary Txy/Pxy and pure-component tables.

COM layout, probed on V15 (2026-11-21):

* Create: \\Data\\Properties\\Analysis.Elements.Add("NAME!BINARY") (also !PURE,
  !GENERIC, !RESIDUE). A name without "!TYPE" fails.
* BINARY Input, written in this order: ANALTYPE (TXY, PXY, GIBBS-ENERGY, ...),
  COMP1, COMP2, CVARNAME (MOLEFRAC/MASSFRAC), CCOMP, VARVALUE=RANGE,
  OPT_CPTINCR=POINT, CLOWER, CUPPER, CNPOINT, then the fixed variable:
  PVARVALUE=LIST + PUNITLABEL + PLIST\\#i rows (Txy), or TVARVALUE/TUNITLABEL/
  TLIST (Pxy). Optional OPSETNAME (property method).
* PURE Input: the properties are the row labels of the UNITS vector (row value =
  unit, blank for the default); PUREPROP is not used (a working GUI analysis
  leaves it empty, and setting only PUREPROP leaves the input incomplete).
  COMPS\\#i, VARVALUE=RANGE with TLOWER/TUPPER/TNPOINT, PVARVALUE=LIST with PLIST,
  and at least one <PHASE>_PHASE=YES.
* After a run: Output\\PROP_DATA\\<PROP>\\<phase or comp>\\...\\<row>, rows "1".."n".
* Live V15: an analysis with incomplete input (HAP_COMPSTATUS bit 64) stops
  every property analysis from running; PURE needs at least one <PHASE>_PHASE=YES.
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


PHASES = ("VAPOR", "LIQUID", "LIQ1", "LIQ2", "SOLID", "TOT")


def _phases(phases: Any) -> list[str]:
    if isinstance(phases, str):
        phases = [phases]
    out = []
    for ph in phases or []:
        p = str(ph).strip().upper()
        p = {"V": "VAPOR", "VAP": "VAPOR", "L": "LIQUID", "LIQ": "LIQUID", "S": "SOLID",
             "TOTAL": "TOT"}.get(p, p)
        if p not in PHASES:
            raise SpecError(f"phase must be among {', '.join(PHASES)}.")
        if p not in out:
            out.append(p)
    if not out:
        raise SpecError("Give at least one phase (e.g. LIQUID).")
    return out


def plan_pure(prop: str | list[str], components: list[str], t_lower: float, t_upper: float,
              points: int = 11, t_units: str | None = None, pressure: float = 1.0,
              p_units: str | None = None, property_method: str | None = None,
              phases: Any = ("LIQUID",)) -> dict[str, Any]:
    comps = [str(c).strip().upper() for c in (components or []) if str(c).strip()]
    if not comps:
        raise SpecError("Give at least one component.")
    phase_list = _phases(phases)
    if float(t_lower) >= float(t_upper):
        raise SpecError("t_lower must be below t_upper.")
    # PURE uses VARVALUE for the temperature selector (TVARVALUE exists only in BINARY).
    # Bound names are given as alternatives; the first one Aspen has is written.
    props = [str(p).strip().upper() for p in ([prop] if isinstance(prop, str) else prop or [])
             if str(p).strip()]
    if not props:
        raise SpecError("Give at least one property (e.g. CP, PL, RHO).")
    writes: list[tuple[Any, Any]] = [(("TVARNAME",), "TEMP"), ("VARVALUE", "RANGE"),
                                     (("TLOWER", "LOWER"), float(t_lower)),
                                     (("TUPPER", "UPPER"), float(t_upper)),
                                     (("OPT_TPTINCR", "OPT_PTINCR", "OPT_CPTINCR"), "POINT"),
                                     (("TNPOINT", "NPOINT"), int(points))]
    if t_units:
        writes.append((("TUNITLABEL", "UNITLABEL"), t_units))
    writes += [("PVARVALUE", "LIST"), ("PUNITLABEL", p_units or "atm")]
    # Live V15: with every <PHASE>_PHASE flag at NO the analysis is input-incomplete,
    # and an incomplete analysis stops all property analyses from running.
    writes += [(f"{p}_PHASE", "YES") for p in phase_list]
    if property_method:
        writes.append(("OPSETNAME", str(property_method).upper()))
    return {"type": "PURE", "writes": writes,
            "rows": [("COMPS", comps), ("PLIST", [float(pressure)])],
            "labelled_rows": [("UNITS", props)]}


# ── results ──────────────────────────────────────────────────────────────
def _row_key(name: str) -> int | None:
    try:
        return int(str(name))
    except ValueError:
        return None


def _kids(n: Any) -> list:
    """Children of a COM node by position, falling back to the row label when
    Elements(i) gives nothing."""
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


HAP_COMPSTATUS = 12                         # HAPAttributeNumber (happ.tlb, V15)
HAP_RESULTS_SUCCESS, HAP_INPUT_INCOMPLETE, HAP_INPUT_COMPLETE = 1, 64, 128


def input_state(obj: Any) -> str | None:
    """'incomplete', 'complete' or None (status unreadable) from HAP_COMPSTATUS."""
    try:
        st = int(obj.AttributeValue(HAP_COMPSTATUS))
    except Exception:
        return None
    if st & HAP_INPUT_INCOMPLETE:
        return "incomplete"
    return "complete" if st & HAP_INPUT_COMPLETE else None


def _no_results_reason(folder: Any, obj: Any) -> str:
    if input_state(obj) == "incomplete":
        return "Aspen marks this analysis input incomplete, so it does not run."
    blocking = [c.Name for c in _kids(folder) if input_state(c) == "incomplete"]
    if blocking:
        return ("No results: analysis input is incomplete for " + ", ".join(blocking)
                + ", and that stops every property analysis from running. Complete or delete it, then run.")
    return "No results yet. Run the simulation first; if it ran, check the run messages."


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
            for vector, labels in plan.get("labelled_rows", []):
                for label in labels:               # value left blank = default unit
                    _insert_row(inp, vector, label)
            if input_state(_child(folder, name)) == "incomplete":
                raise SpecError("Aspen marks the analysis input incomplete, so it was removed "
                                "(an incomplete analysis stops every property analysis from running).")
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


def tool_add_pure_analysis(name: str, prop: str | list[str], components: list[str], t_lower: float,
                           t_upper: float, points: int = 11, t_units: str | None = None,
                           pressure: float = 1.0, p_units: str | None = None,
                           property_method: str | None = None, phases: Any = ("LIQUID",)) -> str:
    try:
        return _create(_clean(name), plan_pure(prop, components, t_lower, t_upper, points,
                                               t_units, pressure, p_units, property_method, phases))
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
        props = [c.Name for c in _kids(_child(inp, "UNITS"))] if inp is not None else []
        if props:
            info["PROPERTIES"] = props
        pd = obj.FindNode(r"Output\PROP_DATA")
        table = flatten_table(pd) if pd is not None else {}
        if not table:
            return {**info, "error": _no_results_reason(root.FindNode(FOLDER), obj)}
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
