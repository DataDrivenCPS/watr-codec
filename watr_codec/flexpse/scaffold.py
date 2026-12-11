"""Render an editable FlexPSE model from selected components and RDF topology."""

import keyword
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pyomo.environ as pyo
from flexcore.exceptions import FlexConfigError
from flexops import Mixer, PlantBlock, SISOBlock, Splitter
from flexops.core.serialize import to_jsonable
from flexops.properties import PROPERTY_PACKAGES
from pyomo.core.expr.numvalue import NumericValue
from rdflib import RDF, RDFS, Namespace, URIRef

from ._rdf import load_model
from .catalog import make_registry, package_registry, select_classes
from .defaults import apply_model_defaults
from .shapes import FLEX
from .topology import S223, connections223, infer_topology
from .workspace import Workspace

WATR = Namespace("https://watermetadata.org/ontology/watr#")
ROLE_NOTES = {
    WATR.MixingBasin: "Consider a Mixer and Tank for flow and storage. Choose how to model mixing power.",
    WATR.AerationBasin: "Consider a Tank and Splitter. Choose a model for aeration and its power draw.",
    WATR.Clarifier: "Choose a separation model and define the effluent, recycle, and waste outlets.",
    WATR.Valve: "Choose whether to model valve control or pressure loss.",
    WATR.Tank: "Consider a Tank if one inlet, one outlet, and liquid storage fit this equipment.",
}


@dataclass(frozen=True)
class _Reference:
    iri: str


def _local_name(node):
    return str(node).rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def _names(nodes, reserved):
    names = {}
    for node in sorted(nodes):
        base = re.sub(r"\W", "_", _local_name(node))
        if not base.isidentifier() or base.startswith("_") or keyword.iskeyword(base):
            base = f"rdf_{base}"
        name = base
        number = 2
        while name in reserved:
            name = f"{base}_{number}"
            number += 1
        names[str(node)] = name
        reserved.add(name)
    return names


def _value_source(value, packages):
    if isinstance(value, _Reference):
        if value.iri not in packages:
            raise ValueError(f"Declare a usable property package for {value.iri}.")
        return f"model.{packages[value.iri]}"
    if isinstance(value, list):
        return "[" + ", ".join(_value_source(item, packages) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(f"{key!r}: {_value_source(item, packages)}" for key, item in value.items())
            + "}"
        )
    plain = to_jsonable(value, where="a construction argument")
    if isinstance(value, NumericValue) and isinstance(plain, dict):
        return f"parse_quantity({plain!r})"
    return repr(plain)


def _declaration(target, constructor, kwargs, packages):
    if not kwargs:
        return [f"{target} = {constructor}()"]
    # Keep options on separate lines so the generated Python is easy to edit.
    if any(not key.isidentifier() or keyword.iskeyword(key) for key in kwargs):
        return [f"{target} = {constructor}(**{_value_source(kwargs, packages)})"]
    args = [f"    {key}={_value_source(value, packages)}," for key, value in kwargs.items()]
    return [f"{target} = {constructor}(", *args, ")"]


def _source_comment(data, node):
    label = data.value(node, RDFS.label)
    text = str(node) if label is None else f"{label} ({node})"
    return "# " + " ".join(text.split())


def _unit_sections(data, classes, names, configs, failures, packages):
    lines = []
    built = set()
    for iri, name in names.items():
        node = URIRef(iri)
        target = f"model.plant.{name}"
        lines.append(_source_comment(data, node))
        cls = classes.get(node)
        types = set(data.objects(node, RDF.type))
        pump_candidate = bool(types & {WATR.Pump, S223.Pump})
        if cls is not None and iri in configs:
            try:
                declaration = _declaration(
                    target, f"unit_models.{cls.__name__}", configs[iri][1], packages
                )
            except (FlexConfigError, ValueError) as error:
                lines.append("# TODO: " + " ".join(str(error).split()))
            else:
                lines.extend([*declaration, ""])
                built.add(iri)
                continue
        if cls is not None:
            for explanation in failures.get(iri, []):
                lines.append(f"# TODO: {explanation.splitlines()[0]}")
        elif pump_candidate:
            lines.append(
                "# Candidate model: Pump. Supply a property package and choose a power relation."
            )
        else:
            notes = [ROLE_NOTES[kind] for kind in sorted(types) if kind in ROLE_NOTES]
            lines.extend(
                f"# TODO: {note}"
                for note in notes or ["Choose a FlexPSE model for this equipment."]
            )
        if cls is not None or pump_candidate:
            class_name = cls.__name__ if cls is not None else "Pump"
            if class_name == "Pump":
                lines.extend(
                    [
                        f"# {target} = unit_models.Pump(",
                        "#     property_package=...,",
                        "#     power_relation=...,  # 'constant_intensity' or 'hydraulic'",
                        "#     energy_intensity=...,  # for constant_intensity",
                        "#     efficiency=...,        # for hydraulic",
                        "# )",
                    ]
                )
            else:
                lines.append(f"# {target} = unit_models.{class_name}(...)")
        elif WATR.MixingBasin in types:
            lines.extend(
                [
                    f"# {target}_mixer = unit_models.Mixer(property_package=..., inlet_names=...)",
                    f"# {target} = unit_models.Tank(property_package=..., max_volume=...)",
                ]
            )
        elif WATR.AerationBasin in types:
            lines.extend(
                [
                    f"# {target} = unit_models.Tank(property_package=..., max_volume=...)",
                    f"# {target}_splitter = unit_models.Splitter(property_package=..., outlet_names=...)",
                ]
            )
        boundary_ports = [
            _local_name(port)
            for port in sorted(data.objects(node, S223.hasConnectionPoint))
            if (None, S223.connectsAt, port) not in data
            and (port, S223.connectsThrough, None) not in data
        ]
        if boundary_ports:
            lines.append("# Review boundary ports: " + ", ".join(boundary_ports))
        lines.append("")
    return lines, built


