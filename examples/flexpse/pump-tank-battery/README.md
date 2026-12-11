# Pump, tank, and battery

[plant.ttl](plant.ttl) is a WaTr and ASHRAE 223 description of a pump filling
a storage tank. The behind-the-meter battery shifts electrical demand across
time at the site's grid connection. Install
[`flex-shacl`](../../../README.md#watr-to-flexpse) and run from the repository root.

1. Validate the equipment graph.

   ```sh
   flex-shacl validate examples/flexpse/pump-tank-battery/plant.ttl
   ```

2. Run [annotate.py](annotate.py). It selects FlexPSE models by WaTr equipment
   type and maps the battery's `s223:hasProperty` ratings into the FlexPSE
   fields. This carries over the 2,000 kWh capacity, 500 kW limit in each
   direction, 95% efficiencies, and 10–90% state-of-charge range. Validate the
   annotated copy to see what the pump and tank still need.

   ```sh
   uv run examples/flexpse/pump-tank-battery/annotate.py \
     examples/flexpse/pump-tank-battery/plant.ttl --output .flex-run/plant_annotated.ttl
   flex-shacl validate .flex-run/plant_annotated.ttl
   ```

3. Repair the annotated graph. Choose **1** to create an aqueous property
   package for the pump, then choose **1** again to reuse it for the tank.
   Shape defaults fill other omitted values. The ASHRAE 223 warnings describe
   observation points without sensors.

   ```sh
   flex-shacl repair .flex-run/plant_annotated.ttl \
     --output .flex-run/plant_repaired.ttl
   ```

4. Generate editable Python from the repaired graph and inferred connections.
   Review the port mappings and remaining TODOs in `.flex-run/plant.py`. Both
   water units refer to `model.pump_SimpleAqueousFlow`, named for the pump
   because repair created the shared package there.

   ```sh
   flex-shacl scaffold .flex-run/plant_repaired.ttl \
     --output .flex-run/plant.py
   ```

The scaffold expresses the battery's percentages as fractions. Both
efficiencies are 0.95 to floating-point precision, and `soc_min` and
`soc_max` are 0.1 and 0.9.
