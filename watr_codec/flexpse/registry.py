"""Register models, validate RDF with Shifty, and instantiate Pyomo blocks."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

import shifty
from ontoenv import OntoEnv
from rdflib import Graph, Namespace, URIRef
from shifty.experimental.result_database import ResultDatabase

from ._rdf import RdfSource, load_graph
from .qudt import QUDT, QudtResolver
from .shapes import FLEX, ConfigSpec, FieldSpec, emit_shacl, extract_config_spec


@dataclass
class RegisteredModel:
    name: str
    model_cls: type
    shape_iri: str
    spec: ConfigSpec


@dataclass
class ValidationExtract:
    conforms: bool
    algebra_result: Any
    shape_map: Any
    ready_kwargs: dict[str, tuple[RegisteredModel, dict[str, Any]]]
    failed_foci: dict[str, list[str]]


class ModelRegistry:
    """Register FlexPSE models, generate shapes, and instantiate conforming models.

    OntoEnv stores the standard QUDT vocabularies in `ontoenv_path/.ontoenv`.
    Pass a path, URL, or list to `qudt_extensions` to add units or quantity kinds
    before registering your models. You can also pass a configured QudtResolver.
    """

    def __init__(
        self,
        qudt: QudtResolver | None = None,
        *,
        qudt_extensions: str | Path | Sequence[str | Path] = (),
        ontoenv_path: str | Path = ".",
        custom_domains: dict[Callable, dict[str, Any]] | None = None,
        exclude_keys: set[str] | None = None,
        ns: Namespace = FLEX,
    ) -> None:
        if qudt is None:
            with OntoEnv.connect(ontoenv_path) as env:
                qudt = QudtResolver(env, extensions=qudt_extensions)
        elif qudt_extensions:
            raise ValueError("Pass extensions to the supplied QudtResolver")
        self.qudt = qudt
        self.custom_domains = dict(custom_domains or {})
        self.exclude_keys = set(exclude_keys or set())
        self.ns = ns
        self.models: dict[str, RegisteredModel] = {}

    def register(
        self,
        model_cls: type,
        *,
        name: str | None = None,
        custom_domains: dict[Callable, dict[str, Any]] | None = None,
        exclude_keys: set[str] | None = None,
    ) -> RegisteredModel:
        """Register a @declare_process_block_class model (e.g. Pump) or its *Data class."""
        # Read CONFIG from the data class behind the IDAES block wrapper.
        data_cls = getattr(model_cls, "_ComponentDataClass", model_cls)
        model_name = name or model_cls.__name__
        # Model-specific domain rules take precedence over registry-wide rules.
        merged_domains = {**self.custom_domains, **(custom_domains or {})}
        merged_exclude = self.exclude_keys | (exclude_keys or set())

        spec = extract_config_spec(
            model_name,
            data_cls.CONFIG,
            qudt=self.qudt,
            custom_domains=merged_domains,
            exclude_keys=merged_exclude,
            ns=self.ns,
        )
        spec.model_cls = model_cls
        if spec.unregistered_domains:
            details = ", ".join(f"{k} -> {d!r}" for k, d in spec.unregistered_domains)
            warnings.warn(f"Unregistered custom CONFIG domains on {model_name}: {details}")

        for field in spec.fields:
            if field.name == "property_package" and data_cls.CONFIG.get(field.name)._domain is None:
                from flexops.core.ops_block import OpsBlockData

                # FlexPSE's unit builder resolves this field to an existing property package.
                if issubclass(data_cls, OpsBlockData):
                    field.node_class = self.ns.PropertyPackage

        entry = RegisteredModel(
            name=model_name,
            model_cls=model_cls,
            shape_iri=str(self.ns[f"{model_name}Shape"]),
            spec=spec,
        )
        self.models[entry.shape_iri] = entry
        return entry

    def register_package(
        self,
        package: ModuleType,
        *,
        skip_subpackages: tuple[str, ...] = ("base", "testing"),
        exclude_names: set[str] | None = None,
    ) -> list[RegisteredModel]:
        """Discover and register all concrete IDAES/FlexPSE ProcessBlock classes in a package."""
        from idaes.core.base.process_block import ProcessBlock

        exclude_names = exclude_names or set()
        registered: list[RegisteredModel] = []
        seen_classes: set[type] = set()

        for mod_info in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}."):
            parts = mod_info.name.split(".")
            if any(skip in parts for skip in skip_subpackages):
                continue
            mod = importlib.import_module(mod_info.name)
            for _, obj in inspect.getmembers(mod, inspect.isclass):
                # Skip aliases and classes imported from other modules.
                if obj in seen_classes or obj.__module__ != mod.__name__:
                    continue
                if not issubclass(obj, ProcessBlock) or obj is ProcessBlock:
                    continue
                if obj.__name__ in exclude_names or inspect.isabstract(obj):
                    continue
                data_cls = getattr(obj, "_ComponentDataClass", None)
                if data_cls is None or not hasattr(data_cls, "CONFIG"):
                    continue
                seen_classes.add(obj)
                registered.append(self.register(obj))
        return registered

    def emit_shacl_graph(self, *, strict_defaults: bool = True, emit_closed: bool = False) -> Graph:
        g = Graph()
        for entry in self.models.values():
            emit_shacl(
                entry.spec,
                strict_defaults=strict_defaults,
                emit_closed=emit_closed,
                ns=self.ns,
                graph=g,
                qudt=self.qudt,
            )
        return g

    def build_result_database(
        self,
        db_path: str | Path,
        data_ttl: RdfSource,
        *,
        strict_defaults: bool = True,
        shapes_ttl: RdfSource | None = None,
    ) -> ResultDatabase:
        """Populate a Shifty SQLite ResultDatabase with one table per model shape."""
        if shapes_ttl is None:
            shapes_ttl = self.emit_shacl_graph(strict_defaults=strict_defaults).serialize(
                format="turtle"
            )
        db = ResultDatabase(str(db_path))
        db.add_shape_tables(
            shapes_ttl,
            shape_query=f"""
                PREFIX flex: <{self.ns}>
                SELECT ?shape WHERE {{ ?shape flex:isModelShape true }}
            """,
        )
        # Expose quantity values and their units for SQL joins.
        db.add_query_table(
            "quantity_values",
            """
            PREFIX qudt: <http://qudt.org/schema/qudt/>
            SELECT ?qv ?numeric_value ?unit
            WHERE {
                ?qv a qudt:QuantityValue .
                OPTIONAL { ?qv qudt:numericValue ?numeric_value }
                OPTIONAL { ?qv qudt:unit ?unit }
            }
            """,
        )
        db.refresh(data_ttl, infer=False)
        return db

    def validate_and_extract(
        self,
        data_ttl: RdfSource,
        *,
        strict_defaults: bool = True,
        ref_resolver: Callable[[str], Any] | dict[str, Any] | None = None,
        shapes_ttl: RdfSource | None = None,
    ) -> ValidationExtract:
        """Run Shifty validate_algebra + shape_map and build ready-to-use model kwargs."""
        if shapes_ttl is None:
            shapes_ttl = self.emit_shacl_graph(strict_defaults=strict_defaults)
        # Use the same graph for validation and for walking nested ConfigDicts.
        data_graph = load_graph(data_ttl)
        # The algebra report explains failures. The shape map groups matched RDF values
        # by component and named configuration field so they can become constructor args.
        algebra_result = shifty.validate_algebra(data_graph, shapes_ttl, infer=False)
        # value_paths follows two predicates from each bound QuantityValue node and
        # stores the number and unit as annotations on the binding.
        smap = shifty.shape_map(
            data_graph,
            shapes_ttl,
            infer=False,
            value_paths={
                "numeric_value": QUDT.numericValue.n3(),
                "unit": QUDT.unit.n3(),
            },
        )

        ready_kwargs: dict[str, tuple[RegisteredModel, dict[str, Any]]] = {}
        failed_foci: dict[str, list[str]] = {}

        for shape_iri, reg in self.models.items():
            for mapping in smap.mappings.get(shape_iri, []):
                # Each focus is one RDF node being checked against this model shape.
                focus_str = str(mapping.focus.value)
                if not mapping.conforms:
                    failed_foci[focus_str] = [
                        b.explain() for _, b in mapping.unsuccessful
                    ]
                    continue

                kwargs = self._mapping_to_kwargs(
                    mapping, reg.spec, data_graph, ref_resolver
                )
                ready_kwargs[focus_str] = (reg, kwargs)

        return ValidationExtract(
            conforms=algebra_result.conforms,
            algebra_result=algebra_result,
            shape_map=smap,
            ready_kwargs=ready_kwargs,
            failed_foci=failed_foci,
        )

    def instantiate_conforming(
        self,
        data_ttl: RdfSource,
        *,
        ref_resolver: Callable[[str], Any] | dict[str, Any] | None = None,
        parent_block: Any | None = None,
        strict_defaults: bool = True,
        shapes_ttl: RdfSource | None = None,
    ) -> tuple[dict[str, Any], ValidationExtract]:
        """Validate, extract, and instantiate all conforming unit models."""
        extract = self.validate_and_extract(
            data_ttl,
            strict_defaults=strict_defaults,
            ref_resolver=ref_resolver,
            shapes_ttl=shapes_ttl,
        )
        instances: dict[str, Any] = {}
        for focus_iri, (reg, kwargs) in extract.ready_kwargs.items():
            instance = reg.model_cls(**kwargs)
            if parent_block is not None:
                # Attaching the component to a Pyomo block triggers construction.
                local_name = focus_iri.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
                setattr(parent_block, local_name, instance)
                instances[focus_iri] = getattr(parent_block, local_name)
            else:
                instances[focus_iri] = instance
        return instances, extract

    def _resolve_ref(
        self, iri: str, ref_resolver: Callable[[str], Any] | dict[str, Any] | None
    ) -> Any:
        # Resolve RDF references to existing objects such as property packages.
        if ref_resolver is None:
            return iri
        if callable(ref_resolver):
            return ref_resolver(iri)
        return ref_resolver[iri]

    def _convert_qv_bound(self, bound_val: Any, f: FieldSpec) -> Any:
        num_terms = bound_val.annotations.get("numeric_value", [])
        unit_terms = bound_val.annotations.get("unit", [])
        raw_num = float(num_terms[0].to_python())
        src_unit = URIRef(str(unit_terms[0].value))
        # Convert from the input QUDT unit to the unit declared by the Pyomo config.
        canonical_num = self.qudt.to_model_value(raw_num, src_unit, f)
        # Restore Pyomo units only for fields that expect a unit-bearing value.
        if f.expects_pyomo_unit and f.pyomo_unit is not None:
            return canonical_num * f.pyomo_unit
        return canonical_num

    def _extract_nested_dict(
        self,
        node_ref: Any,
        spec: ConfigSpec,
        data_graph: Graph,
        ref_resolver: Callable[[str], Any] | dict[str, Any] | None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        node = node_ref.to_rdflib()
        # Read the child node's properties to build the nested config dict.
        for f in spec.fields:
            objs = list(data_graph.objects(node, self.ns[f.name]))
            if not objs:
                continue
            if f.nested_shape is not None:
                out[f.name] = self._extract_nested_dict(
                    objs[0], f.nested_shape, data_graph, ref_resolver
                )
            elif f.is_quantity_value:
                qv = objs[0]
                raw_num = float(next(data_graph.objects(qv, QUDT.numericValue)))
                src_unit = next(data_graph.objects(qv, QUDT.unit))
                val = self.qudt.to_model_value(raw_num, src_unit, f)
                out[f.name] = val * f.pyomo_unit if f.expects_pyomo_unit else val
            elif f.node_class is not None:
                out[f.name] = self._resolve_ref(str(objs[0]), ref_resolver)
            elif f.is_list:
                out[f.name] = [o.toPython() for o in objs]
            else:
                out[f.name] = objs[0].toPython()
        return out

    def _mapping_to_kwargs(
        self,
        mapping: Any,
        spec: ConfigSpec,
        data_graph: Graph,
        ref_resolver: Callable[[str], Any] | dict[str, Any] | None,
    ) -> dict[str, Any]:
        # SHACL property names come from the same config keys used by the constructor.
        fields_by_name = {f.name: f for f in spec.fields}
        kwargs: dict[str, Any] = {}

        for _, binding in mapping.successful:
            f = fields_by_name.get(binding.name)
            if f is None or not binding.values:
                # Omit absent fields so the model can apply its own defaults.
                continue

            if f.is_quantity_value:
                vals = [self._convert_qv_bound(bv, f) for bv in binding.annotated_values]
                kwargs[f.name] = vals if f.is_list else vals[0]
            elif f.nested_shape is not None:
                if f.is_list:
                    kwargs[f.name] = [
                        self._extract_nested_dict(v, f.nested_shape, data_graph, ref_resolver)
                        for v in binding.values
                    ]
                else:
                    kwargs[f.name] = self._extract_nested_dict(
                        binding.values[0], f.nested_shape, data_graph, ref_resolver
                    )
            elif f.node_class is not None:
                vals = [self._resolve_ref(str(v.value), ref_resolver) for v in binding.values]
                kwargs[f.name] = vals if f.is_list else vals[0]
            else:
                vals = [v.to_python() for v in binding.values]
                if f.expects_pyomo_unit and f.pyomo_unit is not None:
                    # RDF decimals must combine with Pyomo's floating-point unit values.
                    vals = [float(value) * f.pyomo_unit for value in vals]
                kwargs[f.name] = vals if f.is_list else vals[0]

        return kwargs
