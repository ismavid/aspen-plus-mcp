"""Property estimation (PCES) and data regression (DRS): read results, set up methods.

COM layout, probed on V15 (2026-11-21):

Estimation, \\Data\\Properties\\Estimation\\Estimate:
* Input switches: UNCHOICE (pure constants), TCHOICE (T-dependent), BINCHOICE,
  GRPCHOICE (YES/NO), ALLONLY (ALL/ONLY). With UNCHOICE=NO, METHODU rows are
  ignored silently.
* Pure-constant methods: METHODU\\<PARAM>\\<COMP>\\#0 (row added with
  InsertRow(0, n) + SetLabel(0, n, False, COMP) on METHODU\\<PARAM>).
* Output, keyed \\<COMP>\\<n>: constants ESTVALUE / PARANAME / ESTMETHOD2 /
  VAR_UNIT; T-dependent ESTVALUE2 / PARANAME2 / ESTMETHOD3 / VAR_UNIT2, where
  PARANAME2 names the first index of each parameter and the following indices
  are its coefficients.

Regression, needs \\Data\\Setup\\Main\\Input\\RUN_CLASS = DRS:
* Cases: \\Data\\Properties\\Regression\\<case>, Elements.Add("NAME").
* Input: REGRESSION, OPSETNAME, ALGORITHM, OBJECT_FUNC, MAXIT, TOL; parameter
  rows PARAMNAME/ELEMNO/CIDI/CIDJ/PINIT/LOWER/UPPER (#i); WEIGHT\\<dataset>.
* Output: ESTVALUE2\\<i> (regressed values), OBJ_FUNC, SIGMA, AAD/AARD/RMS_DEV/
  MAX_DEV\\#i\\<dataset>.
"""

from __future__ import annotations

from typing import Any

from .flowsheeting import SpecError, _child, _set

EST = r"\Data\Properties\Estimation\Estimate"
REG = r"\Data\Properties\Regression"
RUN_CLASS = r"\Data\Setup\Main\Input\RUN_CLASS"
RUN_CLASSES = ("FLOWSHEET", "PROP", "PCES", "DRS", "ADA", "TGS")


def _kids(n: Any) -> list:
    out = []
    if n is None:
        return out
    for i in range(10000):
        try:
            c = n.Elements(i)
        except Exception:
            break
        if c is None:
            break
        out.append(c)
    return out


def _by_index(node: Any) -> dict[str, dict[int, Any]]:
    """node\\<COMP>\\<n> -> {comp: {n: value}}."""
    out: dict[str, dict[int, Any]] = {}
    for comp in _kids(node):
        vals = {}
        for c in _kids(comp):
            try:
                vals[int(c.Name)] = c.Value
            except (TypeError, ValueError):
                continue
        out[comp.Name] = vals
    return out


def group_estimates(values: dict[int, Any], names: dict[int, Any], methods: dict[int, Any],
                    units: dict[int, Any], coefficients: bool) -> list[dict[str, Any]]:
    """Turn index-keyed output vectors into rows of {param, value(s), method, unit}."""
    rows: list[dict[str, Any]] = []
    for i in sorted(values):
        name = names.get(i)
        if name not in (None, ""):
            row = {"param": name, "method": methods.get(i), "unit": units.get(i)}
            if coefficients:
                row["values"] = [values[i]]
            else:
                row["value"] = values[i]
            rows.append(row)
        elif coefficients and rows:
            rows[-1]["values"].append(values[i])
    return rows


def tool_get_estimation_results(component: str | None = None) -> dict:
    """Estimated pure constants and T-dependent parameters per component."""
    from ..com_bridge import aspen

    def impl():
        root = aspen._app.RootModel("")
        est = root.FindNode(EST)
        if est is None:
            return {"error": "This simulation has no property estimation."}
        inp, out = _child(est, "Input"), _child(est, "Output")
        switches = {}
        for k in ("UNCHOICE", "TCHOICE", "BINCHOICE", "GRPCHOICE", "ALLONLY"):
            n = _child(inp, k) if inp is not None else None
            switches[k] = None if n is None else n.Value
        if out is None:
            return {"switches": switches, "error": "No estimation results; run first."}
        get = lambda k: _by_index(_child(out, k))
        v1, n1, m1, u1 = get("ESTVALUE"), get("PARANAME"), get("ESTMETHOD2"), get("VAR_UNIT")
        v2, n2, m2, u2 = get("ESTVALUE2"), get("PARANAME2"), get("ESTMETHOD3"), get("VAR_UNIT2")
        comps = sorted(set(v1) | set(v2))
        if component:
            comps = [c for c in comps if c.upper() == component.upper()]
        res = {}
        for c in comps:
            res[c] = {"constants": group_estimates(v1.get(c, {}), n1.get(c, {}), m1.get(c, {}),
                                                   u1.get(c, {}), False),
                      "t_dependent": group_estimates(v2.get(c, {}), n2.get(c, {}), m2.get(c, {}),
                                                     u2.get(c, {}), True)}
        note = None
        if str(switches.get("UNCHOICE", "")).upper() == "NO":
            note = "UNCHOICE=NO: pure-component constants are NOT estimated (methods set in METHODU are ignored)."
        return {"switches": switches, "components": res, **({"note": note} if note else {})}
    try:
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}


