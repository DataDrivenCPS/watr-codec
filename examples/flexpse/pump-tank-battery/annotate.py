# /// script
# requires-python = ">=3.12"
# dependencies = ["rdflib>=7.6.0"]
# ///

"""Add FlexPSE model selections and battery inputs to the example graph."""

from argparse import ArgumentParser
from pathlib import Path

from rdflib import Graph

parser = ArgumentParser(description=__doc__)
parser.add_argument("plant", type=Path, help="input Turtle equipment graph")
parser.add_argument("--output", type=Path, required=True, help="annotated Turtle output")
args = parser.parse_args()
model = Graph().parse(args.plant, format="turtle")

# Add one row to VALUES for each additional equipment type to map.
model.update("""
PREFIX watr: <https://watermetadata.org/ontology/watr#>
PREFIX flex: <https://flex-pse.org/ns#>

INSERT { ?equipment flex:model ?shape . }
WHERE {
    VALUES (?equipmentType ?shape) {
        (watr:Pump    flex:PumpShape)
        (watr:Tank    flex:TankShape)
        (watr:Battery flex:BatteryModelShape)
    }
    ?equipment a ?equipmentType .
    FILTER NOT EXISTS { ?equipment flex:model ?existingShape . }
}
""")

# Copy the battery ratings from the named properties in plant.ttl. FlexPSE
# expects numeric kWh and kW inputs, and QUDT quantity values for ratios.
battery_prefixes = """
PREFIX plant: <urn:example:pump-tank-battery#>
PREFIX flex: <https://flex-pse.org/ns#>
PREFIX s223: <http://data.ashrae.org/standard223#>
PREFIX qudt: <http://qudt.org/schema/qudt/>
PREFIX unit: <http://qudt.org/vocab/unit/>
"""

model.update(battery_prefixes + """
INSERT { ?battery ?field ?value . }
WHERE {
    VALUES (?property ?field ?unit) {
        (plant:battery-energy-rating flex:energy_capacity     unit:KiloW-HR)
        (plant:max-charge-power      flex:power_charge_max    unit:KiloW)
        (plant:max-discharge-power   flex:power_discharge_max unit:KiloW)
    }
    ?battery flex:model flex:BatteryModelShape ;
        s223:hasProperty ?property .
    ?property s223:hasValue ?value ;
        qudt:hasUnit ?unit .
    FILTER NOT EXISTS { ?battery ?field ?existingValue . }
}
""")

model.update(battery_prefixes + """
INSERT {
    ?battery ?field [
        a qudt:QuantityValue ;
        qudt:numericValue ?value ;
        qudt:unit ?unit
    ] .
}
WHERE {
    VALUES (?property ?field) {
        (plant:charge-efficiency    flex:eta_charge)
        (plant:discharge-efficiency flex:eta_discharge)
        (plant:min-soc              flex:soc_min)
        (plant:max-soc              flex:soc_max)
    }
    ?battery flex:model flex:BatteryModelShape ;
        s223:hasProperty ?property .
    ?property s223:hasValue ?value ;
        qudt:hasUnit ?unit .
    FILTER NOT EXISTS { ?battery ?field ?existingValue . }
}
""")

model.bind("flex", "https://flex-pse.org/ns#")
args.output.parent.mkdir(parents=True, exist_ok=True)
with args.output.open("xb") as output:
    model.serialize(destination=output, format="turtle")
print(f"Wrote {args.output}.")
