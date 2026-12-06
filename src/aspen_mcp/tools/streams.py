"""Stream tools: list, get, set params, composition, connect.

All COM operations run inside aspen.call() lambdas on the dedicated
COM apartment thread.
"""

from __future__ import annotations

from typing import Any

from ..com_bridge import aspen
from .. import snapshot
from .connectivity import stream_connections
from .units import SKIP_KEYS, collect_values_and_units, read_unit_set

_STREAM_RESULT_KEYS = [
    "RES_TEMP", "RES_PRES", "RES_VFRAC", "RES_MASSFLOW",
    "RES_MOLEFLOW", "RES_VOLFLOW", "MW", "COMPTYPE",
]
_STREAM_META_KEYS = ["SOURCE", "DESTINATION", "FULLSOURCE", "FULLDEST"]


def _walk(root, *parts):
    node = root
    for p in parts:
        try:
            node = node.Elements(p)
        except Exception:
            return None
    return node


def _collect_values_on_com(node: Any, max_keys: int = 80) -> dict[str, Any]:
    """Return {Name: Value} for every scalar child of *node* (on COM thread)."""
    data: dict[str, Any] = {}
    seen = 0
    for i in range(10_000):
        try:
            c = node.Elements(i)
        except Exception:
            break
        if c is None:
            break
        if c.ValueType == 0:
            continue
        data[c.Name] = c.Value
        seen += 1
        if seen >= max_keys:
            break
    return data


def _ensure_parent(tree, *parts):
    """Ensure a path exists, creating nodes as needed."""
    node = tree
    for p in parts:
        try:
            n = node.Elements(p)
            if n is None:
                raise Exception("none")
            node = n
        except Exception:
            try:
                node.Elements.Add(p)
                node = node.Elements(p)
            except Exception:
                name = parts[-1] if len(parts) > 0 else p
                try:
                    if name == "Blocks":
                        node.Elements.Add("_d_!MIXER")
                        node = node.Elements("Blocks")
                        node.Elements.Remove("_d_")
                        return node
                    elif name == "Streams":
                        node.Elements.Add("_d_")
                        node = node.Elements("Streams")
                        node.Elements.Remove("_d_")
                        return node
                except Exception:
                    pass
                return None
    return node


def tool_list_all_streams() -> list[str]:
    """List all stream names in the flowsheet."""
    try:
        def impl():
            tree = aspen._app.RootModel("")
            streams_node = _walk(tree, "Data", "Streams")
            if streams_node is None:
                return ["(no streams node)"]
            names = []
            for i in range(10000):
                try:
                    c = streams_node.Elements(i)
                except Exception:
                    break
                if c is None:
                    break
                names.append(c.Name)
            return names
        return aspen.call(impl)
    except Exception as exc:
        return [f"Error: {exc}"]


def cached_block_ports() -> list[dict]:
    """All block ports, walked once per model state (on COM thread).

    The walk touches every port of every block, so it is cached until the
    next write tool (see snapshot.memo)."""
    return snapshot.memo("ports", lambda: _get_block_ports_on_com() or [])


def _stream_from_snapshot(name: str, snap: dict) -> dict[str, Any] | None:
    entry = snap["streams"].get(name)
    if entry is None:
        return None
    fields = entry["fields"]
    result: dict[str, Any] = {"name": name}
    units: dict[str, str] = {}
    values, value_units = snapshot.scalars(fields)
    for k in _STREAM_RESULT_KEYS + _STREAM_META_KEYS:
        if k in values:
            result[k.lower()] = values[k]
            if k in value_units:
                units[k.lower()] = value_units[k]
    remaining = {k: v for k, v in values.items()
                 if k not in _STREAM_RESULT_KEYS + _STREAM_META_KEYS and k not in SKIP_KEYS}
    if remaining:
        result["output"] = remaining
        for k in remaining:
            if k in value_units:
                units[k] = value_units[k]
    for phase_key, out_key in (("X", "mole_frac_liq"), ("Y", "mole_frac_vap")):
        v = fields.get(phase_key, {}).get("v")
        if isinstance(v, dict) and any(x for x in v.values()):
            result[out_key] = v
    result["units"] = units
    result["read_from"] = "results snapshot"
    return result


