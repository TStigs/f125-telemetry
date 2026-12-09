"""Inspect raw Session (ID 1) and Participants (ID 4) packet header/body offsets."""

from __future__ import annotations

import argparse
import os
import socket
import struct

from f1.packets import TRACKS


def inspect_packets(host: str = "0.0.0.0", port: int = 20777, timeout_s: float = 5.0) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.settimeout(timeout_s)

    print(f"Sniffing live F1 UDP packets on {host}:{port}...")
    got_session = False
    got_participants = False

    try:
        while not (got_session and got_participants):
            try:
                data, _ = sock.recvfrom(2048)
            except OSError as exc:
                print(f"Timeout/read stopped: {exc}")
                break

            if len(data) < 29:
                continue

            header = struct.unpack("<HBBBBBQfIIBB", data[:29])
            fmt, yr, maj, min_v, ver, pid, _uid, _stime, _frame_id, _over_frame, p_idx, _sec_p_idx = header

            if pid == 1 and not got_session:
                print("\n=== PACKET ID 1 (SESSION DATA) ===")
                print(f"Header: format={fmt}, year={yr}, major={maj}, minor={min_v}, ver={ver}, p_idx={p_idx}")
                print(f"Raw bytes [29:45]: {list(data[29:45])}")

                for offset in range(29, min(45, len(data))):
                    val_u8 = data[offset]
                    val_i8 = struct.unpack("<b", data[offset : offset + 1])[0]
                    tname = TRACKS.get(val_i8, "Unknown")
                    print(f"Offset {offset} (Header+{offset - 29}): u8={val_u8}, i8={val_i8} -> TRACKS map: {tname}")
                got_session = True

            elif pid == 4 and not got_participants:
                print("\n=== PACKET ID 4 (PARTICIPANTS DATA) ===")
                num_cars = data[29]
                print(f"Num cars: {num_cars}")
                for idx in range(min(num_cars, 3)):
                    off = 30 + idx * 58
                    car_bytes = data[off : off + 58]
                    print(f"\nCar #{idx} raw bytes [0:15]: {list(car_bytes[:15])}")
                    for name_off in (7, 8, 9, 10, 11, 12):
                        raw_name = car_bytes[name_off : name_off + 32]
                        name_decoded = raw_name.decode("utf-8", errors="ignore").rstrip("\x00").strip()
                        print(f"  Name Offset {name_off}: {name_decoded!r}")
                got_participants = True
    finally:
        sock.close()


def main() -> None:
    default_host = os.environ.get("F1_UDP_HOST", "0.0.0.0")
    default_port = int(os.environ.get("F1_UDP_PORT", "20777"))

    parser = argparse.ArgumentParser(description="Inspect raw F1 UDP Session and Participants packets.")
    parser.add_argument("--host", default=default_host, help=f"Bind address (default: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"UDP port (default: {default_port})")
    parser.add_argument("--timeout", type=float, default=5.0, help="Socket timeout in seconds (default: 5)")
    args = parser.parse_args()
    inspect_packets(host=args.host, port=args.port, timeout_s=args.timeout)


if __name__ == "__main__":
    main()
