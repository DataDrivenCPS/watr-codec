"""The FlexPSE unit catalog and its generated SHACL shapes."""

from pathlib import Path

from flexops import unit_models
from flexops.properties import PROPERTY_PACKAGES
from pyomo.environ import units
from rdflib import RDF, RDFS, XSD, BNode, Graph, Literal, URIRef
from rdflib.collection import Collection
from rdflib.graph import ReadOnlyGraphAggregate

from .registry import ModelRegistry
from .shapes import FLEX, SH

SHAPES_FILE = Path("flex_shapes.ttl")
# Use the same public unit-model catalog FlexPSE uses to resolve class names.
MODELS = tuple(getattr(unit_models, name) for name in unit_models.__all__)

# Keep the examples focused on physical model inputs.
EXCLUDE_KEYS = {
    "flexops_config",
    "unit_commitment",
    "external_dispatch",
    "relaxation",
    "costing_package",
}


def make_registry(models: tuple[type, ...] = MODELS, *, qudt=None) -> ModelRegistry:
    """Register the selected models with the same config rules for both scripts."""
    registry = ModelRegistry(qudt=qudt, exclude_keys=EXCLUDE_KEYS)
    for model in models:
        # The battery inherits this config key from OpsBlock but has no fluid ports.
        exclude = {"property_package"} if model is unit_models.BatteryModel else set()
        entry = registry.register(model, exclude_keys=exclude)
        if model is unit_models.BatteryModel:
            battery_units = {
                "energy_capacity": units.kWh,
                "power_charge_max": units.kW,
                "power_discharge_max": units.kW,
            }
            for field in entry.spec.fields:
                if field.name not in battery_units:
                    continue
                # Turtle supplies these as numbers in their native units.
                field.datatype = XSD.double
                field.pyomo_unit = battery_units[field.name]
                field.expects_pyomo_unit = True
                # FlexPSE derives unspecified power limits from capacity at build time.
                field.required = field.name == "energy_capacity"
    return registry


def add_property_package_checks(graph: Graph) -> None:
    """Check package declarations that the standalone RDF builder can resolve."""
    package_shape = FLEX.ConcretePropertyPackageShape
    branches = []
    for name in PROPERTY_PACKAGES:
        package_class = FLEX[name]
        # A concrete package also satisfies the existing flex:PropertyPackage class check.
        graph.add((package_class, RDFS.subClassOf, FLEX.PropertyPackage))
        branch = BNode()
        type_check = BNode()
        graph.add((branch, SH.property, type_check))
        graph.add((type_check, SH.path, RDF.type))
        # The builder looks for this exact rdf:type when choosing a Python class.
        graph.add((type_check, SH.hasValue, package_class))
        branches.append(branch)
    choices = BNode()
    # SHACL expects the alternatives to sh:xone as an RDF list.
    Collection(graph, choices, branches)
    graph.add((package_shape, RDF.type, SH.NodeShape))
    graph.add((package_shape, SH.xone, choices))
    message = Literal(
        "Set flex:property_package to an IRI typed as exactly one supported package: "
        + ", ".join(f"flex:{name}" for name in PROPERTY_PACKAGES)
        + "."
    )
    for prop in list(graph.subjects(SH.path, FLEX.property_package)):
        graph.add((prop, SH.node, package_shape))
        graph.add((prop, SH.message, message))

    # Hydraulic pumps need pressure on the fluid state. Gas packages always have it.
    graph.parse(
        data="""
        @prefix flex: <https://flex-pse.org/ns#> .
        @prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
        @prefix sh: <http://www.w3.org/ns/shacl#> .

        flex:PumpShape sh:node flex:HydraulicPumpPackageCheck .

        flex:HydraulicPumpPackageCheck a sh:NodeShape ;
            sh:or (
            [ sh:not [ sh:property [ sh:path flex:power_relation ; sh:hasValue "hydraulic" ] ] ]
            [ sh:property [ sh:path flex:property_package ; sh:node flex:PressurePackageShape ] ]
            ) ;
            sh:message "Hydraulic pumps need a pressure-enabled package. For flex:SimpleAqueousFlow, set flex:has_pressure true." .

        flex:PressurePackageShape a sh:NodeShape ;
            sh:or (
                [ sh:property [ sh:path rdf:type ; sh:hasValue flex:SimpleGasFlow ] ]
                [ sh:property [ sh:path rdf:type ; sh:hasValue flex:SimpleAqueousFlow ] ;
                  sh:property [ sh:path flex:has_pressure ; sh:hasValue true ; sh:maxCount 1 ] ]
            ) .
    """,
        format="turtle",
    )