def tool_get_stream(name: str) -> dict[str, Any]:
    """Read stream properties — temperature, pressure, flows, and composition.

    Returns top-level keys: res_temp, res_pres, res_vfrac, res_massflow,
    res_moleflow, res_volflow, mw, comptype, destination.
    Plus mole_frac_liq (liquid mole fractions) and
    mole_frac_vap (vapor mole fractions) when available.

    Also returns:
      units        {key: unit} for every value above that has a unit
                   (keys under "output" use their Aspen names), e.g. "F", "psia".
      unit_set     the global input/output unit sets when Aspen exposes them.
      connections  {"source": {block, port} | None,
                    "destination": {block, port} | None,
                    "role": "internal" | "feed" | "product" | "unconnected"}
    """
    try:
        snap = snapshot.get()
        fast = _stream_from_snapshot(name, snap) if snap else None
        if fast is not None:
            def extras():
                unit_set = read_unit_set(aspen._app.RootModel(""))
                try:
                    conn = stream_connections(cached_block_ports(), name)
                    return unit_set, conn, None
                except Exception as exc:
                    return unit_set, None, str(exc)
            unit_set, conn, conn_err = aspen.call(extras)
            if unit_set:
                fast["unit_set"] = unit_set
            if conn is not None:
                fast["connections"] = conn
            else:
                fast["connections_error"] = conn_err
            return fast

        def impl():
            result: dict[str, Any] = {"name": name}
            units: dict[str, str] = {}
            tree = aspen._app.RootModel("")
            out = _walk(tree, "Data", "Streams", name, "Output")
            if out is not None:
                all_vals, all_units = collect_values_and_units(out)
                for k in _STREAM_RESULT_KEYS + _STREAM_META_KEYS:
                    if k in all_vals:
                        result[k.lower()] = all_vals[k]
                        if k in all_units:
                            units[k.lower()] = all_units[k]
                remaining = {k: v for k, v in all_vals.items()
                             if k not in _STREAM_RESULT_KEYS + _STREAM_META_KEYS
                             and k not in SKIP_KEYS}
                if remaining:
                    result["output"] = remaining
                    for k in remaining:
                        if k in all_units:
                            units[k] = all_units[k]
                if all_vals.get("Unit Set"):
                    result["stream_unit_set"] = all_vals["Unit Set"]
            else:
                result["output_error"] = "No Output node"
            result["units"] = units
            unit_set = read_unit_set(tree)
            if unit_set:
                result["unit_set"] = unit_set

            try:
                ports = cached_block_ports()
                result["connections"] = stream_connections(ports, name)
            except Exception as exc:
                result["connections_error"] = str(exc)

            # Read liquid and vapor mole fractions if available
            tree = aspen._app.RootModel("")
            for phase_key, out_key in [("X", "mole_frac_liq"), ("Y", "mole_frac_vap")]:
                phase_node = _walk(tree, "Data", "Streams", name, "Output", phase_key)
                if phase_node is not None:
                    comps = {}
                    for ci in range(100):
                        try:
                            cc = phase_node.Elements(ci)
                        except Exception:
                            break
                        if cc is None:
                            break
                        if cc.ValueType != 0:
                            comps[cc.Name] = cc.Value
                    if comps:
                        result[out_key] = comps

            return result
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}


def tool_get_stream_composition_info(name: str) -> dict[str, Any]:
    """Return known stream composition metadata."""
    try:
        def impl():
            result: dict[str, Any] = {"stream": name}
            tree = aspen._app.RootModel("")
            out = _walk(tree, "Data", "Streams", name, "Output")
            if out is None:
                return {"error": f"Stream '{name}' not found"}
            for k in ("COMPTYPE", "MW", "RES_MOLEFLOW", "RES_MASSFLOW", "SOURCE", "DESTINATION"):
                node = _walk(tree, "Data", "Streams", name, "Output", k)
                if node is not None:
                    result[k.lower()] = node.Value
            return result
        return aspen.call(impl)
    except Exception as exc:
        return {"error": str(exc)}


