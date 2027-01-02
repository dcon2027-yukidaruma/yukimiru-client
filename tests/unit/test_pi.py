import sys
from queue import SimpleQueue
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from yukimiru import pi
from yukimiru.sensors import SENSORS, Sensor, SensorError, collect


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


def test_pi_reader_uses_configured_interfaces_and_decodes_every_sensor(monkeypatch):
    monkeypatch.setattr(pi, "require_pi4", Mock())
    handlers = {
        "read_ads1115": Mock(return_value=[1, 2, 3]),
        "read_ds18b20": Mock(return_value="crc YES\nt=18000"),
        "read_uart": Mock(return_value="ff 07 a1 a7"),
        "read_hx711": Mock(return_value=100),
        "read_echo": Mock(return_value=1_000_000),
        "read_am2302": Mock(return_value=[20, 50]),
    }
    for name, mock in handlers.items():
        monkeypatch.setattr(pi, name, mock)
    reader = pi.PiReader(
        address=0x49, channels=(1, 2, 3), ds_id="28-demo", uart_port="/dev/test", baud=4800
    )
    readings = collect(reader, list(SENSORS))
    for name in SENSORS:
        assert readings[name]["status"] == "ok", (name, readings[name])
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


@pytest.mark.parametrize("pins", [None, {"data": 17}, {"dt": 13, "sck": 19}])
def test_missing_driver_skips_gpio_and_preserves_other_readings(monkeypatch, pins):
    name = "hx711_future"
    if pins is not None:
        monkeypatch.setitem(SENSORS, name, Sensor("Future", "GPIO", pins))
    monkeypatch.setattr(pi, "require_pi4", Mock())
    monkeypatch.setattr(pi, "read_am2302", Mock(return_value=[20, 50]))
    monkeypatch.setattr(pi, "read_ds18b20", Mock(return_value="crc YES\nt=18000"))
    monkeypatch.setattr(pi, "read_hx711", Mock(return_value=100))
    reader = pi.PiReader(
        address=0x48, channels=(0, 1, 2), ds_id=None, uart_port="/dev/test", baud=115200
    )

    readings = collect(reader, ["am2302", name, "ds18b20"])

    pi.read_hx711.assert_not_called()
    pi.read_am2302.assert_called_once_with(17)
    assert readings[name]["status"] == "read_error"
    assert name in readings[name]["error"]
    assert readings["am2302"] == {
        "status": "ok",
        "values": {"temperature_c": 20, "humidity_percent": 50},
    }
    assert readings["ds18b20"] == {"status": "ok", "values": {"temperature_c": 18.0}}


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


def test_hx711_reads_five_words_with_one_reset_and_releases_chip(monkeypatch):
    gpio = Mock(SET_PULL_UP=32)
    gpio.gpiochip_open.return_value = 4
    gpio.gpio_read.side_effect = [0, *[int(bit) for bit in f"{0xA55AAA:024b}"], 1] * 5
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    monkeypatch.setattr(pi, "monotonic_ns", lambda: 0)
    monkeypatch.setattr(pi, "sleep", Mock())
    assert pi.read_hx711(5, 6) == pi.Burst((0xA55AAA,) * 5)
    gpio.gpio_claim_input.assert_called_once_with(4, 5, 32)
    gpio.gpio_claim_output.assert_called_once_with(4, 6, 0)
    assert gpio.gpio_write.call_args_list == [call(4, 6, 1), call(4, 6, 0)] * 126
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


def test_hx711_retries_low_trailer_and_keeps_five_good_words(monkeypatch):
    gpio = Mock(SET_PULL_UP=32)
    # First conversion is stuck low through pulse 25, then five genuine zeros.
    gpio.gpio_read.side_effect = [0] * 26 + ([0] * 25 + [1]) * 5
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    monkeypatch.setattr(pi, "monotonic_ns", lambda: 0)
    monkeypatch.setattr(pi, "sleep", Mock())
    assert pi.read_hx711(5, 6) == pi.Burst((0,) * 5, retries=1)
    gpio.gpiochip_close.assert_called_once()


