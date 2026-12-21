#!/usr/bin/python3
"""Manage only the runtime DHT22 overlay for GPIO17 on a Raspberry Pi 4."""

import re
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

IIO_DEVICES = Path("/sys/bus/iio/devices")
GPIO_PHANDLE = Path("/sys/bus/gpio/devices/gpiochip0/of_node/phandle")
DEVICE_TREE = Path("/sys/firmware/devicetree/base")
MODEL = Path("/proc/device-tree/model")
OWNED = Path("/run/yukimiru-am2302-iio/owned")
OVERLAY = "dht11"
PARAMETER = "gpiopin=17"


def command(*args):
    result = subprocess.run(args, check=False, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{' '.join(args)}: {result.stderr.strip() or result.returncode}")
    return result.stdout


def loaded_dht_overlays():
    overlays = []
    for line in command("dtoverlay", "-l").splitlines():
        if match := re.fullmatch(r"\s*\d+:\s+dht11(?:\s+(.*))?\s*", line):
            overlays.append((match.group(1) or "").split())
    return overlays


def dht_devices():
    devices = []
    for device in sorted(IIO_DEVICES.glob("iio:device*")):
        try:
            name = (device / "name").read_text().strip()
        except FileNotFoundError:
            continue
        if name == OVERLAY or name.startswith(f"{OVERLAY}@"):
            devices.append(device)
    return devices


def gpio17_device(devices):
    phandle = GPIO_PHANDLE.read_bytes()
    if len(phandle) != 4:
        raise RuntimeError("Cannot identify the Raspberry Pi GPIO controller")
    expected = phandle + (17).to_bytes(4, "big")
    matching = []
    for device in devices:
        gpios_path = device.resolve().parent / "of_node" / "gpios"
        try:
            gpios = gpios_path.read_bytes()
        except FileNotFoundError:
            continue
        if len(gpios) == 12 and gpios[:8] == expected:
            matching.append(device)
    if len(matching) > 1:
        raise RuntimeError("Multiple IIO devices claim GPIO17")
    if matching:
        device = matching[0]
        if all(
            (device / attribute).is_file()
            for attribute in ("in_temp_input", "in_humidityrelative_input")
        ):
            return device
    return None


def wait_for_gpio17():
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if device := gpio17_device(dht_devices()):
            return device
        sleep(0.1)
    raise RuntimeError("The GPIO17 DHT22 IIO attributes did not appear")


def has_dht_node():
    # Boot-time overlays are not included in dtoverlay -l. Detect their device
    # tree nodes too, including an existing device that failed to bind.
    for compatible in DEVICE_TREE.rglob("compatible"):
        if b"dht11" in compatible.read_bytes().split(b"\0"):
            return True
    return False


def ensure_gpio17_free():
    # libgpiod v2 reports requested lines with a consumer and their direction.
    info = command("gpioinfo", "-c", "/dev/gpiochip0", "17").strip()
    if not re.search(r'\b17\s+"GPIO17"\s+input\b', info):
        raise RuntimeError("GPIO17 is not an unclaimed input")
    if re.search(r"consumer\s*=|\[used\]|\bused\b|\boutput\b", info):
        raise RuntimeError("GPIO17 is already used by another device")


def ensure_collector_stopped():
    # The collector unit can be in a pending start transaction while systemd
    # launches this prerequisite. Check actual processes, not ActiveState.
    pids = command(
        "systemctl",
        "show",
        "yukimiru-collector.service",
        "--property=MainPID",
        "--property=ControlPID",
        "--value",
    ).splitlines()
    if pids != ["0", "0"]:
        raise RuntimeError("The collector must finish before changing the GPIO overlay")


def remove_owned():
    if not OWNED.exists():
        # A preconfigured device belongs to its existing owner.
        return
    overlays = loaded_dht_overlays()
    if not overlays:
        OWNED.unlink()
        return
    if overlays != [[PARAMETER]]:
        raise RuntimeError("Will not remove an ambiguous or unrelated DHT overlay")
    ensure_collector_stopped()
    command("dtoverlay", "-r", OVERLAY)
    OWNED.unlink()
    print("Removed this service's GPIO17 DHT22 overlay")


def enable():
    if not MODEL.read_bytes().startswith(b"Raspberry Pi 4 Model B"):
        raise RuntimeError("The GPIO17 overlay requires a Raspberry Pi 4 Model B")
    devices = dht_devices()
    if device := gpio17_device(devices):
        print(f"GPIO17 DHT22 IIO device already available: {device.name}")
        return
    overlays = loaded_dht_overlays()
    if overlays == [[PARAMETER]]:
        # Do not add the same overlay again or take ownership of it.
        print(f"Using existing GPIO17 DHT22 overlay: {wait_for_gpio17().name}")
        return
    if devices or overlays or has_dht_node():
        raise RuntimeError("An existing DHT device or overlay needs inspection")
    ensure_collector_stopped()
    ensure_gpio17_free()
    command("dtoverlay", OVERLAY, PARAMETER)
    OWNED.touch(mode=0o600)
    try:
        print(f"Enabled GPIO17 DHT22 IIO device: {wait_for_gpio17().name}")
    except (OSError, RuntimeError):
        remove_owned()
        raise


def main():
    try:
        if sys.argv[1:] == ["start"]:
            enable()
        elif sys.argv[1:] == ["stop"]:
            remove_owned()
        else:
            raise RuntimeError("Usage: am2302-iio.py start|stop")
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"AM2302 IIO setup failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