def tool_set_stream_param(stream_name: str, param: str, value: float, basis: str | None = None) -> str:
    """Set a stream input parameter (TEMP, PRES, TOTAL, or component flow).

    Auto-handles MIXED sub-node writing. Response auto-reports unit
    via .UnitString (e.g. [C], [bar], [kmol/hr]).

    Args:
        stream_name: Stream name (e.g. "S1", "FEED").
        param: TEMP, PRES, TOTAL, VFRAC, or a component ID.
        value: Numeric value. Unit is determined by current Unit-Set
               (response auto-shows [unit] like [C] or [bar]).
        basis: For component flow, e.g. MOLE-FLOW, MASS-FLOW,
               MOLE-FRAC, MASS-FRAC. Required for component flow.

    Note: Use set_param() for BLOCK parameters, NOT this tool.
    Streams and blocks have separate parameter trees in Aspen COM.
    """
    try:
        if basis is not None:
            basis_norm = basis.upper().replace("-", "").replace("_", "")
            if basis_norm in ("MOLEFLOW", "MOLE"):
                basis_val = "MOLE-FLOW"
            elif basis_norm in ("MASSFLOW", "MASS"):
                basis_val = "MASS-FLOW"
            elif basis_norm in ("MOLEFRAC", "MOLE-FRACTION"):
                basis_val = "MOLE-FRAC"
            elif basis_norm in ("MASSFRAC", "MASS-FRACTION"):
                basis_val = "MASS-FRAC"
            else:
                return f"Invalid basis '{basis}'. Valid: MOLE-FLOW, MASS-FLOW, MOLE-FRAC, MASS-FRAC"
            flow_path = rf"\Data\Streams\{stream_name}\Input\FLOW\MIXED"
            err = aspen.set_node_attribute(flow_path, 13, basis_val)
            if err:
                return f"Warning: could not set BASIS: {err}"

        ok = aspen.set_stream_param(stream_name, param, value)
        if ok:
            msg = f"Stream '{stream_name}' {param} = {value}"
            # Try to read unit info from the node
            try:
                def read_stream_unit():
                    tree = aspen._app.RootModel("")
                    node = _walk(tree, "Data", "Streams", stream_name, "Input", param)
                    if node is not None:
                        try:
                            u = node.UnitString
                            if u:
                                return str(u)
                        except:
                            pass
                    return ""
                unit_str = aspen.call(read_stream_unit)
                if unit_str:
                    msg += f" [{unit_str}]"
            except Exception:
                pass
            if basis:
                msg += f" (BASIS={basis_val})"
            return msg
        return f"Error: stream '{stream_name}' or param '{param}' not found"
    except Exception as exc:
        return f"Error: {exc}"


def tool_set_stream_composition(stream_name: str, component: str, flow: float) -> str:
    """Set a component's molar flow in a stream.

    Args:
        stream_name: Stream name.
        component: Component label (use list_components() to confirm
                   actual label, as IDs over 8 chars get truncated).
        flow: Molar flow (unit depends on current Unit-Set, typically kmol/hr).

    Note: Confirm the component label with list_components() first,
    as Aspen truncates IDs > 8 chars internally (e.g. PROPYLENE -> PROPYLEN).
    """
    try:
        ok = aspen.set_stream_composition(stream_name, component, flow)
        if ok:
            return f"Stream '{stream_name}' component '{component}' flow = {flow}"
        return f"Error: component '{component}' not found in stream '{stream_name}'"
    except Exception as exc:
        return f"Error: {exc}"


