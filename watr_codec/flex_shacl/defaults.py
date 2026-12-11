"""Fill omitted FlexPSE config fields from the selected SHACL shapes."""

from rdflib import RDF, BNode, URIRef

from .qudt import QUDT
from .shapes import FLEX, SH


def quantity_shape(shapes, field):
    shape = shapes.value(field, SH.node)
    if shape is not None and (shape, SH["class"], QUDT.QuantityValue) in shapes:
        return shape
    return None


def quantity_default(shapes, shape):
    defaults = {
        shapes.value(prop, SH.path): shapes.value(prop, SH.defaultValue)
        for prop in shapes.objects(shape, SH.property)
    }
    return defaults.get(QUDT.numericValue), defaults.get(QUDT.unit)


def quantity_edit(node, path, number, unit):
    value = BNode()
    return [
        (node, path, value),
        (value, RDF.type, QUDT.QuantityValue),
        (value, QUDT.numericValue, number),
        (value, QUDT.unit, unit),
    ]


def apply_model_defaults(data, shapes):
    """Populate missing config values on selected units in the working graph."""
    pending = [
        (node, shape)
        for shape in shapes.subjects(FLEX.isModelShape)
        for node in shapes.objects(shape, SH.targetNode)
    ]
    seen = set()
    applied = 0
    while pending:
        node, shape = pending.pop()
        if (node, shape) in seen:
            continue
        seen.add((node, shape))
        for field in shapes.objects(shape, SH.property):
            if (field, FLEX.configKey, None) not in shapes:
                continue
            path = shapes.value(field, SH.path)
            if not isinstance(path, URIRef):
                continue
            qv_shape = quantity_shape(shapes, field)
            values = list(data.objects(node, path))
            if values:
                # A supplied quantity is one complete config value. Validate its units as written.
                nested = shapes.value(field, SH.node)
                if qv_shape is None and nested is not None:
                    pending.extend((value, nested) for value in values)
                continue

            default = shapes.value(field, SH.defaultValue)
            if qv_shape is not None:
                amount, unit = quantity_default(shapes, qv_shape)
                if amount is None or unit is None:
                    continue
                for triple in quantity_edit(node, path, amount, unit):
                    data.add(triple)
            elif default is not None:
                data.add((node, path, default))
            else:
                continue
            applied += 1
    return applied
