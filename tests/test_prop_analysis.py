"""Offline tests for property analysis planning and result tables (layout from V15 probe)."""

import pytest

from aspen_mcp.tools import prop_analysis as pa
from aspen_mcp.tools.flowsheeting import SpecError


class N:
    def __init__(self, name, value=None, kids=()):
        self.Name, self.Value, self._k = name, value, list(kids)

    def Elements(self, i):
        if isinstance(i, int):
            return self._k[i]
        return next(k for k in self._k if k.Name == i)


def rows(vals):
    return [N(str(i + 1), v) for i, v in enumerate(vals)]


def test_plan_txy_write_order_matches_live_probe():
    p = pa.plan_binary("toluene", "mch", pressures=1)
    names = [w[0] for w in p["writes"]]
    assert names == ["ANALTYPE", "COMP1", "COMP2", "CVARNAME", "CCOMP", "VARVALUE",
                     "OPT_CPTINCR", "CLOWER", "CUPPER", "CNPOINT", "PVARVALUE", "PUNITLABEL"]
    assert p["type"] == "BINARY" and p["rows"] == [("PLIST", [1.0])]
    assert dict(p["writes"])["COMP1"] == "TOLUENE"


def test_plan_pxy_and_validation():
    p = pa.plan_binary("WATER", "ETOH", kind="pxy", temperatures=[60, 80], units="C")
    assert ("TVARVALUE", "LIST") in p["writes"] and p["rows"] == [("TLIST", [60.0, 80.0])]
    with pytest.raises(SpecError):
        pa.plan_binary("WATER", "WATER")
    with pytest.raises(SpecError):
        pa.plan_binary("WATER", "ETOH", kind="PXY")
    with pytest.raises(SpecError):
        pa._clean("TOO-LONG-NAME")


def test_plan_pure():
    p = pa.plan_pure("cpig", ["water"], 25, 200, points=8, t_units="C")
    # live V15: the property is a UNITS row labelled CPIG; PUREPROP stays empty
    assert p["labelled_rows"] == [("UNITS", ["CPIG"])] and ("COMPS", ["WATER"]) in p["rows"]
    assert not any(w[0] == "PUREPROP" for w in p["writes"])
    assert pa.plan_pure(["cp", "PL"], ["water"], 25, 200)["labelled_rows"] == [("UNITS", ["CP", "PL"])]
    names = [w[0] for w in p["writes"]]
    assert "VARVALUE" in names and "TVARVALUE" not in names   # live V15: PURE has no TVARVALUE
    with pytest.raises(SpecError):
        pa.plan_pure("CP", ["WATER"], 200, 25)


def test_flatten_table_and_vapour_fraction():
    pd = N("PROP_DATA", kids=[
        N("TEMP", kids=[N("TOTAL", kids=rows([110.6, 105.0, 100.9]))]),
        N("MOLEFRAC(C,N)", kids=[N("TOLUENE", kids=rows([0.0, 0.5, 1.0]))]),
        N("KVL", kids=[N("TOTAL", kids=[N("TOLUENE", kids=rows([1.2, 1.1, 1.0])),
                                        N("MCH", kids=rows([1.0, 0.9, 0.8]))])]),
    ])
    t = pa.flatten_table(pd)
    assert t["TEMP TOTAL"] == [110.6, 105.0, 100.9]
    assert t["KVL TOTAL MCH"] == [1.0, 0.9, 0.8]
    pa.add_vapor_fractions(t, ["TOLUENE", "MCH"])
    assert t["y TOLUENE (K*x)"] == pytest.approx([0.0, 0.55, 1.0])
    # Live V15: the MCH liquid x column is mostly empty, so x_MCH = 1 - x_TOLUENE.
    assert t["y MCH (K*x)"] == pytest.approx([1.0, 0.45, 0.0])


def test_analysis_tools_registered_as_writes():
    from aspen_mcp import safety
    assert {"add_binary_analysis", "add_pure_analysis"} <= safety.WRITE_TOOLS


class _LabelOnly:
    """Elements(i) gives None; the child is reachable by its row label (seen on V15)."""
    def __init__(self, name, kids):
        self.Name, self.Value, self._k = name, None, list(kids)
        node = self

        class Els:
            Count = property(lambda s: len(node._k))

            def __call__(s, key):
                if isinstance(key, int):
                    return None
                return next(k for k in node._k if k.Name == key)

            def Label(s, dim, i):
                return node._k[i].Name
        self.Elements = Els()


def test_flatten_reaches_children_by_label():
    pd = _LabelOnly("PROP_DATA", [N("TEMP", kids=[N("TOTAL", kids=rows([100.0, 101.0]))])])
    assert pa.flatten_table(pd) == {"TEMP TOTAL": [100.0, 101.0]}


def test_plan_pure_selects_a_phase():
    """Live V15: with every phase flag at NO the analysis is input-incomplete."""
    w = dict(pa.plan_pure("CP", ["WATER"], 300, 400)["writes"])
    assert w.get("LIQUID_PHASE") == "YES"
    w = dict(pa.plan_pure("CP", ["WATER"], 300, 400, phases=["v", "liquid"])["writes"])
    assert w.get("VAPOR_PHASE") == "YES" and w.get("LIQUID_PHASE") == "YES"
    with pytest.raises(SpecError):
        pa.plan_pure("CP", ["WATER"], 300, 400, phases=["PLASMA"])
    with pytest.raises(SpecError):
        pa.plan_pure("CP", ["WATER"], 300, 400, phases=[])


class _Status(N):
    def __init__(self, name, status):
        super().__init__(name)
        self._st = status

    def AttributeValue(self, n):
        assert n == pa.HAP_COMPSTATUS
        return self._st


def test_input_state_and_no_results_reason():
    # values read live on V15 (2026-12-06): incomplete PURE, complete TXY not run, TXY with results
    pure, txy = _Status("PURE1", 2105410), _Status("TXY1", 2105474)
    assert pa.input_state(pure) == "incomplete" and pa.input_state(txy) == "complete"
    assert pa.input_state(_Status("TXY1", 8321)) == "complete"
    folder = N("Analysis", kids=[pure, txy])
    assert "PURE1" in pa._no_results_reason(folder, txy)
    assert "incomplete" in pa._no_results_reason(folder, pure)
    assert "Run the simulation" in pa._no_results_reason(N("Analysis", kids=[txy]), txy)
