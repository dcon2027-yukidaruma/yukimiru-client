import shlex
from configparser import ConfigParser
from pathlib import Path

import pytest

from yukimiru import cli, pi

ANSIBLE = Path(__file__).resolve().parents[2] / "ansible"
FIRST = "28-000000000001"
SECOND = "28-00000abcdef0"


@pytest.mark.parametrize(
    ("variables", "valid"),
    [
        ({}, True),
        ({"yukimiru_ds_id": SECOND}, True),
        ({"yukimiru_ds_id": "10-00000abcdef0"}, False),
        ({"yukimiru_ds_id": "28-abc"}, False),
        ({"yukimiru_ds_id": "28-00000abcdefg"}, False),
        ({"yukimiru_ds_id": SECOND.upper()}, False),
        ({"yukimiru_ds_id": SECOND + " --flush-only"}, False),
        ({"yukimiru_ds_id": SECOND + "\n"}, False),
        ({"yukimiru_ds_id": False}, False),
    ],
)
def test_collector_validates_ds_id(run_playbook, tmp_path, variables, valid):
    inventory = tmp_path / "inventory.ini"
    inventory.write_text("[raspberry_pi]\nlocalhost\n")
    result = run_playbook(
        ANSIBLE / "setup.yml",
        "--check",
        "--tags",
        "validate_ds_id",
        "--skip-tags",
        "always",
        variables={"yukimiru_upload_enabled": True, **variables},
        inventory=inventory,
    )
    if valid:
        assert result.returncode == 0, result.stdout
    else:
        assert result.returncode != 0 and "yukimiru_ds_id" in result.stdout, result.stdout


def collector_args(**overrides):
    jinja2 = pytest.importorskip("jinja2")
    yaml = pytest.importorskip("yaml")
    defaults = yaml.safe_load((ANSIBLE / "group_vars/raspberry_pi.yml").read_text())
    template = ANSIBLE / "templates/yukimiru-collector.service.j2"
    service = jinja2.Template(template.read_text(), undefined=jinja2.StrictUndefined).render(
        {**defaults, **overrides},
        yukimiru_bin="/home/pi/.local/bin",
        yukimiru_install_user="pi",
    )
    unit = ConfigParser()
    unit.read_string(service)
    _, *argv = shlex.split(unit["Service"]["ExecStart"])
    args = cli.parser().parse_args(argv)
    assert args.command == "upload"
    assert args.sensor == (overrides.get("yukimiru_upload_sensors") or None)
    return args


def test_ds_id_preserves_default_and_explicit_sensor_sets():
    assert collector_args(yukimiru_ds_id=SECOND).ds_id == SECOND
    args = collector_args(yukimiru_ds_id=SECOND, yukimiru_upload_sensors=["uart", "ds18b20"])
    assert args.ds_id == SECOND


def test_scheduled_ds18b20_selection(monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "W1_DEVICES", tmp_path)
    monkeypatch.setattr(pi, "require_pi4", lambda: None)

    def attach(sensor_id, temperature):
        device = tmp_path / sensor_id
        device.mkdir()
        (device / "w1_slave").write_text(f"crc YES\nt={temperature}")

    auto = collector_args(yukimiru_upload_sensors=["ds18b20"])
    selected = collector_args(yukimiru_upload_sensors=["ds18b20"], yukimiru_ds_id=SECOND)
    attach(FIRST, 20000)
    assert cli.read_hardware(auto)["ds18b20"]["values"] == {"temperature_c": 20.0}
    assert cli.read_hardware(selected)["ds18b20"]["status"] == "disconnected"

    attach(SECOND, -2000)
    assert cli.read_hardware(auto)["ds18b20"]["status"] == "read_error"
    assert cli.read_hardware(selected)["ds18b20"]["values"] == {"temperature_c": -2.0}
