import pytest

pytest.importorskip("flexops")
pytest.importorskip("ontoenv")
pytest.importorskip("shifty")

from flexops.unit_models import BatteryModel, Pump
from pyomo.common.config import ConfigDict, ConfigValue

from watr_codec.flex_shacl import extract_config_spec


def test_infers_pump_constraints_from_config():
    spec = extract_config_spec("Pump", Pump._ComponentDataClass.CONFIG)
    fields = {field.name: field for field in spec.fields}
    assert fields["power_relation"].allowed_values == ["constant_intensity", "hydraulic"]
    assert fields["efficiency"].min_exclusive == 0
    assert fields["efficiency"].max_inclusive == 1


def test_distinguishes_open_and_closed_bounds():
    spec = extract_config_spec("BatteryModel", BatteryModel._ComponentDataClass.CONFIG)
    fields = {field.name: field for field in spec.fields}
    assert fields["eta_charge"].min_exclusive == 0
    assert fields["soc_min"].min_inclusive == 0
    assert fields["soc_min"].min_exclusive is None


def test_does_not_infer_a_partial_guard_or_call_the_validator():
    from rdflib import XSD

    def domain(value):
        if isinstance(value, (int, float)) and 0 < value < 1 and value != 0.5:
            return float(value)
        raise AssertionError("Shape generation must not call this validator")

    config = ConfigDict()
    config.declare("fraction", ConfigValue(default=0.5, domain=domain))
    spec = extract_config_spec("Example", config)
    assert spec.unregistered_domains == [("Example.fraction", domain)]
    assert spec.fields[0].min_exclusive is None

    overridden = extract_config_spec(
        "Example", config, custom_domains={domain: {"datatype": XSD.string}}
    )
    assert overridden.unregistered_domains == []
    assert overridden.fields[0].datatype == XSD.string
