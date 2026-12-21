import sys
from queue import SimpleQueue
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from yukimiru import pi
from yukimiru.sensors import SENSORS, SensorError


def test_supported_model_and_missing_or_wrong_model(monkeypatch, tmp_path):
    model = tmp_path / "model"
    monkeypatch.setattr(pi, "MODEL_PATH", model)
    with pytest.raises(ValueError, match="requires a Raspberry Pi 4"):
        pi.require_pi4()
    model.write_text("Raspberry Pi 5 Model B\x00", encoding="ascii")
    with pytest.raises(ValueError, match="unsupported board"):
        pi.require_pi4()
    model.write_text("Raspberry Pi 4 Model B Rev 1.5\x00", encoding="ascii")
    pi.require_pi4()


def test_pi_reader_uses_configured_interfaces(monkeypatch):
    monkeypatch.setattr(pi, "require_pi4", Mock())
    handlers = {
        "read_ads1115": Mock(return_value=[1, 2, 3]),
        "read_ds18b20": Mock(return_value="crc YES\nt=18000"),
        "read_uart": Mock(return_value="cd"),
        "read_hx711": Mock(return_value=100),
        "read_echo": Mock(return_value=1_000_000),
        "read_am2302": Mock(return_value=[20, 50]),
    }
    for name, mock in handlers.items():
        monkeypatch.setattr(pi, name, mock)
    reader = pi.PiReader(
        address=0x49, channels=(1, 2, 3), ds_id="28-demo", uart_port="/dev/test", baud=4800
    )
    for name in SENSORS:
        assert reader.read(name) is not None
    handlers["read_ads1115"].assert_called_once_with(0x49, (1, 2, 3))
    handlers["read_ds18b20"].assert_called_once_with("28-demo")
    handlers["read_uart"].assert_called_once_with("/dev/test", 4800)
    assert handlers["read_hx711"].call_args_list == [call(13, 19), call(5, 6)]
    handlers["read_echo"].assert_called_once_with(23, 24)
    handlers["read_am2302"].assert_called_once_with(17)
    handlers["read_uart"].side_effect = OSError("missing device")
    with pytest.raises(SensorError, match="missing device") as error:
        reader.read("uart")
    assert error.value.status == "read_error"


def test_driver_releases_i2c_on_success_and_failure(monkeypatch):
    bus = Mock()
    adc = Mock()
    adc_factory = Mock(return_value=adc)
    input_factory = Mock(side_effect=lambda _, pin: SimpleNamespace(value=10 + pin))
    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(I2C=lambda: bus))
    monkeypatch.setitem(
        sys.modules, "adafruit_ads1x15.ads1115", SimpleNamespace(ADS1115=adc_factory)
    )
    monkeypatch.setitem(
        sys.modules, "adafruit_ads1x15.analog_in", SimpleNamespace(AnalogIn=input_factory)
    )
    assert pi.read_ads1115(0x48, (0, 1, 3)) == [10, 11, 13]
    adc_factory.assert_called_once_with(bus, address=0x48, gain=1)
    bus.deinit.assert_called_once_with()
    input_factory.side_effect = OSError
    with pytest.raises(OSError):
        pi.read_ads1115(0x48, (0, 1, 3))
    assert bus.deinit.call_count == 2


def test_onewire_sensor_selection(monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "W1_DEVICES", tmp_path)
    with pytest.raises(SensorError, match="no matching"):
        pi.read_ds18b20(None)
    for suffix, temp in [("a", 20_000), ("b", -2000)]:
        device = tmp_path / f"28-{suffix}"
        device.mkdir()
        (device / "w1_slave").write_text(f"crc YES\nt={temp}", encoding="ascii")
    with pytest.raises(ValueError, match="multiple DS18B20"):
        pi.read_ds18b20(None)
    assert pi.read_ds18b20("28-b").endswith("t=-2000")


def test_uart_bytes_and_timeout(monkeypatch):
    port = MagicMock()
    port.__enter__.return_value = port
    port.read.side_effect = [b"\xff\x07\xa1\xa7", b"", b"\x00\x07\xa1\xa7"]
    factory = Mock(return_value=port)
    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=factory))
    assert pi.read_uart("/dev/serial0", 115200) == "ff 07 a1 a7"
    factory.assert_called_once_with(
        "/dev/serial0", 115200, timeout=3, write_timeout=3, exclusive=True
    )
    port.reset_input_buffer.assert_called_once_with()
    port.write.assert_called_once_with(b"\x55")
    with pytest.raises(TimeoutError):
        pi.read_uart("/dev/serial0", 115200)
    with pytest.raises(ValueError, match="frame header"):
        pi.read_uart("/dev/serial0", 115200)


