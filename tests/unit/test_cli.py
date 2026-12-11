import json
import sys

import pytest

from yukimiru import cli


def test_pin_map(capsys):
    assert cli.main(["pins"]) == 0
    assert "tx=GPIO14 (pin 8)" in capsys.readouterr().out
    assert cli.main(["pins", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ds18b20"]["pins"]["data"]["bcm"] == 4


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
