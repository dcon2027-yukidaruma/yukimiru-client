from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Sensor:
    label: str
    bus: str
    pins: dict[str, int]


SENSORS = {
    "ads1115": Sensor("ADS1115", "I2C", {"sda": 2, "scl": 3}),
    "ds18b20": Sensor("DS18B20", "1-Wire", {"data": 4}),
    "uart": Sensor("SEN0598", "UART", {"tx": 14, "rx": 15}),
    "hx711_10kg": Sensor("HX711 10 kg", "GPIO", {"dt": 13, "sck": 19}),
    "hx711_5kg": Sensor("HX711 5 kg", "GPIO", {"dt": 5, "sck": 6}),
    "hc_sr04": Sensor("HC-SR04", "GPIO", {"trig": 23, "echo": 24}),
    "am2302": Sensor("AM2302", "GPIO", {"data": 17}),
}

HX711_SENSOR_IDS = ("hx711_10kg", "hx711_5kg")

HEADER_PINS = {
    2: 3,
    3: 5,
    4: 7,
    5: 29,
    6: 31,
    13: 33,
    14: 8,
    15: 10,
    17: 11,
    19: 35,
    23: 16,
    24: 18,
}


class SensorError(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


class Reader(Protocol):
    def read(self, sensor_id: str) -> object: ...


def pin_map():
    return {
        name: {
            "label": sensor.label,
            "bus": sensor.bus,
            "pins": {
                role: {"bcm": bcm, "header": HEADER_PINS[bcm]}
                for role, bcm in sensor.pins.items()
            },
        }
        for name, sensor in SENSORS.items()
    }


def decode(sensor_id: str, raw: object) -> dict:
    if sensor_id == "ads1115":
        if (
            not isinstance(raw, list)
            or len(raw) != 3
            or any(type(value) is not int or not -32768 <= value <= 32767 for value in raw)
        ):
            raise ValueError("ADS1115 requires three signed 16-bit counts")
        return {
            label: {"counts": value, "volts": round(value * 4.096 / 32768, 6)}
            for label, value in zip(("bend_1", "bend_2", "rpr_220"), raw, strict=True)
        }
    if sensor_id == "ds18b20":
        lines = raw.splitlines() if isinstance(raw, str) else []
        if len(lines) < 2 or not lines[0].endswith(" YES"):
            raise ValueError("DS18B20 CRC or response error")
        if lines[0].partition(":")[0].split() == ["00"] * 9:
            raise ValueError("DS18B20 returned an all-zero scratchpad")
        _, marker, value = lines[1].partition("t=")
        if not marker:
            raise ValueError("DS18B20 temperature field missing")
        milli_celsius = int(value)
        if not -55_000 <= milli_celsius <= 125_000:
            raise ValueError("DS18B20 temperature out of range")
        return {"temperature_c": milli_celsius / 1000}
    if sensor_id == "uart":
        if not isinstance(raw, str):
            raise ValueError("UART requires hexadecimal byte data")
        data = bytes.fromhex(raw)
        if not data or len(data) > 256:
            raise ValueError("UART sample must contain 1–256 bytes")
        reading = {"hex": data.hex(" "), "bytes": len(data)}
        if len(data) == 4 and data[0] == 0xFF:
            if (sum(data[:3]) & 0xFF) != data[3]:
                raise ValueError("SEN0598 checksum mismatch")
            distance = int.from_bytes(data[1:3], "big")
            if not 20 <= distance <= 3000:
                raise ValueError("SEN0598 distance out of range (20–3000 mm)")
            reading["distance_mm"] = distance
        return reading
    if sensor_id in HX711_SENSOR_IDS:
        if type(raw) is not int or not 0 <= raw <= 0xFFFFFF:
            raise ValueError("HX711 requires an unsigned 24-bit word")
        signed = raw - 0x1000000 if raw & 0x800000 else raw
        return {"counts": signed}
    if sensor_id == "hc_sr04":
        if type(raw) is not int or raw <= 0:
            raise ValueError("HC-SR04 requires a positive ECHO duration")
        scaled = raw * 17_150  # 343 m/s divided by two for the return path, in cm/s.
        if not 2_000_000_000 <= scaled <= 400_000_000_000:
            raise ValueError("HC-SR04 echo outside the 2–400 cm measurement range")
        cm = scaled / 1_000_000_000
        return {"distance_cm": round(cm, 2), "echo_ns": raw}
    if sensor_id != "am2302":
        raise ValueError(f"unknown sensor: {sensor_id}")
    if (
        not isinstance(raw, list)
        or len(raw) != 2
        or any(type(value) not in (int, float) for value in raw)
    ):
        raise ValueError("AM2302 requires temperature and humidity values")
    temperature, humidity = raw
    if not (-40 <= temperature <= 80 and 0 <= humidity <= 100):
        raise ValueError("AM2302 measurement out of range")
    return {"temperature_c": temperature, "humidity_percent": humidity}


def collect(reader: Reader, sensor_ids: list[str]) -> dict:
    readings = {}
    for name in sensor_ids:
        try:
            values = decode(name, reader.read(name))
        except SensorError as error:
            readings[name] = {"status": error.status, "error": str(error)}
        except ValueError as error:
            readings[name] = {"status": "read_error", "error": str(error)}
        else:
            readings[name] = {"status": "ok", "values": values}
    return readings
