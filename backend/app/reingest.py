"""Offline CLI & helper to re-ingest compressed raw UDP capture files (.f1udp.gz) into SQLite."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Callable, Optional

from sqlalchemy.orm import sessionmaker

from .database import DATABASE_URL, create_db_engine
from .init_db import bootstrap_db
from .listener import DirectTelemetryListener
from .raw_capture import iter_raw_capture


def reingest_capture_file(
    capture_path: str,
    db_url: str = DATABASE_URL,
    session_factory: Optional[Callable] = None,
) -> dict:
    """Replay a .f1udp.gz capture file through DirectTelemetryListener without writing another capture."""
    if not os.path.exists(capture_path):
        raise FileNotFoundError(f"Capture file not found: {capture_path}")

    engine = None
    if session_factory is None:
        bootstrap_db(db_url=db_url)
        engine = create_db_engine(db_url)
        session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    lst = DirectTelemetryListener(raw_capture_enabled=False)
    lst._get_db = session_factory
    lst._current_raw_capture_path = os.path.abspath(capture_path)

    total_packets = 0
    parsed_packets = 0
    for ts, payload in iter_raw_capture(capture_path):
        total_packets += 1
        if lst.process_raw_packet(payload, now=ts, record_raw=False):
            parsed_packets += 1

    lst._flush_pending_batches(force=True)
    if engine is not None:
        engine.dispose()

    return {
        "capture_path": os.path.abspath(capture_path),
        "packets_read": total_packets,
        "packets_parsed": parsed_packets,
        "frames_saved": lst.frames_saved,
        "car_states_saved": lst.car_states_saved,
        "session_db_id": lst.current_session_db_id,
        "session_uid": lst.current_session_uid,
        "parse_errors": lst.parse_errors,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Re-ingest raw F1 UDP capture files (.f1udp.gz) into the DB.")
    parser.add_argument("captures", nargs="+", help="Path(s) to .f1udp.gz capture file(s)")
    parser.add_argument("--db-url", default=DATABASE_URL, help="Target SQLAlchemy database URL")
    args = parser.parse_args(argv)

    for path in args.captures:
        print(f"🔄 Re-ingesting {path} ...")
        summary = reingest_capture_file(path, db_url=args.db_url)
        print(
            f"✅ Done: {summary['packets_parsed']}/{summary['packets_read']} packets parsed | "
            f"{summary['frames_saved']} frames | {summary['car_states_saved']} car states | "
            f"Session ID={summary['session_db_id']} (errors={summary['parse_errors']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