def _pyomo_port(data, unit, port, direction, classes):
    if port is None:
        return None
    alias = data.value(port, FLEX.portName, any=False)
    if alias is not None:
        return str(alias)

    cls = classes.get(unit)
    single_port = cls is not None and issubclass(
        cls._ComponentDataClass, SISOBlock._ComponentDataClass
    )
    if (direction == "outlet" and cls is Mixer) or (direction == "inlet" and cls is Splitter):
        single_port = True
    if cls is None and set(data.objects(unit, RDF.type)) & {WATR.Pump, S223.Pump}:
        single_port = True

    # Map the standard inlet/outlet only when the RDF also has one port on that side.
    role = S223.OutletConnectionPoint if direction == "outlet" else S223.InletConnectionPoint
    owned = set(data.objects(unit, S223.hasConnectionPoint))
    owned.update(data.subjects(S223.isConnectionPointOf, unit))
    directional = {candidate for candidate in owned if (candidate, RDF.type, role) in data}
    return direction if single_port and directional == {port} else None


def _arc_lines(name, source, destination, enabled):
    lines = [
        f"model.plant.{name} = Arc(",
        f"    source={source},",
        f"    destination={destination},",
        ")",
    ]
    return lines if enabled else [f"# {line}" for line in lines]


def _port_expression(unit, port, names):
    if unit not in names or port is None:
        return "..."
    return f"model.plant.{names[unit]}.find_component({port!r})"


def _connections(data, names, built, classes):
    lines = []
    active = False
    explicit = {}
    reserved = set(names.values())
    explicit_nodes = sorted(set(data.subjects(RDF.type, FLEX.Connection)))
    for index, node in enumerate(explicit_nodes, start=1):
        source = str(data.value(node, FLEX.source, any=False))
        destination = str(data.value(node, FLEX.destination, any=False))
        source_port = str(data.value(node, FLEX.sourcePort, default="outlet", any=False))
        destination_port = str(data.value(node, FLEX.destinationPort, default="inlet", any=False))
        explicit.setdefault((source, destination), set()).add((source_port, destination_port))
        name = f"rdf_connection_{index}"
        reserved.add(name)
        enabled = source in built and destination in built
        lines.append(_source_comment(data, node))
        if not enabled:
            lines.append("# TODO: Define both units before enabling this connection.")
        lines.extend(
            _arc_lines(
                name,
                _port_expression(source, source_port, names),
                _port_expression(destination, destination_port, names),
                enabled,
            )
        )
        lines.append("")
        active |= enabled

    inferred, unresolved = connections223(data)
    pairs = Counter((str(link.source), str(link.destination)) for link in inferred)
    arc_names = _names({link.iri for link in inferred}, reserved)
    for link in inferred:
        source, destination = str(link.source), str(link.destination)
        source_port = _pyomo_port(data, link.source, link.outlet, "outlet", classes)
        destination_port = _pyomo_port(data, link.destination, link.inlet, "inlet", classes)
        overrides = explicit.get((source, destination), set())
        # An authored link takes precedence when it identifies the same route.
        if link.iri in explicit_nodes or (source_port, destination_port) in overrides:
            continue
        if len(overrides) == 1 and pairs[source, destination] == 1:
            continue

        lines.append(_source_comment(data, link.iri))
        left = (
            f"{_local_name(link.source)}.{_local_name(link.outlet)}"
            if link.outlet
            else _local_name(link.source)
        )
        right = (
            f"{_local_name(link.destination)}.{_local_name(link.inlet)}"
            if link.inlet
            else _local_name(link.destination)
        )
        lines.append(f"# ASHRAE 223 connection {left} -> {right}")
        enabled = (
            source in built and destination in built and bool(source_port and destination_port)
        )
        if not enabled:
            lines.append(
                "# TODO: Review the Pyomo ports and enable this arc after defining its units."
            )
        # Keep the RDF port names in editable templates where a Pyomo name needs review.
        source_name = source_port or (_local_name(link.outlet) if link.outlet else None)
        destination_name = destination_port or (_local_name(link.inlet) if link.inlet else None)
        lines.extend(
            _arc_lines(
                arc_names[str(link.iri)],
                _port_expression(source, source_name, names),
                _port_expression(destination, destination_name, names),
                enabled,
            )
        )
        lines.append("")
        active |= enabled

    for node in unresolved:
        lines.append(_source_comment(data, node))
        lines.append("# TODO: Identify a unique upstream and downstream unit for this connection.")

    if lines and (explicit_nodes or inferred):
        expand = 'pyo.TransformationFactory("network.expand_arcs").apply_to(model)'
        lines.append(expand if active else f"# {expand}")
    return lines, bool(explicit_nodes or inferred)


