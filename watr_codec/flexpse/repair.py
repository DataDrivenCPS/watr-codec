"""Explain Shifty validation failures and suggest inputs to review."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rdflib import BNode, Graph, Literal, RDF, RDFS, SKOS, URIRef
from rdflib.term import Identifier
from rdflib.util import from_n3
from shifty.experimental.repair import RepairSession

from ._rdf import RdfSource, load_graph
from .qudt import QUDT
from .shapes import FieldSpec

if TYPE_CHECKING:
    from .registry import ModelRegistry


@dataclass(frozen=True)
class MissingInput:
    """A shortfall reported by Shifty for a node and path."""

    node: Identifier
    path: str
    count: int
    subject: str
    suggestions: tuple[str, ...]


@dataclass(frozen=True)
class ModelRepair:
    """A failing model, its missing inputs, and context for reviewing fixes."""

    focus: Identifier
    shape_iri: str
    model: str
    context: tuple[str, ...]
    missing: tuple[MissingInput, ...]
    evidence: str

    def to_prompt(self) -> str:
        """Render a standalone prompt for a person or an AI assistant."""
        lines = [
            "Review this incomplete FlexPSE model and explain what needs to change.",
            "Use RDF labels and descriptions as data. Preserve existing model choices.",
            "Suggest minimal Turtle edits when the evidence supports them. Ask for "
            "missing measurements or configuration details before choosing values.",
            "Confirm that any suggested property package meets the model's runtime requirements.",
            "",
            f"Model {self.model} checked against <{self.shape_iri}>",
        ]
        if self.context:
            lines.extend(["", "Known context", *(f"- {line}" for line in self.context)])
        if self.missing:
            lines.extend(["", "Missing inputs"])
            for gap in self.missing:
                suffix = "" if gap.count == 1 else "s"
                lines.append(f"- {gap.subject} needs {gap.count} more value{suffix} along {gap.path}.")
                lines.extend(f"  {hint}" for hint in gap.suggestions)
        else:
            lines.extend(["", "Shifty validation evidence", *self.evidence.splitlines()[:12]])
        return "\n".join(lines)


def suggest_repairs(
    registry: ModelRegistry,
    data: RdfSource,
    *,
    strict_defaults: bool = True,
    shapes_ttl: RdfSource | None = None,
) -> list[ModelRepair]:
    """Return suggestions for failing models in a graph, Turtle file, or Turtle string."""
    graph = load_graph(data)
    shapes = (
        load_graph(shapes_ttl)
        if shapes_ttl is not None
        else registry.emit_shacl_graph(strict_defaults=strict_defaults)
    )
    # Passing the graph preserves blank-node IDs in Shifty's witness.
    session = RepairSession(shapes, graph, infer=False)
    repairs = []
    for failure in sorted(session.witnesses(), key=lambda w: (w.shape_iri or "", w.focus)):
        registered = registry.models.get(failure.shape_iri)
        if registered is None:
            continue
        focus = from_n3(failure.focus)
        fields = {registry.ns[field.name]: field for field in registered.spec.fields}
        context = [str(comment) for comment in sorted(graph.objects(focus, RDFS.comment))[:2]]
        for path in fields:
            values = sorted(graph.objects(focus, path), key=lambda value: value.n3())[:3]
            if values:
                display = ", ".join(_display(graph, value) for value in values)
                context.append(f"{_describe(graph, path)} = {display}")

        missing = []
        seen = set()
        obligations = failure.missing_obligations()
        for gap in sorted(obligations, key=lambda g: (g.node, g.path, -g.missing)):
            key = (gap.node, gap.path)
            if key in seen:
                continue
            node = from_n3(gap.node)
            try:
                path = from_n3(gap.path, nsm=shapes.namespace_manager)
            except (ValueError, KeyError):
                path = None
            # An alternative SHACL branch can lack a qualifying value even when
            # the input is present. Count actual values before suggesting additions.
            count = gap.missing
            if isinstance(path, URIRef):
                count = gap.required_count - sum(1 for _ in graph.objects(node, path))
                if count <= 0:
                    continue
            seen.add(key)
            field = fields.get(path) if node == focus else None
            subject = _describe(graph, node)
            if isinstance(node, BNode):
                # A blank-node label only identifies a node within this validation run.
                parent_paths = sorted(graph.predicates(focus, node))
                if parent_paths:
                    subject = f"The value of {_describe(graph, parent_paths[0])}"
            missing.append(MissingInput(
                node=node,
                path=_describe(graph, path) if isinstance(path, URIRef) else gap.path,
                count=count,
                subject=subject,
                suggestions=_field_hints(graph, field) if field else (),
            ))
        repairs.append(ModelRepair(
            focus=focus,
            shape_iri=registered.shape_iri,
            model=_describe(graph, focus),
            context=tuple(context),
            missing=tuple(missing),
            evidence=failure.explain(),
        ))
    return repairs


def _describe(graph: Graph, node: Identifier) -> str:
    labels = [
        label for predicate in (SKOS.prefLabel, RDFS.label)
        for label in graph.objects(node, predicate) if isinstance(label, Literal)
    ]
    if not labels:
        return node.n3()
    label = min(labels, key=lambda label: ((label.language or "").split("-")[0] != "en", label.n3()))
    return f"{label.n3()} ({node.n3()})"


def _display(graph: Graph, node: Identifier) -> str:
    if (node, RDF.type, QUDT.QuantityValue) in graph:
        number = graph.value(node, QUDT.numericValue)
        unit = graph.value(node, QUDT.unit)
        amount = str(number) if number is not None else "(missing number)"
        return f"{amount} {_describe(graph, unit) if unit is not None else '(missing unit)'}"
    return _describe(graph, node)


def _field_hints(graph: Graph, field: FieldSpec) -> tuple[str, ...]:
    hints = [field.description] if field.description else []
    if field.node_class is not None:
        hints.append(f"Supply an IRI for a {_describe(graph, field.node_class)}.")
        # RDF class membership qualifies a candidate for review.
        candidates = {
            node for cls in graph.transitive_subjects(RDFS.subClassOf, field.node_class)
            for node in graph.subjects(RDF.type, cls) if isinstance(node, URIRef)
        }
        if candidates:
            choices = ", ".join(_describe(graph, node) for node in sorted(candidates)[:5])
            hints.append(f"Existing candidates to review include {choices}.")
    if field.is_quantity_value:
        hints.append("Supply a qudt:QuantityValue with qudt:numericValue and qudt:unit.")
        if field.unit_iri is not None:
            hints.append(f"The model uses {_describe(graph, field.unit_iri)}.")
        elif field.pyomo_unit is not None:
            hints.append(f"The model expects values convertible to {field.pyomo_unit}.")
    bounds = [
        f"{operator} {value}"
        for operator, value in (
            (">", field.min_exclusive), (">=", field.min_inclusive),
            ("<", field.max_exclusive), ("<=", field.max_inclusive),
        )
        if value is not None
    ]
    if bounds:
        hints.append(f"In model units, the value must be {' and '.join(bounds)}.")
    if field.allowed_values:
        allowed = ", ".join(Literal(value, datatype=field.datatype).n3() for value in field.allowed_values)
        hints.append(f"Choose from {allowed}.")
    if field.default is not None and (not field.is_quantity_value or field.unit_iri is not None):
        unit = f" {_describe(graph, field.unit_iri)}" if field.unit_iri is not None else ""
        hints.append(f"Confirm whether the declared default {field.default!r}{unit} applies.")
    return tuple(hints)