def set_method_cell(row: Any, method: str) -> None:
    """Write the method into cell 0 of a METHODU\\<PARAM>\\<COMP> row.

    Live V15: Elements("#0") does not find the cell by its display name, and an
    existing row already holds cell 0 (a reloaded file or an earlier call), so
    inserting another cell shifts the old one to #1. Address the cell by position
    and insert only into an empty row.
    """
    els = row.Elements
    if els.Count == 0:
        els.InsertRow(0, 0)
    _set(row, [0], method)


def tool_set_estimation_method(component: str, param: str, method: str = "DEFINITI") -> str:
    """Estimate one pure constant (e.g. ZC of DES-OXAC by DEFINITI) and turn UNCHOICE on."""
    from ..com_bridge import aspen
    comp, prm, meth = (str(x).strip().upper() for x in (component, param, method))

    def impl():
        root = aspen._app.RootModel("")
        inp = root.FindNode(EST + r"\Input")
        if inp is None:
            raise SpecError("This simulation has no property estimation input.")
        vec = inp.FindNode(rf"METHODU\{prm}")
        if vec is None:
            raise SpecError(f"Aspen has no estimation method table for {prm}.")
        row = _child(vec, comp)
        if row is None:
            n = vec.Elements.Count
            vec.Elements.InsertRow(0, n)
            vec.Elements.SetLabel(0, n, False, comp)
            row = _child(vec, comp)
        if row is None:
            raise SpecError(f"Aspen did not add {comp} to the {prm} method table.")
        set_method_cell(row, meth)
        notes = []
        un = _child(inp, "UNCHOICE")
        if un is not None and str(un.Value or "").upper() != "YES":
            _set(inp, ["UNCHOICE"], "YES")
            notes.append("UNCHOICE switched to YES (pure constants were not being estimated)")
        return (f"{prm} of {comp} will be estimated by {meth}."
                + ("\n" + "; ".join(notes) if notes else "") + "\nRun, then get_estimation_results.")
    try:
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


def tool_set_run_class(run_class: str) -> str:
    """Switch the run type (FLOWSHEET, PROP, PCES, DRS = data regression, ...)."""
    from ..com_bridge import aspen
    rc = str(run_class).strip().upper()
    rc = {"REGRESSION": "DRS", "ESTIMATION": "PCES", "ANALYSIS": "PROP"}.get(rc, rc)
    if rc not in RUN_CLASSES:
        return f"Error: run_class must be one of {', '.join(RUN_CLASSES)} (or REGRESSION)."

    def impl():
        inp = aspen._app.RootModel("").FindNode(RUN_CLASS.rsplit("\\", 1)[0])
        node = _child(inp, "RUN_CLASS") if inp is not None else None
        if node is None:
            raise SpecError("No Setup\\Main\\RUN_CLASS node.")
        old = node.Value
        _set(inp, ["RUN_CLASS"], rc)
        return f"Run type {old} -> {rc}."
    try:
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


PARAM_FIELDS = ("PARAMNAME", "ELEMNO", "CIDI", "CIDJ", "PINIT", "LOWER", "UPPER", "USAGE")
DEV_FIELDS = ("AAD", "AARD", "AVG_DEV", "RMS_DEV", "MAX_DEV")


def _vector(node: Any) -> list:
    return [c.Value for c in _kids(node)]


