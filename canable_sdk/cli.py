"""CLI entrypoints for direct device testing.
"""
from __future__ import annotations

import argparse
import logging

from .driver import ZDTCanable


def _parse_port(text: str) -> tuple[int, int]:
    parts = text.split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("port must be formatted as BUS:ADDR (e.g. 1:4)")
    try:
        bus, addr = int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be formatted as BUS:ADDR (e.g. 1:4)") from exc
    if bus < 0 or addr < 0:
        raise argparse.ArgumentTypeError("bus and address must be non-negative integers")
    return (bus, addr)


def _format_device(index: int, dev: dict) -> str:
    name = f"{dev.get('manufacturer', '')} {dev.get('product', '')}".strip() or "CANable"
    parts = [f"[{index}] {name}"]
    if dev.get("serial"):
        parts.append(f"S/N: {dev['serial']}")
    if dev.get("bus") is not None and dev.get("address") is not None:
        parts.append(f"bus:addr={dev['bus']}:{dev['address']}")
    if dev.get("port_numbers"):
        parts.append(f"ports={'.'.join(str(p) for p in dev['port_numbers'])}")
    if dev.get("in_use"):
        parts.append("(in use)")
    return "  " + "  ".join(parts)


def _cli(argv=None):
    parser = argparse.ArgumentParser(description="CANable 2.5 CLI monitor")
    parser.add_argument("--list", action="store_true", help="list connected CANable devices and exit")
    parser.add_argument("--fd", action="store_true", help="enable CAN FD mode")
    parser.add_argument("--bitrate", type=int, default=500_000, help="nominal bitrate in bps (default: 500000)")
    parser.add_argument("--data-bitrate", type=int, default=2_000_000,
                        help="CAN FD data bitrate in bps (default: 2000000)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--serial", type=str, default=None, help="open device by USB serial number")
    group.add_argument("--port", type=_parse_port, default=None, help="open device by USB BUS:ADDR")
    group.add_argument("--index", type=int, default=None, help="open device by 0-based index from --list")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    devs = ZDTCanable.list_devices()
    if not devs:
        print("No CANable devices found")
        return

    print(f"Found {len(devs)} device(s):")
    for i, d in enumerate(devs):
        print(_format_device(i, d))

    if args.list:
        return

    selector = {}
    if args.serial is not None:
        selector["serial"] = args.serial
    elif args.port is not None:
        selector["port"] = args.port
    elif args.index is not None:
        if not 0 <= args.index < len(devs):
            parser.error(f"--index {args.index} out of range (0..{len(devs) - 1})")
        chosen = devs[args.index]
        if chosen.get("bus") is not None and chosen.get("address") is not None:
            selector["port"] = (chosen["bus"], chosen["address"])
        if chosen.get("serial"):
            selector["serial"] = chosen["serial"]

    with ZDTCanable(**selector) as bus:
        bus.fd_mode = args.fd
        bus.set_bitrate(args.bitrate)
        if args.fd:
            bus.set_data_bitrate(args.data_bitrate)
        bus.start()

        print(f"Listening on {bus._device_tag()} (CAN FD={'ON' if args.fd else 'OFF'}, Ctrl+C to exit)")
        try:
            while True:
                frame = bus.receive(timeout=1.0)
                if frame is not None:
                    print(frame)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    _cli()
