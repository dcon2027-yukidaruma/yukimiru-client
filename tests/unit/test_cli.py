import json
import sys

import pytest

from yukimiru import cli
from yukimiru.emulator import example


def test_pin_map_and_printed_example(capsys):
    assert cli.main(["pins"]) == 0
    assert "tx=GPIO14 (pin 8)" in capsys.readouterr().out
    assert cli.main(["pins", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ds18b20"]["pins"]["data"]["bcm"] == 4
    assert cli.main(["example", "--preset", "miswired"]) == 0
    assert json.loads(capsys.readouterr().out) == example("miswired")


def test_success_and_fault_output(capsys):
    assert cli.main(["simulate", "--json", "--sensor", "uart", "--sensor", "uart"]) == 0
    assert list(json.loads(capsys.readouterr().out)["readings"]) == ["uart"]
    assert cli.main(["simulate", "--preset", "miswired"]) == 1
    assert "uart         wiring_error" in capsys.readouterr().out


def test_custom_scenario_or_invalid_input(tmp_path, capsys):
    fixture = tmp_path / "mine.json"
    fixture.write_text(json.dumps(example("normal")), encoding="utf-8")
    assert cli.main(["simulate", "--scenario", str(fixture)]) == 0
    assert "temperature_c" in capsys.readouterr().out
    fixture.write_text("broken", encoding="utf-8")
    assert cli.main(["simulate", "--scenario", str(fixture)]) == 2
    assert "yukimiru:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--uart-baud", "0"], "UART baud must be positive"),
        (["--ads-channels", "1", "1", "2"], "ADS1115 channels must be distinct"),
    ],
)
def test_invalid_hardware_options(options, message, capsys):
    assert cli.main(["read", *options]) == 2
    assert message in capsys.readouterr().err


def test_hardware_output_uses_same_decoder(monkeypatch, capsys):
    class Hardware:
        def __init__(self, **options):
            assert options["address"] == 0x49
            assert options["channels"] == (0, 1, 2)

        def read(self, name):
            assert name == "hx711_10kg"
            return 0x800000

    monkeypatch.setattr(cli, "PiReader", Hardware)
    result = cli.main(["read", "--ads-address", "0x49", "--json", "--sensor", "hx711_10kg"])
    assert result == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "mode": "read",
        "readings": {
            "hx711_10kg": {"status": "ok", "values": {"counts": -8388608}},
        },
    }


def test_entrypoint_exit_status(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["yukimiru", "pins"])
    with pytest.raises(SystemExit) as result:
        cli.entrypoint()
    assert result.value.code == 0
