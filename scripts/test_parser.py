"""Quick CLI smoke parser for live F1 Motion (0), Lap (2), and Telemetry (6) UDP packets."""

from __future__ import annotations

import argparse
import os
import socket
import struct


def parse_udp_all(
    host: str = "0.0.0.0",
    port: int = 20777,
    max_telemetry: int = 20,
    timeout_s: float = 3.0,
) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.settimeout(timeout_s)

    print(f"Listening for F1 UDP packets on {host}:{port}...")
    count = 0
    try:
        while count < max_telemetry:
            try:
                data, _addr = sock.recvfrom(2048)
            except OSError as exc:
                print(f"Timeout/read stopped: {exc}")
                break

            if len(data) < 29:
                continue

            header = struct.unpack("<HBBBBBQfIIBB", data[:29])
            _fmt, _yr, _maj, _min_v, _ver, pid, _uid, _stime, frame_id, _over_frame, p_idx, _sec_p_idx = header

            if pid == 6:  # Telemetry
                off = 29 + p_idx * 60
                if len(data) >= off + 18:
                    speed, throttle, _steer, brake, _clutch, gear, _rpm = struct.unpack("<HfffBbH", data[off : off + 18])
                    print(
                        f"Tel | Frame #{frame_id} | Speed: {speed} km/h | "
                        f"Throttle: {throttle * 100:.1f}% | Brake: {brake * 100:.1f}% | Gear: {gear}"
                    )
                    count += 1
            elif pid == 0:  # Motion
                off = 29 + p_idx * 60
                if len(data) >= off + 12:
                    x, _y, z = struct.unpack("<fff", data[off : off + 12])
                    print(f"Motion | Frame #{frame_id} | Pos: X={x:.1f}, Z={z:.1f}")
            elif pid == 2:  # Lap
                off = 29 + p_idx * 57
                if len(data) >= off + 45:
                    _last_lap, curr_lap, _s1_ms, _s1_m, _s2_ms, _s2_m = struct.unpack("<IIHHHH", data[off : off + 16])
                    lap_dist = struct.unpack("<f", data[off : off + 40][-4:])[0]
                    lap_num = data[off + 44]
                    print(f"Lap | Lap #{lap_num} | Time: {curr_lap} ms | Dist: {lap_dist:.1f} m")
    finally:
        sock.close()


def main() -> None:
    default_host = os.environ.get("F1_UDP_HOST", "0.0.0.0")
    default_port = int(os.environ.get("F1_UDP_PORT", "20777"))

    parser = argparse.ArgumentParser(description="Print live parsed Motion/Lap/Telemetry UDP packets.")
    parser.add_argument("--host", default=default_host, help=f"Bind address (default: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"UDP port (default: {default_port})")
    parser.add_argument("--count", type=int, default=20, help="Telemetry packets to print before exiting")
    parser.add_argument("--timeout", type=float, default=3.0, help="Socket timeout in seconds (default: 3)")
    args = parser.parse_args()
    parse_udp_all(host=args.host, port=args.port, max_telemetry=args.count, timeout_s=args.timeout)


if __name__ == "__main__":
    main()
