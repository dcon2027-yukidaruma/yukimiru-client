import argparse
import json
import sys

from . import hx711, upload
from .pi import PiReader
from .sensors import SENSORS, collect, pin_map


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="yukimiru",
        description="Local Raspberry Pi 4 sensor reader",
        epilog="GPIO emulator: https://github.com/dcon2027-yukidaruma/rpi-emulator",
    )
    sub = command.add_subparsers(dest="command", required=True)

    pins = sub.add_parser("pins", help="show BCM GPIO and physical header numbers")
    pins.add_argument("--json", action="store_true", help="print machine-readable output")

    hardware = sub.add_parser("read", help="read sensors from Raspberry Pi 4 hardware")
    hardware_arguments(hardware)
    hardware.add_argument("--json", action="store_true", help="print machine-readable output")
    sender = sub.add_parser(
        "upload", help="collect, persist and send readings to the Web API"
    )
    hardware_arguments(sender)
    upload.add_arguments(sender)
    return command


def hardware_arguments(hardware):
    hardware.add_argument(
        "--ads-address",
        type=lambda value: int(value, 0),
        choices=range(0x48, 0x4C),
        default=0x48,
        metavar="I2C_ADDRESS",
    )
    hardware.add_argument(
        "--ads-channels",
        type=int,
        nargs=3,
        choices=range(4),
        default=(0, 1, 2),
        metavar="CHANNEL",
    )
    hardware.add_argument("--ds-id", help="select an attached 28-* device")
    hardware.add_argument("--uart-port", default="/dev/serial0")
    hardware.add_argument("--uart-baud", type=int, default=115200)
    hardware.add_argument(
        "--sensor",
        choices=SENSORS,
        action="append",
        help="read one sensor; repeat to select several",
    )


def read_hardware(args):
    if args.uart_baud <= 0:
        raise ValueError("UART baud must be positive")
    if len(set(args.ads_channels)) != 3:
        raise ValueError("ADS1115 channels must be distinct")
    reader = PiReader(
        address=args.ads_address,
        channels=args.ads_channels,
        ds_id=args.ds_id,
        uart_port=args.uart_port,
        baud=args.uart_baud,
    )
    sensor_ids = list(dict.fromkeys(args.sensor)) if args.sensor else list(SENSORS)
    return collect(reader, sensor_ids)


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "upload":
            return upload.run(args, read_hardware, annotate=hx711.annotate_steps)
        if args.command == "pins":
            mapping = pin_map()
            if args.json:
                print(json.dumps(mapping, indent=2))
            else:
                for name, sensor in mapping.items():
                    pins = ", ".join(
                        f"{role}=GPIO{pin['bcm']} (pin {pin['header']})"
                        for role, pin in sensor["pins"].items()
                    )
                    print(f"{name} [{sensor['bus']}]: {pins}")
            return 0
        readings = read_hardware(args)
    except (OSError, ValueError) as error:
        print(f"yukimiru: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                {"mode": args.command, "readings": readings}, indent=2, ensure_ascii=False
            )
        )
    else:
        for name, result in readings.items():
            detail = (
                json.dumps(result["values"], ensure_ascii=False)
                if result["status"] == "ok"
                else result["error"]
            )
            print(f"{name:<12} {result['status']:<13} {detail}")
    return int(any(result["status"] != "ok" for result in readings.values()))


def entrypoint():
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
