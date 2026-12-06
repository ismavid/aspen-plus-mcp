"""
aspen_mcp.server — FastMCP entry point.

Registers all tools and runs the MCP server on stdio.
"""

from __future__ import annotations

import logging
import sys

from fastmcp import FastMCP

from .com_bridge import aspen
from . import safety
from . import snapshot
from .tools.simulation import (
    tool_status,
    tool_attach,
    tool_open_file,
    tool_close_file,
    tool_run,
    tool_run_async,
    tool_save,
    tool_reinit,
    tool_reinit_and_run,
    tool_new_simulation,
    tool_stop_simulation,
    tool_visible,
    tool_run_script,
    tool_batch_refresh,
)
from .tools.streams import (
    tool_list_all_streams,
    tool_get_stream,
    tool_get_streams,
    tool_get_stream_composition_info,
    tool_set_stream_param,
    tool_set_stream_composition,
    tool_set_stream_composition_batch,
    tool_add_stream,
    tool_remove_stream,
    tool_connect,
    tool_connect_port,
    tool_disconnect,
    tool_list_block_ports,
)
from .tools.blocks import (
    tool_list_all_blocks,
    tool_get_block,
    tool_block_status,
    tool_set_param,
    tool_add_block,
    tool_remove_block,
    tool_explore,
)
from .tools.components import (
    tool_list_components,
    tool_add_component,
    tool_remove_component,
    tool_get_property_method,
    tool_set_property_method,
)
from .tools.reactions import (
    tool_add_reaction_set,
    tool_remove_reaction_set,
    tool_add_reaction,
    tool_remove_reaction,
    tool_list_reaction_sets,
    tool_setup_block_reaction,
)
from .tools.flowsheeting import (
    tool_add_design_spec,
    tool_add_calculator,
    tool_list_flowsheeting_objects,
    tool_get_flowsheeting_object,
    tool_remove_flowsheeting_object,
)
from .tools.analysis_objects import (
    tool_add_sensitivity,
    tool_add_optimization,
    tool_add_constraint,
    tool_add_transfer,
)
from .tools.layout import tool_get_layout, tool_move_blocks
from .tools.transfer import tool_export_backup, tool_import_backup
from .tools.edr import (
    tool_list_edr_exchangers,
    tool_get_edr,
    tool_set_edr_inputs,
    tool_get_utility_costs,
)
from .tools.prop_analysis import (
    tool_add_binary_analysis,
    tool_add_pure_analysis,
    tool_get_property_analysis,
)
from .tools.prop_estimation import (
    tool_get_estimation_results,
    tool_set_estimation_method,
    tool_set_run_class,
    tool_get_regression,
    tool_add_regression_data,
    tool_add_regression_case,
)
from .tools.analysis import (
    tool_sensitivity,
    tool_export_report_file,
    tool_diagnose,
    tool_search_convergence_knowledge,
    tool_generate_input_summary,
    tool_readback,
    tool_find_incomplete_inputs,
    tool_list_tear_streams,
    tool_set_tear_estimate,
    tool_validate_block,
    tool_probe_f4,
    tool_simulation_warnings,
)
from .tools.deep_probe import tool_deep_probe
from .tools.fix_trivial import tool_fill_trivial_params
from .tools.flowsheet import (
    tool_flowsheet_topology,
    tool_add_side_duty,
    tool_remove_side_duty,
    tool_configure_fsplit,
    tool_list_all_ports,
    cache_block_type,
    uncache_block_type,
)
from .tools.columns import (
    tool_set_column_stages,
    tool_set_condenser_type,
    tool_set_reboiler_type,
    tool_set_feed_stage,
    tool_set_product_stage,
    tool_set_column_pressure,
)
from .tools.internals import (
    tool_list_column_internals,
    tool_add_column_internals,
    tool_add_internals_section,
    tool_remove_internals_section,
    tool_configure_tray_section,
    tool_configure_packed_section,
    tool_set_internals_param,
    tool_describe_internals_params,
    tool_get_column_hydraulics,
    tool_oconnell_efficiency,
    tool_column_height_estimate,
    tool_resize_column_stages,
)
from .tools.cache_tools import (
    tool_get_call_log,
    tool_clear_call_log,
    tool_get_sensitivity_history,
    tool_clear_sensitivity_cache,
)
from .tools.sensitivity_advanced import (
    tool_sensitivity_advanced,
)
from .tools.help_content import get_help
from .tools.paths import (
    tool_get_value,
    tool_set_value,
    tool_insert_row,
)
from .tools.utilities import (
    tool_add_utility,
    tool_batch_add_utilities,
    tool_list_utilities,
    tool_get_utility,
    tool_remove_utility,
)