def test_hx711_stuck_low_and_expired_deadline(monkeypatch):
    gpio = Mock()
    gpio.gpio_read.return_value = 0
    monkeypatch.setattr(pi, "monotonic_ns", lambda: 0)
    monkeypatch.setattr(pi, "sleep", Mock())
    with pytest.raises(RuntimeError, match="DOUT"):
        pi.hx711_word(gpio, 4, 5, 6)
    with pytest.raises(TimeoutError, match="burst timeout"):
        pi.hx711_word(gpio, 4, 5, 6, stop_at=0)


def test_hx711_late_word_timeout_keeps_partial_diagnostics(monkeypatch):
    gpio = Mock(SET_PULL_UP=32, error=RuntimeError)
    monkeypatch.setitem(sys.modules, "lgpio", gpio)
    monkeypatch.setattr(pi, "sleep", Mock())
    pulses = Mock(side_effect=[(0xFFFFFF, 1), (7, 0), TimeoutError("missing")])
    monkeypatch.setattr(pi, "hx711_word", pulses)
    with pytest.raises(RuntimeError, match=r"partial=\[-1, 7\], completed retries=1"):
        pi.read_hx711(5, 6)
    gpio.gpiochip_close.assert_called_once()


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


def test_dht_uses_bitbanging_and_closes_sensor(monkeypatch, caplog, tmp_path):
    class Device:
        humidity = 55.2
        exit = Mock()

        @property
        def temperature(self):
            return temperatures()

    temperatures = Mock(
        side_effect=[RuntimeError("A full buffer was not returned. Try again.")] * 4 + [19.2]
    )
    monkeypatch.delenv("YUKIMIRU_AM2302_DRIVER", raising=False)
    monkeypatch.setattr(pi, "IIO_DEVICES", tmp_path / "iio")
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


@pytest.fixture
def iio_devices(monkeypatch, tmp_path):
    root = tmp_path / "iio"
    root.mkdir()
    phandle = tmp_path / "gpio-phandle"
    phandle.write_bytes((3).to_bytes(4, "big"))
    monkeypatch.setattr(pi, "IIO_DEVICES", root)
    monkeypatch.setattr(pi, "GPIO_CONTROLLER_PHANDLE", phandle)
    monkeypatch.delenv("YUKIMIRU_AM2302_DRIVER", raising=False)

    def add(index, name="dht11@11", bcm=17, controller=3):
        platform = tmp_path / "platform" / str(index)
        node = platform / "of_node"
        node.mkdir(parents=True)
        device = platform / f"iio:device{index}"
        device.mkdir()
        (device / "name").write_text(name + "\n", encoding="ascii")
        (node / "gpios").write_bytes(
            b"".join(cell.to_bytes(4, "big") for cell in (controller, bcm, 64))
        )
        (device / "in_temp_input").write_text("-12300\n", encoding="ascii")
        (device / "in_humidityrelative_input").write_text("56700\n", encoding="ascii")
        path = root / device.name
        path.symlink_to(device, target_is_directory=True)
        return path

    return add


def test_am2302_iio_selects_exact_controller_and_gpio(monkeypatch, iio_devices):
    iio_devices(0, name="unrelated-adc")
    iio_devices(1, bcm=4)
    iio_devices(2, controller=5)
    selected = iio_devices(3, name="dht11")
    (pi.IIO_DEVICES / "iio:device99").mkdir()

    assert pi.find_am2302_iio(17) == selected.resolve()
    assert pi.find_am2302_iio(18) is None
    assert pi.read_am2302(17) == [-12.3, 56.7]
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    assert pi.read_am2302(17) == [-12.3, 56.7]

    iio_devices(4)
    with pytest.raises(RuntimeError, match="multiple AM2302 IIO devices"):
        pi.find_am2302_iio(17)


def test_am2302_iio_invalid_device_tree_is_not_used(monkeypatch, iio_devices):
    device = iio_devices(0)
    gpio_spec = device.resolve().parent / "of_node" / "gpios"
    gpio_spec.write_bytes(b"\x00")
    with pytest.raises(RuntimeError, match="invalid GPIO specifier"):
        pi.find_am2302_iio(17)

    gpio_spec.unlink()
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    with pytest.raises(RuntimeError, match="cannot identify GPIO"):
        pi.read_am2302(17)


