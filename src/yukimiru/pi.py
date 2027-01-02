"""Raspberry Pi 4 drivers. Optional hardware packages are loaded on demand."""

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, SimpleQueue
from time import monotonic, monotonic_ns, sleep

from .hx711 import SAMPLE_COUNT, Burst, signed_count
from .sensors import HX711_SENSOR_IDS, SENSORS, SensorError

MODEL_PATH = Path("/proc/device-tree/model")
W1_DEVICES = Path("/sys/bus/w1/devices")
IIO_DEVICES = Path("/sys/bus/iio/devices")
GPIO_CONTROLLER_PHANDLE = Path("/sys/bus/gpio/devices/gpiochip0/of_node/phandle")
AM2302_MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)


def require_pi4():
    try:
        model = MODEL_PATH.read_text(encoding="ascii").rstrip("\x00")
    except OSError as error:
        raise ValueError("hardware reading requires a Raspberry Pi 4") from error
    if not model.startswith("Raspberry Pi 4 Model B"):
        raise ValueError(f"unsupported board for this pin map: {model}")


def read_ads1115(address, channels):
    import board
    from adafruit_ads1x15.ads1115 import ADS1115
    from adafruit_ads1x15.analog_in import AnalogIn

    bus = board.I2C()
    try:
        adc = ADS1115(bus, address=address, gain=1)
        return [AnalogIn(adc, channel).value for channel in channels]
    finally:
        bus.deinit()


def read_ds18b20(sensor_id):
    devices = sorted(W1_DEVICES.glob("28-*"))
    if sensor_id is not None:
        devices = [path for path in devices if path.name == sensor_id]
    if not devices:
        raise SensorError("disconnected", "no matching DS18B20 on the 1-Wire bus")
    if len(devices) > 1:
        raise ValueError("multiple DS18B20 devices detected; choose one with --ds-id")
    return (devices[0] / "w1_slave").read_text(encoding="ascii")


def read_uart(device, baud):
    import serial

    with serial.Serial(device, baud, timeout=3, write_timeout=3, exclusive=True) as port:
        port.reset_input_buffer()
        port.write(b"\x55")
        frame = port.read(4)
        if len(frame) != 4:
            raise TimeoutError("no complete SEN0598 frame received in 3 seconds")
        if frame[0] != 0xFF:
            raise ValueError("SEN0598 frame header mismatch")
        return frame.hex(" ")


@contextmanager
def gpio_handle():
    import lgpio

    try:
        handle = lgpio.gpiochip_open(0)
        try:
            yield lgpio, handle
        finally:
            lgpio.gpiochip_close(handle)
    except lgpio.error as error:
        raise RuntimeError(f"lgpio: {error}") from error


def reset_hx711(gpio, handle, clock):
    gpio.gpio_write(handle, clock, 1)
    try:
        sleep(0.001)
    finally:
        gpio.gpio_write(handle, clock, 0)


def hx711_pulse(gpio, handle, data, clock):
    start = monotonic_ns()
    gpio.gpio_write(handle, clock, 1)
    try:
        bit = gpio.gpio_read(handle, data)
    finally:
        gpio.gpio_write(handle, clock, 0)
    return bit if monotonic_ns() - start <= 50_000 else None


def hx711_word(gpio, handle, data, clock, *, stop_at=None):
    for attempt in range(4):
        now = monotonic()
        deadline = now + 2
        if stop_at is not None:
            if now >= stop_at:
                raise TimeoutError(f"HX711 burst timeout on GPIO{data}")
            deadline = min(deadline, stop_at)
        while gpio.gpio_read(handle, data):
            if monotonic() >= deadline:
                raise TimeoutError(f"HX711 data on GPIO{data} did not go low in time")
            sleep(0.001)

        word = 0
        for _ in range(24):
            bit = hx711_pulse(gpio, handle, data, clock)
            if bit not in (0, 1):
                failure = "HX711 clock exceeded its high-time limit or invalid bit"
                break
            word = (word << 1) | bit
        else:
            # Pulse 25 selects A/128. DOUT must go high, even for a zero reading.
            end_bit = hx711_pulse(gpio, handle, data, clock)
            if end_bit == 1:
                return word, attempt
            failure = (
                "HX711 clock exceeded its high-time limit"
                if end_bit is None
                else "HX711 DOUT did not return high on pulse 25"
            )
        if attempt < 3:
            reset_hx711(gpio, handle, clock)
    raise RuntimeError(failure)


def read_hx711(data, clock) -> Burst:
    words = []
    retries = 0
    try:
        with gpio_handle() as (gpio, handle):
            gpio.gpio_claim_input(handle, data, gpio.SET_PULL_UP)
            gpio.gpio_claim_output(handle, clock, 0)
            reset_hx711(gpio, handle, clock)
            stop_at = monotonic() + 5
            for _ in range(SAMPLE_COUNT):
                word, retried = hx711_word(gpio, handle, data, clock, stop_at=stop_at)
                words.append(word)
                retries += retried
    except (OSError, RuntimeError) as error:
        partial = [signed_count(w) for w in words]
        raise RuntimeError(
            f"{error}; GPIO{data} partial={partial}, completed retries={retries}"
        ) from error
    return Burst(tuple(words), retries)


def echo_duration(edges, timeout=0.25):
    rising = None
    deadline = monotonic() + timeout
    try:
        while monotonic() < deadline:
            level, timestamp = edges.get(timeout=max(0, deadline - monotonic()))
            if level == 1:
                rising = timestamp
            elif level == 0 and rising is not None and timestamp > rising:
                return timestamp - rising
    except Empty:
        pass
    raise TimeoutError("HC-SR04 echo timed out")


