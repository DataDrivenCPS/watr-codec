# WaTr Codec

Codecs for converting WaTr knowledge graphs to and from other formats.

| Codec | Package | Tests |
| --- | --- | --- |
| PyPES to WaTr | [`watr_codec.pypes`](watr_codec/pypes) | [PyPES tests](tests/pypes) |
| WaTr to FlexPSE | [`watr_codec.flexpse`](watr_codec/flexpse) | [FlexPSE tests](tests/flexpse) |

Each package keeps its mapping data or shapes in its own `data/` directory.

## WaTr to FlexPSE

The optional `flex` extra adds `flex-shacl`. Run these from the repository root
with [uv](https://docs.astral.sh/uv/).

- [Pump walkthrough](examples/flexpse/pump/README.md) shows validation, repair, and JSON export.
- [Pump, tank, and battery](examples/flexpse/pump-tank-battery/README.md) starts with a WaTr
  equipment graph, selects FlexPSE models, and generates editable Python.

The first WaTr run downloads WaTr and QUDT into `.ontoenv/`. The package
includes the FlexPSE shapes and ASHRAE 223 graph. Run
`uv run --extra flex flex-shacl shapes` to regenerate `flex_shapes.ttl`.
