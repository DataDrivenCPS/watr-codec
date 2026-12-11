# Two pumps

Install [`flex-shacl`](../../../README.md#watr-to-flexpse) and run from the
repository root. The first validation reports that the second pump needs a
property package. During repair, choose **1** to link the existing package.
Repair also fills in the default efficiency.

```sh
flex-shacl validate examples/flexpse/pump/pump.ttl
flex-shacl repair examples/flexpse/pump/pump.ttl \
  --output .flex-run/pump_repaired.ttl
flex-shacl validate .flex-run/pump_repaired.ttl
flex-shacl build .flex-run/pump_repaired.ttl \
  --output .flex-run/pump_model.json
```

Inspect `.flex-run/pump_model.json`, the native FlexPSE configuration.
Supply a value in the input Turtle to override a shape default.
