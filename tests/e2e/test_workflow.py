import json
import os
import subprocess
import sys
from copy import deepcopy

import pytest

EXPECTED_WIRING = {
    "ads1115": {"sda": 2, "scl": 3},
    "ds18b20": {"data": 4},
    "uart": {"tx": 14, "rx": 15},
    "hx711_10kg": {"dt": 5, "sck": 6},
    "hx711_5kg": {"dt": 13, "sck": 19},
    "hc_sr04": {"trig": 23, "echo": 24},
    "am2302": {"data": 17},
}
EXPECTED_VALUES = {
    "ads1115": {
        "bend_1": {"counts": 16000, "volts": 2.0},
        "bend_2": {"counts": 12000, "volts": 1.5},
        "rpr_220": {"counts": 500, "volts": 0.0625},
    },
    "ds18b20": {"temperature_c": -1.25},
    "uart": {"hex": "01 23 45 67", "bytes": 4},
    "hx711_10kg": {"counts": 234000},
    "hx711_5kg": {"counts": -100},
    "hc_sr04": {"distance_cm": 17.15, "echo_ns": 1_000_000},
    "am2302": {"temperature_c": 18.4, "humidity_percent": 70.2},
}
WIRES = [
    pytest.param(sensor, role, bcm, id=f"{sensor}-{role}-GPIO{bcm}")
    for sensor, pins in EXPECTED_WIRING.items()
    for role, bcm in pins.items()
]


@pytest.fixture(scope="session")
def invoke(tmp_path_factory):
    # Reject DNS and IP sockets in the CLI process, including loopback.
    guard = tmp_path_factory.mktemp("offline-guard") / "sitecustomize.py"
    guard.write_text(
        """import socket

class OfflineSocket(socket.socket):
    def __init__(self, family=socket.AF_INET, *args, **kwargs):
        if family in (socket.AF_INET, socket.AF_INET6):
            raise RuntimeError("E2E forbids IP sockets")
        super().__init__(family, *args, **kwargs)

def reject_dns(*args, **kwargs):
    raise RuntimeError("E2E forbids DNS")

socket.socket = OfflineSocket
socket.getaddrinfo = reject_dns
""",
        encoding="utf-8",
    )
    executable = os.environ.get("YUKIMIRU_E2E_EXE")
    command = [executable] if executable else [sys.executable, "-m", "yukimiru"]
    env = {**os.environ, "PYTHONPATH": str(guard.parent)}
    probe = subprocess.run(
        [sys.executable, "-c", "import socket; socket.socket()"],
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert probe.returncode != 0
    assert "E2E forbids IP sockets" in probe.stderr

    def run(*args):
        return subprocess.run(
            [*command, *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )

    return run


@pytest.fixture(scope="session")
def normal_scenario(invoke):
    result = invoke("example", "--preset", "normal")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def wiring(normal_scenario):
    return deepcopy(normal_scenario)


def simulate_file(invoke, tmp_path, scenario, *options):
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(scenario), encoding="utf-8")
    return invoke("simulate", "--scenario", str(path), "--json", *options)


def test_documented_bcm_pin_map(invoke):
    result = invoke("pins", "--json")
    assert result.returncode == 0, result.stderr
    pin_map = json.loads(result.stdout)
    assert {
        name: {role: pin["bcm"] for role, pin in sensor["pins"].items()}
        for name, sensor in pin_map.items()
    } == EXPECTED_WIRING


@pytest.mark.parametrize("sensor", EXPECTED_WIRING)
def test_each_sensor_reads_with_expected_wiring(invoke, tmp_path, wiring, sensor):
    assert wiring["sensors"][sensor]["pins"] == EXPECTED_WIRING[sensor]
    result = simulate_file(invoke, tmp_path, wiring, "--sensor", sensor)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "mode": "simulate",
        "readings": {sensor: {"status": "ok", "values": EXPECTED_VALUES[sensor]}},
    }


def test_editable_pin_scenario_runs_without_network(invoke, tmp_path, wiring):
    fixture = wiring
    fixture["sensors"]["uart"]["pins"] = {"tx": 15, "rx": 14}
    fixture["sensors"]["hx711_5kg"]["pins"]["dt"] = None
    fixture["sensors"]["ds18b20"]["sample"] = "crc NO\nt=20000"
    result = simulate_file(invoke, tmp_path, fixture)
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)["readings"]
    assert report["uart"]["status"] == "wiring_error"
    assert "expected GPIO14" in report["uart"]["error"]
    assert report["hx711_5kg"]["status"] == "disconnected"
    assert report["ds18b20"]["status"] == "read_error"
    assert report["am2302"]["values"]["temperature_c"] == 18.4


@pytest.mark.parametrize(("sensor", "role", "bcm"), WIRES)
@pytest.mark.parametrize("change", ["open", "miswired"])
def test_each_signal_line_can_fail(invoke, tmp_path, wiring, sensor, role, bcm, change):
    wiring["sensors"][sensor]["pins"][role] = None if change == "open" else 26
    result = simulate_file(invoke, tmp_path, wiring)
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)["readings"]
    expected = (
        {"status": "disconnected", "error": f"{role} is unconnected"}
        if change == "open"
        else {
            "status": "wiring_error",
            "error": f"{role} is wired to GPIO26; expected GPIO{bcm}",
        }
    )
    failures = {
        name: reading for name, reading in report.items() if reading["status"] != "ok"
    }
    assert failures == {sensor: expected}


