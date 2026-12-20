import pytest

from yukimiru.sensors import SENSORS, SensorError, collect, decode, pin_map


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


def test_ds18b20_rejects_an_all_zero_scratchpad_but_accepts_zero_degrees():
    invalid = "00 00 00 00 00 00 00 00 00"
    with pytest.raises(ValueError, match="all-zero scratchpad"):
        decode("ds18b20", f"{invalid} : crc=00 YES\n{invalid} t=0")

    valid = "00 00 4b 46 7f ff 0c 10 c8"
    assert decode("ds18b20", f"{valid} : crc=c8 YES\n{valid} t=0") == {"temperature_c": 0.0}


def test_normal_fixture_decodes_all_protocols():
    class StubReader:
        def read(self, name):
            return {
                "ads1115": [16000, 12000, 500],
                "ds18b20": "crc YES\nt=-1250",
                "uart": "ff 07 a1 a7",
                "hx711_10kg": 234000,
                "hx711_5kg": 0xFFFF9C,
                "hc_sr04": 1_000_000,
                "am2302": [18.4, 70.2],
            }[name]

    values = collect(StubReader(), list(SENSORS))
    assert all(result["status"] == "ok" for result in values.values())
    assert values["ads1115"]["values"]["bend_1"] == {"counts": 16000, "volts": 2.0}
    assert values["ds18b20"]["values"]["temperature_c"] == -1.25
    assert values["uart"]["values"] == {"hex": "ff 07 a1 a7", "bytes": 4, "distance_mm": 1953}
    assert values["hx711_10kg"]["values"]["counts"] == 234000
    assert values["hx711_5kg"]["values"]["counts"] == -100
    assert values["hc_sr04"]["values"]["distance_cm"] == 17.15
    assert values["am2302"]["values"]["humidity_percent"] == 70.2
    assert pin_map()["uart"]["pins"] == {
        "tx": {"bcm": 14, "header": 8},
        "rx": {"bcm": 15, "header": 10},
    }
    assert pin_map()["hx711_5kg"]["pins"] == {
        "dt": {"bcm": 5, "header": 29},
        "sck": {"bcm": 6, "header": 31},
    }
    assert pin_map()["hx711_10kg"]["pins"] == {
        "dt": {"bcm": 13, "header": 33},
        "sck": {"bcm": 19, "header": 35},
    }


def test_faults_do_not_stop_the_reader():
    class StubReader:
        def read(self, name):
            if name == "ds18b20":
                raise SensorError("disconnected", "missing")
            return "ff 07 a1 00"

    report = collect(StubReader(), ["ds18b20", "uart"])
    assert report["ds18b20"]["status"] == "disconnected"
    assert report["uart"]["status"] == "read_error"
    assert "checksum" in report["uart"]["error"]
    with pytest.raises(ValueError, match="out of range"):
        decode("uart", "ff 00 13 12")