def tool_add_stream(name: str) -> str:
    """Add a new stream via Elements collection."""
    try:
        def impl():
            tree = aspen._app.RootModel("")
            str_node = _walk(tree, "Data", "Streams")
            if str_node is None:
                str_node = _ensure_parent(tree, "Data", "Streams")
                if str_node is None:
                    return f"Error: Cannot create Streams node"
            str_node.Elements.Add(name)
            return f"Stream '{name}' added"
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


def tool_set_stream_composition_batch(stream_name: str, components: dict[str, float],
                                      basis: str = "MOLE-FLOW",
                                      total_flow: float | None = None) -> str:
    """Batch-set stream composition with BASIS control and optional total flow.

    Args:
        stream_name: Stream name (e.g. 'FEED').
        components: {component_id: value} dict.
        basis: MOLE-FLOW (default), MASS-FLOW, MOLE-FRAC, MASS-FRAC.
        total_flow: Required when basis is a fraction (e.g. MOLE-FRAC).
    """
    try:
        basis_norm = basis.upper().replace("-", "").replace("_", "")
        if basis_norm in ("MOLEFLOW", "MOLE"):
            basis_val = "MOLE-FLOW"
        elif basis_norm in ("MASSFLOW", "MASS"):
            basis_val = "MASS-FLOW"
        elif basis_norm in ("MOLEFRAC", "MOLE-FRACTION"):
            basis_val = "MOLE-FRAC"
        elif basis_norm in ("MASSFRAC", "MASS-FRACTION"):
            basis_val = "MASS-FRAC"
        else:
            return f"Invalid basis '{basis}'. Valid: MOLE-FLOW, MASS-FLOW, MOLE-FRAC, MASS-FRAC"

        is_frac = "FRAC" in basis_val

        flow_path = rf"\Data\Streams\{stream_name}\Input\FLOW\MIXED"
        err = aspen.set_node_attribute(flow_path, 13, basis_val)
        if err:
            return f"Error setting BASIS: {err}"

        if is_frac and total_flow is None:
            return f"Error: {basis_val} requires total_flow parameter."

        if total_flow is not None:
            aspen.set_stream_param(stream_name, "TOTAL", total_flow)

        results = []
        for comp, val in components.items():
            ok = aspen.set_stream_composition(stream_name, comp, val)
            results.append(f"{comp}={val}" if ok else f"{comp}=FAILED")

        msg = f"Stream '{stream_name}' composition set (BASIS={basis_val}): {', '.join(results)}"
        if total_flow is not None:
            msg += f", total_flow={total_flow}"
        return msg
    except Exception as exc:
        return f"Error: {exc}"


def tool_remove_stream(name: str) -> str:
    """Remove a stream via Elements.Remove."""
    try:
        def impl():
            tree = aspen._app.RootModel("")
            str_elems = _walk(tree, "Data", "Streams").Elements
            str_elems.Remove(name)
            return f"Stream '{name}' removed"
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


def _get_block_ports_on_com() -> list[dict] | None:
    """Return list of {block, name, count, streams} for all block ports (on COM thread)."""
    tree = aspen._app.RootModel("")
    blocks_node = _walk(tree, "Data", "Blocks")
    if blocks_node is None:
        return None
    all_ports: list[dict] = []
    for bi in range(500):
        try:
            block = blocks_node.Elements(bi)
        except Exception:
            break
        if block is None:
            break
        block_name = block.Name
        try:
            ports_node = block.Elements("Ports")
        except Exception:
            continue
        for pi in range(50):
            try:
                p = ports_node.Elements(pi)
            except Exception:
                break
            if p is None:
                break
            els = p.Elements
            streams = []
            for j in range(els.Count):
                try:
                    streams.append(els.Item(j).Name)
                except Exception:
                    break
            all_ports.append({"block": block_name, "name": p.Name, "count": els.Count, "streams": streams})
    return all_ports