def test_gpio_collision_reports_both_connections(invoke, tmp_path, wiring):
    wiring["sensors"]["am2302"]["pins"]["data"] = 4
    result = simulate_file(invoke, tmp_path, wiring)
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)["readings"]
    assert report["ds18b20"] == {
        "status": "wiring_error",
        "error": "GPIO4 has conflicting connections",
    }
    assert report["am2302"]["status"] == "wiring_error"
    assert report["ads1115"]["status"] == "ok"


@pytest.mark.parametrize("pin", [-1, 28])
def test_bcm_numbers_outside_header_range_are_rejected(invoke, tmp_path, wiring, pin):
    wiring["sensors"]["am2302"]["pins"]["data"] = pin
    result = simulate_file(invoke, tmp_path, wiring)
    assert result.returncode == 2
    assert "pins must be BCM integers 0–27 or null" in result.stderr


@pytest.mark.parametrize("pin", [0, 27])
def test_bcm_numbers_at_header_limits_are_accepted_as_wires(invoke, tmp_path, wiring, pin):
    wiring["sensors"]["am2302"]["pins"]["data"] = pin
    result = simulate_file(invoke, tmp_path, wiring, "--sensor", "am2302")
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["readings"]["am2302"] == {
        "status": "wiring_error",
        "error": f"data is wired to GPIO{pin}; expected GPIO17",
    }


@pytest.mark.parametrize("sensor", EXPECTED_WIRING)
def test_correct_wiring_with_unresponsive_device(invoke, tmp_path, wiring, sensor):
    wiring["sensors"][sensor]["sample"] = None
    result = simulate_file(invoke, tmp_path, wiring, "--sensor", sensor)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["readings"][sensor] == {
        "status": "read_error",
        "error": "no sensor response",
    }


@pytest.mark.parametrize(
    ("sensor", "raw", "field", "expected"),
    [
        pytest.param(
            "ads1115",
            [-32768, 0, 0],
            "bend_1",
            {"counts": -32768, "volts": -4.096},
            id="ads-min",
        ),
        pytest.param(
            "ads1115",
            [32767, 0, 0],
            "bend_1",
            {"counts": 32767, "volts": 4.095875},
            id="ads-max",
        ),
        pytest.param("ads1115", [-32769, 0, 0], None, None, id="ads-below-min"),
        pytest.param("ads1115", [32768, 0, 0], None, None, id="ads-above-max"),
        pytest.param("ds18b20", "crc YES\nt=-55000", "temperature_c", -55.0, id="ds-min"),
        pytest.param("ds18b20", "crc YES\nt=125000", "temperature_c", 125.0, id="ds-max"),
        pytest.param("ds18b20", "crc YES\nt=-55001", None, None, id="ds-below-min"),
        pytest.param("ds18b20", "crc YES\nt=125001", None, None, id="ds-above-max"),
        pytest.param("uart", "ff", "bytes", 1, id="uart-min"),
        pytest.param("uart", "a5" * 256, "bytes", 256, id="uart-max"),
        pytest.param("uart", "", None, None, id="uart-empty"),
        pytest.param("uart", "a5" * 257, None, None, id="uart-above-max"),
        pytest.param("hx711_10kg", 0x7FFFFF, "counts", 8388607, id="hx10-signed-max"),
        pytest.param("hx711_10kg", 0x800000, "counts", -8388608, id="hx10-signed-min"),
        pytest.param("hx711_10kg", 0x1000000, None, None, id="hx10-overflow"),
        pytest.param("hx711_5kg", 0x7FFFFF, "counts", 8388607, id="hx5-signed-max"),
        pytest.param("hx711_5kg", 0x800000, "counts", -8388608, id="hx5-signed-min"),
        pytest.param("hx711_5kg", -1, None, None, id="hx5-underflow"),
        pytest.param("hc_sr04", 116_619, "distance_cm", 2.0, id="hc-min"),
        pytest.param("hc_sr04", 23_323_615, "distance_cm", 400.0, id="hc-max"),
        pytest.param("hc_sr04", 116_618, None, None, id="hc-below-min"),
        pytest.param("hc_sr04", 23_323_616, None, None, id="hc-above-max"),
        pytest.param("am2302", [-40, 0], "temperature_c", -40, id="am-temperature-min"),
        pytest.param("am2302", [80, 0], "humidity_percent", 0, id="am-humidity-min"),
        pytest.param("am2302", [80, 100], "temperature_c", 80, id="am-temperature-max"),
        pytest.param("am2302", [-40, 100], "humidity_percent", 100, id="am-humidity-max"),
        pytest.param("am2302", [-40.01, 50], None, None, id="am-temperature-below-min"),
        pytest.param("am2302", [80.01, 50], None, None, id="am-temperature-above-max"),
        pytest.param("am2302", [20, -0.01], None, None, id="am-humidity-below-min"),
        pytest.param("am2302", [20, 100.01], None, None, id="am-humidity-above-max"),
    ],
)
def test_sensor_value_boundaries(invoke, tmp_path, wiring, sensor, raw, field, expected):
    wiring["sensors"][sensor]["sample"] = raw
    result = simulate_file(invoke, tmp_path, wiring, "--sensor", sensor)
    assert result.returncode == (1 if field is None else 0), result.stderr
    reading = json.loads(result.stdout)["readings"][sensor]
    if field is None:
        assert reading["status"] == "read_error"
    else:
        assert reading["status"] == "ok"
        assert reading["values"][field] == expected


def test_selected_sensor_and_invalid_file(invoke, tmp_path):
    response = invoke("simulate", "--preset", "disconnected", "--sensor", "ads1115", "--json")
    assert response.returncode == 0, response.stderr
    assert list(json.loads(response.stdout)["readings"]) == ["ads1115"]
    assert invoke("simulate", "--scenario", str(tmp_path / "missing.json")).returncode == 2
