import subprocess
import sys
from math import isclose
from pathlib import Path

import pytest
from rdflib import RDF, Graph, Literal, Namespace

pytest.importorskip("flexops")
pytest.importorskip("ontoenv")
pytest.importorskip("shifty")

from watr_codec.flexpse import FLEX
from watr_codec.flexpse.builder import build_model_from_rdf
from watr_codec.flexpse.cli import main
from watr_codec.flexpse.qudt import QUDT, UNIT
from watr_codec.flexpse.topology import S223, connections223
from watr_codec.flexpse.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]
EX = Namespace("https://example.org/plant#")
FLEX_DATA = ROOT / "watr_codec/flexpse/data"
SHAPES = FLEX_DATA / "flex_shapes.ttl"
PUMP_EXAMPLE = ROOT / "examples/flexpse/pump/pump.ttl"
A2O_EXAMPLE = Path(__file__).with_name("fixtures") / "a2o-train.ttl"


def test_validate_requires_an_explicit_input(capsys):
    with pytest.raises(SystemExit) as error:
        main(["validate"])
    assert error.value.code == 2
    assert "the following arguments are required: data" in capsys.readouterr().err


def test_plant_annotation_copies_battery_ratings_and_preserves_explicit_inputs(tmp_path):
    example = ROOT / "examples/flexpse/pump-tank-battery"
    battery = Namespace("urn:example:pump-tank-battery#").battery
    original = Graph().parse(example / "plant.ttl")
    original.add((battery, FLEX.eta_charge, EX.explicit_efficiency))
    original.add((EX.explicit_efficiency, RDF.type, QUDT.QuantityValue))
    original.add((EX.explicit_efficiency, QUDT.numericValue, Literal(92)))
    original.add((EX.explicit_efficiency, QUDT.unit, UNIT.PERCENT))
    source = tmp_path / "plant.ttl"
    original.serialize(source, format="turtle")
    output = tmp_path / "plant_annotated.ttl"

    subprocess.run(
        [sys.executable, example / "annotate.py", source, "--output", output],
        check=True,
    )

    annotated = Graph().parse(output)
    assert set(original) <= set(annotated)
    assert list(annotated.objects(battery, FLEX.eta_charge)) == [EX.explicit_efficiency]
    for field, value in (
        (FLEX.energy_capacity, 2000),
        (FLEX.power_charge_max, 500),
        (FLEX.power_discharge_max, 500),
    ):
        assert annotated.value(battery, field, any=False).toPython() == value
    for field, value in (
        (FLEX.eta_discharge, 95),
        (FLEX.soc_min, 10),
        (FLEX.soc_max, 90),
    ):
        quantity = annotated.value(battery, field, any=False)
        assert (quantity, RDF.type, QUDT.QuantityValue) in annotated
        assert (quantity, QUDT.unit, UNIT.PERCENT) in annotated
        assert annotated.value(quantity, QUDT.numericValue, any=False).toPython() == value


def test_validate_and_repair_use_the_same_model_annotations(tmp_path, capsys):
    graph = Graph().parse(PUMP_EXAMPLE)
    graph.remove((EX.pump_incomplete, RDF.type, FLEX.Pump))
    data = tmp_path / "pump.ttl"
    graph.serialize(data, format="turtle")
    annotations = tmp_path / "annotations.ttl"
    Graph().add((EX.pump_incomplete, FLEX.model, FLEX.PumpShape)).serialize(
        annotations, format="turtle"
    )
    args = [str(data), "--annotations", str(annotations), "--shapes", str(SHAPES)]

    assert main(["validate", *args]) == 1
    report = capsys.readouterr().out
    assert "pump_incomplete" in report and "flex:property_package" in report
    assert "flex:efficiency" not in report
    assert "Hydraulic pumps need" not in report

    repaired = tmp_path / "out" / "repaired.ttl"
    assert main(["repair", *args, "--choose", "1", "--output", str(repaired)]) == 0
    assert main(["validate", str(repaired), "--shapes", str(SHAPES)]) == 0
    assert data.is_file() and annotations.is_file()


