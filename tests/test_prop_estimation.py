"""Offline tests for estimation/regression result shaping (layout from V15 probe)."""

from aspen_mcp.tools import prop_estimation as pe


def test_group_constants():
    rows = pe.group_estimates({1: 0.218, 2: 676.2}, {1: "ZC", 2: "TC"},
                              {1: "DEFINITI", 2: "JOBACK"}, {2: "K"}, coefficients=False)
    assert rows == [{"param": "ZC", "method": "DEFINITI", "unit": None, "value": 0.218},
                    {"param": "TC", "method": "JOBACK", "unit": "K", "value": 676.2}]


def test_group_t_dependent_coefficients():
    """PARANAME2 names only the first index of each parameter (2-EHN: 1 CPIG, 12 PLXANT)."""
    values = {i: float(i) for i in range(1, 15)}
    names = {1: "CPIG", 12: "PLXANT"}
    rows = pe.group_estimates(values, names, {1: "JOBACK", 12: "RIEDEL"}, {}, coefficients=True)
    assert [r["param"] for r in rows] == ["CPIG", "PLXANT"]
    assert rows[0]["values"] == [float(i) for i in range(1, 12)]
    assert rows[1]["values"] == [12.0, 13.0, 14.0] and rows[1]["method"] == "RIEDEL"


def test_estimation_and_regression_tools_registered():
    from aspen_mcp import safety
    assert {"set_estimation_method", "set_run_class"} <= safety.WRITE_TOOLS


def test_regression_param_rows_write_type_first():
    """Live V15: without TYPE first, NRTL and the component IDs are rejected."""
    rows = pe.plan_regression_params([{"param": "nrtl", "element": 2, "i": "etoac", "j": "ethanol"},
                                      {"param": "TC", "i": "ETOAC", "initial": 523.3}])
    assert [w[0] for w in rows[0]] == ["TYPE", "PARAMNAME", "ELEMNO", "CIDI", "CIDJ", "USAGE"]
    assert rows[0][0] == ("TYPE", "BI-PARAMETER") and ("ELEMNO", 2) in rows[0]
    assert rows[1][0] == ("TYPE", "PARAMETER") and ("PINIT", 523.3) in rows[1]
    assert not any(w[0] == "CIDJ" for w in rows[1])


def test_regression_validation():
    import pytest
    from aspen_mcp.tools.flowsheeting import SpecError
    with pytest.raises(SpecError):
        pe.plan_regression_params([{"param": "NRTL", "type": "BI-PARAMETER", "i": "A"}])
    with pytest.raises(SpecError):
        pe.check_points([[40.0, 136.6, 0.006]], 6)
    pe.check_points([[40.0, 136.6, 0.006, 0.994, 0.022, 0.978]], 6)


# ── fixes for the live V15 retest (2026-12-06) ───────────────────────────
class _Cell:
    def __init__(self, value=None):
        self.Value = value


class _Row:
    """METHODU\\<PARAM>\\<COMP>: cells by position only; "#0" by name fails (live V15)."""
    def __init__(self, *cells):
        self.inserts = 0
        row = self

        class Els:
            def __call__(self, key):
                if not isinstance(key, int):
                    raise KeyError(key)
                return row.cells[key]

            @property
            def Count(self):
                return len(row.cells)

            def InsertRow(self, dim, i):
                row.inserts += 1
                row.cells.insert(i, _Cell())
        self.cells = list(cells)
        self.Elements = Els()


def test_method_cell_overwrites_existing_cell_without_insert():
    row = _Row(_Cell("DEFINITI"))
    pe.set_method_cell(row, "GANI")
    assert row.inserts == 0 and [c.Value for c in row.cells] == ["GANI"]


def test_method_cell_inserts_into_empty_row():
    row = _Row()
    pe.set_method_cell(row, "DEFINITI")
    assert row.inserts == 1 and [c.Value for c in row.cells] == ["DEFINITI"]


class _DataSet:
    """Data set Input with a 3-D VALUE (point, column, column) that already has row 0.

    Like live V15, InsertRow before the last row is refused; with `stale`, the
    first append is refused until STATESPEC is written again.
    """
    def __init__(self, ncols, stale=False):
        ds = self
        self.rows = [[None] * ncols]
        self.stale = stale
        self.statespec_writes = 0

        class ValEls:
            def RowCount(self, dim):
                return len(ds.rows)

            def InsertRow(self, dim, i):
                if i != len(ds.rows) or ds.stale:
                    raise RuntimeError("Insert is not allowed in this dimension")
                ds.rows.append([None] * ncols)

            def Item(self, i, c, c2):
                assert c == c2
                outer = ds

                class Proxy:
                    @property
                    def Value(self):
                        return outer.rows[i][c]

                    @Value.setter
                    def Value(self, v):
                        outer.rows[i][c] = v
                return Proxy()

        class StateSpec:
            Name = "STATESPEC"

            @property
            def Value(self):
                return "TPXY"

            @Value.setter
            def Value(self, v):
                ds.statespec_writes += 1
                ds.stale = False

        value = type("V", (), {"Elements": ValEls()})()
        nodes = {"VALUE": value, "STATESPEC": StateSpec()}
        self.Elements = lambda k: nodes[k]


def test_value_rows_fill_row_zero_then_append():
    ds = _DataSet(2)
    before = pe.write_value_rows(ds, [["0.1", "0.1"], [1.0, 2.0], [3.0, 4.0]])
    assert before == 1 and ds.statespec_writes == 0
    assert ds.rows == [["0.1", "0.1"], [1.0, 2.0], [3.0, 4.0]]


def test_value_rows_refill_statespec_when_append_refused():
    ds = _DataSet(2, stale=True)
    pe.write_value_rows(ds, [["0.1", "0.1"], [1.0, 2.0]])
    assert ds.statespec_writes == 1 and ds.rows[1] == [1.0, 2.0]
