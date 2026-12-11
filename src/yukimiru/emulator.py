import json
from collections import Counter
from pathlib import Path

from .sensors import SENSORS, SensorError

PRESETS = ("normal", "disconnected", "miswired", "bad-data")


def example(preset: str):
    scratchpad = "ec ff 4b 46 7f ff 05 10 30"
    raw = {
        "ads1115": [16000, 12000, 500],
        "ds18b20": f"{scratchpad} : crc=30 YES\n{scratchpad} t=-1250",
        "uart": "01 23 45 67",
        "hx711_10kg": 234000,
        "hx711_5kg": 0xFFFF9C,
        "hc_sr04": 1_000_000,
        "am2302": [18.4, 70.2],
    }
    sensors = {
        name: {"pins": sensor.pins.copy(), "sample": raw[name]}
        for name, sensor in SENSORS.items()
    }
    if preset == "disconnected":
        del sensors["ds18b20"]
        sensors["am2302"]["pins"]["data"] = None
    elif preset == "miswired":
        sensors["uart"]["pins"] = {"tx": 15, "rx": 14}
    elif preset == "bad-data":
        sensors["ds18b20"]["sample"] = raw["ds18b20"].replace(" YES", " NO")
        sensors["hc_sr04"]["sample"] = None
    return {"sensors": sensors}


class Emulator:
    def __init__(self, scenario: object):
        if not isinstance(scenario, dict) or set(scenario) != {"sensors"}:
            raise ValueError("scenario must be an object containing only 'sensors'")
        entries = scenario["sensors"]
        if not isinstance(entries, dict):
            raise ValueError("'sensors' must be an object")
        for name, config in entries.items():
            if name not in SENSORS:
                raise ValueError(f"unknown sensor: {name}")
            if not isinstance(config, dict) or set(config) != {"pins", "sample"}:
                raise ValueError(f"{name}: expected 'pins' and 'sample'")
            pins = config["pins"]
            if not isinstance(pins, dict) or pins.keys() - SENSORS[name].pins.keys():
                raise ValueError(f"{name}: unknown pin role or non-object pin map")
            if any(
                pin is not None and (type(pin) is not int or not 0 <= pin <= 27)
                for pin in pins.values()
            ):
                raise ValueError(f"{name}: pins must be BCM integers 0–27 or null")
        self.entries = entries
        self.pin_uses = Counter(
            pin
            for entry in entries.values()
            for pin in entry["pins"].values()
            if pin is not None
        )

    @classmethod
    def from_file(cls, path: Path):
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def read(self, sensor_id: str) -> object:
        entry = self.entries.get(sensor_id)
        if entry is None:
            raise SensorError("disconnected", "sensor is absent")
        for role, expected in SENSORS[sensor_id].pins.items():
            connected = entry["pins"].get(role)
            if connected is None:
                raise SensorError("disconnected", f"{role} is unconnected")
            if connected != expected:
                raise SensorError(
                    "wiring_error",
                    f"{role} is wired to GPIO{connected}; expected GPIO{expected}",
                )
            if self.pin_uses[connected] > 1:
                raise SensorError(
                    "wiring_error", f"GPIO{connected} has conflicting connections"
                )
        if entry["sample"] is None:
            raise SensorError("read_error", "no sensor response")
        return entry["sample"]
