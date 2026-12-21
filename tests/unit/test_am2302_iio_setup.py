import importlib.util
from pathlib import Path

import pytest

ANSIBLE = Path(__file__).resolve().parents[2] / "ansible"
SPEC = importlib.util.spec_from_file_location(
    "am2302_iio_setup", ANSIBLE / "files" / "am2302-iio.py"
)
assert SPEC is not None and SPEC.loader is not None
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


@pytest.fixture
def system(monkeypatch, tmp_path):
    model = tmp_path / "model"
    model.write_bytes(b"Raspberry Pi 4 Model B\0")
    owned = tmp_path / "owned"
    monkeypatch.setattr(setup, "MODEL", model)
    monkeypatch.setattr(setup, "OWNED", owned)
    monkeypatch.setattr(setup, "has_dht_node", lambda: False)
    monkeypatch.setattr(setup, "dht_devices", lambda: [])
    monkeypatch.setattr(setup, "gpio17_device", lambda devices: None)
    monkeypatch.setattr(setup, "ensure_gpio17_free", lambda: None)
    monkeypatch.setattr(setup, "ensure_collector_stopped", lambda: None)
    commands = []
    overlays = []
    monkeypatch.setattr(setup, "loaded_dht_overlays", lambda: overlays)

    def command(*args):
        commands.append(args)
        if args == ("dtoverlay", "dht11", "gpiopin=17"):
            overlays.append(["gpiopin=17"])
        if args == ("dtoverlay", "-r", "dht11"):
            overlays.clear()

    monkeypatch.setattr(setup, "command", command)
    monkeypatch.setattr(setup, "wait_for_gpio17", lambda: Path("iio:device0"))
    return commands, overlays, owned


def test_own_overlay_is_added_once_and_removed_on_rollback(system):
    commands, overlays, owned = system
    setup.enable()
    setup.enable()
    assert commands == [("dtoverlay", "dht11", "gpiopin=17")]
    assert owned.is_file()
    assert overlays == [["gpiopin=17"]]
    setup.remove_owned()
    setup.remove_owned()
    assert commands[-1] == ("dtoverlay", "-r", "dht11")
    assert len(commands) == 2
    assert not owned.exists()
    assert overlays == []


def test_existing_gpio17_device_is_not_owned_or_removed(monkeypatch, system):
    commands, overlays, owned = system
    overlays.append(["gpiopin=17"])
    monkeypatch.setattr(setup, "gpio17_device", lambda devices: Path("iio:device2"))
    setup.enable()
    setup.remove_owned()
    assert commands == []
    assert not owned.exists()
    assert overlays == [["gpiopin=17"]]


def test_unrelated_overlay_is_not_replaced_or_removed(system):
    commands, overlays, owned = system
    overlays.append(["gpiopin=22"])
    with pytest.raises(RuntimeError, match="existing DHT"):
        setup.enable()
    owned.touch()
    with pytest.raises(RuntimeError, match="unrelated"):
        setup.remove_owned()
    assert commands == []


def test_failed_driver_initialization_cleans_up_own_overlay(monkeypatch, system):
    commands, overlays, owned = system

    def missing():
        raise RuntimeError("attributes did not appear")

    monkeypatch.setattr(setup, "wait_for_gpio17", missing)
    with pytest.raises(RuntimeError, match="attributes did not appear"):
        setup.enable()
    assert commands == [
        ("dtoverlay", "dht11", "gpiopin=17"),
        ("dtoverlay", "-r", "dht11"),
    ]
    assert not owned.exists()
    assert overlays == []


def test_gpio17_identity_uses_the_phandle_and_pin(monkeypatch, tmp_path):
    phandle = (3).to_bytes(4, "big")
    phandle_path = tmp_path / "phandle"
    phandle_path.write_bytes(phandle)
    monkeypatch.setattr(setup, "GPIO_PHANDLE", phandle_path)

    def create(name, controller, pin):
        parent = tmp_path / name
        node = parent / "of_node"
        node.mkdir(parents=True)
        (node / "gpios").write_bytes(controller + pin.to_bytes(4, "big") + b"\0" * 4)
        device = parent / "iio:device0"
        device.mkdir()
        (device / "in_temp_input").touch()
        (device / "in_humidityrelative_input").touch()
        return device

    other_pin = create("other-pin", phandle, 22)
    other_controller = create("other-controller", (4).to_bytes(4, "big"), 17)
    correct = create("correct", phandle, 17)
    assert setup.gpio17_device([other_pin, other_controller]) is None
    assert setup.gpio17_device([other_pin, other_controller, correct]) == correct
    with pytest.raises(RuntimeError, match="Multiple IIO"):
        setup.gpio17_device([correct, create("duplicate", phandle, 17)])


def test_gpio_guard_rejects_an_occupied_line(monkeypatch):
    monkeypatch.setattr(
        setup, "command", lambda *args: 'gpiochip0 17 "GPIO17" input consumer="other"'
    )
    with pytest.raises(RuntimeError, match="already used"):
        setup.ensure_gpio17_free()
    monkeypatch.setattr(setup, "command", lambda *args: 'gpiochip0 17 "GPIO17" input')
    setup.ensure_gpio17_free()


def test_service_orders_startup_and_uses_a_nonrequired_dependency():
    service = (ANSIBLE / "files" / "yukimiru-am2302-iio.service").read_text()
    drop_in = (ANSIBLE / "files" / "am2302-iio.conf").read_text()
    assert "Before=yukimiru-collector.service" in service
    assert "WantedBy=multi-user.target" in service
    assert (
        "ExecStart=/usr/bin/python3 /usr/local/libexec/yukimiru-am2302-iio.py start"
        in service
    )
    assert "Wants=yukimiru-am2302-iio.service" in drop_in
    assert "After=yukimiru-am2302-iio.service" in drop_in
    assert "Environment=YUKIMIRU_AM2302_DRIVER=iio" in drop_in
    assert "Requires=" not in drop_in
