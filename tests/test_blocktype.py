"""Block model type vs icon name, mode gating, and incomplete property analyses."""

from __future__ import annotations

from conftest import G, N, FakeNode


class AttrNode(FakeNode):
    """FakeNode with AttributeValue(i) answers from a dict (missing -> raise)."""

    def __init__(self, name, value=None, children=None, attrs=None):
        super().__init__(name, value, None, children)
        self._attrs = attrs or {}

    def AttributeValue(self, i):
        if i not in self._attrs:
            raise AttributeError(i)
        return self._attrs[i]


def param(name, value=None):
    # 7 enterable, 11 in/out (0 = input), 19 description, 2/3 unit row/col
    n = AttrNode(name, value, attrs={7: 1, 11: 0, 19: name, 2: 0, 3: 0})
    n.ValueType = 1
    return n


def test_model_type_prefers_record_type_over_icon():
    from aspen_mcp.tools.blocktype import model_type, type_fields
    blk = AttrNode("B1", "FRACT1", children=[], attrs={6: "RadFrac"})
    assert model_type(blk) == "RADFRAC"
    assert type_fields(blk) == {"type": "RADFRAC", "icon": "FRACT1"}


def test_model_type_falls_back_to_icon():
    from aspen_mcp.tools.blocktype import model_type, type_fields
    assert model_type(AttrNode("B1", "HEATER", children=[])) == "HEATER"
    assert model_type(AttrNode("B1", "GEN-HS", children=[], attrs={6: 3})) == "GEN-HS"
    assert model_type(AttrNode("B1", "ICON1", children=[], attrs={6: "not a model"})) == "ICON1"
    assert type_fields(AttrNode("B1", "HEATER", children=[])) == {"type": "HEATER"}
    assert model_type(AttrNode("B1", None, children=[])) is None


def _tree(block):
    return G("root", G("Data", G("Blocks", block)))


def test_mode_logic_only_when_the_block_has_the_mode_selector():
    from aspen_mcp.tools.analysis import _categorize_block_params
    no_selector = AttrNode("H1", "GEN-HS", attrs={6: "HEATER"},
                           children=[G("Input", param("TEMP"), param("PRES"))])
    crit, irr, opt, mode = _categorize_block_params(_tree(no_selector), "H1")
    assert mode is None and not crit and not irr
    assert [l.split()[0] for l in opt] == ["TEMP", "PRES"]

    with_selector = AttrNode("H1", "GEN-HS", attrs={6: "HEATER"},
                             children=[G("Input", param("SPEC_OPT", "DUTY"),
                                         param("TEMP"), param("DUTY"))])
    crit, irr, opt, mode = _categorize_block_params(_tree(with_selector), "H1")
    assert mode == "SPEC_OPT=DUTY"
    assert [l.split()[0] for l in crit] == ["DUTY"]
    assert [l.split()[0] for l in irr] == ["TEMP"]


def test_unknown_mode_value_does_not_guess():
    from aspen_mcp.tools.analysis import _categorize_block_params
    blk = AttrNode("H1", "GEN-HS", attrs={6: "HEATER"},
                   children=[G("Input", param("SPEC_OPT", "WEIRD"), param("TEMP"))])
    crit, irr, opt, mode = _categorize_block_params(_tree(blk), "H1")
    assert mode is None and not crit and not irr
    assert [l.split()[0] for l in opt] == ["TEMP"]


def test_get_block_summary_reports_model_and_icon(fake_aspen):
    from aspen_mcp.tools import blocks
    b1 = fake_aspen._app.RootModel().Elements("Data").Elements("Blocks").Elements("B1")
    b1.Value = "FRACT1"
    b1.AttributeValue = lambda i: {6: "RADFRAC"}[i]
    out = blocks.tool_get_block("B1")
    assert out["type"] == "RADFRAC" and out["icon"] == "FRACT1", out


class _Root:
    def __init__(self, folder):
        self._folder = folder

    def FindNode(self, path):
        return self._folder if path.endswith("Analysis") else None


def test_incomplete_property_analyses_are_listed():
    from aspen_mcp.tools.analysis import _incomplete_property_analyses
    folder = G("Analysis",
               AttrNode("PURE-1", children=[], attrs={12: 128}),
               AttrNode("TXY1", children=[], attrs={12: 64}))
    lines = _incomplete_property_analyses(_Root(folder))
    assert "TXY1" in lines[0] and "PURE-1" not in lines[0]
    assert _incomplete_property_analyses(_Root(G("Analysis",
                                         AttrNode("PURE-1", children=[], attrs={12: 128})))) == []
    assert _incomplete_property_analyses(_Root(None)) == []