def scaffold_model(path: Path, workspace: Workspace, *, annotations=None, shapes_path=None) -> str:
    """Return source code without constructing any of the selected model blocks."""
    data = load_model(path, annotations)
    infer_topology(data, workspace)
    shapes = workspace.shapes(path=shapes_path)
    classes = select_classes(data, shapes)
    apply_model_defaults(data, shapes)
    package_lines, packages, configs, failures = [], {}, {}, {}
    if classes or any((None, RDF.type, FLEX[name]) in data for name in PROPERTY_PACKAGES):
        registry = package_registry(data, workspace.qudt)
        if registry.models:
            result = registry.validate_and_extract(data, strict_defaults=False)
            names = _names(
                result.ready_kwargs, set(dir(pyo.ConcreteModel)) | {"plant", "time_block"}
            )
            for iri, (entry, kwargs) in result.ready_kwargs.items():
                try:
                    declaration = _declaration(
                        f"model.{names[iri]}", f"properties.{entry.name}", kwargs, {}
                    )
                except (FlexConfigError, ValueError) as error:
                    package_lines.append("# TODO: " + " ".join(str(error).split()))
                else:
                    package_lines.extend(declaration)
                    packages[iri] = names[iri]
            for iri, reasons in result.failed_foci.items():
                package_lines.extend(
                    f"# TODO: {iri} {reason.splitlines()[0]}" for reason in reasons
                )
        if classes:
            registry = make_registry(tuple(dict.fromkeys(classes.values())), qudt=workspace.qudt)
            result = registry.validate_and_extract(data, shapes_ttl=shapes, ref_resolver=_Reference)
            configs, failures = result.ready_kwargs, result.failed_foci

    equipment = set(classes) | set(data.subjects(S223.hasConnectionPoint))
    for kind in (*ROLE_NOTES, WATR.Pump, S223.Pump, S223.Equipment):
        equipment.update(data.subjects(RDF.type, kind))
    for predicate in (S223.connectsFrom, S223.connectsTo, FLEX.source, FLEX.destination):
        equipment.update(data.objects(None, predicate))
    names = _names({node for node in equipment if isinstance(node, URIRef)}, set(dir(PlantBlock)))
    units, built = _unit_sections(data, classes, names, configs, failures, packages)
    connections, has_arcs = _connections(data, names, built, classes)

    lines = [
        repr(f"Editable FlexPSE scaffold for {path.name}. Review the TODOs before using it."),
        "",
    ]
    lines.extend(
        [
            "import pyomo.environ as pyo",
            "from flexops import PlantBlock, TimeBlock, unit_models",
        ]
    )
    if packages:
        lines.append("from flexops import properties")
    if any("parse_quantity(" in line for line in [*package_lines, *units]):
        lines.append("from flexops.core.units import parse_quantity")
    if has_arcs:
        lines.append("from pyomo.network import Arc")
    lines.extend(
        [
            "",
            f"model = pyo.ConcreteModel(name={path.stem!r})",
            "# Review this example time horizon for your operating data.",
            'model.time_block = TimeBlock(start_date="2025-01-01", end_date="2025-01-01T00:45",',
            "                            time_step=15 * pyo.units.min)",
            "model.plant = PlantBlock(time_block=model.time_block)",
            "",
            "# Property packages",
            *(
                package_lines
                or ["# TODO: Declare a property package appropriate for the modeled streams."]
            ),
            "",
            "# Units",
            *units,
            "",
            "# Connections",
            *connections,
        ]
    )
    return "\n".join(lines).rstrip() + "\n"