def test_gpio_is_closed_on_driver_error(monkeypatch):
    class GPIOError(Exception):
        pass

    gpio = SimpleNamespace(
        error=GPIOError, gpiochip_open=Mock(return_value=4), gpiochip_close=Mock()
    )
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    with pytest.raises(RuntimeError, match="lgpio: denied"), pi.gpio_handle() as (_, handle):
        assert handle == 4
        raise GPIOError("denied")
    gpio.gpiochip_close.assert_called_once_with(4)


def test_hx711_reads_twenty_five_pulses_and_releases_chip(monkeypatch):
    gpio = Mock(SET_PULL_UP=32)
    gpio.gpiochip_open.return_value = 4
    gpio.gpio_read.side_effect = [0, *[int(bit) for bit in f"{0xA55AAA:024b}"], 1]
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    monkeypatch.setattr(pi, "monotonic_ns", lambda: 0)
    monkeypatch.setattr(pi, "sleep", Mock())
    assert pi.read_hx711(5, 6) == 0xA55AAA
    gpio.gpio_claim_input.assert_called_once_with(4, 5, 32)
    gpio.gpio_claim_output.assert_called_once_with(4, 6, 0)
    assert gpio.gpio_write.call_args_list == [call(4, 6, 1), call(4, 6, 0)] * 26
    gpio.gpiochip_close.assert_called_once_with(4)


def test_hx711_long_clock_and_ready_timeout(monkeypatch):
    gpio = Mock()
    gpio.gpio_read.return_value = 0
    ticks = iter([0, 50_001])
    monkeypatch.setattr(pi, "monotonic_ns", lambda: next(ticks))
    assert pi.hx711_pulse(gpio, 4, 5, 6) is None
    gpio.gpio_write.assert_called_with(4, 6, 0)

    monkeypatch.setattr(pi, "hx711_pulse", Mock(return_value=None))
    reset = Mock()
    monkeypatch.setattr(pi, "reset_hx711", reset)
    with pytest.raises(RuntimeError, match="high-time limit"):
        pi.hx711_word(gpio, 4, 5, 6)
    assert reset.call_count == 3

    gpio.gpio_read.return_value = 1
    monkeypatch.setattr(pi, "monotonic", Mock(side_effect=[0, 3]))
    with pytest.raises(TimeoutError, match="GPIO5"):
        pi.hx711_word(gpio, 4, 5, 6)


def test_hc_sr04_uses_echo_timestamps(monkeypatch):
    gpio = Mock(BOTH_EDGES=3, SET_PULL_DOWN=16)
    gpio.gpiochip_open.return_value = 4
    callback = Mock()
    gpio.callback.return_value = callback

    def send_echo(*_args, **_options):
        function = gpio.callback.call_args.args[-1]
        function(4, 24, 0, 90)
        function(4, 24, 1, 100)
        function(4, 24, 0, 1_000_100)

    gpio.tx_pulse.side_effect = send_echo
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    assert pi.read_echo(23, 24) == 1_000_000
    gpio.gpio_claim_alert.assert_called_once_with(4, 24, 3, 16)
    gpio.tx_pulse.assert_called_once_with(4, 23, 15, 100, pulse_cycles=1)
    callback.cancel.assert_called_once_with()
    with pytest.raises(TimeoutError, match="echo timed out"):
        pi.echo_duration(SimpleQueue(), timeout=0.002)


def test_dht_uses_bitbanging_and_closes_sensor(monkeypatch, caplog):
    class Device:
        humidity = 55.2
        exit = Mock()

        @property
        def temperature(self):
            return temperatures()

    temperatures = Mock(
        side_effect=[RuntimeError("A full buffer was not returned. Try again.")] * 4 + [19.2]
    )
    dht = Mock(return_value=Device())
    sleep = Mock()
    monkeypatch.setattr(pi, "sleep", sleep)
    monkeypatch.setitem(sys.modules, "adafruit_dht", SimpleNamespace(DHT22=dht))
    monkeypatch.setitem(sys.modules, "board", SimpleNamespace(D17="pin17"))
    assert pi.read_am2302(17) == [19.2, 55.2]
    dht.assert_called_once_with("pin17", use_pulseio=False)
    assert temperatures.call_count == 5
    assert sleep.call_args_list == [call(2.2)] * 4
    assert "AM2302 attempt 4/5 failed: A full buffer was not returned." in caplog.text
    Device.exit.assert_called_once_with()
    temperatures.reset_mock()
    sleep.reset_mock()
    temperatures.side_effect = RuntimeError("no sensor")
    with pytest.raises(RuntimeError, match="no sensor"):
        pi.read_am2302(17)
    assert temperatures.call_count == 5
    assert sleep.call_args_list == [call(2.2)] * 4
    assert "AM2302 attempt 5/5 failed: no sensor" in caplog.text
    assert Device.exit.call_count == 2