def tool_get_regression(case: str | None = None) -> dict:
    """List regression cases, or one case's parameters, regressed values and deviations."""
    from ..com_bridge import aspen

    def impl():
        root = aspen._app.RootModel("")
        run_class = getattr(root.FindNode(RUN_CLASS), "Value", None)
        reg = root.FindNode(REG)
        if reg is None:
            return {"run_class": run_class,
                    "error": "No regression folder. Set the run type with set_run_class('DRS')."}
        if not case:
            return {"run_class": run_class, "cases": [c.Name for c in _kids(reg)]}
        obj = _child(reg, case.upper()) or _child(reg, case)
        if obj is None:
            return {"error": f"No regression case '{case}'."}
        inp, out = _child(obj, "Input"), _child(obj, "Output")
        settings = {k: getattr(_child(inp, k), "Value", None)
                    for k in ("REGRESSION", "OPSETNAME", "ALGORITHM", "OBJECT_FUNC", "MAXIT", "TOL")}
        cols = {f: _vector(_child(inp, f)) for f in PARAM_FIELDS}
        n = max((len(v) for v in cols.values()), default=0)
        params = [{f: (cols[f][i] if i < len(cols[f]) else None) for f in PARAM_FIELDS} for i in range(n)]
        weights = {c.Name: c.Value for c in _kids(_child(inp, "WEIGHT"))}
        result: dict[str, Any] = {"run_class": run_class, "case": obj.Name, "settings": settings,
                                  "parameters": params, "data_sets": weights}
        if out is not None:
            est = _vector(_child(out, "ESTVALUE2"))
            for i, v in enumerate(est):
                if i < len(params):
                    params[i]["regressed"] = v
            for k in ("OBJ_FUNC", "SIGMA"):
                node = _child(out, k)
                if node is not None:
                    result[k.lower()] = node.Value
            devs = {}
            for f in DEV_FIELDS:
                node = _child(out, f)
                for row in _kids(node):
                    for ds in _kids(row):
                        devs.setdefault(ds.Name, {}).setdefault(f, []).append(ds.Value)
            if devs:
                result["deviations"] = devs
        return result
    try:
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}


# ── building regressions (recipe verified live on V15 drs1, 2026-11-21) ──────
DATA = r"\Data\Properties\Data"


def plan_regression_params(params: list[dict]) -> list[list[tuple[str, Any]]]:
    """Ordered writes per parameter row. TYPE must come first, or NRTL/CIDs are rejected."""
    if not params:
        raise SpecError("Give at least one parameter row.")
    rows = []
    for p in params:
        name = str(p.get("param", "")).strip().upper()
        if not name:
            raise SpecError("Each parameter row needs 'param' (e.g. NRTL, WILSON, TC).")
        ci, cj = p.get("i") or p.get("comp_i"), p.get("j") or p.get("comp_j")
        kind = str(p.get("type") or ("BI-PARAMETER" if cj else "PARAMETER")).upper()
        w: list[tuple[str, Any]] = [("TYPE", kind), ("PARAMNAME", name),
                                    ("ELEMNO", int(p.get("element", p.get("elem", 1))))]
        if ci:
            w.append(("CIDI", str(ci).upper()))
        if kind == "BI-PARAMETER":
            if not cj:
                raise SpecError(f"{name}: a binary parameter needs both i and j.")
            w.append(("CIDJ", str(cj).upper()))
        w.append(("USAGE", str(p.get("usage", "REGRESS")).upper()))
        for k, node in (("initial", "PINIT"), ("lower", "LOWER"), ("upper", "UPPER")):
            if p.get(k) is not None:
                w.append((node, float(p[k])))
        rows.append(w)
    return rows


def check_points(points: list[list[Any]], ncols: int) -> None:
    if not points:
        raise SpecError("Give at least one data point.")
    for i, row in enumerate(points):
        if len(row) != ncols:
            raise SpecError(f"Point {i + 1} has {len(row)} values; this data set has {ncols} columns.")


def _value_columns(value_node: Any) -> list[str]:
    els = value_node.Elements
    n = els.RowCount(1)                 # dimension 1 = variable (TEMPERATURE, PRESSURE, X, Y)
    cols = []
    for j in range(n):
        try:
            cols.append(f"{els.Label(1, j)} {els.Label(2, j)}")
        except Exception:
            cols.append(str(j))
    return cols


def write_value_rows(inp: Any, rows: list[list[Any]]) -> int:
    """Write rows into a data set's VALUE table (point, column, column); return its old row count.

    Live V15: a new MIXTURE set already has point row 0, and InsertRow(0, 0) is
    refused ("Insert is not allowed in this dimension"). Fill the rows that exist,
    then append at the end. If Aspen refuses the append, write STATESPEC back to
    itself (it rebuilds the table) and append again.
    """
    value = _child(inp, "VALUE")
    before = value.Elements.RowCount(0)
    for i in range(before, len(rows)):
        try:
            value.Elements.InsertRow(0, value.Elements.RowCount(0))
        except Exception:
            ss = _child(inp, "STATESPEC")
            if ss is None:
                raise
            _set(inp, ["STATESPEC"], ss.Value)
            value = _child(inp, "VALUE")
            value.Elements.InsertRow(0, value.Elements.RowCount(0))
    els = value.Elements
    for i, row in enumerate(rows):
        for c, v in enumerate(row):
            if v is not None:
                els.Item(i, c, c).Value = v
    return before


