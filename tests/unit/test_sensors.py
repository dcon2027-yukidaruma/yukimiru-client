import json

import pytest

from yukimiru.emulator import Emulator, example
from yukimiru.sensors import SENSORS, collect, decode, pin_map


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("ads1115", [True, 0, 0]),
        ("ads1115", [0, -32769, 0]),
        ("ads1115", [0, 0]),
        ("ds18b20", None),
        ("ds18b20", "crc YES\nno temperature"),
        ("ds18b20", "crc YES\nt=125001"),
        ("ds18b20", "crc NO\nt=2000"),
        ("uart", 12),
        ("uart", "xy"),
        ("uart", ""),
        ("hx711_10kg", -1),
        ("hx711_5kg", 0x1000000),
        ("hc_sr04", 0),
        ("hc_sr04", 38_000_000),
        ("am2302", [20, None]),
        ("am2302", [20, 110]),
        ("am2302", [float("nan"), 40]),
        ("other", []),
    ],
)
def test_invalid_protocol_samples(name, raw):
    with pytest.raises(ValueError):
        decode(name, raw)


def test_normal_fixture_decodes_all_protocols():
    values = collect(Emulator(example("normal")), list(SENSORS))
    assert all(result["status"] == "ok" for result in values.values())
    assert values["ads1115"]["values"]["bend_1"] == {"counts": 16000, "volts": 2.0}
    assert values["ds18b20"]["values"]["temperature_c"] == -1.25
    assert values["uart"]["values"] == {"hex": "01 23 45 67", "bytes": 4}
    assert values["hx711_10kg"]["values"]["counts"] == 234000
    assert values["hx711_5kg"]["values"]["counts"] == -100
    assert values["hc_sr04"]["values"]["distance_cm"] == 17.15
    assert values["am2302"]["values"]["humidity_percent"] == 70.2
    assert pin_map()["uart"]["pins"] == {
        "tx": {"bcm": 14, "header": 8},
        "rx": {"bcm": 15, "header": 10},
    }


@pytest.mark.parametrize(
    ("preset", "failures"),
    [
        ("disconnected", {"ds18b20": "disconnected", "am2302": "disconnected"}),
        ("miswired", {"uart": "wiring_error"}),
        ("bad-data", {"ds18b20": "read_error", "hc_sr04": "read_error"}),
    ],
)
def test_emulated_faults_are_isolated(preset, failures):
    values = collect(Emulator(example(preset)), list(SENSORS))
    assert {
        name: item["status"] for name, item in values.items() if item["status"] != "ok"
    } == failures
    assert values["ads1115"]["status"] == "ok"


def test_duplicate_and_missing_connections(tmp_path):
    fixture = example("normal")
    fixture["sensors"]["uart"]["pins"]["tx"] = 17
    del fixture["sensors"]["hc_sr04"]["pins"]["echo"]
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    values = collect(Emulator.from_file(path), ["am2302", "hc_sr04"])
    assert values["am2302"]["status"] == "wiring_error"
    assert "conflicting connections" in values["am2302"]["error"]
    assert values["hc_sr04"]["status"] == "disconnected"


@pytest.mark.parametrize(
    "fixture",
    [
        [],
        {"sensors": []},
        {"sensors": {"extra": {}}},
        {"sensors": {"am2302": []}},
        {"sensors": {"am2302": {"pins": [], "sample": [20, 40]}}},
        {"sensors": {"am2302": {"pins": {"x": 17}, "sample": [20, 40]}}},
        {"sensors": {"am2302": {"pins": {"data": 40}, "sample": [20, 40]}}},
        {"sensors": {"am2302": {"pins": {"data": True}, "sample": [20, 40]}}},
    ],
)
def test_invalid_scenario_shapes(fixture):
    with pytest.raises(ValueError):
        Emulator(fixture)
