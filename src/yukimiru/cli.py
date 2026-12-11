import argparse
import json
import sys
from pathlib import Path

from .emulator import PRESETS, Emulator, example
from .pi import PiReader
from .sensors import SENSORS, collect, pin_map


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        prog="yukimiru", description="Local Raspberry Pi 4 sensor reader and wiring simulator"
    )
    sub = command.add_subparsers(dest="command", required=True)

    pins = sub.add_parser("pins", help="show BCM GPIO and physical header numbers")
    pins.add_argument("--json", action="store_true", help="print machine-readable output")

    fixture = sub.add_parser("example", help="print an editable JSON wiring scenario")
    fixture.add_argument("--preset", choices=PRESETS, default="normal")

    simulator = sub.add_parser("simulate", help="read a virtual GPIO wiring scenario")
    source = simulator.add_mutually_exclusive_group()
    source.add_argument("--preset", choices=PRESETS, default="normal")
    source.add_argument("--scenario", type=Path, help="read an editable JSON wiring scenario")

    hardware = sub.add_parser("read", help="read sensors from Raspberry Pi 4 hardware")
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
    hardware.add_argument("--uart-baud", type=int, default=9600)

    for reader in (simulator, hardware):
        reader.add_argument(
            "--sensor",
            choices=SENSORS,
            action="append",
            help="read one sensor; repeat to select several",
        )
        reader.add_argument(
            "--json", action="store_true", help="print machine-readable output"
        )
    return command


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "example":
            print(json.dumps(example(args.preset), ensure_ascii=False, indent=2))
            return 0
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
        if args.command == "simulate":
            reader = (
                Emulator.from_file(args.scenario)
                if args.scenario
                else Emulator(example(args.preset))
            )
        else:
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
        readings = collect(reader, sensor_ids)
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