def _connect_port_on_com(block_name: str, port_name: str, stream_name: str) -> str:
    """Connect a stream to a specific block port (on COM thread).

    APPEND mode (does NOT clear+add). Checks if the stream is already
    connected; only adds if not. Allows multiple streams on the same
    port (e.g. multiple feeds into MIXER F(IN)).

    NOTE: Manipulates Ports collection (data layer), not the graphical
    flowsheet. Re-open .apw to refresh visual connections.
    """
    tree = aspen._app.RootModel("")
    block = _walk(tree, "Data", "Blocks", block_name)
    if block is None:
        return f"Block '{block_name}' not found"
    try:
        ports_node = block.Elements("Ports")
    except Exception:
        return f"No Ports on block '{block_name}'"
    try:
        port = ports_node.Elements(port_name)
    except Exception:
        return f"Port '{port_name}' not found on block '{block_name}'"
    if port is None:
        return f"Port '{port_name}' not found on block '{block_name}'"
    port_els = port.Elements
    
    # Check if the stream is already connected to this port
    already_connected = False
    for i in range(port_els.Count):
        try:
            if port_els.Item(i).Name == stream_name:
                already_connected = True
                break
        except Exception:
            pass
    
    if already_connected:
        return f"Stream '{stream_name}' already connected to {block_name}:{port_name}"
    
    port_els.Add(stream_name)
    return f"Stream '{stream_name}' connected to {block_name}:{port_name}"


def tool_connect(source_block: str, dest_block: str, stream_name: str | None = None,
                    source_port: str | None = None, dest_port: str | None = None) -> str:
    """Connect source_block to dest_block via an auto-created or specified stream.

    Args:
        source_block: Name of the source block (or "FEED" for a feed stream).
        dest_block: Name of the destination block.
        stream_name: Auto-generated if not given.
        source_port: Default "P(OUT)" for blocks. Feed streams have no source port.
        dest_port: Default "F(IN)" for blocks.
    """
    if stream_name is None:
        stream_name = f"{source_block}-{dest_block}"
    if source_port is None:
        source_port = "P(OUT)"
    if dest_port is None:
        dest_port = "F(IN)"

    try:
        def impl():
            # Ensure stream exists
            tree = aspen._app.RootModel("")
            if _walk(tree, "Data", "Streams", stream_name) is None:
                str_elems = _walk(tree, "Data", "Streams").Elements
                str_elems.Add(stream_name)

            r1 = _connect_port_on_com(source_block, source_port, stream_name)
            if "Error" in r1:
                return f"Connect failed at source: {r1}"
            r2 = _connect_port_on_com(dest_block, dest_port, stream_name)
            if "Error" in r2:
                return f"Connect failed at dest: {r2}"
            return f"Connected {source_block}:{source_port} --[{stream_name}]--> {dest_block}:{dest_port}"
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


def tool_connect_port(block_name: str, port_name: str, stream_name: str) -> str:
    """Connect a stream to one block port (granular control)."""
    try:
        def impl():
            tree = aspen._app.RootModel("")
            if _walk(tree, "Data", "Streams", stream_name) is None:
                str_elems = _walk(tree, "Data", "Streams").Elements
                str_elems.Add(stream_name)
            return _connect_port_on_com(block_name, port_name, stream_name)
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