logging.basicConfig(
    level=logging.WARNING,
    format="%(levelname)s  %(name)s  %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("aspen_mcp")

# Initialize COM on the main thread so that COM proxy objects returned
# from the COM apartment thread can be marshalled correctly.
try:
    import pythoncom
    pythoncom.CoInitialize()
    logger.info("CoInitialize on main thread")
except Exception:
    pass


def _read_old_value(tool_name: str, args: dict) -> dict | None:
    """Read the value a write tool is about to replace (for the change log)."""
    if tool_name == "set_param":
        parts = ("Data", "Blocks", args.get("block_name"), "Input", args.get("param"))
    elif tool_name == "set_stream_param":
        parts = ("Data", "Streams", args.get("stream_name"), "Input", args.get("param"))
    elif tool_name == "set_stream_composition":
        parts = ("Data", "Streams", args.get("stream_name"), "Input", "FLOW", "MIXED",
                 args.get("component"))
    elif tool_name == "set_value":
        parts = None
    else:
        return None
    if aspen._app is None:
        return None

    def impl():
        root = aspen._app.RootModel("")
        if parts is None:
            node = root.FindNode(args.get("path"))
        else:
            node = root
            for p in parts:
                if p is None:
                    return None
                try:
                    node = node.Elements(p)
                except Exception:
                    return None
                if node is None:
                    return None
            try:
                if node.ValueType == 0 and node.Elements.Count > 0:
                    node = node.Elements(0)   # stream TEMP/PRES live under MIXED
            except Exception:
                pass
        if node is None:
            return None
        try:
            unit = node.UnitString or None
        except Exception:
            unit = None
        return {"value": node.Value, "unit": unit}

    return aspen.call(impl)


# Run tools rebuild the results snapshot themselves after the run, so they
# only invalidate before; every other write tool invalidates after.
_RUN_TOOLS = frozenset({"run", "reinit_and_run"})


def _invalidating(fn):
    """Drop cached results (snapshot, ports) around a write tool."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        snapshot.invalidate()
        try:
            return fn(*args, **kwargs)
        finally:
            if fn.__name__ not in _RUN_TOOLS:
                snapshot.invalidate()
    return wrapper


def create_server() -> FastMCP:
    mcp = FastMCP("Aspen Plus MCP")

    def tool(*targs, **tkwargs):
        """mcp.tool() that also writes every write-tool call to the change log."""
        def deco(fn):
            kwargs = dict(tkwargs)
            hints = safety.annotations_for(fn.__name__)
            if hints and "annotations" not in kwargs:
                kwargs["annotations"] = hints
            if fn.__name__ in safety.WRITE_TOOLS:
                fn = safety.logged(fn, _read_old_value)
                fn = _invalidating(fn)
            try:
                return mcp.tool(*targs, **kwargs)(fn)
            except TypeError:
                if "annotations" not in kwargs or "annotations" in tkwargs:
                    raise
                # A FastMCP too old to take annotations: register the tool without them.
                return mcp.tool(*targs, **tkwargs)(fn)
        return deco

    # ── safety ───────────────────────────────────────────────────────────

    @tool()
    def safety_status() -> dict:
        """Show the safety layer state: original file, working copy, whether the
        document is attached from the GUI, the change-log path and protected folders."""
        return safety.state.status()

    @tool()
    def get_change_log(limit: int = 50) -> list[dict]:
        """Return the last *limit* logged changes (tool, args, old value, result, time)."""
        return safety.state.read_log(limit)

    # ── simulation ───────────────────────────────────────────────────────

    @tool()
    def status() -> dict:
        """Get the Aspen Plus connection and engine status."""
        return tool_status()

    @tool()
    def probe() -> dict:
        """Diagnose COM state (app, root, tree access)."""
        try:
            return aspen.probe()
        except Exception as exc:
            return {"error": str(exc)}

    @tool()
    def open_file(file_path: str) -> str:
        """Open an Aspen Plus simulation (.apw/.apwz via InitFromFile2, .bkp via
        InitFromArchive2). A file already open in the GUI is attached instead;
        if DCOM cannot start Aspen, AspenPlus.exe is launched and attached.

        By default a timestamped working copy is opened (in an aspen_mcp_work
        folder) and the original is never modified. Set ASPEN_MCP_COPY_ON_OPEN=0
        to open files in place."""
        return tool_open_file(file_path)

    @tool()
    def attach(file_path: str | None = None) -> str:
        """Attach to a simulation already open in the Aspen Plus GUI (work live in
        the user's window). Without a path, takes the first open document."""
        return tool_attach(file_path)

    @tool()
    def close_file() -> str:
        """Close the currently-open simulation file.
        
        After closing, clears the COM reference on the main thread
        so the next call() auto-reconnects cleanly.
        """
        return tool_close_file()

    @tool()
    def run() -> str:
        """Run the simulation.

        The engine runs asynchronously and is polled (up to 1 h), so slow
        machines do not hit the COM call timeout.
        Before running, automatically checks feed streams for
        TEMP/PRES/composition. After run, checks BLKSTAT/BLKMSG.
        """
        return tool_run()

    @tool()
    def run_async() -> str:
        """Run the simulation (asynchronous)."""
        return tool_run_async()

    @tool()
    def save(file_path: str | None = None, allow_overwrite: bool = False) -> str:
        """Save the simulation. Optionally provide a SaveAs path.

        Saves the working copy by default. Overwriting the original file or a
        document attached from the GUI needs allow_overwrite=True; folders under
        Program Files or ASPEN_MCP_PROTECTED are always refused.
        """
        return tool_save(file_path, allow_overwrite)

    @tool()
    def reinit() -> str:
        """Reinitialize the simulation (reset results)."""
        return tool_reinit()

    @tool()
    def reinit_and_run() -> str:
        """Reinitialize then run (async run, polled up to 1 h).

        If the simulation exceeds the limit, it is stopped and an error is returned.
        Before running, automatically checks feed streams for
        TEMP/PRES/composition. After run, checks BLKSTAT/BLKMSG.
        """
        return tool_reinit_and_run()

    @tool()
    def new_simulation() -> str:
        """Create a new blank simulation from the built-in template.

        Closes any open file first, copies blank template to %%TEMP%%,
        then opens the copy. Template has 0 components and empty topology.
        Uses a bundled template so no external files are needed.
        """
        return tool_new_simulation()

    @tool()
    def stop_simulation() -> str:
        """Stop the currently running simulation."""
        return tool_stop_simulation()

    @tool()
    def visible(show: bool) -> str:
        """Show or hide the Aspen Plus GUI window."""
        return tool_visible(show)

    @tool()
    def run_script(file_path: str) -> str:
        """Execute a Python script inside Aspen Plus."""
        return tool_run_script(file_path)

    @tool()
    def batch_refresh(off: bool) -> str:
        """Disable or re-enable GUI refresh (speed up bulk operations)."""
        return tool_batch_refresh(off)

    # ── streams ──────────────────────────────────────────────────────────

    @tool()
    def list_all_streams() -> list[str]:
        """List all stream names in the flowsheet."""
        return tool_list_all_streams()

    @tool()
    def get_stream(name: str) -> dict:
        """Read stream output properties (temp, pressure, flows, etc.).

        Every value comes with its unit in "units" (e.g. res_temp -> "F"),
        the file's unit set in "unit_set", and "connections" names the
        source and destination blocks and whether the stream is a feed,
        product or internal stream.
        """
        return tool_get_stream(name)

    @tool()
    def get_streams(names: list[str] | None = None, fields: list[str] | None = None,
                    composition: str | None = "MOLEFRAC") -> dict:
        """Stream table for many streams in ONE call (prefer this over repeated
        get_stream). Default columns: TEMP_OUT, PRES_OUT, VFRAC_OUT, MOLEFLMX,
        MASSFLMX, VOLFLMX, SOURCE, DESTINATION; units listed once in "units".
        names: subset of streams (default all). fields: other Aspen result
        names. composition: MOLEFRAC | MASSFRAC | MOLEFLOW | MASSFLOW | None,
        values in the order of "components". Needs results (run first)."""
        return tool_get_streams(names, fields, composition)

    @tool()
    def get_stream_composition_info(name: str) -> dict:
        """Get stream composition metadata (COMPTYPE, MW, flows)."""
        return tool_get_stream_composition_info(name)

    @tool()
    def set_stream_param(stream_name: str, param: str, value: float, basis: str | None = None) -> str:
        """Set a stream input parameter (TEMP, PRES, TOTAL, or component with BASIS).

        ⚠️  Aspen 物流参数必须通过此工具设置，不能直接用 set_param。
            自动处理 MIXED 子节点写入逻辑。

        Common params: TEMP (温度), PRES (压力), TOTAL (总流量).
        basis: 可选——MOLE-FLOW, MASS-FLOW, MOLE-FRAC, MASS-FRAC.
        Unit is determined by the current Unit-Set.
        """
        return tool_set_stream_param(stream_name, param, value, basis)

    @tool()
    def set_stream_composition(stream_name: str, component: str, flow: float) -> str:
        """Set a component's molar flow in a stream.

        NOTE: IDs over 8 chars get truncated (PROPYLENE -> PROPYLEN).
        Use list_components() to see actual labels.

        Args:
            stream_name: Stream name.
            component: Component label (confirmed via list_components).
            flow: Molar flow (unit depends on Unit-Set).
        """
        return tool_set_stream_composition(stream_name, component, flow)

    @tool()
    def set_stream_composition_batch(stream_name: str, components: dict[str, float],
                                     basis: str = "MOLE-FLOW",
                                     total_flow: float | None = None) -> str:
        """Batch-set stream composition with BASIS control and optional total flow.

        Handles BASIS switching, all components, and total flow in one call.
        Use this instead of calling set_stream_composition repeatedly.

        Args:
            stream_name: Stream name (e.g. 'FEED').
            components: {component_id: value} dict.
            basis: MOLE-FLOW (default), MASS-FLOW, MOLE-FRAC, MASS-FRAC.
            total_flow: Required when basis is a fraction (e.g. MOLE-FRAC).

        Examples:
            set_stream_composition_batch("FEED", {"ETHANOL": 50, "WATER": 50})
            set_stream_composition_batch("FEED", {"ETHANOL": 0.5, "WATER": 0.5},
                                         basis="MOLE-FRAC", total_flow=100)
        """
        return tool_set_stream_composition_batch(stream_name, components, basis, total_flow)

    @tool()
    def add_stream(name: str) -> str:
        """Add a new stream to the flowsheet."""
        return tool_add_stream(name)

    @tool()
    def remove_stream(name: str) -> str:
        """Remove a stream from the flowsheet."""
        return tool_remove_stream(name)

    @tool()
    def connect(source_block: str, dest_block: str, stream_name: str | None = None,
                  source_port: str | None = None, dest_port: str | None = None) -> str:
        """Connect source_block to dest_block via an auto-created or specified stream.

        Auto-creates the stream if it doesn't exist.
        Default ports: P(OUT) on source, F(IN) on destination.
        Override with source_port/dest_port for non-standard ports
        (e.g. V(OUT) for FLASH2 vapor, L(OUT) for FLASH2 liquid).
        """
        return tool_connect(source_block, dest_block, stream_name, source_port, dest_port)

    @tool()
    def connect_port(block_name: str, port_name: str, stream_name: str) -> str:
        """Connect a stream to a single block port.

        APPEND mode: does NOT clear port. Multiple streams on same port OK.
        If stream is already connected, does nothing.
        NOTE: Re-open .apw to refresh visual connections.
        Use list_block_ports to see available ports.
        """
        return tool_connect_port(block_name, port_name, stream_name)

    @tool()
    def disconnect(stream_name: str) -> str:
        """Disconnect a stream from all ports and remove it.
        
        Now uses a snapshot-first algorithm to safely handle partial failures.
        Scans all connections first, removes from ports one-by-one,
        and only removes from the Streams collection if all port removals succeeded.
        This prevents crashes on remove_block() after a failed disconnect.
        """
        return tool_disconnect(stream_name)

    @tool()
    def list_block_ports(block_name: str) -> str:
        """List available ports on a block and which streams are connected."""
        return tool_list_block_ports(block_name)

    # ── blocks ───────────────────────────────────────────────────────────

    @tool()
    def list_all_blocks() -> list[str]:
        """List all block names in the flowsheet."""
        return tool_list_all_blocks()

    @tool()
    def get_block(name: str, detail: str = "summary") -> dict:
        """Read block specification and results.

        detail="summary" (default): type, the input values that are set, scalar
        results, units, connections. detail="full": every node incl. unset
        inputs, profiles and subobjects (large).
        "units" gives the unit of each value per section (input/output/...),
        "unit_set" the file's unit set, and "connections" lists the block's
        inlet and outlet streams with their ports.
        """
        return tool_get_block(name, detail)

    @tool()
    def set_param(block_name: str, param: str, value: str | float) -> str:
        """Set a block parameter value.

        Only for block parameters (TEMP, PRES, HEATOPT, etc.).
        Do NOT use for stream parameters -- use set_stream_param instead.
        """
        return tool_set_param(block_name, param, value)

    @tool()
    def add_block(name: str, block_type: str) -> str:
        """Add a block (HEATER, MIXER, RGIBBS, RPLUG, RCSTR, RSTOIC, etc).

        RGIBBS: just TEMP+PRES, no RXN_ID needed.
        RPLUG/RCSTR: use insert_row + set_value for RXN_ID.
        RStoic: use setup_block_reaction() for block-level stoichiometry.
        """
        result = tool_add_block(name, block_type)
        if result.startswith("Block '"):
            cache_block_type(name, block_type)
        return result

    @tool()
    def remove_block(name: str) -> str:
        """Remove a block from the flowsheet.

        IMPORTANT: Disconnect all connected streams first with disconnect(),
        then remove the block. Wrong order can crash the COM server.
        Use list_block_ports(name) to see active connections.
        """
        uncache_block_type(name)
        return tool_remove_block(name)

    @tool()
    def block_status(name: str) -> dict:
        """Read block convergence status (BLKSTAT, PER_ERROR, PROPSTAT, BLKMSG).

        BLKSTAT: 0=OK (success), 1=converged, 2=not converged (ran but diverged), 3=warning.
        BLKSTAT=0 is the normal success state in Aspen v15.
        BLKMSG has the actual Aspen error text (more useful than BLKSTAT).
        """
        return tool_block_status(name)

    @tool()
    def explore(path: str) -> dict:
        """Explore the Aspen Plus object tree at a backslash path (e.g. Data\\Properties)."""
        return tool_explore(path)

    # ── components / property ───────────────────────────────────────────────

    @tool()
    def list_components() -> list[str]:
        """List all components in the simulation."""
        return tool_list_components()

    @tool()
    def add_component(component_id: str) -> str:
        """Add a component to the simulation (e.g. WATER, ETHANOL).

        NOTE: IDs over 8 chars get truncated (PROPYLENE -> PROPYLEN).
        Use list_components() after adding to see the actual label.
        Column 2 (type) is auto-filled by Aspen.
        """
        return tool_add_component(component_id)

    @tool()
    def remove_component(component_id: str) -> str:
        """Remove a component from the simulation."""
        return tool_remove_component(component_id)

    @tool()
    def get_property_method() -> str:
        """Get the current global property method (e.g. PENG-ROB, NRTL)."""
        return tool_get_property_method()

    @tool()
    def set_property_method(method: str) -> str:
        """Set the global property method (e.g. NRTL, PENG-ROB, UNIQUAC, IDEAL)."""
        return tool_set_property_method(method)

    # ── reactions ───────────────────────────────────────────────────────────

    @tool()
    def add_reaction_set(name: str, reaction_type: str = "POWERLAW") -> str:
        """Create a new reaction set (POWERLAW, LHHW, GENERAL, EQUILIBRIUM)."""
        return tool_add_reaction_set(name, reaction_type)

    @tool()
    def remove_reaction_set(name: str) -> str:
        """Remove a reaction set and all its reactions."""
        return tool_remove_reaction_set(name)

    @tool()
    def add_reaction(
        reaction_set: str,
        reaction_no: int,
        reactants: dict[str, float],
        products: dict[str, float],
        phase: str = "L",
        exponents: dict[str, float] | None = None,
    ) -> str:
        r"""Add a reaction with stoichiometry to a reaction set.

        Args:
            reaction_set: Reaction set name (e.g. R-1).
            reaction_no: Reaction number (usually 1).
            reactants: {component_id: coefficient}, e.g. {"ETHYLENE": 1, "WATER": 1}
            products: {component_id: coefficient}, e.g. {"ETHANOL": 1}
            phase: 'L' (liquid) or 'V' (vapor).
            exponents: {component_id: exponent}. Defaults to abs(reactant coeff).

            NOTE: Assign to RPLUG/RCSTR:
              insert_row(r"\Data\Blocks\R-1\Input\RXN_ID")
              set_value(r"\Data\Blocks\R-1\Input\RXN_ID\#0", "R-1")
        """
        return tool_add_reaction(reaction_set, reaction_no, reactants, products, phase, exponents)

    @tool()
    def remove_reaction(reaction_set: str, reaction_no: int) -> str:
        """Remove a single reaction from a reaction set."""
        return tool_remove_reaction(reaction_set, reaction_no)

    @tool()
    def list_reaction_sets() -> list[str]:
        """List all reaction sets."""
        return tool_list_reaction_sets()

    @tool()
    def setup_block_reaction(
        block_name: str,
        reaction_no: int = 1,
        temperature: float | None = None,
        pressure: float | None = None,
        reactants: dict[str, float] | None = None,
        products: dict[str, float] | None = None,
        key_component: str | None = None,
        conversion: float | None = None,
    ) -> str:
        """Set up a stoichiometric reaction inside a block (RStoic).

        Block-level internal stoichiometry via COEF/COEF1/CONV tables,
        NOT external reaction sets (those are for RCSTR/RPlug).

        Supports RStoic. N reactions = N rows -- do NOT insert extra empty rows.
        Use after add_block + set_param(TEMP/PRES).

        For REquil (no CONV) or RYield (MOLE_YIELD), use manual
        insert_row + set_label + set_value pattern instead.

        Args:
            block_name: Block name (e.g. R-1).
            reaction_no: Reaction number (1-based).
            temperature: Operating temperature (C). Sets SPEC_OPT=TP.
            pressure: Operating pressure (bar).
            reactants: {component_id: coefficient}, e.g. {"ETHYLENE": 1, "WATER": 1}
            products: {component_id: coefficient}, e.g. {"ETHANOL": 1}
            key_component: Key reactant for conversion (defaults to first reactant).
            conversion: Fractional conversion of key component (0.0-1.0).

            NOTE: Coefficients should be positive - the tool auto-negates
            for reactants and sets them positive for products.
        """
        return tool_setup_block_reaction(
            block_name, reaction_no, temperature, pressure,
            reactants, products, key_component, conversion,
        )

    # ── flowsheet topology ───────────────────────────────────────────────

    @tool()
    def flowsheet_topology() -> str:
        """Show the flowsheet topology: source --[stream]--> destination."""
        return tool_flowsheet_topology()

    @tool()
    def add_side_duty(block_name: str, stage: int, duty: float) -> str:
        """Add/update a side heater/cooler duty on a RadFrac stage."""
        return tool_add_side_duty(block_name, stage, duty)

    @tool()
    def remove_side_duty(block_name: str, stage: int) -> str:
        """Remove a side duty from a RadFrac stage."""
        return tool_remove_side_duty(block_name, stage)

    # ── generic path access ──────────────────────────────────────────────

    @tool()
    def get_value(path: str) -> str:
        """Read a value by backslash path (e.g. \\Data\\Streams\\S1\\Output\\RES_TEMP)."""
        return tool_get_value(path)

    @tool()
    def set_value(path: str, value: str | float, unit: str | None = None) -> str:
        """Write a value by backslash path (e.g. \\Data\\Blocks\\B1\\Input\\TEMP)."""
        return tool_set_value(path, value, unit)

    @tool()
    def insert_row(path: str, dimension: int = 0) -> str:
        r"""Insert a new row in a table-type node.

        CRITICAL for RPLUG/RCSTR: RXN_ID starts empty (0 rows).
        You MUST insert_row BEFORE set_value:
          insert_row("\Data\Blocks\R-1\Input\RXN_ID")
          set_value("\Data\Blocks\R-1\Input\RXN_ID\#0", "R-1")

        Args:
            path: Backslash path to the table node.
            dimension: Table dimension (default 0).
        """
        return tool_insert_row(path, dimension)

    # ── analysis ─────────────────────────────────────────────────────────

    @tool()
    def sensitivity(
        block_name: str,
        variable: str,
        values: list[float],
        unit: str = "",
    ) -> dict:
        """Manual sensitivity: sweep a block variable and re-run."""
        return tool_sensitivity(block_name, variable, values, unit)

    @tool()
    def export_report_file(file_path: str) -> str:
        """Export the simulation report to a .rep file."""
        return tool_export_report_file(file_path)

    @tool()
    def diagnose(keywords: list[str]) -> str:
        """Diagnose convergence issues: live status + knowledge base search.

        BLKSTAT=0 = OK (normal). BLKSTAT=2 = not converged (ran but diverged).
        BLKSTAT=2 = not converged (ran but diverged).
        BLKMSG has the actual Aspen error text.

        Args:
            keywords: Keywords to search the knowledge base
                      (e.g. ["Wegstein"], ["COLUMN DRIES UP"], ["NRTL"]).
        """
        return tool_diagnose(keywords)

    @tool()
    def search_convergence_knowledge(keywords: list[str]) -> list[dict]:
        """Search convergence troubleshooting knowledge base (verbose).

        Also searches convergence method guide and common error table.
        Use diagnose() for a human-readable report with live status.
        """
        return tool_search_convergence_knowledge(keywords)

    @tool()
    def generate_input_summary(file_path: str, mode: int = 0) -> str:
        """Generate an input summary file (.bkp) for debugging.
        
        Args:
            file_path: Output file path (.bkp).
            mode: 0=input summary, 1=full backup, 4=input, 5=input+graphics.
        """
        return tool_generate_input_summary(file_path, mode)

    @tool()
    def readback(file_path: str, mode: int = 0) -> str:
        """Read back a .bkp file into the current simulation.

        Use after editing a .bkp file generated by generate_input_summary().
        This is the reliable way to add utility definitions via COM.

        Args:
            file_path: Path to .bkp file.
            mode: 0=input summary (default), 1=full backup.
        """
        return tool_readback(file_path, mode)

    @tool()
    def find_incomplete_inputs(thorough: bool = False) -> str:
        """Scan the simulation for incomplete input nodes.

        Uses smart categorization per block type:
        - Reads SPEC_OPT to determine the current operating mode
        - Groups params into Critical / Mode-irrelevant / Optional
        - Critical params are the ones that truly need filling for the current mode
        - Mode-irrelevant params can be ignored (only matter if mode changes)

        For unknown block types, lists all active-but-unset params as before.
        CC Nodes/Output/User Table are filtered out.
        Blocks that Aspen itself marks input-complete are skipped unless
        thorough=True (then their optional params are listed too).
        """
        return tool_find_incomplete_inputs(thorough)

    # -- tear streams -------------------------------------------------------

    # ── flowsheeting objects: design specs, calculators ──────────────────

    @tool()
    def add_design_spec(
        name: str,
        defines: list[dict],
        spec: str,
        target: float | str,
        tolerance: float | str,
        vary: dict,
        lower: float,
        upper: float,
        step_size: float | None = None,
        max_step_size: float | None = None,
    ) -> str:
        """Create a Design Spec: vary one input until spec = target ± tolerance.

        defines: sampled variables, e.g.
          [{"name": "XMCH", "vartype": "MOLE-FRAC", "stream": "3", "component": "MCH"}]
          [{"name": "QREB", "vartype": "BLOCK-VAR", "block": "B1", "sentence": "RESULTS",
            "variable": "REB-DUTY"}]
          Fields: name (Fortran name, <= 8 chars), vartype, block, stream, substream
          (default MIXED), component, sentence, variable, id1-id3, element, propset,
          paramno, units.
        spec: Fortran expression of the defines, e.g. "XMCH".
        target, tolerance: numbers or Fortran expressions, e.g. 0.98 and 0.0001.
        vary: the manipulated input, same fields without name, e.g.
          {"vartype": "BLOCK-VAR", "block": "B1", "sentence": "COL-SPECS", "variable": "MOLE-RR"}
          {"vartype": "STREAM-VAR", "stream": "1", "variable": "TEMP"}
        lower, upper: bounds of the vary in the file's units.
        Values are checked by Aspen in order vartype → sentence → variable; an
        invalid combination is reported and the half-built spec is removed.
        """
        return tool_add_design_spec(name, defines, spec, target, tolerance, vary,
                                    lower, upper, step_size, max_step_size)

    @tool()
    def add_calculator(
        name: str,
        defines: list[dict],
        fortran: list[str] | str,
        declarations: list[str] | str | None = None,
    ) -> str:
        """Create a Calculator block that runs Fortran on sampled variables.

        defines: like add_design_spec, plus "direction": "import" (read, default)
          or "export" (written by the calculator, e.g. a block input). Example:
          [{"name": "TFEED", "vartype": "STREAM-VAR", "stream": "1", "variable": "TEMP",
            "direction": "import"},
           {"name": "TB1", "vartype": "BLOCK-VAR", "block": "B1", "sentence": "PARAM",
            "variable": "PRES", "direction": "export"}]
        fortran: statements, one per line, e.g. ["TB1 = TFEED/10.0 + 14.7"]. Lines
          are stored in Aspen's form (prefixed with "F" and spaces) automatically.
        declarations: optional Fortran declarations, e.g. ["REAL*8 K"].
        Aspen places the calculator in the sequence from its imports and exports.
        """
        return tool_add_calculator(name, defines, fortran, declarations)

    @tool()
    def add_sensitivity(
        name: str,
        varies: list[dict],
        tabulate: list[str] | str,
        defines: list[dict] | None = None,
    ) -> str:
        """Create an Aspen Sensitivity block (Model Analysis Tools) that Aspen runs itself.

        varies: 1-5 manipulated inputs, each like
          {"vartype": "STREAM-VAR", "stream": "2", "variable": "MOLE-FLOW",
           "lower": 1200, "upper": 2000, "points": 9}
          (use "increment" instead of "points" for a fixed step).
        defines: variables to sample, same format as add_design_spec, e.g.
          [{"name": "XMCH", "vartype": "MOLE-FRAC", "stream": "3", "component": "MCH"}]
        tabulate: expressions to tabulate, e.g. ["XMCH"] or ["XMCH*100"].
        After a run, get_flowsheeting_object('sensitivity', name) returns the table.
        """
        return tool_add_sensitivity(name, varies, tabulate, defines)

    @tool()
    def add_constraint(
        name: str,
        defines: list[dict],
        expression: str,
        operator: str,
        bound: float | str,
        tolerance: float | str,
    ) -> str:
        """Create a Constraint for optimizations: expression OPERATOR bound ± tolerance.

        operator: GE (>=), LE (<=) or EQ (=). defines as in add_design_spec.
        Reference it by name in add_optimization(constraints=[...]).
        """
        return tool_add_constraint(name, defines, expression, operator, bound, tolerance)

    @tool()
    def add_optimization(
        name: str,
        defines: list[dict],
        objective: str,
        sense: str,
        varies: list[dict],
        constraints: list[str] | None = None,
        fortran: list[str] | str | None = None,
    ) -> str:
        """Create an Aspen Optimization: maximize or minimize an objective by varying inputs.

        defines: sampled variables (as in add_design_spec).
        objective: Fortran expression of the defines, e.g. "QREB" or "-PROFIT".
        sense: "maximize" or "minimize".
        varies: each like {"vartype": "BLOCK-VAR", "block": "B1", "sentence": "COL-SPECS",
          "variable": "MOLE-RR", "lower": 1, "upper": 10} (optional "step_size").
        constraints: names of constraints made with add_constraint.
        fortran: optional Fortran lines run before the objective is evaluated.
        """
        return tool_add_optimization(name, defines, objective, sense, varies, constraints, fortran)

    @tool()
    def add_transfer(name: str, source: dict, destinations: list[dict]) -> str:
        """Create a Transfer block that copies one variable's value to other inputs.

        source: {"vartype": "BLOCK-VAR", "block": "SEG-1", "sentence": "PARAM",
                 "variable": "IN-DIAM"}
        destinations: list of the same shape, e.g. the same variable in SEG-2, SEG-3.
        """
        return tool_add_transfer(name, source, destinations)

    @tool()
    def list_flowsheeting_objects() -> dict:
        """List design specs, calculators, transfers, sensitivities, optimizations
        and constraints in the simulation."""
        return tool_list_flowsheeting_objects()

    @tool()
    def get_flowsheeting_object(kind: str, name: str) -> dict:
        """Read a flowsheeting object's input and results (kind: design-spec,
        calculator, transfer, sensitivity, optimization, constraint)."""
        return tool_get_flowsheeting_object(kind, name)

    @tool()
    def remove_flowsheeting_object(kind: str, name: str) -> str:
        """Delete a design spec, calculator, transfer, sensitivity, optimization or
        constraint by kind and name."""
        return tool_remove_flowsheeting_object(kind, name)

    @tool()
    def get_layout() -> dict:
        """Read block and stream positions on the flowsheet drawing.

        Positions are not in the COM tree, so the working copy is saved as .bkp
        and its graphics section is read. Units are Aspen drawing units (x right, y up).
        """
        return tool_get_layout()

    @tool()
    def export_backup(chunk: int = 0, token: str | None = None, chunk_chars: int | None = None) -> dict | str:
        """Send the open simulation to the client as a full .bkp backup, for clients that cannot
        read this PC's disk (a viewer page, a remote chat).

        The working copy is saved as .bkp (as get_layout does) and returned gzip-compressed and
        base64-encoded in "data", split into parts. Call without arguments for part 0; it returns
        {name, path, token, chunk, chunks, bytes, sha256, encoding, data}. For the other parts call
        export_backup(chunk=i, token=<token>). Join the parts, base64-decode, then gunzip.
        chunk_chars sets the part size in characters (20,000 to 900,000; default 400,000).
        A document attached from the GUI is never saved: it is sent only from a .bkp on disk.
        """
        return tool_export_backup(chunk, token, chunk_chars)

    @tool()
    def import_backup(name: str, data: str, chunk: int = 0, chunks: int = 1, token: str | None = None) -> str:
        """Receive a .bkp backup from the client and open it, for clients that cannot write to
        this PC's disk.

        data is the file gzip-compressed then base64-encoded (plain base64 also works). A large
        file is sent in several calls with the same token, chunk = 0..chunks-1. After the last
        part the file is written to the work folder (imports) and opened like open_file: as a
        working copy with its own change log. The log records the name, size and hash, not the data.
        """
        return tool_import_backup(name, data, chunk, chunks, token)

    @tool()
    def move_blocks(moves: dict, relative: bool = False, move_terminals: bool = True) -> str:
        """Move blocks on the flowsheet drawing.

        moves: {"B1": [x, y]} absolute positions, or [dx, dy] offsets with relative=True.
        Streams attached to a moved block follow it: feeds/products move rigidly
        (move_terminals=False keeps their free ends in place), and a stream between
        two blocks has only the moved block's end shifted.
        Works on the working copy: saves it as .bkp, edits the drawing, reopens it.
        Refused on a document attached from the GUI.
        """
        return tool_move_blocks(moves, relative, move_terminals)

    @tool()
    def list_edr_exchangers() -> dict:
        """List HeatX blocks with their EDR (.edr) file and key rigorous results:
        area ratio, pressure drops, nozzle rho-v2 check, vibration, TEMA type."""
        return tool_list_edr_exchangers()

    @tool()
    def get_edr(block: str, names: list[str] | None = None) -> dict:
        """Read one rigorous HeatX's EDR results and geometry (shell ID, tubes, length,
        baffles, nozzles). names: extra EDR scalar/array names to return, e.g.
        ["ExcessSurfDirty", "NozActualIDTS"]."""
        return tool_get_edr(block, names)

    @tool()
    def set_edr_inputs(block: str, scalars: dict | None = None, arrays: dict | None = None) -> str:
        """Edit the EDR geometry of a rigorous HeatX in the working copy.

        scalars: {"TubeLng": 53.63, "BafSpcCC": 6.0} (values in the file's units, see get_edr).
        arrays: {"NozActualIDSS": {"0": 1.049}, "NozActualODSS": {"0": 1.315}}
                (index 0 = inlet, 1 = outlet; SS = shell side, TS = tube side).
        Then run reinit_and_run. Converting a HeatX to rigorous mode still needs the GUI.
        """
        return tool_set_edr_inputs(block, scalars, arrays)

    @tool()
    def get_utility_costs() -> dict:
        """Utility cost and CO2 totals (Results Summary > Utility-Sum) and per-utility
        usage/cost. Needs utilities defined and a run. Capital cost (Economic
        Evaluation) and Energy Analyzer are not scriptable on V15."""
        return tool_get_utility_costs()

    @tool()
    def add_binary_analysis(name: str, comp1: str, comp2: str, kind: str = "TXY",
                            pressures: list[float] | float | None = None,
                            temperatures: list[float] | float | None = None,
                            units: str | None = None, points: int = 11,
                            basis: str = "MOLEFRAC", property_method: str | None = None) -> str:
        """Create a binary property analysis (Txy at given pressures, or Pxy at given
        temperatures) over x(comp1) = 0..1 in `points` steps. units: pressure unit for
        TXY (default atm) or temperature unit for PXY (default C). Run, then
        get_property_analysis(name)."""
        return tool_add_binary_analysis(name, comp1, comp2, kind, pressures, temperatures,
                                        units, points, basis, property_method)

    @tool()
    def add_pure_analysis(name: str, prop: str | list[str], components: list[str], t_lower: float,
                          t_upper: float, points: int = 11, t_units: str | None = None,
                          pressure: float = 1.0, p_units: str | None = None,
                          property_method: str | None = None,
                          phases: list[str] | None = None) -> str:
        """Create a pure-component property analysis (prop: one or more of CP, CPIG, DHVL,
        PL, RHO, MU...) over a temperature range at one pressure. phases: VAPOR, LIQUID, SOLID...
        (default LIQUID). t_units default: the file's unit set."""
        return tool_add_pure_analysis(name, prop, components, t_lower, t_upper, points,
                                      t_units, pressure, p_units, property_method,
                                      phases or ["LIQUID"])

    @tool()
    def get_property_analysis(name: str) -> dict:
        """Read a property analysis result table (columns such as "TEMP TOTAL",
        "MOLEFRAC(C,N) TOLUENE", "KVL TOTAL TOLUENE"; vapour y = K*x added for binaries)."""
        return tool_get_property_analysis(name)

    @tool()
    def get_estimation_results(component: str | None = None) -> dict:
        """Property estimation (PCES) results: estimated constants (TC, PC, ZC...) and
        T-dependent parameters (CPIG, PLXANT...) with methods, plus the estimation
        switches (UNCHOICE=NO means constants are not estimated at all)."""
        return tool_get_estimation_results(component)

    @tool()
    def set_estimation_method(component: str, param: str, method: str = "DEFINITI") -> str:
        """Have Aspen estimate one pure-component constant (e.g. ZC by DEFINITI, TC by
        JOBACK). Also switches pure-constant estimation on if it was off."""
        return tool_set_estimation_method(component, param, method)

    @tool()
    def set_run_class(run_class: str) -> str:
        """Set the run type: FLOWSHEET, PROP (property analysis), PCES (estimation) or
        DRS / REGRESSION (data regression; makes Properties > Regression available)."""
        return tool_set_run_class(run_class)

    @tool()
    def get_regression(case: str | None = None) -> dict:
        """List data regression cases, or read one: settings, parameter rows with
        initial and regressed values, objective function and deviations per data set."""
        return tool_get_regression(case)

    @tool()
    def add_regression_data(name: str, components: list[str], points: list[list] | None = None,
                            std_dev: list | None = None, statespec: str = "TPXY",
                            data_type: str = "EQUILIBRIUM") -> dict:
        """Create an experimental data set for regression (statespec TPXY, TXY, PXY, TPX...).
        Call first without points to get the column order (e.g. TEMPERATURE C, PRESSURE
        mmHg, X ETOAC, X ETHANOL, Y ETOAC, Y ETHANOL), then with points as one list per
        point in that order. std_dev: one value per column (e.g. 0.1, "0.1%"). Needs DRS."""
        return tool_add_regression_data(name, components, points, std_dev, statespec, data_type)

    @tool()
    def add_regression_case(name: str, data_sets: dict, params: list[dict],
                            property_method: str | None = None, evaluate_only: bool = False) -> str:
        """Create a data regression case. data_sets: {"VLE1": 1.0} (weights). params:
        [{"param": "NRTL", "element": 1, "i": "ETOAC", "j": "ETHANOL"},
         {"param": "NRTL", "element": 1, "i": "ETHANOL", "j": "ETOAC"}, ...]
        (optional initial/lower/upper). Run, then get_regression(name)."""
        return tool_add_regression_case(name, data_sets, params, property_method, evaluate_only)

    @tool()
    def list_tear_streams() -> list[str]:
        """List all tear streams in the simulation (recycle loops)."""
        return tool_list_tear_streams()

    @tool()
    def set_tear_estimate(stream_name: str, temp: float | None = None,
                           pres: float | None = None,
                           total_flow: float | None = None) -> str:
        """Set initial estimate for a tear (recycle) stream.

        Args:
            stream_name: Tear stream name.
            temp: Estimated temperature (C).
            pres: Estimated pressure (bar).
            total_flow: Estimated total molar flow (kmol/hr).
        """
        return tool_set_tear_estimate(stream_name, temp, pres, total_flow)

    # -- simulation warnings -------------------------------------------------

    @tool()
    def simulation_warnings() -> list[str]:
        """Scan for common config issues (pressure mismatch, unconnected feeds)."""
        return tool_simulation_warnings()

    @tool()
    def probe_f4() -> str:
        """Deep probe Aspen COM for F4/NextRequiredInput methods."""
        return tool_probe_f4()

    @tool()
    def validate_block(block_name: str) -> str:
        """Check block validation status (Engine.Ready, input completeness, errors)."""
        return tool_validate_block(block_name)

    @tool()
    def fill_trivial_params() -> str:
        """Fill trivial/meaningless active-but-unset parameters across all blocks.

        Many parameters show up in find_incomplete_inputs() because they are
        "active" (i7=1) but never filled — they are COM infrastructure, UI
        artifacts, estimation placeholders, or dynamic/holdup params irrelevant
        to steady-state simulation. This function fills them with safe defaults
        (0 for numbers, "" for strings) so that subsequent diagnostics only
        show the truly important missing parameters.
        """
        return tool_fill_trivial_params()

    @tool()
    def deep_probe(block_name: str = "") -> str:
        """Deep probe a block's input node properties for validation info."""
        return tool_deep_probe(block_name)

    # -- fsplit ---------------------------------------------------------------

    @tool()
    def configure_fsplit(block_name: str, outlet_name: str, frac: float) -> str:
        """Add/configure a second product outlet on an FSPLIT block.

        Args:
            block_name: FSPLIT block name (e.g. S-1).
            outlet_name: Product stream name (e.g. RECYCLE).
            frac: Split fraction (0.0-1.0) for this outlet.
        """
        return tool_configure_fsplit(block_name, outlet_name, frac)

    @tool()
    def list_all_ports() -> str:
        """List all block ports and connected streams across the entire flowsheet.

        One-command overview of every block, port names, and connected streams.
        Use before connect() to see available ports, or before disconnect().
        """
        return tool_list_all_ports()


    # -- column configuration ---------------------------------------------------

    @tool()
    def set_column_stages(block_name: str, nstage: int) -> str:
        """Set the number of stages on a RadFrac / ABSBR1 column.

        NSTAGE is the total number of theoretical stages (including
        condenser and reboiler if present).

        Args:
            block_name: Column block name (e.g. 'HPD', 'C1').
            nstage: Number of stages (integer >= 2).
        """
        return tool_set_column_stages(block_name, nstage)

    @tool()
    def set_condenser_type(block_name: str, condenser_type: str) -> str:
        """Set the condenser type on a RadFrac column.

        Args:
            block_name: Column block name.
            condenser_type: One of 'NONE', 'TOTAL', 'PARTIAL-V',
                            'PARTIAL-L', 'PARTIAL-VL'.
        """
        return tool_set_condenser_type(block_name, condenser_type)

    @tool()
    def set_reboiler_type(block_name: str, reboiler_type: str) -> str:
        """Set the reboiler type on a RadFrac column.

        Args:
            block_name: Column block name.
            reboiler_type: One of 'NONE', 'KETTLE', 'THERMOSIPHON',
                           'INTERNALS', 'FIRED'.
        """
        return tool_set_reboiler_type(block_name, reboiler_type)

    @tool()
    def set_feed_stage(block_name: str, stream_name: str, stage: int) -> str:
        """Set the feed stage for a stream entering a column.

        The stream must already be connected to the column via connect()
        or connect_port().

        Args:
            block_name: Column block name.
            stream_name: Feed stream name.
            stage: Stage number (1 = top, NSTAGE = bottom).
        """
        return tool_set_feed_stage(block_name, stream_name, stage)

    @tool()
    def set_product_stage(block_name: str, stream_name: str,
                           stage: int, phase: str = "L") -> str:
        """Set the product draw stage and phase for a column product stream.

        Args:
            block_name: Column block name.
            stream_name: Product stream name.
            stage: Stage number from which to draw.
            phase: 'L' (liquid, default) or 'V' (vapor).
        """
        return tool_set_product_stage(block_name, stream_name, stage, phase)

    @tool()
    def set_column_pressure(block_name: str, top_pres: float,
                             dp_stage: float | None = None) -> str:
        """Set the column pressure profile.

        Args:
            block_name: Column block name.
            top_pres: Pressure at the top stage (in current unit-set, e.g. bar).
            dp_stage: Optional pressure drop per stage. If omitted, constant
                      pressure is assumed.
        """
        return tool_set_column_pressure(block_name, top_pres, dp_stage)

    # ── column internals (trays / packing, hydraulics, height) ───────────

    @tool()
    def list_column_internals(block_name: str, config: str | None = None) -> dict:
        """Show a RadFrac's Column Internals: configurations, sections
        (stages, tray/packing, spacing, diameter, deck, efficiency) and results."""
        return tool_list_column_internals(block_name, config)

    @tool()
    def add_column_internals(block_name: str, config: str = "INT-1") -> str:
        """Create a Column Internals configuration (INT-1...) and make it active."""
        return tool_add_column_internals(block_name, config)

    @tool()
    def add_internals_section(block_name: str, section: str, stage_start: int,
                              stage_end: int, internal_type: str = "TRAY",
                              config: str | None = None) -> str:
        """Add a section (e.g. CS-1, stages 2..N-1) to the active internals.

        With a condenser the first tray is stage 2; with a kettle reboiler
        the last tray is NSTAGE-1. internal_type: TRAY or PACKING.
        """
        return tool_add_internals_section(block_name, section, stage_start, stage_end,
                                          internal_type, config)

    @tool()
    def remove_internals_section(block_name: str, section: str,
                                 config: str | None = None) -> str:
        """Remove a section from the Column Internals."""
        return tool_remove_internals_section(block_name, section, config)

    @tool()
    def configure_tray_section(block_name: str, section: str, tray_type: str = "SIEVE",
                               n_passes: int = 1, tray_spacing_m: float | None = None,
                               mode: str = "INTER-SIZING", diameter_m: float | None = None,
                               deck_thickness: str | None = None,
                               deck_thickness_mm: float | None = None,
                               weir_height_mm: float | None = None,
                               hole_diameter_mm: float | None = None,
                               hole_area_fraction: float | None = None,
                               downcomer_clearance_mm: float | None = None,
                               overall_efficiency: float | None = None,
                               foaming_factor: float | None = None,
                               update_pressure: bool | None = None,
                               config: str | None = None) -> str:
        """Set tray geometry for a section.

        mode INTER-SIZING sizes the diameter for the flooding target;
        RATING needs diameter_m and reports flooding / downcomer backup.
        deck_thickness: '10 GAUGE' (carbon steel), '12 GAUGE', '14 GAUGE' (SS), 'OTHER'.
        overall_efficiency = theoretical stages / real trays (sets tray count/height).
        update_pressure=True lets the hydraulics set the column pressure profile.
        """
        return tool_configure_tray_section(
            block_name, section, tray_type, n_passes, tray_spacing_m, mode, diameter_m,
            deck_thickness, deck_thickness_mm, weir_height_mm, hole_diameter_mm,
            hole_area_fraction, downcomer_clearance_mm, overall_efficiency,
            foaming_factor, update_pressure, config)

    @tool()
    def configure_packed_section(block_name: str, section: str, packing_type: str,
                                 vendor: str | None = None, material: str | None = None,
                                 size: str | None = None,
                                 packed_height_m: float | None = None,
                                 hetp_m: float | None = None, mode: str = "INTER-SIZING",
                                 diameter_m: float | None = None,
                                 update_pressure: bool | None = None,
                                 config: str | None = None) -> str:
        """Set a packed section, e.g. MELLAPAK / SULZER / STANDARD / 250Y."""
        return tool_configure_packed_section(block_name, section, packing_type, vendor,
                                             material, size, packed_height_m, hetp_m, mode,
                                             diameter_m, update_pressure, config)

    @tool()
    def set_internals_param(block_name: str, section: str | None, param: str,
                            value: str | float | int, config: str | None = None) -> str:
        """Set any Column Internals input CA_xxx (section-level, or config-level
        when section is None). Options are validated against Aspen's list."""
        return tool_set_internals_param(block_name, section, param, value, config)

    @tool()
    def describe_internals_params(block_name: str, name_filter: str = "",
                                  config: str | None = None) -> list[dict]:
        """List CA_xxx internals inputs with Aspen's description, unit, options
        and current value (filter by substring, e.g. 'WEIR', 'DC', 'DECK')."""
        return tool_describe_internals_params(block_name, name_filter, config)

    @tool()
    def get_column_hydraulics(block_name: str, config: str | None = None,
                              per_stage: bool = False) -> dict:
        """Column Internals results per section (diameter, % flood, downcomer
        backup, pressure drop, height); per_stage=True adds stage profiles."""
        return tool_get_column_hydraulics(block_name, config, per_stage)

    @tool()
    def oconnell_efficiency(block_name: str, light_key: str, heavy_key: str,
                            stage_from: int | None = None,
                            stage_to: int | None = None) -> dict:
        """Overall tray efficiency by O'Connell from the converged profiles
        (alpha LK/HK and liquid viscosity), with the real tray count."""
        return tool_oconnell_efficiency(block_name, light_key, heavy_key,
                                        stage_from, stage_to)

    @tool()
    def column_height_estimate(block_name: str, top_space_m: float = 1.0,
                               bottom_space_m: float | None = None,
                               sump_residence_min: float = 5.0,
                               feed_extra_spacing: float = 0.5,
                               config: str | None = None) -> dict:
        """Tangent-to-tangent height and L/D from the internals (trays from
        CA_EFF and spacing, packed heights, top space and a sized sump)."""
        return tool_column_height_estimate(block_name, top_space_m, bottom_space_m,
                                           sump_residence_min, feed_extra_spacing, config)

    @tool()
    def resize_column_stages(block_name: str, nstage: int,
                             feed_stages: dict[str, int] | None = None,
                             update_internals: bool = True) -> str:
        """Change NSTAGE and keep feed/product stages and internals sections consistent."""
        return tool_resize_column_stages(block_name, nstage, feed_stages, update_internals)

        # -- sensitivity advanced ------------------------------------------------

    @tool()
    def sensitivity_advanced(
        block_name: str,
        variable: str,
        values: list[float],
        linked_params: dict[str, float] | None = None,
        targets: list[str] | None = None,
        feed_stream: str | None = None,
        feed_temp: float | None = None,
        feed_pres: float | None = None,
        feed_composition: dict[str, float] | None = None,
        title: str = "",
    ) -> dict:
        """Sweep a block variable with linked params and collect results."""
        return tool_sensitivity_advanced(
            block_name, variable, values, linked_params, targets,
            feed_stream, feed_temp, feed_pres, feed_composition, title,
        )



    # -- table label helper ------------------------------------------------

    @tool()
    def set_label(path: str, index: int, label: str, dimension: int = 0) -> str:
        r"""Set a label on a table-type node at a given dimension and index.

        Used for setting row/column labels in 2D tables (e.g. COEF, COEF1, CONV).
        Example: set_label(r'Data\Blocks\R1\Input\CONV', index=0, label='1')
        """
        from .tools._common import set_table_label
        from .com_bridge import aspen
        ok = aspen.call(lambda: set_table_label(aspen._app.RootModel(""), path, dimension, index, label))
        return f"Label set: [{dimension},{index}] = '{label}'" if ok else f"Failed to set label"

    # -- trace --------------------------------------------------------------

    @tool()
    def trace_start() -> str:
        """Start recording COM call trace (for debugging differences between GUI and MCP operations)."""
        from .com_bridge import aspen
        return aspen.trace_start()

    @tool()
    def trace_stop() -> list:
        """Stop recording COM call trace and return the log."""
        from .com_bridge import aspen
        result = aspen.trace_stop()
        return result

    # -- cache / call log ---------------------------------------------------

    @tool()
    def get_call_log(limit: int = 20) -> list[dict]:
        """Show recent tool call history (up to 200 saved)."""
        return tool_get_call_log(limit)

    @tool()
    def clear_call_log() -> str:
        """Clear the tool call history."""
        return tool_clear_call_log()

    @tool()
    def get_sensitivity_history() -> list[dict]:
        """Show all saved sensitivity analysis results."""
        return tool_get_sensitivity_history()

    @tool()
    def clear_sensitivity_cache() -> str:
        """Clear all cached sensitivity results."""
        return tool_clear_sensitivity_cache()

    # -- utilities -------------------------------------------------------------

    @tool()
    def add_utility(utility_name: str, utility_type: str,
                    block_name: str | None = None,
                    params: dict | None = None) -> str:
        """Add a utility (WATER, STEAM, ELECTRICITY, etc.) with full configuration.

        WARNING: NEVER set UTILITY_ID via set_param() -- it corrupts the
        simulation state irreversibly. Always use this tool instead.

        All parameters are set atomically. Optionally assign to a block.

        Valid utility_type values: WATER, STEAM, ELECTRICITY, REFRIGERANT, FUEL.

        Common params by type:
          WATER:        TIN, TOUT, PRES, VFRAC(=0), CALOPT(=DUTY)
          STEAM:        PRES, VFRAC(=1), TIN, TOUT, or DEGSUP_OUT
          ELECTRICITY:  CALOPT(=DUTY)

        Example:
          add_utility('CHW-01', 'WATER', 'COOLER', {'TIN':5, 'TOUT':15, 'PRES':0.4})
          add_utility('LPS-01', 'STEAM', 'ASSI-REB', {'PRES':0.5, 'VFRAC':1})
          add_utility('ELEC-01', 'ELECTRICITY', 'COMP')
        """
        return tool_add_utility(utility_name, utility_type, block_name, params)

    @tool()
    def batch_add_utilities(utilities: list[dict]) -> str:
        """Create multiple utilities in a single atomic COM call.

        Each dict must have 'name' and 'type'. Optional keys: 'block', 'params'.

        This bypasses the Aspen engine's incremental-validation issue where
        multiple Add() calls each trigger a validation pass. By doing all
        Add() calls in one COM apartment dispatch, the engine only sees
        the final complete state once.

        Example:
          batch_add_utilities([
            {"name": "CHW-01", "type": "WATER", "block": "COOLER",
             "params": {"TIN":2, "TOUT":7, "PRES":0.4, "VFRAC":0}},
            {"name": "LPS-01", "type": "STEAM", "block": "ASSI-REB",
             "params": {"PRES":0.5, "VFRAC":1, "TIN":152, "TOUT":152}},
            {"name": "ELEC-01", "type": "ELECTRICITY", "block": "COMP"},
          ])
        """
        return tool_batch_add_utilities(utilities)

    @tool()
    def list_utilities() -> list[str]:
        """List all defined utilities."""
        return tool_list_utilities()

    @tool()
    def get_utility(name: str) -> dict:
        """Read a utility's input and output parameters."""
        return tool_get_utility(name)

    @tool()
    def remove_utility(name: str) -> str:
        """Remove a utility. Clears UTILITY_ID/COND_UTIL/REB_UTIL on all blocks, then removes the node.

        Also clears column condenser/reboiler references (COND_UTIL/REB_UTIL).
        After removing, call find_incomplete_inputs() to verify.
        """
        return tool_remove_utility(name)

    # -- help ----------------------------------------------------------------

    @tool()
    def help(topic: str | None = None) -> str:
        """Get detailed usage guide for Aspen MCP workflows.

        Topics: workflow-basic, workflow-from-scratch, workflow-reaction,
                block-reaction, deletion-order, com-recovery, stream-params,
                reaction-manual, component-facts, tips, pitfalls, dev-pattern,
                attribute-values, set-params, diagnostics,
                fill-trivial-params, com-sta-conflict, utilities, quick-start.

        Workflow rule: ALWAYS run find_incomplete_inputs() before reinit_and_run().

          diagnostics       -- find_incomplete_inputs (smart categorization), validate_block, diagnose
          fill-trivial-params -- fill infrastructure/UI-artifact params with safe defaults
          attribute-values -- COM metadata index meanings (i2, i3, i7, i11, i19)
          set-params       -- unit hints + range display on set_param/set_stream_param
          list-all-ports   -- one-command view of every block ports and connected streams
          block-reaction   -- setup stoichiometric reactions in RStoic blocks
          utilities        -- add utilities (WATER, STEAM, ELECTRICITY) safely
          quick-start      -- one-page overview of every tool and workflow

        Call without arguments to list all topics.
        """
        return get_help(topic)

    logger.info("All tools registered")
    return mcp


mcp_server = create_server()


def main() -> None:
    """Entry point: connect to Aspen and run the MCP server."""
    mcp_server.run(transport="stdio")


if __name__ == "__main__":
    main()
