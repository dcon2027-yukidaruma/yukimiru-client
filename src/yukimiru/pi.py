"""Raspberry Pi 4 drivers. Optional hardware packages are loaded on demand."""

import logging
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, SimpleQueue
from time import monotonic, monotonic_ns, sleep

from .sensors import SENSORS, SensorError

MODEL_PATH = Path("/proc/device-tree/model")
W1_DEVICES = Path("/sys/bus/w1/devices")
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


def hx711_word(gpio, handle, data, clock):
    for attempt in range(4):
        deadline = monotonic() + 2
        while gpio.gpio_read(handle, data):
            if monotonic() >= deadline:
                raise TimeoutError(f"HX711 data on GPIO{data} did not go low in 2 seconds")
            sleep(0.001)

        word = 0
        for _ in range(24):
            bit = hx711_pulse(gpio, handle, data, clock)
            if bit is None:
                break
            word = (word << 1) | bit
        else:
            # The 25th clock selects channel A, gain 128 for the next reading.
            if hx711_pulse(gpio, handle, data, clock) is not None:
                return word
        if attempt < 3:
            reset_hx711(gpio, handle, clock)
    raise RuntimeError("HX711 clock exceeded its high-time limit")


def read_hx711(data, clock):
    with gpio_handle() as (gpio, handle):
        gpio.gpio_claim_input(handle, data, gpio.SET_PULL_UP)
        gpio.gpio_claim_output(handle, clock, 0)
        reset_hx711(gpio, handle, clock)
        return hx711_word(gpio, handle, data, clock)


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


def read_am2302(bcm):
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


class PiReader:
    def __init__(self, *, address, channels, ds_id, uart_port, baud):
        require_pi4()
        self.address = address
        self.channels = channels
        self.ds_id = ds_id
        self.uart_port = uart_port
        self.baud = baud

    def read(self, sensor_id: str) -> object:
        pins = SENSORS[sensor_id].pins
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
            return read_hx711(pins["dt"], pins["sck"])
        except (OSError, RuntimeError, ImportError) as error:
            raise SensorError("read_error", str(error)) from error