def tool_disconnect(stream_name: str) -> str:
    """Disconnect a stream from all ports and remove it.

    Safety: snapshots ALL connections FIRST, then removes from ports one
    by one collecting errors, and only removes from the Streams collection
    if at least one port removal succeeded.  Never leaves the stream in a
    half-disconnected state that could crash remove_block().
    """
    try:
        def impl():
            tree = aspen._app.RootModel("")
            blocks_node = _walk(tree, "Data", "Blocks")
            if blocks_node is None:
                return "Error: blocks node not found"

            # Phase 1: snapshot — find every (block, port) this stream lives on
            connections: list[tuple] = []
            for bi in range(500):
                try:
                    block = blocks_node.Elements(bi)
                except Exception:
                    break
                if block is None:
                    break
                try:
                    ports_node = block.Elements("Ports")
                except Exception:
                    continue
                for pi in range(30):
                    try:
                        port = ports_node.Elements(pi)
                    except Exception:
                        break
                    if port is None:
                        break
                    try:
                        port_els = port.Elements
                    except Exception:
                        continue
                    for k in range(port_els.Count):
                        try:
                            item = port_els.Item(k)
                            if item.Name == stream_name:
                                connections.append((block, port, port_els, k))
                                break
                        except Exception:
                            break

            # Phase 2: remove from ports (best-effort, collect errors)
            disconnected: list[str] = []
            failures: list[str] = []
            for block, port, port_els, idx in connections:
                try:
                    port_els.Remove(idx)
                    disconnected.append(f"{block.Name}:{port.Name}")
                except Exception as exc:
                    failures.append(f"{block.Name}:{port.Name}")

            # Phase 3: remove from Streams collection
            # Only if at least 1 port removal succeeded, so we don't orphan
            # the stream reference in the collection.
            str_removed = False
            if not failures:
                try:
                    str_elems = _walk(tree, "Data", "Streams").Elements
                    str_elems.Remove(stream_name)
                    str_removed = True
                except Exception:
                    pass

            # Build result message
            parts = []
            if disconnected:
                parts.append(f"disconnected from {', '.join(disconnected)}")
            if failures:
                parts.append(f"FAILED on {', '.join(failures)}")
            if str_removed:
                parts.append("and removed")
            elif not failures and not disconnected:
                parts.append("was not connected to any block")
            else:
                parts.append("(kept in Streams collection — see failures above)")

            return f"Stream '{stream_name}' " + ", ".join(parts)
        _ensure_blocks_node()
        return aspen.call(impl)
    except Exception as exc:
        return f"Error disconnecting stream '{stream_name}': {exc}"

def _ensure_blocks_node():
    """Re-create Data/Blocks node if Aspen auto-removed it."""
    def impl():
        tree = aspen._app.RootModel("")
        data = _walk(tree, "Data")
        if data is None:
            return False
        blks = _walk(tree, "Data", "Blocks")
        if blks is not None:
            return True
        try:
            data.Elements.Add("Blocks")
            return True
        except Exception:
            return False
    return aspen.call(impl)


def tool_list_block_ports(block_name: str) -> str:
    """List all ports on a block and which streams are connected."""
    try:
        def impl():
            tree = aspen._app.RootModel("")
            block = _walk(tree, "Data", "Blocks", block_name)
            if block is None:
                return f"Block '{block_name}' not found"
            try:
                ports_node = block.Elements("Ports")
            except Exception:
                return f"Block '{block_name}' has no ports"
            lines = [f"Ports for block '{block_name}':"]
            for pi in range(50):
                try:
                    p = ports_node.Elements(pi)
                except Exception:
                    break
                if p is None:
                    break
                els = p.Elements
                streams = []
                for j in range(els.Count):
                    try:
                        streams.append(els.Item(j).Name)
                    except Exception:
                        break
                streams_str = ", ".join(streams) if streams else "(empty)"
                lines.append(f"  {p.Name} -> [{streams_str}]")
            return "\n".join(lines)
        return aspen.call(impl)
    except Exception as exc:
        return f"Error: {exc}"


_TABLE_FIELDS = ["TEMP_OUT", "PRES_OUT", "VFRAC_OUT", "MOLEFLMX", "MASSFLMX", "VOLFLMX",
                 "SOURCE", "DESTINATION"]
_COMPOSITION_BASES = ("MOLEFRAC", "MASSFRAC", "MOLEFLOW", "MASSFLOW")