def tool_add_regression_data(name: str, components: list[str], points: list[list[Any]] | None = None,
                             std_dev: list[Any] | None = None, statespec: str = "TPXY",
                             data_type: str = "EQUILIBRIUM") -> dict:
    """Create a MIXTURE data set; with points=None, only report its column order."""
    from ..com_bridge import aspen
    nm = str(name).strip().upper()

    def impl():
        root = aspen._app.RootModel("")
        folder = root.FindNode(DATA)
        if folder is None:
            raise SpecError("No Properties\\Data folder.")
        if _child(folder, nm) is None:
            folder.Elements.Add(f"{nm}!MIXTURE")
            inp = _child(_child(folder, nm), "Input")
            if inp is None:
                raise SpecError(f"Aspen did not create data set {nm}.")
            try:
                _set(inp, ["DATATYPE1"], str(data_type).upper())
                cids = _child(inp, "CIDS")
                for i, c in enumerate(components):
                    cids.Elements.InsertRow(0, i)
                    _set(inp, ["CIDS", i], str(c).upper())
                _set(inp, ["STATESPEC"], str(statespec).upper())
            except Exception:
                try:
                    folder.Elements.Remove(nm)
                except Exception:
                    pass
                raise
        inp = _child(_child(folder, nm), "Input")
        value = _child(inp, "VALUE")
        cols = _value_columns(value)
        if not points:
            return {"data_set": nm, "columns": cols,
                    "note": "Call again with points (one list per point, in this column order)."}
        check_points(points, len(cols))
        sd = std_dev or ["0.1"] * len(cols)
        check_points([sd], len(cols))
        rows = [sd] + list(points)          # point 0 is the standard-deviation row
        before = write_value_rows(inp, rows)
        use = _child(inp, "USE")
        for i in range(len(rows)):
            if _child(use, i) is None:
                use.Elements.InsertRow(0, use.Elements.Count)
            _set(inp, ["USE", i], "STD-DEV" if i == 0 else "DATA")
        extra = before - len(rows)
        if extra > 0:
            return {"data_set": nm, "columns": cols, "points": len(points),
                    "note": f"{extra} older point row(s) after these were left as they were."}
        return {"data_set": nm, "columns": cols, "points": len(points)}
    try:
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}


def tool_add_regression_case(name: str, data_sets: dict[str, float], params: list[dict],
                             property_method: str | None = None, evaluate_only: bool = False) -> str:
    """Create a regression case. params: [{"param": "NRTL", "element": 1, "i": "ETOAC",
    "j": "ETHANOL"}, ...]. Needs run type DRS."""
    from ..com_bridge import aspen
    nm = str(name).strip().upper()
    try:
        rows = plan_regression_params(params)
        if not data_sets:
            raise SpecError("Give at least one data set, e.g. {\"VLE1\": 1.0}.")
    except SpecError as exc:
        return f"Error: {exc}"

    def impl():
        root = aspen._app.RootModel("")
        reg = root.FindNode(REG)
        if reg is None:
            raise SpecError("No regression folder; call set_run_class('DRS') first.")
        if _child(reg, nm) is not None:
            raise SpecError(f"Case {nm} already exists.")
        reg.Elements.Add(nm)
        inp = _child(_child(reg, nm), "Input")
        try:
            _set(inp, ["REGRESSION"], "EVALUATION" if evaluate_only else "REGRESSION")
            if property_method:
                _set(inp, ["OPSETNAME"], str(property_method).upper())
            for i, writes in enumerate(rows):
                _child(inp, "PARAMNAME").Elements.InsertRow(0, i)
                for node, value in writes:
                    _set(inp, [node, i], value)
            weight = _child(inp, "WEIGHT")
            for k, (ds, wv) in enumerate(data_sets.items()):
                weight.Elements.InsertRow(0, k)
                weight.Elements.SetLabel(0, k, False, str(ds).upper())
                _set(inp, ["WEIGHT", str(ds).upper()], float(wv))
        except Exception:
            try:
                reg.Elements.Remove(nm)
            except Exception:
                pass
            raise
        return (f"Regression case {nm} created with {len(rows)} parameter(s) and data set(s) "
                f"{', '.join(map(str, data_sets))}. Run, then get_regression('{nm}').")
    try:
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"
