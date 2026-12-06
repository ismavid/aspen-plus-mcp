"""Offline tests for the Economics handoff (markers read from V15 .bkp files, 2026-12-06)."""

import os

from aspen_mcp.tools import economics as ec

SETTINGS = ('&lt;DashboardPanel IsExpanded="true" IsTurnedOff="false" Version="41"&gt;'
            '&lt;Item Type="AspenTech.ActivationDashboard.EconomicAnalysis.DashboardItem"&gt;'
            '&lt;Field Name="_incompleteButActivated" Value="false" /&gt;'
            '&lt;Field Name="_isResetDashboardButLeaveItOn" Value="true" /&gt;&lt;/Item&gt;'
            '&lt;Item Type="AspenTech.ActivationDashboard.EnergyAnalysis.DashboardItem"&gt;'
            '&lt;Field Name="_incompleteButActivated" Value="true" /&gt;&lt;/Item&gt;')
BKP = ("    initializeicarus 17\n    customglobaldatapropset7\n    economics_active 0\n"
       "    tpsaupgrade 1\n$_APWNSHELL_SETTINGS\n" + SETTINGS + "\n$_END_APWNSHELL_SETTINGS\n")


def test_parse_bkp_economics_reads_switch_and_dashboard_item():
    r = ec.parse_bkp_economics(BKP)
    assert r["economics_active"] == 0
    # the Energy Analysis item after it must not leak into the Economics fields
    assert r["dashboard"] == {"incomplete_but_activated": False, "reset_but_leave_on": True}


def test_parse_bkp_without_markers():
    assert ec.parse_bkp_economics("nothing here") == {"economics_active": None, "dashboard": None}


def test_find_scenarios_and_status(tmp_path):
    scen = tmp_path / "asi_project" / "PMCLEAN_ECON" / "Scenario1"
    scen.mkdir(parents=True)
    (scen / "Scenario1.izp").write_bytes(b"x" * 10)
    (scen / "Scenario1.szp").write_bytes(b"y" * 20)
    old = 1_700_000_000
    for f in scen.iterdir():
        os.utime(f, (old, old))
    bkp = tmp_path / "plant.bkp"
    bkp.write_text(BKP, encoding="latin-1")
    found = ec.find_scenarios(tmp_path)
    assert found[0]["project"] == "PMCLEAN_ECON" and found[0]["files"] == {"izp": 10, "szp": 20}
    st = ec.tool_economics_status(str(bkp))
    assert st["economics_active"] == 0 and "not activated" in st["summary"]
    assert st["scenarios"][0]["older_than_file"] is True


def test_prepare_economics_needs_an_open_file():
    from aspen_mcp import safety
    safety.state.reset()
    assert "error" in ec.tool_prepare_economics()


def test_prepare_economics_warns_about_unsaved_changes(tmp_path, monkeypatch):
    from aspen_mcp import safety
    f = tmp_path / "w.bkp"
    f.write_text("x")
    safety.state.reset()
    safety.state.original, safety.state.working = str(tmp_path / "orig.bkp"), str(f)
    monkeypatch.setattr(safety.state, "read_log", lambda limit=50: [
        {"tool": "save"}, {"tool": "set_block_value"}, {"tool": "run"}])
    r = ec.tool_prepare_economics()
    assert r["open_in_aspen_window"] == str(f) and "1 change" in r["warning"]
    assert r["steps"] == ec.GUI_STEPS
    safety.state.reset()
