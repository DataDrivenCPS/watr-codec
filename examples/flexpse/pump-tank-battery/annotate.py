# /// script
# requires-python = ">=3.12"
# dependencies = ["rdflib>=7.6.0"]
# ///

"""Add FlexPSE model selections to a Turtle equipment graph."""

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

model.bind("flex", "https://flex-pse.org/ns#")
args.output.parent.mkdir(parents=True, exist_ok=True)
with args.output.open("xb") as output:
    model.serialize(destination=output, format="turtle")
print(f"Wrote {args.output}.")
