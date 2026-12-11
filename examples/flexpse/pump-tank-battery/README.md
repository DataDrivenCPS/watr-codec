# Pump, tank, and battery

[plant.ttl](plant.ttl) is a WaTr and ASHRAE 223 description of a pump filling
a storage tank, with a battery at the grid connection. Install
[`flex-shacl`](../../../README.md#watr-to-flexpse) and run from the repository root.

1. Validate the equipment graph.

   ```sh
   flex-shacl validate examples/flexpse/pump-tank-battery/plant.ttl
   ```

2. Run [annotate.py](annotate.py). Its SPARQL table adds `flex:model` selections
   by WaTr equipment type. Validate the annotated copy to see the missing
   FlexPSE inputs.

   ```sh
   uv run examples/flexpse/pump-tank-battery/annotate.py \
     examples/flexpse/pump-tank-battery/plant.ttl --output .flex-run/plant_annotated.ttl
   flex-shacl validate .flex-run/plant_annotated.ttl
   ```

3. Repair the annotated graph. Enter `2000` kWh for battery capacity, choose the
   option to create an aqueous property package for the pump, and reuse that
   package for the tank. Shape defaults fill omitted values. The ASHRAE 223
   warnings describe observation points without sensors.

   ```sh
   flex-shacl repair .flex-run/plant_annotated.ttl \
     --output .flex-run/plant_repaired.ttl
   ```

4. Generate editable Python from the repaired graph and inferred connections.
   Review the port mappings and remaining TODOs in `.flex-run/plant.py`.

   ```sh
   flex-shacl scaffold .flex-run/plant_repaired.ttl \
     --output .flex-run/plant.py
   ```

The load-shifting reference case uses 500 kW in each direction, 95% charge and
discharge efficiency, and a 10–90% state-of-charge range. Supply those values
in the annotated Turtle to override the defaults. FlexPSE computes omitted
battery power limits from the energy capacity at a one-hour rate.