def test_am2302_driver_selection_does_not_fallback_from_explicit_iio(
    monkeypatch, iio_devices
):
    bitbang = Mock(return_value=[19.2, 55.2])
    monkeypatch.setattr(pi, "read_am2302_bitbang", bitbang)
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    with pytest.raises(RuntimeError, match="IIO device for GPIO17 not found"):
        pi.read_am2302(17)
    bitbang.assert_not_called()

    monkeypatch.delenv("YUKIMIRU_AM2302_DRIVER")
    assert pi.read_am2302(17) == [19.2, 55.2]
    assert bitbang.call_count == 1

    iio_devices(0)
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "bitbang")
    assert pi.read_am2302(17) == [19.2, 55.2]
    assert bitbang.call_count == 2

    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "invalid")
    with pytest.raises(RuntimeError, match="must be auto, iio or bitbang"):
        pi.read_am2302(17)


def test_unavailable_am2302_iio_does_not_stop_other_sensors(monkeypatch, iio_devices):
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    monkeypatch.setattr(pi, "require_pi4", Mock())
    monkeypatch.setattr(pi, "read_ds18b20", Mock(return_value="crc YES\nt=18000"))
    reader = pi.PiReader(
        address=0x48, channels=(0, 1, 2), ds_id=None, uart_port="/dev/test", baud=115200
    )
    readings = collect(reader, ["am2302", "ds18b20"])
    assert readings["am2302"]["status"] == "read_error"
    assert "IIO device for GPIO17 not found" in readings["am2302"]["error"]
    assert readings["ds18b20"] == {"status": "ok", "values": {"temperature_c": 18.0}}


def test_am2302_iio_retries_both_channels(monkeypatch, caplog, iio_devices):
    device = iio_devices(0)
    temperature = device / "in_temp_input"
    humidity = device / "in_humidityrelative_input"
    humidity.unlink()

    def recover(seconds):
        assert seconds == 2.2
        temperature.write_text("0\n", encoding="ascii")
        humidity.write_text("100000\n", encoding="ascii")

    sleeper = Mock(side_effect=recover)
    monkeypatch.setattr(pi, "sleep", sleeper)
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    assert pi.read_am2302(17) == [0.0, 100.0]
    sleeper.assert_called_once_with(2.2)
    assert "AM2302 IIO attempt 1/5 failed" in caplog.text
    temperature.write_text("-40000\n", encoding="ascii")
    humidity.write_text("0\n", encoding="ascii")
    assert pi.read_am2302(17) == [-40.0, 0.0]
    temperature.write_text("80000\n", encoding="ascii")
    assert pi.read_am2302(17) == [80.0, 0.0]


@pytest.mark.parametrize(
    ("attribute", "contents"),
    [
        ("in_temp_input", "not-a-number"),
        ("in_temp_input", "80001"),
        ("in_temp_input", "-40001"),
        ("in_humidityrelative_input", "100001"),
        ("in_humidityrelative_input", "-1"),
        ("in_humidityrelative_input", ""),
    ],
)
def test_am2302_iio_invalid_channel_is_reported(
    attribute, contents, monkeypatch, caplog, iio_devices
):
    device = iio_devices(0)
    (device / attribute).write_text(contents, encoding="ascii")
    sleeper = Mock()
    bitbang = Mock()
    monkeypatch.setattr(pi, "sleep", sleeper)
    monkeypatch.setattr(pi, "read_am2302_bitbang", bitbang)
    monkeypatch.setenv("YUKIMIRU_AM2302_DRIVER", "iio")
    with pytest.raises(RuntimeError, match="AM2302 IIO read failed"):
        pi.read_am2302(17)
    assert sleeper.call_args_list == [call(2.2)] * 4
    assert "AM2302 IIO attempt 5/5 failed" in caplog.text
    bitbang.assert_not_called()


def test_am2302_iio_timeout_and_cache_interval(monkeypatch, iio_devices):
    device = iio_devices(0)
    sleeper = Mock()
    monkeypatch.setattr(pi, "sleep", sleeper)
    monkeypatch.setattr(pi, "monotonic", Mock(side_effect=[0, 2] * 5))
    with pytest.raises(RuntimeError, match="exceeded the cache interval"):
        pi.read_am2302_iio(device)
    assert sleeper.call_args_list == [call(2.2)] * 4

    monkeypatch.setattr(pi, "monotonic", Mock(return_value=0))
    timed_out = MagicMock()
    timed_out.__truediv__.side_effect = TimeoutError("timed out")
    with pytest.raises(RuntimeError, match="IIO read failed: timed out"):
        pi.read_am2302_iio(timed_out)
