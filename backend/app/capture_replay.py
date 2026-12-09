"""In-memory raw UDP (.f1udp.gz) capture replay controller for offline Pit Wall playback."""

from __future__ import annotations

import gzip
import os
import threading
import time
from typing import Optional

from .database import CAPTURES_DIR
from .listener import DirectTelemetryListener
from .raw_capture import FORMAT_VERSION, HEADER_STRUCT, MAGIC, RECORD_STRUCT


class CaptureReplayController:
    """Streams a recorded .f1udp.gz capture through an isolated memory-only DirectTelemetryListener.

    - Zero SQLite writes (never pollutes recorded sessions or laps).
    - Full 22/24-car grid, 2D track map, weather forecast, battles, ERS/fuel, and SC alerts.
    - Supports 0.25x..8.0x speed, pause/resume, automatic long-pause skipping, and looping.
    """

    def __init__(self, captures_dir: Optional[str] = None):
        self.captures_dir = captures_dir or CAPTURES_DIR
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._parser: Optional[DirectTelemetryListener] = None

        self.active: bool = False
        self.paused: bool = False
        self.loop: bool = True
        self.skip_to_action: bool = False
        self.min_start_lap: int = 2
        self._fast_forwarding: bool = False
        self.filename: Optional[str] = None
        self.filepath: Optional[str] = None
        self.speed: float = 1.0
        self.session_db_id: Optional[int] = None
        self.packets_processed: int = 0
        self.progress_pct: float = 0.0
        self.last_error: Optional[str] = None

    def resolve_capture_path(self, filename: str) -> str:
        """Safely resolve a capture filename strictly inside CAPTURES_DIR."""
        safe_name = os.path.basename(filename)
        if not safe_name or safe_name != filename or not safe_name.endswith(".f1udp.gz"):
            raise ValueError("Invalid capture filename")
        full_path = os.path.abspath(os.path.join(self.captures_dir, safe_name))
        base_dir = os.path.abspath(self.captures_dir)
        if not full_path.startswith(base_dir + os.sep) or not os.path.isfile(full_path):
            raise FileNotFoundError(f"Capture file not found: {safe_name}")
        return full_path

    def start(
        self,
        filename: str,
        speed: float = 1.0,
        session_db_id: Optional[int] = None,
        loop: bool = True,
        skip_to_action: bool = False,
        min_start_lap: int = 2,
    ) -> dict:
        filepath = self.resolve_capture_path(filename)
        clamped_speed = max(0.25, min(8.0, float(speed)))

        self.stop()

        parser = DirectTelemetryListener(memory_only=True, raw_capture_enabled=False)
        with self._lock:
            self._stop_event.clear()
            self._parser = parser
            self.active = True
            self.paused = False
            self.loop = bool(loop)
            self.skip_to_action = bool(skip_to_action)
            self.min_start_lap = max(1, int(min_start_lap))
            self._fast_forwarding = bool(skip_to_action)
            self.filename = os.path.basename(filepath)
            self.filepath = filepath
            self.speed = clamped_speed
            self.session_db_id = session_db_id
            self.packets_processed = 0
            self.progress_pct = 0.0
            self.last_error = None

        t = threading.Thread(
            target=self._run_loop,
            args=(filepath, parser),
            daemon=True,
            name="capture-replay-worker",
        )
        self._thread = t
        t.start()

        # Wait briefly for header packets — or up to 3.0s when fast-forwarding a demo broadcast straight to green-flag racing
        wait_cap = 3.0 if skip_to_action else 0.15
        deadline = time.monotonic() + wait_cap
        while time.monotonic() < deadline and self.active:
            if skip_to_action:
                if not self._fast_forwarding:
                    break
            elif self.packets_processed >= 20:
                break
            time.sleep(0.015)

        return self.status()

    def set_speed(self, speed: float) -> dict:
        with self._lock:
            self.speed = max(0.25, min(8.0, float(speed)))
        return self.status()

    def set_paused(self, paused: Optional[bool] = None) -> dict:
        with self._lock:
            if paused is None:
                self.paused = not self.paused
            else:
                self.paused = bool(paused)
        return self.status()

    def stop(self) -> dict:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        with self._lock:
            self._thread = None
            self.active = False
            self.paused = False
            self.progress_pct = 0.0
            self.packets_processed = 0
        return {"active": False, "mode": "capture"}

    def status(self) -> dict:
        with self._lock:
            snap_track = None
            snap_driver = None
            snap_lap = None
            if self._parser is not None:
                snap_track = self._parser.current_track_name
                snap_driver = self._parser.live_state["driver"].get("name")
                snap_lap = self._parser.live_state["lap"].get("current_lap_num")
            return {
                "active": self.active,
                "mode": "capture",
                "paused": self.paused,
                "filename": self.filename,
                "session_db_id": self.session_db_id,
                "speed": self.speed,
                "progress_pct": round(self.progress_pct, 1),
                "packets_processed": self.packets_processed,
                "track_name": snap_track,
                "driver_name": snap_driver,
                "lap_num": snap_lap,
                "error": self.last_error,
            }

    def get_live_track_trace(self) -> list[dict]:
        with self._lock:
            parser = self._parser if self.active else None
        if parser is None:
            return []
        return parser.get_live_track_trace()

    def get_parser(self) -> Optional[DirectTelemetryListener]:
        with self._lock:
            return self._parser if self.active else None

    def overlay_snapshot(self, base: dict) -> dict:
        """Overlay active capture replay onto base snapshot unless live PS5 UDP is streaming."""
        if base.get("source") == "ps5":
            return base
        with self._lock:
            if not self.active or self._parser is None:
                return base
            parser = self._parser
            replay_meta = {
                "active": True,
                "mode": "capture",
                "paused": self.paused,
                "filename": self.filename,
                "lap_id": None,
                "progress_pct": round(self.progress_pct, 1),
                "speed": self.speed,
                "packets_processed": self.packets_processed,
            }
            session_db_id = self.session_db_id

        snap = parser.get_live_snapshot()
        snap["source"] = "replay"
        if session_db_id is not None and not snap["session"].get("session_db_id"):
            snap["session"]["session_db_id"] = session_db_id

        # Keep live UDP listener status visible while displaying the capture's parsed packet chips
        base_ing = base.get("ingestion") or {}
        snap_ing = snap.get("ingestion") or {}
        snap_ing["listener_running"] = base_ing.get("listener_running", False)
        snap_ing["udp_host"] = base_ing.get("udp_host", "0.0.0.0")
        snap_ing["udp_port"] = base_ing.get("udp_port", 20777)
        snap_ing["allowed_sender_ip"] = base_ing.get("allowed_sender_ip")
        snap_ing["raw_capture_enabled"] = base_ing.get("raw_capture_enabled", False)
        snap_ing["bind_error"] = base_ing.get("bind_error")
        snap_ing["last_sender_ip"] = base_ing.get("last_sender_ip")
        snap_ing["filtered_packets"] = base_ing.get("filtered_packets", 0)
        snap["ingestion"] = snap_ing

        replay_meta["lap_num"] = snap["lap"].get("current_lap_num")
        replay_meta["driver_name"] = snap["driver"].get("name")
        replay_meta["track_name"] = snap["session"].get("track_name")
        snap["replay"] = replay_meta
        return snap

    def _run_loop(self, filepath: str, parser: DirectTelemetryListener) -> None:
        try:
            file_size = max(1, os.path.getsize(filepath))
            while not self._stop_event.is_set():
                prev_ts: Optional[float] = None
                fast_fwd = self.skip_to_action
                with self._lock:
                    self._fast_forwarding = fast_fwd
                with open(filepath, "rb") as raw_fh:
                    with gzip.GzipFile(fileobj=raw_fh, mode="rb") as gz_fh:
                        header = gz_fh.read(HEADER_STRUCT.size)
                        if len(header) < HEADER_STRUCT.size:
                            break
                        magic, version, _flags = HEADER_STRUCT.unpack(header)
                        if magic != MAGIC or version != FORMAT_VERSION:
                            with self._lock:
                                self.last_error = f"Unsupported capture format in {os.path.basename(filepath)}"
                            break

                        while not self._stop_event.is_set():
                            # Handle pause cleanly without burning CPU
                            while self.paused and not self._stop_event.is_set():
                                time.sleep(0.03)
                            if self._stop_event.is_set():
                                break

                            try:
                                rec = gz_fh.read(RECORD_STRUCT.size)
                                if len(rec) < RECORD_STRUCT.size:
                                    break
                                ts, length = RECORD_STRUCT.unpack(rec)
                                payload = gz_fh.read(length)
                                if len(payload) < length:
                                    break
                            except (EOFError, OSError):
                                break

                            if not fast_fwd and prev_ts is not None:
                                dt = ts - prev_ts
                                if dt > 0.0:
                                    # Automatically skip long menu/pause gaps (>1.5s)
                                    effective_dt = min(dt, 0.08) if dt > 1.5 else dt
                                    spd = max(0.25, self.speed)
                                    wait_s = effective_dt / spd
                                    if wait_s > 0.001:
                                        end_wait = time.monotonic() + wait_s
                                        while not self._stop_event.is_set() and time.monotonic() < end_wait:
                                            if self.paused:
                                                break
                                            rem = end_wait - time.monotonic()
                                            if rem > 0:
                                                time.sleep(min(0.025, rem))
                            prev_ts = ts

                            if self._stop_event.is_set():
                                break

                            parser.process_raw_packet(payload, now=time.time(), record_raw=False)
                            pct = min(100.0, (raw_fh.tell() / file_size) * 100.0)
                            if fast_fwd:
                                cur_spd = float(parser.live_state["car"].get("speed_kph") or 0.0)
                                cur_lap = int(parser.live_state["lap"].get("current_lap_num") or 0)
                                tot_laps = int(parser.live_state["session"].get("total_laps") or 0)
                                target_lap = self.min_start_lap if tot_laps >= (self.min_start_lap + 1) else 1
                                reached_target = cur_lap >= target_lap and cur_spd >= 140.0
                                reached_fallback = pct >= 35.0 and cur_spd >= 80.0
                                if reached_target or reached_fallback:
                                    fast_fwd = False
                                    with self._lock:
                                        self._fast_forwarding = False
                            with self._lock:
                                self.packets_processed += 1
                                self.progress_pct = pct

                if not self.loop or self._stop_event.is_set():
                    break
                # Reset cleanly for next loop pass
                parser.reset_session_caches()
                with self._lock:
                    self.progress_pct = 0.0
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
        finally:
            with self._lock:
                self._fast_forwarding = False
                if self._parser is parser:
                    self.active = False
