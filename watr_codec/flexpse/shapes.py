"""Extract Pyomo config specifications and emit their SHACL shapes."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Callable

import pyomo.environ as pyo
from pyomo.common.config import (
    Bool,
    ConfigDict,
    ConfigList,
    In,
    InEnum,
    Integer,
    IsInstance,
    ListOf,
    NegativeFloat,
    NegativeInt,
    NonNegativeFloat,
    NonNegativeInt,
    NonPositiveFloat,
    NonPositiveInt,
    PositiveFloat,
    PositiveInt,
    SetOf,
)
from pyomo.core.expr.numvalue import NumericValue
from pyomo.environ import units as pyunits
from rdflib import BNode, Graph, Literal, Namespace, RDF, RDFS, URIRef, XSD
from rdflib.collection import Collection

from .domains import infer_domain
from .qudt import QK, QUDT, UNIT, QudtResolver

SH = Namespace("http://www.w3.org/ns/shacl#")
FLEX = Namespace("https://flex-pse.org/ns#")

NUMERIC_DATATYPES = (XSD.double, XSD.decimal, XSD.float, XSD.integer)
FLOAT_DATATYPES = (XSD.double, XSD.float, XSD.decimal)

try:
    from idaes.core.util.config import DefaultBool, useDefault
except ImportError:
    DefaultBool = useDefault = None


def _is_sentinel_default(val: Any) -> bool:
    # IDAES can defer a config value to its parent using useDefault.
    if val is None or val is useDefault:
        return True
    return getattr(val, "name", None) == "useDefault" or repr(val) == "useDefault"


@dataclass
class FieldSpec:
    name: str
    description: str = ""
    required: bool = False
    is_list: bool = False
    default: Any = None
    datatype: URIRef | None = None
    node_class: URIRef | None = None
    nested_shape: ConfigSpec | None = None
    allowed_values: list[Any] = field(default_factory=list)
    min_inclusive: float | int | None = None
    min_exclusive: float | int | None = None
    max_inclusive: float | int | None = None
    max_exclusive: float | int | None = None
    # RDF can carry a unit even when Pyomo expects a plain float.
    is_quantity_value: bool = False
    expects_pyomo_unit: bool = False
    pyomo_unit: Any = None
    unit_iri: URIRef | None = None
    quantity_kind_iri: URIRef | None = None
    compatible_units: list[URIRef] = field(default_factory=list)


@dataclass
class ConfigSpec:
    name: str
    target_class: URIRef | None
    closed: bool = False
    is_top_level: bool = True
    fields: list[FieldSpec] = field(default_factory=list)
    unregistered_domains: list[tuple[str, Any]] = field(default_factory=list)
    model_cls: type | None = None


BUILTIN_DOMAINS: dict[Any, dict[str, Any]] = {
    bool: {"datatype": XSD.boolean},
    Bool: {"datatype": XSD.boolean},
    int: {"datatype": XSD.integer},
    Integer: {"datatype": XSD.integer},
    float: {"datatype": XSD.double},
    str: {"datatype": XSD.string},
    PositiveInt: {"datatype": XSD.integer, "min_exclusive": 0},
    NonNegativeInt: {"datatype": XSD.integer, "min_inclusive": 0},
    NegativeInt: {"datatype": XSD.integer, "max_exclusive": 0},
    NonPositiveInt: {"datatype": XSD.integer, "max_inclusive": 0},
    PositiveFloat: {"datatype": XSD.double, "min_exclusive": 0.0},
    NonNegativeFloat: {"datatype": XSD.double, "min_inclusive": 0.0},
    NegativeFloat: {"datatype": XSD.double, "max_exclusive": 0.0},
    NonPositiveFloat: {"datatype": XSD.double, "max_inclusive": 0.0},
}
if DefaultBool is not None:
    BUILTIN_DOMAINS[DefaultBool] = {"datatype": XSD.boolean}


def _unwrap_value_and_unit(val: Any) -> tuple[Any, Any]:
    if _is_sentinel_default(val):
        return None, None
    if isinstance(val, enum.Enum):
        return val.value, None
    if isinstance(val, NumericValue):
        return float(pyo.value(val)), pyunits.get_units(val)
    return val, None


def _inspect_domain(
    domain: Any,
    custom_registry: dict[Callable, dict[str, Any]],
    ns: Namespace,
) -> tuple[dict[str, Any], bool]:
    """Return (metadata_dict, recognized_bool)."""
    if domain is None:
        return {}, True
    if domain in custom_registry:
        return dict(custom_registry[domain]), True
    if domain in BUILTIN_DOMAINS:
        return dict(BUILTIN_DOMAINS[domain]), True
    if isinstance(domain, InEnum):
        return {"datatype": XSD.string, "allowed_values": [e.value for e in domain._domain]}, True
    if isinstance(domain, In):
        vals = list(domain._domain)
        dt = XSD.integer if vals and all(isinstance(v, int) for v in vals) else XSD.string
        return {"datatype": dt, "allowed_values": vals}, True
    if isinstance(domain, (ListOf, SetOf)):
        # The item domain supplies the constraints for each RDF value.
        inner, ok = _inspect_domain(domain.domain, custom_registry, ns)
        inner["is_list"] = True
        return inner, ok
    if isinstance(domain, IsInstance):
        if len(domain.baseClasses) == 1:
            return {"node_class": ns[domain.baseClasses[0].__name__]}, True
        return {}, False
    inferred = infer_domain(domain)
    return (inferred, True) if inferred is not None else ({}, False)


def extract_config_spec(
    name: str,
    config_block: ConfigDict,
    *,
    qudt: QudtResolver | None = None,
    custom_domains: dict[Callable, dict[str, Any]] | None = None,
    exclude_keys: set[str] | None = None,
    max_visibility: int = 0,
    ns: Namespace = FLEX,
    is_top_level: bool = True,
) -> ConfigSpec:
    """Recursively walk a live Pyomo ConfigDict (including inherited keys)."""
    custom_domains = custom_domains or {}
    exclude_keys = exclude_keys or set()

    # An implicit Pyomo config accepts keys beyond those declared here.
    is_implicit = bool(getattr(config_block, "_implicit_declaration", False))
    spec = ConfigSpec(
        name=name,
        target_class=ns[name] if is_top_level else None,
        closed=not is_implicit,
        is_top_level=is_top_level,
    )

    # Read declarations directly to inspect domains and unevaluated defaults.
    for key, entry in config_block._data.items():
        if key in exclude_keys:
            continue
        if getattr(entry, "_visibility", 0) > max_visibility:
            continue

        if isinstance(entry, ConfigDict):
            nested = extract_config_spec(
                f"{name}_{key}",
                entry,
                qudt=qudt,
                custom_domains=custom_domains,
                exclude_keys=exclude_keys,
                max_visibility=max_visibility,
                ns=ns,
                is_top_level=False,
            )
            spec.unregistered_domains.extend(nested.unregistered_domains)
            # An empty open config has no declared fields to supply.
            is_open_empty = (not nested.closed) and len(nested.fields) == 0
            spec.fields.append(
                FieldSpec(
                    name=key,
                    description=entry._description or "",
                    required=not is_open_empty,
                    nested_shape=nested,
                )
            )
            continue

        is_list = isinstance(entry, ConfigList)
        if is_list and isinstance(entry._domain, ConfigDict):
            # Reuse the item shape for every entry in the config list.
            nested = extract_config_spec(
                f"{name}_{key}_item",
                entry._domain,
                qudt=qudt,
                custom_domains=custom_domains,
                exclude_keys=exclude_keys,
                max_visibility=max_visibility,
                ns=ns,
                is_top_level=False,
            )
            spec.unregistered_domains.extend(nested.unregistered_domains)
            spec.fields.append(
                FieldSpec(
                    name=key,
                    description=entry._description or "",
                    required=False,
                    is_list=True,
                    nested_shape=nested,
                )
            )
            continue

        meta, recognized = _inspect_domain(entry._domain, custom_domains, ns)
        if not recognized:
            spec.unregistered_domains.append((f"{name}.{key}", entry._domain))

        raw_default = entry._default
        default_val, pyomo_unit = _unwrap_value_and_unit(raw_default)

        # A scalar default can supply the datatype when the domain leaves it open.
        datatype = meta.get("datatype")
        if datatype is None and meta.get("node_class") is None and default_val is not None:
            if isinstance(default_val, bool):
                datatype = XSD.boolean
            elif isinstance(default_val, int):
                datatype = XSD.integer
            elif isinstance(default_val, float):
                datatype = XSD.double
            elif isinstance(default_val, str):
                datatype = XSD.string

        # Use QuantityValue for numeric inputs such as energy intensity and efficiency.
        expects_pyomo_unit = pyomo_unit is not None
        is_qv = expects_pyomo_unit or (
            datatype in FLOAT_DATATYPES and not meta.get("allowed_values")
        )
        effective_unit = pyomo_unit if expects_pyomo_unit else (
            pyunits.dimensionless if is_qv else None
        )

        unit_iri, qk_iri, compat_units = (
            qudt.resolve(effective_unit, field_name=key)
            if (qudt is not None and effective_unit is not None)
            else (UNIT.UNITLESS if is_qv else None, None, [UNIT.UNITLESS] if is_qv else [])
        )

        spec.fields.append(
            FieldSpec(
                name=key,
                description=entry._description or "",
                required=_is_sentinel_default(raw_default),
                is_list=is_list or meta.get("is_list", False),
                default=default_val,
                datatype=datatype,
                node_class=meta.get("node_class"),
                allowed_values=meta.get("allowed_values", []),
                min_inclusive=meta.get("min_inclusive"),
                min_exclusive=meta.get("min_exclusive"),
                max_inclusive=meta.get("max_inclusive"),
                max_exclusive=meta.get("max_exclusive"),
                is_quantity_value=is_qv,
                expects_pyomo_unit=expects_pyomo_unit,
                pyomo_unit=pyomo_unit,
                unit_iri=unit_iri,
                quantity_kind_iri=qk_iri,
                compatible_units=compat_units,
            )
        )

    return spec


def _add_numeric_datatype_constraint(g: Graph, prop_node: BNode, datatype: URIRef) -> None:
    if datatype in FLOAT_DATATYPES:
        # Turtle writes 75.0 as xsd:decimal and 75 as xsd:integer.
        branches = []
        for dt in NUMERIC_DATATYPES:
            b = BNode()
            g.add((b, SH.datatype, dt))
            branches.append(b)
        head = BNode()
        Collection(g, head, branches)
        g.add((prop_node, SH["or"], head))
    else:
        g.add((prop_node, SH.datatype, datatype))


def _add_quantity_value_shape(
    g: Graph, shape_iri: URIRef, f: FieldSpec, qudt: QudtResolver | None
) -> None:
    g.add((shape_iri, RDF.type, SH.NodeShape))
    g.add((shape_iri, SH["class"], QUDT.QuantityValue))
    if f.quantity_kind_iri is not None:
        # Record the quantity kind as metadata. The unit property enforces compatibility.
        g.add((shape_iri, QUDT.hasQuantityKind, f.quantity_kind_iri))

    val_ps = BNode()
    g.add((shape_iri, SH.property, val_ps))
    g.add((val_ps, SH.path, QUDT.numericValue))
    g.add((val_ps, SH.name, Literal("numeric_value")))
    g.add((val_ps, SH.order, Literal(1)))
    g.add((val_ps, SH.minCount, Literal(1)))
    g.add((val_ps, SH.maxCount, Literal(1)))
    _add_numeric_datatype_constraint(g, val_ps, f.datatype or XSD.double)
    # Publish the numeric default only when we can identify its unit.
    if f.default is not None and f.unit_iri is not None:
        g.add((val_ps, SH.defaultValue, Literal(f.default, datatype=XSD.double)))

    bounds = []
    for attr, pred in (
        ("min_inclusive", SH.minInclusive),
        ("min_exclusive", SH.minExclusive),
        ("max_inclusive", SH.maxInclusive),
        ("max_exclusive", SH.maxExclusive),
    ):
        bound = getattr(f, attr)
        if bound is not None:
            bounds.append((pred, bound))

    unit_ps = BNode()
    g.add((shape_iri, SH.property, unit_ps))
    g.add((unit_ps, SH.path, QUDT.unit))
    g.add((unit_ps, SH.name, Literal("unit")))
    g.add((unit_ps, SH.order, Literal(2)))
    g.add((unit_ps, SH.minCount, Literal(1)))
    g.add((unit_ps, SH.maxCount, Literal(1)))
    g.add((unit_ps, SH.nodeKind, SH.IRI))
    if f.unit_iri is not None:
        g.add((unit_ps, SH.defaultValue, f.unit_iri))

    if f.compatible_units:
        head = BNode()
        Collection(g, head, f.compatible_units)
        g.add((unit_ps, SH["in"], head))
    elif f.unit_iri is not None:
        g.add((unit_ps, SH.hasValue, f.unit_iri))

    if bounds and qudt is not None and any(u != f.unit_iri for u in f.compatible_units):
        # Pair each unit with its bounds. For example, a fraction of 1 is 100%.
        branches = []
        for unit in f.compatible_units:
            branch, unit_check, value_check = BNode(), BNode(), BNode()
            g.add((branch, SH.property, unit_check))
            g.add((unit_check, SH.path, QUDT.unit))
            g.add((unit_check, SH.hasValue, unit))
            g.add((branch, SH.property, value_check))
            g.add((value_check, SH.path, QUDT.numericValue))
            for pred, bound in bounds:
                converted = qudt.from_model_value(bound, unit, f)
                g.add((value_check, pred, Literal(converted, datatype=XSD.double)))
            branches.append(branch)
        head = BNode()
        Collection(g, head, branches)
        g.add((shape_iri, SH["or"], head))
    else:
        for pred, bound in bounds:
            g.add((val_ps, pred, Literal(bound, datatype=XSD.double)))


def emit_shacl(
    spec: ConfigSpec,
    *,
    strict_defaults: bool = True,
    emit_closed: bool = False,
    ns: Namespace = FLEX,
    graph: Graph | None = None,
    qudt: QudtResolver | None = None,
) -> Graph:
    """Emit SHACL with FlexPSE metadata for the model and its config fields.

    Each property has a `flex:configKey` and, when declared, a `flex:pyomoUnit`.
    Registered model shapes also record the Python model and config classes.
    """
    g = graph if graph is not None else Graph()
    g.bind("sh", SH)
    g.bind("qudt", QUDT)
    g.bind("unit", UNIT)
    g.bind("quantitykind", QK)
    g.bind("flex", ns)
    if ns != FLEX:
        g.bind("flexpse", FLEX)
    g.bind("xsd", XSD)
    g.bind("rdfs", RDFS)

    shape = ns[f"{spec.name}Shape"]
    g.add((shape, RDF.type, SH.NodeShape))
    g.add((shape, RDFS.label, Literal(f"{spec.name} configuration")))

    if spec.is_top_level and spec.target_class is not None:
        g.add((shape, SH.targetClass, spec.target_class))
        # The SQLite writer selects these shapes for its model tables.
        g.add((shape, ns.isModelShape, Literal(True)))
        g.add((shape, FLEX.modelName, Literal(spec.name)))
        if spec.model_cls is not None:
            model_cls = spec.model_cls
            data_cls = getattr(model_cls, "_ComponentDataClass", model_cls)
            g.add((shape, FLEX.className, Literal(model_cls.__name__)))
            for predicate, cls in ((FLEX.pythonClass, model_cls), (FLEX.configClass, data_cls)):
                g.add((shape, predicate, Literal(f"{cls.__module__}.{cls.__qualname__}")))

    if emit_closed and spec.closed:
        g.add((shape, SH.closed, Literal(True)))
        ign = BNode()
        # Keep rdf:type legal on closed shapes so nodes can declare their class.
        Collection(g, ign, [RDF.type])
        g.add((shape, SH.ignoredProperties, ign))

    for idx, f in enumerate(spec.fields, start=1):
        ps = BNode()
        g.add((shape, SH.property, ps))
        g.add((ps, SH.path, ns[f.name]))
        # Shifty uses the property name to match bindings to config keys.
        g.add((ps, SH.name, Literal(f.name)))
        g.add((ps, FLEX.configKey, Literal(f.name)))
        if f.pyomo_unit is not None:
            g.add((ps, FLEX.pyomoUnit, Literal(str(f.pyomo_unit))))
        g.add((ps, SH.order, Literal(idx)))

        if not f.is_list:
            g.add((ps, SH.maxCount, Literal(1)))
        # Strict mode requires explicit values for scalar fields with defaults.
        if f.required or (strict_defaults and not f.is_list and f.nested_shape is None):
            g.add((ps, SH.minCount, Literal(1)))
        if f.description:
            g.add((ps, SH.description, Literal(f.description)))

        if f.nested_shape is not None:
            emit_shacl(
                f.nested_shape,
                strict_defaults=strict_defaults,
                emit_closed=emit_closed,
                ns=ns,
                graph=g,
                qudt=qudt,
            )
            g.add((ps, SH.node, ns[f"{f.nested_shape.name}Shape"]))
            continue

        if f.is_quantity_value:
            qv_shape = ns[f"{spec.name}_{f.name}_QuantityValueShape"]
            _add_quantity_value_shape(g, qv_shape, f, qudt)
            g.add((ps, SH.node, qv_shape))
            if f.default is not None and f.unit_iri is None:
                # Record the native default with flex:pyomoUnit when QUDT has no exact unit.
                g.add((ps, FLEX.pyomoDefault, Literal(f.default, datatype=XSD.double)))
            continue

        if f.node_class is not None:
            g.add((ps, SH["class"], f.node_class))
            g.add((ps, SH.nodeKind, SH.IRI))
            continue

        if f.datatype is not None:
            _add_numeric_datatype_constraint(g, ps, f.datatype)
        if f.default is not None and f.datatype is not None:
            g.add((ps, SH.defaultValue, Literal(f.default, datatype=f.datatype)))

        for attr, pred in (
            ("min_inclusive", SH.minInclusive),
            ("min_exclusive", SH.minExclusive),
            ("max_inclusive", SH.maxInclusive),
            ("max_exclusive", SH.maxExclusive),
        ):
            bound = getattr(f, attr)
            if bound is not None:
                g.add((ps, pred, Literal(bound, datatype=f.datatype or XSD.double)))

        if f.allowed_values:
            head = BNode()
            Collection(
                g,
                head,
                [Literal(v, datatype=f.datatype or XSD.string) for v in f.allowed_values],
            )
            g.add((ps, SH["in"], head))

    return g