def test_custom_shapes_supplement_flexpse_shapes(tmp_path, capsys):
    shapes = tmp_path / "shapes.ttl"
    shapes.write_text(
        "@prefix sh: <http://www.w3.org/ns/shacl#> .\n"
        "<urn:example:shape> a sh:NodeShape ; sh:targetNode <urn:example:node> ;\n"
        "    sh:property [ sh:path <urn:example:required> ; sh:minCount 1 ] .\n"
    )
    data = tmp_path / "data.ttl"
    data.write_text(f"<urn:example:node> <{FLEX.model}> <{FLEX.Pump}> .\n")

    assert main(["validate", str(data), "--shapes", str(shapes)]) == 1
    report = capsys.readouterr().out
    assert "FlexPSE components selected: 1" in report
    assert "PumpShape" in report and "urn:example:required" in report

    assert main(["repair", str(data), "--shapes", str(shapes)]) == 0
    suggestions = capsys.readouterr().out
    assert "No automatic patch suggested" in suggestions
    assert "validate --verbose" in suggestions and "Constraint:" not in suggestions


def test_repair_saves_shape_defaults_and_keeps_an_explicit_quantity(tmp_path, monkeypatch, capsys):
    answers = iter(["flex:SimpleAqueousFlow"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    output = tmp_path / "repaired.ttl"

    assert main(["repair", str(PUMP_EXAMPLE), "--output", str(output)]) == 0
    transcript = capsys.readouterr().out
    assert transcript.count("Focus node ex:pump_incomplete") == 1
    assert "Value node ex:pump_incomplete" in transcript
    assert "1. ex:aq_props" in transcript
    assert "Create ex:pump_incomplete-SimpleAqueousFlow" in transcript
    assert "Applied 1 FlexPSE defaults." in transcript
    assert "flex:efficiency" not in transcript
    data = Graph().parse(output)
    package = data.value(EX.pump_incomplete, FLEX.property_package)
    assert (package, RDF.type, FLEX.SimpleAqueousFlow) in data
    assert data.value(package, FLEX.has_pressure) == Literal(True)
    default = data.value(EX.pump_incomplete, FLEX.efficiency)
    override = data.value(EX.pump_good, FLEX.efficiency)
    assert data.value(default, QUDT.numericValue).toPython() == 0.7
    assert data.value(override, QUDT.numericValue).toPython() == 75
    assert data.value(override, QUDT.unit) == UNIT.PERCENT
    assert main(["validate", str(output)]) == 0


def test_battery_repair_accepts_capacity_without_requiring_a_package(tmp_path, monkeypatch, capsys):
    source = tmp_path / "battery.ttl"
    source.write_text(f"<{EX.battery}> <{FLEX.model}> <{FLEX.BatteryModel}> .\n")
    answers = iter(["2000"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    output = tmp_path / "repaired.ttl"

    assert main(["repair", str(source), "--output", str(output)]) == 0
    assert "property_package" not in capsys.readouterr().out
    data = Graph().parse(output)
    assert data.value(EX.battery, FLEX.energy_capacity) == Literal(2000)
    assert data.value(EX.battery, FLEX.property_package) is None
    assert data.value(EX.battery, FLEX.dynamic) == Literal(False)
    assert data.value(EX.battery, FLEX.power_charge_max) is None
    assert main(["validate", str(output)]) == 0


def test_build_uses_shape_defaults_and_native_battery_power_fallback(tmp_path):
    source = tmp_path / "battery.ttl"
    source.write_text(
        "@prefix flex: <https://flex-pse.org/ns#> .\n"
        "@prefix qudt: <http://qudt.org/schema/qudt/> .\n"
        "@prefix unit: <http://qudt.org/vocab/unit/> .\n"
        f"<{EX.battery}> flex:model flex:BatteryModel ; flex:energy_capacity 2000.0 ;\n"
        "  flex:power_charge_max 500.0 ;\n"
        "  flex:eta_charge [ a qudt:QuantityValue ; qudt:numericValue 95 ;"
        " qudt:unit unit:PERCENT ] .\n"
    )
    battery = build_model_from_rdf(source).plant.battery
    assert isclose(battery.config.eta_charge, 0.95)
    assert battery.config.eta_discharge == 1.0
    assert next(iter(battery.power_charge.values())).ub == 500
    assert next(iter(battery.power_discharge.values())).ub == 2000


def test_repair_groups_nested_findings_and_filters_incompatible_units(tmp_path, monkeypatch, capsys):
    data = Graph().parse(PUMP_EXAMPLE)
    quantity = data.value(EX.pump_good, FLEX.efficiency)
    data.remove((quantity, QUDT.numericValue, None))
    data.remove((quantity, QUDT.unit, None))
    source = tmp_path / "pump.ttl"
    data.serialize(source, format="turtle")
    answers = iter(["m", "75", "m", "unit:PERCENT", "", "q"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    output = tmp_path / "repaired.ttl"

    assert main(["repair", str(source), "--output", str(output)]) == 0
    transcript = capsys.readouterr().out
    nested = transcript.split("Focus node ex:pump_incomplete")[0]
    assert "via flex:efficiency" in nested
    assert "qudt:numericValue" in nested and "qudt:unit" in nested
    assert "unit:PERCENT (allowed value)" in nested
    assert "unit:UNITLESS (shape default)" not in nested
    assert "Some SHACL findings remain." in transcript
    repaired = Graph().parse(output)
    quantity = repaired.value(EX.pump_good, FLEX.efficiency)
    assert repaired.value(quantity, QUDT.numericValue) == Literal(75)
    assert repaired.value(quantity, QUDT.unit) == UNIT.PERCENT
    assert repaired.value(EX.pump_incomplete, FLEX.property_package) is None


def test_validate_selects_watr_from_imports_and_accepts_an_override(tmp_path, monkeypatch, capsys):
    path = tmp_path / "treatment.ttl"
    path.write_bytes(A2O_EXAMPLE.read_bytes())
    profiles = []

    def load_shapes(self, profile, *, path=None):
        profiles.append(profile)
        if profile == "flex":
            return Graph().parse(SHAPES)
        return Graph().parse(
            data="@prefix sh: <http://www.w3.org/ns/shacl#> . "
            "<urn:example:shape> a sh:NodeShape ; sh:targetNode <urn:example:node> ."
        )

    monkeypatch.setattr(Workspace, "shapes", load_shapes)
    assert main(["validate", str(path)]) == 0
    report = capsys.readouterr().out
    assert "FlexPSE shapes + WaTr 0.3.rc2 + ASHRAE 223" in report
    assert "FlexPSE components selected: 0" in report
    assert main(["validate", str(path), "--profile", "flex"]) == 0
    assert profiles == ["flex", "watr", "flex"]

    annotations = tmp_path / "annotations.ttl"
    annotations.write_text(
        f"<https://watermetadata.org/ontology/modules/examples/a2o-train#rasPump> "
        f"<{FLEX.model}> <{FLEX.Pump}> .\n"
    )
    assert main(["validate", str(path), "--annotations", str(annotations)]) == 1
    report = capsys.readouterr().out
    assert "FlexPSE components selected: 1" in report
    assert "WaTr 0.3.rc2 + ASHRAE 223" in report and "flex:property_package" in report


def test_scaffold_writes_editable_arcs_from_inferred_a2o_connections(tmp_path, monkeypatch):
    load_shapes = Workspace.shapes

    def shapes(self, profile="flex", *, path=None):
        if profile == "watr":
            return Graph().parse(FLEX_DATA / "223.ttl")
        return load_shapes(self, profile, path=path)

    monkeypatch.setattr(Workspace, "shapes", shapes)
    data = Graph().parse(A2O_EXAMPLE)
    for predicate in (S223.connectsAt, S223.connectsFrom, S223.connectsTo, S223.connectsThrough):
        data.remove((None, predicate, None))
    input_path = tmp_path / "cnx-only.ttl"
    data.serialize(input_path, format="turtle")
    output = tmp_path / "a2o.py"
    assert (
        main(
            [
                "--workspace",
                str(tmp_path),
                "scaffold",
                str(input_path),
                "--shapes",
                str(SHAPES),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    source = output.read_text()
    compile(source, str(output), "exec")
    assert "model.plant = PlantBlock" in source
    assert "# model.plant.rasPump = unit_models.Pump(" in source
    assert source.count(" = Arc(") == 9
    assert "# model.plant.connAerobicToClarifier = Arc(" in source
    assert "source=model.plant.aerobicZone.find_component('aerobicOutlet')" in source
    assert "aerobicZone.aerobicOutlet" in source and "clarifier.clarifierInlet" in source
    assert not (tmp_path / ".ontoenv").exists()


def test_topology_can_read_ownership_declared_on_flexpse_units():
    data = Graph()
    for triple in (
        (EX.pipe, RDF.type, S223.Connection),
        (EX.pipe, S223.connectsAt, EX.discharge),
        (EX.pipe, S223.connectsAt, EX.suction),
        (EX.upstream, S223.hasConnectionPoint, EX.discharge),
        (EX.downstream, S223.hasConnectionPoint, EX.suction),
        (EX.discharge, RDF.type, S223.OutletConnectionPoint),
        (EX.suction, RDF.type, S223.InletConnectionPoint),
    ):
        data.add(triple)

    links, unresolved = connections223(data)
    assert not unresolved
    (link,) = links
    assert (link.source, link.outlet) == (EX.upstream, EX.discharge)
    assert (link.destination, link.inlet) == (EX.downstream, EX.suction)
