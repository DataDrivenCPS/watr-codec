"""Find and preview candidate Turtle repairs using Shifty's evidence and repair gate."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import islice, product

from flexops.properties import PROPERTY_PACKAGES
from rdflib import RDF, RDFS, SH, XSD, BNode, Graph, Literal, URIRef
from rdflib.term import Identifier
from rdflib.util import from_n3
from shifty.experimental.repair import RepairDelta, RepairSession

from .defaults import quantity_default, quantity_edit, quantity_shape
from .qudt import QUDT
from .shapes import FLEX

MAX_OPTIONS = 12
PACKAGE_CLASSES = tuple(FLEX[name] for name in PROPERTY_PACKAGES)


def _field_options(data, shapes, node, path, field, *, include_boolean_alternatives=False):
    """Use schema defaults, enumerated values, and resources in the input graph."""
    options = []
    ns = data.namespace_manager

    default = shapes.value(field, SH.defaultValue)
    allowed = shapes.value(field, SH["in"])
    values = {default: "shape default"}
    values.setdefault(shapes.value(field, SH.hasValue), "required value")
    if allowed is not None:
        for value in shapes.items(allowed):
            values.setdefault(value, "allowed value")
    if include_boolean_alternatives and shapes.value(field, SH.datatype) == XSD.boolean:
        for value in (Literal(True), Literal(False)):
            values.setdefault(value, "boolean value")

    value_class = shapes.value(field, SH["class"])
    if value_class is not None:
        classes = set(data.transitive_subjects(RDFS.subClassOf, value_class))
        classes.update(shapes.transitive_subjects(RDFS.subClassOf, value_class))
        for cls in sorted(classes):
            for value in sorted(data.subjects(RDF.type, cls)):
                values.setdefault(value, "existing resource")

    for value, source in values.items():
        if value is not None and (node, path, value) not in data:
            options.append(
                (
                    f"{value.n3(ns)} ({source})",
                    [(node, path, value)],
                )
            )

    # QuantityValue defaults live on the numeric and unit fields of the nested shape.
    value_shape = quantity_shape(shapes, field)
    if value_shape is not None:
        quantities = {quantity_default(shapes, value_shape): "shape default"}
        for owner, value in sorted(data.subject_objects(path)):
            if owner != node and (value, RDF.type, QUDT.QuantityValue) in data:
                number, unit = data.value(value, QUDT.numericValue), data.value(value, QUDT.unit)
                quantities.setdefault((number, unit), f"copied from {owner.n3(ns)}")
        for (number, unit), source in quantities.items():
            if number is not None and unit is not None:
                options.append(
                    (
                        f"{number} {unit.n3(ns)} ({source})",
                        quantity_edit(node, path, number, unit),
                    )
                )
    return options


def _repair_delta(additions, deletions=()):
    def ntriples(triples):
        return "\n".join(" ".join(term.n3() for term in triple) + " ." for triple in triples)

    return RepairDelta.from_ntriples(add=ntriples(additions), delete=ntriples(deletions))


def _properties(data, shapes, focus, shape):
    """Reach property shapes on the focus and its existing sh:node values."""
    pending = [(focus, shape)]
    seen = set()
    while pending:
        node, shape = pending.pop()
        if (node, shape) in seen:
            continue
        seen.add((node, shape))
        fields = list(shapes.objects(shape, SH.property))
        if (shape, SH.path, None) in shapes:
            fields.append(shape)
        for field in fields:
            path = shapes.value(field, SH.path)
            if isinstance(path, URIRef):
                yield (node, path), field
                for nested in shapes.objects(field, SH.node):
                    pending.extend((value, nested) for value in data.objects(node, path))


def _term(text, namespace):
    if text.startswith(("https://", "http://", "urn:")):
        text = f"<{text}>"
    if text.startswith("<") and not text.endswith(">"):
        raise ValueError("Close the IRI with >.")
    try:
        return from_n3(text, nsm=namespace)
    except KeyError:
        raise ValueError("Unknown prefix. Use a prefix from the model or a full IRI.") from None


@dataclass(frozen=True)
class RepairField:
    focus: Identifier
    node: Identifier
    shape: URIRef | None
    path: URIRef
    field: Identifier
    message: str
    existing: Identifier | None = None

    @property
    def deletions(self):
        if self.existing is None:
            return ()
        return ((self.node, self.path, self.existing),)


def _repair_fields(data, shapes, session, findings):
    fields = {}
    notes = set()
    ns = shapes.namespace_manager
    findings_by_shape = {(v.focus_node, v.shape_name): v for v in findings}
    for failure in session.witnesses():
        focus = from_n3(failure.focus)
        shape = URIRef(failure.shape_iri) if failure.shape_iri else None
        properties = dict(_properties(data, shapes, focus, shape)) if shape else {}
        # Shifty can abbreviate simple paths and also reports paths such as ^s223:observes.
        paths = {name: path for _, path in properties for name in (path.n3(ns), path.n3())}
        covered = set()
        nested = set()
        for gap in failure.missing_obligations():
            node, path = from_n3(gap.node), paths.get(gap.path)
            field = properties.get((node, path))
            if field is None:
                notes.add((focus, node, shape, gap.path))
                continue
            missing = gap.required_count - sum(1 for _ in data.objects(node, path))
            if missing > 0:
                covered.add(path)
                if node != focus:
                    nested.add(node)
                fields.setdefault(
                    (focus, node, shape, path, None),
                    RepairField(
                        focus,
                        node,
                        shape,
                        path,
                        field,
                        "Missing 1 value" if missing == 1 else f"Missing {missing} values",
                    ),
                )

        # A direct value-level failure can be edited without guessing which assertion to remove.
        finding = findings_by_shape.get((failure.focus, failure.shape_iri))
        if finding is None:
            continue
        for reason in finding.reasons:
            path = paths.get(reason.path)
            value = from_n3(reason.value)
            if value in nested or (path in covered and reason.observed_count is not None):
                continue
            matches = [
                (node, field)
                for (node, predicate), field in properties.items()
                if predicate == path and (node, path, value) in data
            ]
            if len(matches) == 1:
                node, field = matches[0]
                fields.setdefault(
                    (focus, node, shape, path, value),
                    RepairField(
                        focus,
                        node,
                        shape,
                        path,
                        field,
                        reason.author_message or reason.message,
                        value,
                    ),
                )
            elif path not in covered:
                notes.add((focus, focus, shape, reason.path or "Shape constraint"))
    return sorted(
        fields.values(),
        key=lambda item: (
            str(item.focus),
            item.node != item.focus,
            str(item.node),
            str(item.shape),
            float(shapes.value(item.field, SH.order, default=0)),
            str(item.path),
        ),
    ), sorted(notes, key=lambda item: tuple(map(str, item)))


def _propose_repairs(data, shapes, session, failures):
    """Try combinations for one failing shape at a time and keep checked patches."""
    candidates = []
    notes = []
    ns = data.namespace_manager
    # Gate an empty patch to get the original findings in the same form as later checks.
    before = session.gate(RepairDelta.from_ntriples())
    before_count = sum(len(finding.reasons) for finding in before.remaining)

    for failure in failures:
        focus = from_n3(failure.focus)
        shape = URIRef(failure.shape_iri) if failure.shape_iri else None
        fields = (
            {shapes.value(prop, SH.path): prop for prop in shapes.objects(shape, SH.property)}
            if shape is not None
            else {}
        )
        options_by_field = []
        seen = set()
        for gap in failure.missing_obligations():
            try:
                path = from_n3(gap.path, nsm=shapes.namespace_manager)
            except (KeyError, ValueError):
                continue
            if gap.node != failure.focus or path not in fields or path in seen:
                continue
            seen.add(path)
            # A repair for a missing value should leave existing assertions in place.
            if sum(1 for _ in data.objects(focus, path)) < gap.required_count:
                options = _field_options(data, shapes, focus, path, fields[path])
                if options:
                    options_by_field.append(
                        [
                            (f"Set {path.n3(ns)} to {description}.", triples)
                            for description, triples in options
                        ]
                    )
                else:
                    notes.append(f"{focus.n3(ns)} needs a value for {path.n3(ns)} from you.")

        if not options_by_field:
            notes.append(f"No automatic patch suggested for {focus.n3(ns)}.")
            continue
        # Combine one suggestion per field and bound the number of patches we try.
        for bundle in islice(product(*options_by_field), MAX_OPTIONS):
            additions = [triple for _, triples in bundle for triple in triples]
            delta = _repair_delta(additions)
            # Shifty checks the patched graph against the original without saving the edits.
            outcome = session.gate(delta)
            remaining = sum(len(finding.reasons) for finding in outcome.remaining)
            # A patch can fix a field even while the component still fails another field.
            if outcome.is_sound and (outcome.is_progress or remaining < before_count):
                candidates.append(RepairOption(focus.n3(ns), tuple(bundle), remaining))
    return candidates, list(dict.fromkeys(notes))


@dataclass(frozen=True)
class RepairOption:
    focus: str
    changes: tuple
    remaining: int


class RepairReview:
    """Review and stage SHACL-checked edits on a copy of the asserted data."""

    def __init__(self, data: Graph, shapes: Graph, *, infer=False, bundled=False):
        self.graph = Graph()
        self.graph += data
        for prefix, uri in data.namespaces():
            self.graph.bind(prefix, uri, replace=True)
        for prefix, uri in shapes.namespaces():
            self.graph.bind(prefix, uri, override=False)
        self._shapes = shapes
        self._session = RepairSession(shapes, data, infer=infer)
        self._before = self._session.gate(RepairDelta.from_ntriples())
        self.diagnostics = self._session.diagnostics
        self.conforms = not self._before.remaining
        self.options, self.notes = [], []
        self.fields = []
        if bundled:
            self.options, self.notes = _propose_repairs(
                data, shapes, self._session, self._session.witnesses()
            )
        elif not self.conforms:
            self.fields, self.notes = _repair_fields(
                data, shapes, self._session, self._before.remaining
            )

    def choices(self, item):
        options = _field_options(
            self.graph,
            self._shapes,
            item.node,
            item.path,
            item.field,
            include_boolean_alternatives=True,
        )
        if item.path == FLEX.property_package and isinstance(item.node, URIRef):
            for package_class in PACKAGE_CLASSES:
                package, triples = self._new_package(item, package_class)
                ns = self.graph.namespace_manager
                pressure = ", pressure enabled" if package_class == FLEX.SimpleAqueousFlow else ""
                options.append(
                    (
                        f"Create {package.n3(ns)} ({package_class.n3(ns)}{pressure}) and link it",
                        triples,
                    )
                )
        return [
            (description, triples)
            for description, triples in options
            if self._check(item, triples)[1]
        ]

    def _new_package(self, item, package_class):
        suffix = str(package_class).rsplit("#", 1)[-1]
        stem = f"{item.node}-{suffix}"
        package = URIRef(stem)
        number = 2
        while (package, None, None) in self.graph or (None, None, package) in self.graph:
            package = URIRef(f"{stem}-{number}")
            number += 1
        triples = [(item.node, item.path, package), (package, RDF.type, package_class)]
        # A pressure-enabled aqueous package supports either pump power relation.
        if package_class == FLEX.SimpleAqueousFlow:
            triples.append((package, FLEX.has_pressure, Literal(True)))
        return package, triples

    def description(self, item):
        if item.existing is None:
            message = self._shapes.value(item.field, SH.message)
            if message:
                return message
        return self._shapes.value(item.field, SH.description)

    @property
    def remaining(self):
        return len(self._before.remaining)

    def input_hint(self, item):
        if item.path == FLEX.property_package:
            return "an existing package IRI or a package type to create and link"
        shape = quantity_shape(self._shapes, item.field)
        if shape is not None:
            unit_field = next(
                (
                    prop
                    for prop in self._shapes.objects(shape, SH.property)
                    if (prop, SH.path, QUDT.unit) in self._shapes
                ),
                None,
            )
            unit = self._shapes.value(unit_field, SH.defaultValue) if unit_field else None
            if unit is None:
                allowed = self._shapes.value(unit_field, SH["in"]) if unit_field else None
                unit = self._shapes.value(allowed, RDF.first) if allowed else None
            if unit is not None:
                return f"a number and QUDT unit, e.g. 1 {unit.n3(self.graph.namespace_manager)}"
            return "a number followed by a QUDT unit IRI"
        if self._shapes.value(item.field, SH.datatype) == XSD.boolean:
            return "true or false"
        if (
            self._shapes.value(item.field, SH["class"]) is not None
            or self._shapes.value(item.field, SH.nodeKind) == SH.IRI
            or item.path == QUDT.unit
        ):
            return "a prefixed name or full IRI"
        return "a Turtle value (number, literal, or IRI)"

    def manual(self, item, answer):
        namespace = self.graph.namespace_manager
        if quantity_shape(self._shapes, item.field) is not None:
            try:
                amount, unit = answer.split()
                number = Decimal(amount)
            except (ValueError, InvalidOperation):
                raise ValueError("Enter " + self.input_hint(item) + ".") from None
            unit = _term(unit, namespace)
            if not number.is_finite() or not isinstance(unit, URIRef):
                raise ValueError("Enter " + self.input_hint(item) + ".")
            return quantity_edit(item.node, item.path, Literal(number), unit)

        value = _term(answer, namespace)
        if item.path == FLEX.property_package:
            if value in PACKAGE_CLASSES:
                return self._new_package(item, value)[1]
            if not isinstance(value, URIRef) or not any(
                (value, RDF.type, package_class) in self.graph for package_class in PACKAGE_CLASSES
            ):
                raise ValueError(
                    "Use an existing package IRI or enter flex:SimpleAqueousFlow "
                    "or flex:SimpleGasFlow to create and link one."
                )
        if isinstance(value, BNode) and not answer.startswith("_:"):
            if self._shapes.value(item.field, SH.datatype) == XSD.string:
                value = Literal(answer)
            else:
                raise ValueError("Enter " + self.input_hint(item) + ". Quote text values.")
        if not isinstance(value, (Literal, URIRef, BNode)):
            raise TypeError("Enter a single RDF value.")
        return [(item.node, item.path, value)]

    def _check(self, item, triples):
        delta = _repair_delta(triples, item.deletions)
        result = self._session.gate(delta)
        if not result.is_sound:
            return delta, False
        # Once a quantity has both parts, require its unit and numeric bounds to agree.
        other_part = {QUDT.unit: QUDT.numericValue, QUDT.numericValue: QUDT.unit}.get(item.path)
        if (
            other_part is not None
            and (item.node, other_part, None) in self.graph
            and any(
                reason.value == item.node.n3()
                for finding in result.remaining
                for reason in finding.reasons
            )
        ):
            return delta, False
        previous = sum(len(finding.reasons) for finding in self._before.remaining)
        remaining = sum(len(finding.reasons) for finding in result.remaining)
        # Fixing one field can reduce the reasons while leaving its component nonconforming.
        return delta, result.is_progress or remaining < previous

    def stage(self, item, triples):
        delta, accepted = self._check(item, triples)
        if not accepted:
            raise ValueError("This edit must resolve a finding without introducing a new one.")
        self._session = self._session.advance(delta)
        self._before = self._session.gate(RepairDelta.from_ntriples())
        # Shifty's session can contain inferred triples. Save only the approved edits.
        for triple in item.deletions:
            self.graph.remove(triple)
        for triple in triples:
            self.graph.add(triple)

    def apply(self, choice: int) -> Graph:
        if not 1 <= choice <= len(self.options):
            raise ValueError(f"Choose a repair number from 1 to {len(self.options)}.")
        # Save only the approved additions, even when the gate ran inference.
        for _, triples in self.options[choice - 1].changes:
            for triple in triples:
                self.graph.add(triple)
        return self.graph