def generate_shapes(*, qudt=None) -> Graph:
    """Generate the model shapes and the checks needed by the RDF builder."""
    graph = make_registry(qudt=qudt).emit_shacl_graph(strict_defaults=False)
    add_property_package_checks(graph)
    return graph


def target_models(data: Graph, shapes: Graph, *, required: bool = False) -> dict[URIRef, URIRef]:
    """Apply explicit model selections in place and return the shape for each unit."""
    targets = {
        shapes.value(shape, SH.targetClass): shape
        for shape in shapes.subjects(FLEX.isModelShape, Literal(True))
    }
    if not targets:
        if required:
            raise ValueError("The shapes file has no FlexPSE model shapes.")
        return {}

    choices = {**targets, **{shape: shape for shape in targets.values()}}
    type_matches = {}
    # Subclass relationships may be declared in the input data or in the shapes file.
    context = ReadOnlyGraphAggregate([data, shapes])
    for target, shape in targets.items():
        for subtype in context.transitive_subjects(RDFS.subClassOf, target):
            for node in data.subjects(RDF.type, subtype):
                type_matches.setdefault(node, set()).add(shape)
    units = set(data.subjects(FLEX.model)) | type_matches.keys()
    if not units:
        if required:
            raise ValueError(
                "No FlexPSE units selected. Add an annotation such as flex:model flex:Pump."
            )
        return {}

    selected_shapes = {}
    for node in sorted(units):
        if not isinstance(node, URIRef):
            raise ValueError(f"Use an IRI for unit {node}.")
        explicit = set(data.objects(node, FLEX.model))
        selected = explicit or type_matches[node]
        if len(selected) != 1:
            raise ValueError(f"{node}: select one FlexPSE class or shape.")
        (choice,) = selected
        if choice not in choices:
            raise ValueError(f"{node}: unknown FlexPSE class or shape {choice}.")
        shape = choices[choice]
        selected_shapes[node] = shape

        # Target the selected component directly, keeping its original ontology types.
        shapes.add((shape, SH.targetNode, node))
    # Each unit now has an explicit target. Clear the class targets so an annotation
    # can select a different shape from the one its RDF type would have selected.
    for shape in targets.values():
        shapes.remove((shape, SH.targetClass, None))
    return selected_shapes


def select_classes(data: Graph, shapes: Graph, *, required: bool = False) -> dict[URIRef, type]:
    """Resolve selected shapes through the installed FlexPSE unit catalog."""
    catalog = {f"{cls.__module__}.{cls.__qualname__}": cls for cls in MODELS}
    classes = {}
    for node, shape in target_models(data, shapes, required=required).items():
        class_path = str(shapes.value(shape, FLEX.pythonClass))
        if class_path not in catalog:
            raise ValueError(f"{shape}: {class_path} is not in the installed FlexPSE unit catalog.")
        classes[node] = catalog[class_path]
    return classes


def package_registry(data: Graph, qudt) -> ModelRegistry:
    """Register the concrete property packages declared in the data."""
    registry = ModelRegistry(qudt=qudt)
    package_ids = set()
    for name, cls in PROPERTY_PACKAGES.items():
        nodes = set(data.subjects(RDF.type, FLEX[name]))
        if nodes:
            registry.register(cls)
        for node in nodes:
            if not isinstance(node, URIRef) or node in package_ids:
                raise ValueError(f"{node}: use one property package type on a named IRI.")
            package_ids.add(node)
            data.add((node, RDF.type, FLEX.PropertyPackage))
    return registry
