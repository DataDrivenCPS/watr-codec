"""Build a FlexPSE plant from Turtle with `uv run flex-shacl build model.ttl`.

Select a unit with `a flex:Pump`, `flex:model flex:Pump`, or
`flex:model flex:PumpShape`. Supply its inputs using the `flex:` properties
in the generated shape. Use `a flex:SimpleAqueousFlow` or
`a flex:SimpleGasFlow` on a property package referenced by a unit.

Optional `flex:Connection` nodes link units through `flex:source` and
`flex:destination`. Their `flex:sourcePort` and `flex:destinationPort` strings
default to "outlet" and "inlet". `--annotations` reads these declarations
and inputs from a separate Turtle file about the same instances.
All `flex:` terms use https://flex-pse.org/ns#.
"""

import re
from pathlib import Path

import pyomo.environ as pyo
from flexcore.config.io import dumps_spec
from flexops import PlantBlock, TimeBlock, emit_model
from pyomo.network import Arc, Port
from rdflib import RDF, URIRef

from ._rdf import load_model
from .catalog import make_registry, package_registry, select_classes
from .defaults import apply_model_defaults
from .shapes import FLEX
from .workspace import Workspace, write_output


def _checked_config(registry, data, shapes=None, resolve_ref=None):
    """Use shape-map bindings to convert validated RDF values into Python kwargs."""
    result = registry.validate_and_extract(
        data, shapes_ttl=shapes, ref_resolver=resolve_ref, strict_defaults=False
    )
    if not result.conforms or result.failed_foci:
        failures = ["FlexPSE validation failed."]
        for focus, reasons in result.failed_foci.items():
            failures.append(focus)
            failures.extend(f"  {reason}" for reason in reasons)
        raise ValueError("\n".join(failures))
    return result.ready_kwargs


def _attach(block, iri, component):
    """Name a Pyomo component from the last part of its RDF identifier."""
    local_name = str(iri).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
    name = re.sub(r"\W", "_", local_name)
    if not name or hasattr(block, name):
        raise ValueError(f"{iri}: component name {name!r} is empty or already in use.")
    # Attaching the component to a constructed Pyomo block runs its build logic.
    block.add_component(name, component)
    return component


def _build_packages(model, data, qudt):
    """Build declared packages before resolving units' references to them."""
    registry = package_registry(data, qudt)
    if not registry.models:
        return {}
    # Index the live packages by RDF IRI so units can share the same Pyomo object.
    return {
        iri: _attach(model, iri, entry.model_cls(**kwargs))
        for iri, (entry, kwargs) in _checked_config(registry, data).items()
    }


def build_model_from_rdf(
    path: str | Path,
    *,
    annotations: str | Path | None = None,
    shapes_path: str | Path | None = None,
    workspace: Workspace | None = None,
    start_date: str = "2025-01-01",
    end_date: str = "2025-01-01T00:45",
    step_minutes: int = 15,
) -> pyo.ConcreteModel:
    """Validate selected components and return a constructed FlexPSE/Pyomo model."""
    if workspace is None:
        workspace = Workspace()
    data = load_model(path, annotations)
    shapes = workspace.shapes(path=shapes_path)

    unit_classes = select_classes(data, shapes, required=True)
    apply_model_defaults(data, shapes)

    # Build the time horizon and property packages before units that reference them.
    model = pyo.ConcreteModel(name=Path(path).stem)
    model.time_block = TimeBlock(
        start_date=start_date, end_date=end_date, time_step=step_minutes * pyo.units.min
    )
    model.plant = PlantBlock(time_block=model.time_block)
    registry = make_registry(tuple(dict.fromkeys(unit_classes.values())), qudt=workspace.qudt)

    references = _build_packages(model, data, registry.qudt)

    def resolve_ref(iri):
        if iri in references:
            return references[iri]

        node = URIRef(iri)
        owners = [unit for unit in unit_classes if (unit, FLEX.property_package, node) in data]
        if not owners:
            raise ValueError(f"Cannot resolve {node.n3()} to a FlexPSE object.")

        package = node.n3(data.namespace_manager)
        units = ", ".join(unit.n3(data.namespace_manager) for unit in owners)
        types = ", ".join(
            t.n3(data.namespace_manager) for t in sorted(data.objects(node, RDF.type))
        )
        declared = f"Its declared type is {types}." if types else "It has no declared RDF type."
        raise ValueError(
            f"{units} use {package} via flex:property_package.\n"
            f"{declared} The builder needs a concrete FlexPSE property-package type.\n"
            "For an aqueous stream, add this Turtle statement.\n"
            f"  {package} a flex:SimpleAqueousFlow .\n"
            "For a gas stream, use flex:SimpleGasFlow."
        )

    # SHACL supplies required config, and the registry handles values and unit conversion.
    config = _checked_config(registry, data, shapes, resolve_ref)
    units = {}
    for node, cls in unit_classes.items():
        if str(node) not in config:
            raise ValueError(f"{node}: validation returned no configuration for {cls.__name__}.")
        _, kwargs = config[str(node)]
        units[node] = _attach(model.plant, node, cls(**kwargs))

    # A connection names two RDF units and the Pyomo ports to link on those units.
    for index, node in enumerate(data.subjects(RDF.type, FLEX.Connection), start=1):
        source = data.value(node, FLEX.source, any=False)
        dest = data.value(node, FLEX.destination, any=False)
        if source not in units or dest not in units:
            raise ValueError(f"{node}: source and destination must identify selected units.")
        source_name = data.value(node, FLEX.sourcePort, default="outlet", any=False)
        dest_name = data.value(node, FLEX.destinationPort, default="inlet", any=False)
        source_port = units[source].find_component(str(source_name))
        dest_port = units[dest].find_component(str(dest_name))
        if not isinstance(source_port, Port) or not isinstance(dest_port, Port):
            raise ValueError(
                f"{node}: check port {source_name!r} on {source} and {dest_name!r} on {dest}."
            )
        model.plant.add_component(
            f"rdf_connection_{index}", Arc(source=source_port, destination=dest_port)
        )
    # Expand port links into the equations Pyomo uses to tie stream variables together.
    pyo.TransformationFactory("network.expand_arcs").apply_to(model)
    return model


def export_model(model: pyo.ConcreteModel, path: Path) -> None:
    """Save a native FlexPSE spec that can rebuild the model."""
    if path.suffix.lower() != ".json":
        raise ValueError("The model output must have a .json extension.")
    # emit_model recovers a rebuildable FlexPSE spec. dumps_spec formats its JSON.
    write_output(path, dumps_spec(emit_model(model)) + "\n")