def read_echo(trigger, echo):
    edges = SimpleQueue()

    def on_echo(chip, pin, level, timestamp):
        edges.put((level, timestamp))

    with gpio_handle() as (gpio, handle):
        gpio.gpio_claim_output(handle, trigger, 0)
        gpio.gpio_claim_alert(handle, echo, gpio.BOTH_EDGES, gpio.SET_PULL_DOWN)
        callback = gpio.callback(handle, echo, gpio.BOTH_EDGES, on_echo)
        try:
            gpio.tx_pulse(handle, trigger, 15, 100, pulse_cycles=1)
            return echo_duration(edges)
        finally:
            callback.cancel()


def find_am2302_iio(bcm):
    candidates = []
    for device in sorted(IIO_DEVICES.glob("iio:device*")):
        try:
            name = (device / "name").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            continue
        if name != "dht11" and not name.startswith("dht11@"):
            continue

        # An IIO hardware device belongs to its platform device in sysfs. Read
        # its device-tree GPIO specifier rather than guessing the IIO index.
        resolved = device.resolve()
        try:
            gpio_spec = (resolved.parent / "of_node" / "gpios").read_bytes()
            controller = GPIO_CONTROLLER_PHANDLE.read_bytes()
        except OSError as error:
            raise RuntimeError(
                f"cannot identify GPIO for AM2302 IIO device {name}"
            ) from error
        if len(gpio_spec) != 12 or len(controller) != 4:
            raise RuntimeError("AM2302 IIO device has an invalid GPIO specifier")
        if gpio_spec[:4] == controller and int.from_bytes(gpio_spec[4:8], "big") == bcm:
            candidates.append(resolved)
    if len(candidates) > 1:
        raise RuntimeError(f"multiple AM2302 IIO devices for GPIO{bcm}")
    return candidates[0] if candidates else None


def read_am2302_iio(device):
    for attempt in range(1, AM2302_MAX_ATTEMPTS + 1):
        try:
            started = monotonic()
            temperature = int((device / "in_temp_input").read_text(encoding="ascii"))
            humidity = int((device / "in_humidityrelative_input").read_text(encoding="ascii"))
            # The kernel driver caches the paired sample for two seconds.
            # Read both channels back-to-back to share the acquisition.
            if monotonic() - started >= 2:
                raise RuntimeError("AM2302 IIO channel reads exceeded the cache interval")
            if not (-40_000 <= temperature <= 80_000 and 0 <= humidity <= 100_000):
                raise ValueError("AM2302 IIO measurement out of range")
            return [temperature / 1000, humidity / 1000]
        except (OSError, ValueError, RuntimeError) as error:
            logger.warning(
                "AM2302 IIO attempt %d/%d failed: %s", attempt, AM2302_MAX_ATTEMPTS, error
            )
            if attempt == AM2302_MAX_ATTEMPTS:
                raise RuntimeError(f"AM2302 IIO read failed: {error}") from error
            sleep(2.2)


def read_am2302_bitbang(bcm):
    import adafruit_dht
    import board

    # Trixie uses the Python bit-bang implementation for this sensor.
    sensor = adafruit_dht.DHT22(getattr(board, f"D{bcm}"), use_pulseio=False)
    try:
        for attempt in range(1, AM2302_MAX_ATTEMPTS + 1):
            try:
                return [sensor.temperature, sensor.humidity]
            except RuntimeError as error:
                logger.warning(
                    "AM2302 attempt %d/%d failed: %s", attempt, AM2302_MAX_ATTEMPTS, error
                )
                if attempt == AM2302_MAX_ATTEMPTS:
                    raise
                # Leave more than two seconds between DHT acquisitions so
                # the driver starts a new measurement instead of using its cache.
                sleep(2.2)
    finally:
        sensor.exit()


def read_am2302(bcm):
    driver = os.environ.get("YUKIMIRU_AM2302_DRIVER", "auto")
    if driver not in ("auto", "iio", "bitbang"):
        raise RuntimeError("YUKIMIRU_AM2302_DRIVER must be auto, iio or bitbang")
    if driver != "bitbang":
        device = find_am2302_iio(bcm)
        if device is not None:
            return read_am2302_iio(device)
        if driver == "iio":
            raise RuntimeError(f"AM2302 IIO device for GPIO{bcm} not found")
    return read_am2302_bitbang(bcm)


class PiReader:
    def __init__(self, *, address, channels, ds_id, uart_port, baud):
        require_pi4()
        self.address = address
        self.channels = channels
        self.ds_id = ds_id
        self.uart_port = uart_port
        self.baud = baud

    def read(self, sensor_id: str) -> object:
        sensor = SENSORS.get(sensor_id)
        if sensor is None:
            raise SensorError("read_error", f"unknown sensor: {sensor_id}")
        pins = sensor.pins
        try:
            if sensor_id == "ads1115":
                return read_ads1115(self.address, self.channels)
            if sensor_id == "ds18b20":
                return read_ds18b20(self.ds_id)
            if sensor_id == "uart":
                return read_uart(self.uart_port, self.baud)
            if sensor_id == "hc_sr04":
                return read_echo(pins["trig"], pins["echo"])
            if sensor_id == "am2302":
                return read_am2302(pins["data"])
            if sensor_id in HX711_SENSOR_IDS:
                return read_hx711(pins["dt"], pins["sck"])
            raise SensorError("read_error", f"no driver for sensor: {sensor_id}")
        except (OSError, RuntimeError, ImportError) as error:
            raise SensorError("read_error", str(error)) from error
