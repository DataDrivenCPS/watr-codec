# WaTr Codec

Codecs for converting WaTr knowledge graphs to and from other formats.

| Codec | Package | Tests |
| --- | --- | --- |
| PyPES to WaTr | [`watr_codec.pypes`](watr_codec/pypes) | [PyPES tests](tests/pypes) |
| WaTr to FlexPSE | [`watr_codec.flexpse`](watr_codec/flexpse) | [FlexPSE tests](tests/flexpse) |

Each package keeps its mapping data or shapes in its own `data/` directory.

## WaTr to FlexPSE

Install the tool once from the repository root with [uv](https://docs.astral.sh/uv/guides/tools/#installing-tools).

```sh
uv tool install '.[flex]'
flex-shacl --help
```

If uv reports that its tool directory is missing from your PATH, run
`uv tool update-shell` and open a new terminal.

- [Pump walkthrough](examples/flexpse/pump/README.md) shows validation, repair, and JSON export.
- [Pump, tank, and battery](examples/flexpse/pump-tank-battery/README.md) starts with a WaTr
  equipment graph, selects FlexPSE models, and generates editable Python.

The walkthroughs read from `examples/flexpse/` and write generated files to
`.flex-run/`. The first run with the WaTr profile downloads WaTr and QUDT into
`.ontoenv/`. The package includes the FlexPSE shapes and ASHRAE 223 graph.

Regenerate the packaged FlexPSE shapes with the following command.

```sh
flex-shacl shapes \
  --output watr_codec/flexpse/data/flex_shapes.ttl
```
