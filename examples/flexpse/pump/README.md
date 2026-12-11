# Two pumps

Run from the repository root. Validation shows that the second pump needs a
property package. Repair fills in its default efficiency. Choose **1** to link
the existing package.

```sh
uv run --extra flex flex-shacl validate examples/flexpse/pump/pump.ttl
uv run --extra flex flex-shacl repair examples/flexpse/pump/pump.ttl --output .flex-run/pump_repaired.ttl
uv run --extra flex flex-shacl validate .flex-run/pump_repaired.ttl
uv run --extra flex flex-shacl build .flex-run/pump_repaired.ttl
```

Inspect `.flex-run/pump_repaired_model.json`, the native FlexPSE configuration.
Supply a value in the input Turtle to override a shape default.