def tool_get_streams(names: list[str] | None = None, fields: list[str] | None = None,
                     composition: str | None = "MOLEFRAC") -> dict[str, Any]:
    """Stream table for many streams in one call, from the results snapshot.

    Units are given once per field. *fields* are Aspen result names
    (default: T, P, vapor fraction, mole/mass/volume flow, source,
    destination). *composition* is MOLEFRAC, MASSFRAC, MOLEFLOW, MASSFLOW
    or None; component values are listed in the order of "components".
    """
    try:
        cols = [f.upper() for f in (fields or _TABLE_FIELDS)]
        basis = composition.upper() if composition else None
        if basis and basis not in _COMPOSITION_BASES:
            return {"error": f"composition must be one of {_COMPOSITION_BASES} or None"}
        snap = snapshot.get()
        read_from = "results snapshot"
        if snap is None:
            # Aspen refuses the export on a file that has not been run in this
            # session; read just the requested fields over COM instead.
            snap = {"streams": aspen.call(lambda: _table_fields_on_com(names, cols, basis))}
            read_from = "COM (per field; results snapshot unavailable: %s)" % snapshot.last_error
        streams = snap["streams"]
        wanted = list(names) if names else list(streams)
        missing = [n for n in wanted if n not in streams]
        units: dict[str, str] = {}
        components: list[str] | None = None
        rows: dict[str, Any] = {}
        unknown: set[str] = set()
        for n in wanted:
            if n not in streams:
                continue
            f = streams[n]["fields"]
            row: dict[str, Any] = {}
            for c in cols:
                if c not in f:
                    unknown.add(c)
                    continue
                row[c] = f[c].get("v")
                if f[c].get("u"):
                    units[c] = f[c]["u"]
            if basis and basis in f and isinstance(f[basis].get("v"), dict):
                comp = f[basis]["v"]
                if components is None:
                    components = list(comp)
                row[basis] = [comp.get(k) for k in components]
                if f[basis].get("u"):
                    units[basis] = f[basis]["u"]
            rows[n] = row
        out: dict[str, Any] = {"units": units, "streams": rows, "read_from": read_from}
        if components:
            out["components"] = components
        if missing:
            out["not_in_snapshot"] = missing
        if unknown:
            some = next(iter(streams.values()))["fields"] if streams else {}
            out["unknown_fields"] = sorted(unknown)
            out["available_fields"] = sorted(some)
        return out
    except Exception as exc:
        return {"error": str(exc)}


def _has_children(node: Any) -> bool:
    try:
        return node.Elements.Count > 0
    except Exception:
        return False


def _leaf(node: Any) -> Any:
    """The value node for a result field: stream results such as TEMP_OUT are
    indexed by substream in the COM tree (TEMP_OUT\\MIXED), and the indexed
    node's own Value is not the result."""
    for _ in range(3):
        if node is None or not _has_children(node):
            return node
        mixed = _walk(node, "MIXED")
        node = mixed if mixed is not None else None
    return None


def _table_fields_on_com(names: list[str] | None, cols: list[str],
                         basis: str | None) -> dict[str, Any]:
    """Snapshot-shaped {stream: {"fields": ...}} with only the requested fields (COM thread)."""
    from .units import iter_children, node_unit
    tree = aspen._app.RootModel("")
    snode = _walk(tree, "Data", "Streams")
    all_names = list(names) if names else [c.Name for c in iter_children(snode)]
    out: dict[str, Any] = {}
    for n in all_names:
        o = _walk(tree, "Data", "Streams", n, "Output")
        if o is None:
            continue
        fields: dict[str, Any] = {}
        for c in cols:
            child = _leaf(_walk(o, c))
            if child is None:
                continue
            f: dict[str, Any] = {"v": child.Value}
            u = node_unit(child)
            if u:
                f["u"] = u
            fields[c] = f
        if basis:
            node = _walk(o, basis)
            mixed = _walk(node, "MIXED") if node is not None else None
            kids = list(iter_children(mixed if mixed is not None else node))
            comp = {k.Name: k.Value for k in kids if not _has_children(k)}
            if comp:
                f = {"v": comp}
                u = node_unit(kids[0])
                if u:
                    f["u"] = u
                fields[basis] = f
        out[n] = {"fields": fields}
    return out
