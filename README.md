# WaTr Codec
Utilities for encoding and decoding WaTr knowledge graphs from other formats (e.g., WaterTAP, PyPES)


## WaTr to FlexPSE

The optional `flex` extra adds `flex-shacl`. Run these from the repository root
with [uv](https://docs.astral.sh/uv/).

- [Pump walkthrough](examples/pump/README.md) shows validation, repair, and JSON export.
- [Pump, tank, and battery](examples/pump-tank-battery/README.md) starts with a WaTr
  equipment graph, selects FlexPSE models, and generates editable Python.

The first WaTr run downloads WaTr and QUDT into `.ontoenv/`. The package
includes the FlexPSE shapes and ASHRAE 223 graph. Run
`uv run --extra flex flex-shacl shapes` to regenerate `flex_shapes.ttl`.
