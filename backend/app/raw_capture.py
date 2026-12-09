"""Compressed raw UDP capture writer & reader (.f1udp.gz) for lossless replay & re-ingestion."""

from __future__ import annotations

import gzip
import os
import struct
import time
from datetime import datetime, timezone
from typing import Iterator, Optional

from .database import CAPTURES_DIR

MAGIC = b"F1UDP01\x00"
HEADER_STRUCT = struct.Struct("<8sHH")
RECORD_STRUCT = struct.Struct("<dH")
FORMAT_VERSION = 1


def is_raw_capture_enabled() -> bool:
    """Raw .f1udp.gz capture recording is opt-in (OFF by default) to avoid silent disk growth."""
    return os.environ.get("F1_RAW_CAPTURE_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


class RawCaptureWriter:
    """Streams raw F1 UDP datagrams into a gzip-compressed framed capture file per session."""

    def __init__(self, captures_dir: Optional[str] = None, enabled: Optional[bool] = None):
        self.captures_dir = captures_dir or CAPTURES_DIR
        self.enabled = is_raw_capture_enabled() if enabled is None else enabled
        self._fh: Optional[gzip.GzipFile] = None
        self.current_session_uid: Optional[str] = None
        self.current_path: Optional[str] = None
        self.packets_written: int = 0
        self._last_flush_at: float = 0.0

    def ensure_session(self, session_uid: str) -> Optional[str]:
        """Ensure an open capture file exists for session_uid, rotating if session changed."""
        if not self.enabled or not session_uid:
            return None
        if self.current_session_uid == session_uid and self._fh is not None:
            return self.current_path

        self.close()
        os.makedirs(self.captures_dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_uid = "".join(ch for ch in str(session_uid) if ch.isalnum() or ch in ("-", "_"))[:40]
        filename = f"{stamp}_{safe_uid}.f1udp.gz"
        path = os.path.join(self.captures_dir, filename)

        fh = gzip.open(path, "wb", compresslevel=4)
        fh.write(HEADER_STRUCT.pack(MAGIC, FORMAT_VERSION, 0))
        self._fh = fh
        self.current_session_uid = session_uid
        self.current_path = path
        self.packets_written = 0
        self._last_flush_at = time.monotonic()
        return path

    def write_packet(self, session_uid: str, payload: bytes, timestamp_sec: Optional[float] = None) -> Optional[str]:
        if not self.enabled or not payload or len(payload) > 65535:
            return None
        path = self.ensure_session(session_uid)
        if self._fh is None:
            return None
        ts = time.time() if timestamp_sec is None else float(timestamp_sec)
        self._fh.write(RECORD_STRUCT.pack(ts, len(payload)))
        self._fh.write(payload)
        self.packets_written += 1

        now_mono = time.monotonic()
        if (now_mono - self._last_flush_at) >= 2.0:
            self._fh.flush()
            self._last_flush_at = now_mono
        return path

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        self.current_session_uid = None
        self.current_path = None


def iter_raw_capture(path: str) -> Iterator[tuple[float, bytes]]:
    """Yield (timestamp_sec, payload_bytes) tuples from a .f1udp.gz capture file.

    Tolerates truncated trailing bytes (e.g. if capture stopped mid-write on power loss).
    """
    with gzip.open(path, "rb") as fh:
        header = fh.read(HEADER_STRUCT.size)
        if len(header) < HEADER_STRUCT.size:
            return
        magic, version, _flags = HEADER_STRUCT.unpack(header)
        if magic != MAGIC or version != FORMAT_VERSION:
            raise ValueError(f"Unsupported capture format in {path!r}: magic={magic!r}, version={version}")

        while True:
            try:
                rec = fh.read(RECORD_STRUCT.size)
                if len(rec) < RECORD_STRUCT.size:
                    break
                ts, length = RECORD_STRUCT.unpack(rec)
                payload = fh.read(length)
                if len(payload) < length:
                    break
                yield ts, payload
            except (EOFError, OSError):
                break
