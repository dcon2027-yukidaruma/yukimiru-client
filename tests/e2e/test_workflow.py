import json
import os
import subprocess
import sys

import pytest


@pytest.fixture
def invoke(tmp_path):
    # Reject DNS and IP sockets in the CLI process, including loopback.
    guard = tmp_path / "sitecustomize.py"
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
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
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


def test_editable_pin_scenario_runs_without_network(invoke, tmp_path):
    nominal = invoke("simulate", "--preset", "normal", "--json")
    assert nominal.returncode == 0, nominal.stderr
    assert len(json.loads(nominal.stdout)["readings"]) == 7
    template = invoke("example")
    assert template.returncode == 0, template.stderr

    fixture = json.loads(template.stdout)
    fixture["sensors"]["uart"]["pins"] = {"tx": 15, "rx": 14}
    fixture["sensors"]["hx711_5kg"]["pins"]["dt"] = None
    fixture["sensors"]["ds18b20"]["sample"] = "crc NO\nt=20000"
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")

    result = invoke("simulate", "--scenario", str(path), "--json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)["readings"]
    assert report["uart"]["status"] == "wiring_error"
    assert "expected GPIO14" in report["uart"]["error"]
    assert report["hx711_5kg"]["status"] == "disconnected"
    assert report["ds18b20"]["status"] == "read_error"
    assert report["am2302"]["values"]["temperature_c"] == 18.4


def test_selected_sensor_and_invalid_file(invoke, tmp_path):
    response = invoke("simulate", "--preset", "disconnected", "--sensor", "ads1115", "--json")
    assert response.returncode == 0, response.stderr
    assert list(json.loads(response.stdout)["readings"]) == ["ads1115"]
    assert invoke("simulate", "--scenario", str(tmp_path / "missing.json")).returncode == 2
