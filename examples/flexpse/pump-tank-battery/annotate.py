"""Regenerate plant_annotated.ttl from the equipment types in plant.ttl."""

from pathlib import Path

from rdflib import Graph

HERE = Path(__file__).resolve().parent
model = Graph().parse(HERE / "plant.ttl", format="turtle")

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
output = HERE / "plant_annotated.ttl"
model.serialize(destination=output, format="turtle")
print(f"Wrote {output}.")
