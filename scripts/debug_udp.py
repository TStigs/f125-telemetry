"""Lightweight UDP connectivity checker for F1 25 / F1 26 telemetry streams."""

from __future__ import annotations

import argparse
import os
import socket
import time


def detect_local_ip() -> str:
    """Return the primary local LAN IPv4 address without sending network traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "<this-machine-lan-ip>"
    finally:
        sock.close()


def debug_udp_sniffer(
    host: str = "0.0.0.0",
    port: int = 20777,
    duration_seconds: float = 10.0,
    max_packets: int | None = None,
) -> int:
    local_ip = detect_local_ip()
    print(f"Listening for F1 UDP packets on {host}:{port} for up to {duration_seconds:g}s...")
    print(f"In-game UDP Telemetry target (PS5 / Xbox / PC): {local_ip}:{port}")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        sock.bind((host, port))
    except OSError as exc:
        print(f"Could not bind to {host}:{port}: {exc}")
        print("Note: Stop the backend listener first if it is already using this port.")
        return 1

    sock.settimeout(0.5)
    start_time = time.monotonic()
    packets_received = 0

    try:
        while time.monotonic() - start_time < duration_seconds:
            if max_packets is not None and packets_received >= max_packets:
                break
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError as exc:
                print(f"Error reading socket: {exc}")
                break

            packets_received += 1
            if len(data) >= 7:
                packet_id = data[6]
                print(
                    f"Packet #{packets_received} from {addr[0]}:{addr[1]} | "
                    f"{len(data)} bytes | packet_id={packet_id}"
                )
            else:
                print(f"Packet #{packets_received} from {addr[0]}:{addr[1]} | {len(data)} bytes")
    finally:
        sock.close()

    print(f"\nFinished. Total raw UDP packets received: {packets_received}")
    return 0 if packets_received > 0 else 2


def main() -> int:
    default_host = os.environ.get("F1_UDP_HOST", "0.0.0.0")
    default_port = int(os.environ.get("F1_UDP_PORT", "20777"))

    parser = argparse.ArgumentParser(description="Verify incoming F1 25/26 UDP telemetry packets.")
    parser.add_argument("--host", default=default_host, help=f"Bind address (default: {default_host})")
    parser.add_argument("--port", type=int, default=default_port, help=f"UDP port (default: {default_port})")
    parser.add_argument("--duration", type=float, default=10.0, help="Seconds to listen (default: 10)")
    parser.add_argument("--max-packets", type=int, default=None, help="Stop after receiving N packets")
    args = parser.parse_args()
    return debug_udp_sniffer(
        host=args.host,
        port=args.port,
        duration_seconds=args.duration,
        max_packets=args.max_packets,
    )


if __name__ == "__main__":
    raise SystemExit(main())
