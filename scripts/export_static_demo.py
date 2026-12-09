#!/usr/bin/env python3
"""Export a self-contained static demo data folder from demo_bundle/.

Produces compact JSON + CSV snapshots suitable for hosting the Vite static demo
build (`frontend/dist-demo/`) on Cloudflare Pages, GitHub Pages, or any static
file host at $0/month with zero backend server and zero cookies/storage writes
for visitors (except local Pit Wall widget layouts in localStorage).

Usage:
    .venv/bin/python scripts/export_static_demo.py
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import gzip
import json
import math
import os
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "demo_bundle" / "f1_telemetry_v3.db"
DEFAULT_CAPTURE = (
    REPO_ROOT
    / "demo_bundle"
    / "captures"
    / "20261201T191310Z_11733584486199903040.f1udp.gz"
)
DEFAULT_OUT = REPO_ROOT / "frontend" / "dist-demo" / "demo-data"

DEL_SENTINEL = "__DEL__"
CLOUDFLARE_FILE_LIMIT_BYTES = 25 * 1024 * 1024


def _round_compact(obj: Any, parent_key: str = "") -> Any:
    """Recursively trim noisy floating-point tails while keeping telemetry accurate."""
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return None
        if obj.is_integer():
            return int(obj)
        if parent_key in ("throttle", "brake", "steer", "lap_fraction", "progress"):
            return round(obj, 3)
        return round(obj, 2)
    if isinstance(obj, dict):
        return {k: _round_compact(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_compact(v, parent_key) for v in obj]
    return obj


def _diff_value(prev: Any, cur: Any) -> tuple[bool, Any]:
    """Compute a compact reversible patch transforming `prev` into `cur`."""
    if prev == cur and type(prev) is type(cur):
        return False, None
    if isinstance(prev, dict) and isinstance(cur, dict):
        patch: dict[str, Any] = {}
        for k in prev:
            if k not in cur:
                patch[k] = DEL_SENTINEL
        for k, v in cur.items():
            if k not in prev:
                patch[k] = v
            else:
                changed, sub = _diff_value(prev[k], v)
                if changed:
                    patch[k] = sub
        if not patch:
            return False, None
        return True, patch
    if (
        isinstance(prev, list)
        and isinstance(cur, list)
        and len(prev) == len(cur)
        and len(cur) >= 4
        and all(isinstance(x, dict) for x in prev)
        and all(isinstance(x, dict) for x in cur)
    ):
        arr_patch: dict[str, Any] = {}
        for i, (pi, ci) in enumerate(zip(prev, cur)):
            changed, sub = _diff_value(pi, ci)
            if changed:
                arr_patch[str(i)] = sub
        if not arr_patch:
            return False, None
        wrapped = {"__arr": arr_patch}
        if len(json.dumps(wrapped, separators=(",", ":"))) < len(
            json.dumps(cur, separators=(",", ":"))
        ):
            return True, wrapped
    return True, cur


def _write_json(path: Path, payload: Any, *, compact_floats: bool = False) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _round_compact(payload) if compact_floats else payload
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    path.write_bytes(raw)
    return len(raw)


def _write_bytes(path: Path, raw: bytes) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return len(raw)


async def _asgi_get(app: Any, path: str, params: dict[str, Any] | None = None) -> tuple[int, bytes]:
    qs = urlencode(
        {k: v for k, v in (params or {}).items() if v is not None},
        doseq=True,
    ).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": qs,
        "headers": [(b"accept", b"application/json")],
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 12345),
    }
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    chunks: list[bytes] = []

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                chunks.append(body)

    await app(scope, receive, send)
    return status_code, b"".join(chunks)


def _fetch_json(app: Any, path: str, params: dict[str, Any] | None = None) -> Any:
    status, body = asyncio.run(_asgi_get(app, path, params))
    if status != 200:
        raise RuntimeError(f"GET {path} {params or ''} returned HTTP {status}: {body[:200]!r}")
    return json.loads(body.decode("utf-8"))


def _fetch_bytes(app: Any, path: str, params: dict[str, Any] | None = None) -> bytes:
    status, body = asyncio.run(_asgi_get(app, path, params))
    if status != 200:
        raise RuntimeError(f"GET {path} {params or ''} returned HTTP {status}: {body[:200]!r}")
    return body


def _export_live_replay(
    capture_path: Path,
    db: Any,
    featured_session_id: int | None,
    featured_track_id: int | None,
    *,
    start_lap: int,
    duration_sec: float,
    hz: float,
    playback_speed: float,
    strategy_every: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically decode a racing segment from `.f1udp.gz` into compact delta frames."""
    from backend.app.listener import DirectTelemetryListener
    from backend.app.raw_capture import FORMAT_VERSION, HEADER_STRUCT, MAGIC, RECORD_STRUCT
    from backend.app.strategy import compute_live_strategy

    parser = DirectTelemetryListener(memory_only=True, raw_capture_enabled=False)
    file_size = max(1, capture_path.stat().st_size)
    sample_dt = 1.0 / max(1.0, hz)

    fast_fwd = True
    prev_ts: float | None = None
    sim_clock = 0.0
    next_emit_t = 0.0
    virtual_now = 1_700_000_000.0
    packets = 0

    base_snap: dict[str, Any] | None = None
    prev_snap: dict[str, Any] | None = None
    deltas: list[Any] = []
    strategies: list[dict[str, Any]] = []
    seen_laps: list[int] = []
    seen_calls: list[str] = []

    def _build_snap(pct: float) -> dict[str, Any]:
        snap = parser.get_live_snapshot()
        snap["source"] = "replay"
        sess = snap.setdefault("session", {})
        if featured_session_id is not None and not sess.get("session_db_id"):
            sess["session_db_id"] = featured_session_id
        if featured_track_id is not None and not sess.get("track_db_id"):
            sess["track_db_id"] = featured_track_id
        # Strip host-specific ingestion metadata for static demo privacy & compactness
        ing = snap.get("ingestion") or {}
        snap["ingestion"] = {
            "listener_running": False,
            "udp_host": "0.0.0.0",
            "udp_port": 20777,
            "allowed_sender_ip": None,
            "raw_capture_enabled": False,
            "bind_error": None,
            "last_sender_ip": None,
            "filtered_packets": 0,
            "total_packets": ing.get("total_packets", packets),
            "packets_per_sec": round(float(ing.get("packets_per_sec") or 0.0), 1),
            "last_packet_age_ms": 0,
            "packets_by_type": ing.get("packets_by_type") or {},
        }
        snap["replay"] = {
            "active": True,
            "mode": "capture",
            "paused": False,
            "filename": capture_path.name,
            "lap_id": None,
            "progress_pct": round(pct, 1),
            "speed": playback_speed,
            "packets_processed": packets,
            "lap_num": (snap.get("lap") or {}).get("current_lap_num"),
            "driver_name": (snap.get("driver") or {}).get("name"),
            "track_name": sess.get("track_name"),
        }
        return _round_compact(snap)

    with open(capture_path, "rb") as raw_fh:
        with gzip.GzipFile(fileobj=raw_fh, mode="rb") as gz_fh:
            hdr = gz_fh.read(HEADER_STRUCT.size)
            if len(hdr) < HEADER_STRUCT.size:
                raise RuntimeError(f"Capture header truncated: {capture_path}")
            magic, version, _flags = HEADER_STRUCT.unpack(hdr)
            if magic != MAGIC or version != FORMAT_VERSION:
                raise RuntimeError(f"Unsupported capture format in {capture_path}")

            while True:
                rec = gz_fh.read(RECORD_STRUCT.size)
                if len(rec) < RECORD_STRUCT.size:
                    break
                ts, length = RECORD_STRUCT.unpack(rec)
                payload = gz_fh.read(length)
                if len(payload) < length:
                    break

                dt = 0.0
                if prev_ts is not None:
                    raw_dt = ts - prev_ts
                    if raw_dt > 0.0:
                        dt = min(raw_dt, 0.08) if raw_dt > 1.5 else raw_dt
                prev_ts = ts
                virtual_now += dt if dt > 0.0 else 0.005

                parser.process_raw_packet(payload, now=virtual_now, record_raw=False)
                packets += 1
                pct = min(100.0, (raw_fh.tell() / file_size) * 100.0)

                if fast_fwd:
                    cur_spd = float(parser.live_state["car"].get("speed_kph") or 0.0)
                    cur_lap = int(parser.live_state["lap"].get("current_lap_num") or 0)
                    tot_laps = int(parser.live_state["session"].get("total_laps") or 0)
                    target_lap = start_lap if tot_laps >= (start_lap + 1) else max(1, min(2, tot_laps))
                    reached = (cur_lap >= target_lap and cur_spd >= 140.0) or (
                        pct >= 45.0 and cur_spd >= 80.0
                    )
                    if reached:
                        fast_fwd = False
                        sim_clock = 0.0
                        next_emit_t = 0.0
                    else:
                        continue
                else:
                    sim_clock += dt

                if sim_clock >= next_emit_t:
                    frame_idx = len(deltas) if base_snap is not None else 0
                    cur_snap = _build_snap(pct)
                    lap_no = int((cur_snap.get("lap") or {}).get("current_lap_num") or 0)
                    if lap_no and (not seen_laps or seen_laps[-1] != lap_no):
                        seen_laps.append(lap_no)

                    if base_snap is None:
                        base_snap = cur_snap
                        prev_snap = copy.deepcopy(cur_snap)
                        deltas.append({})
                    else:
                        changed, patch = _diff_value(prev_snap, cur_snap)
                        deltas.append(patch if changed else {})
                        prev_snap = cur_snap

                    if frame_idx % max(1, strategy_every) == 0:
                        strat = compute_live_strategy(
                            cur_snap,
                            db=db,
                            parser=parser,
                        )
                        strat_compact = _round_compact(strat)
                        strategies.append(strat_compact)
                        call_lbl = str(strat_compact.get("call") or "")
                        if call_lbl and (not seen_calls or seen_calls[-1] != call_lbl):
                            seen_calls.append(call_lbl)

                    next_emit_t += sample_dt
                    if sim_clock >= duration_sec:
                        break

    if base_snap is None:
        raise RuntimeError(f"No playable frames decoded from {capture_path}")

    bundle = {
        "version": 1,
        "hz": hz,
        "playback_speed": playback_speed,
        "duration_sec": round(sim_clock, 1),
        "frame_count": len(deltas),
        "strategy_every": max(1, strategy_every),
        "filename": capture_path.name,
        "session_db_id": featured_session_id,
        "track_db_id": featured_track_id,
        "base": base_snap,
        "frames": deltas,
        "strategies": strategies,
    }
    summary = {
        "frame_count": len(deltas),
        "strategy_snapshots": len(strategies),
        "duration_sec": round(sim_clock, 1),
        "laps_covered": seen_laps,
        "strategy_calls": seen_calls,
        "start_speed_kph": (base_snap.get("car") or {}).get("speed_kph"),
        "start_position": (base_snap.get("race") or {}).get("player_position"),
    }
    return bundle, summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Export static demo JSON/CSV bundle.")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--capture", type=Path, default=DEFAULT_CAPTURE)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--start-lap", type=int, default=4, help="Starting lap for looping live Pit Wall clip.")
    ap.add_argument("--duration-sec", type=float, default=190.0, help="Race seconds to include in live loop.")
    ap.add_argument("--hz", type=float, default=6.0, help="Live loop frame sampling rate (Hz).")
    ap.add_argument("--playback-speed", type=float, default=1.0, help="Default browser replay multiplier.")
    ap.add_argument(
        "--strategy-every",
        type=int,
        default=12,
        help="Compute a synced live strategy snapshot every N replay frames.",
    )
    args = ap.parse_args()

    db_path = args.db.resolve()
    capture_path = args.capture.resolve()
    out_dir = args.out_dir.resolve()

    if not db_path.is_file():
        raise SystemExit(f"Demo SQLite DB not found: {db_path}")
    if not capture_path.is_file():
        raise SystemExit(f"Demo capture not found: {capture_path}")

    # Configure backend modules strictly against the read-only demo bundle
    os.environ["F1_TELEMETRY_DB_URL"] = f"sqlite:///{db_path}"
    os.environ["F1_TELEMETRY_CAPTURES_DIR"] = str(capture_path.parent)
    os.environ["F1_DEMO_MODE"] = "1"
    os.environ["F1_RAW_CAPTURE_ENABLED"] = "0"

    sys.path.insert(0, str(REPO_ROOT))
    from sqlalchemy.orm import joinedload

    from backend.app.database import SessionLocal
    from backend.app.main import _lap_compare_meta, app
    from backend.app.models import CarStateSample, Lap, Session as DBSession, SessionParticipant
    from backend.app.strategy import _build_session_player_and_rivals

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Top-level catalog & configuration snapshots
    health = _fetch_json(app, "/api/health")
    status = _fetch_json(app, "/api/status")
    settings = _fetch_json(app, "/api/listener/settings")
    captures = _fetch_json(app, "/api/captures")
    layouts = _fetch_json(app, "/api/pitwall/layouts")
    seasons = _fetch_json(app, "/api/seasons")
    tracks = _fetch_json(app, "/api/tracks")
    sessions = _fetch_json(app, "/api/sessions")

    # Locate featured race session matching the broadcast capture filename
    featured_session = next(
        (s for s in sessions if s.get("raw_capture_path") == capture_path.name),
        None,
    )
    if featured_session is None:
        featured_session = next(
            (s for s in sorted(sessions, key=lambda r: r["id"], reverse=True) if "race" in str(r.get("session_type", "")).lower()),
            sessions[0] if sessions else None,
        )
    featured_session_id = int(featured_session["id"]) if featured_session else None
    featured_track_id = int(featured_session["track_id"]) if (featured_session and featured_session.get("track_id")) else None

    status["demo_mode"] = True
    status["demo_static"] = True
    status["demo_broadcast_active"] = True
    status["demo_broadcast_filename"] = capture_path.name
    status["demo_featured_session_id"] = featured_session_id
    if isinstance(status.get("replay"), dict):
        status["replay"].update({
            "active": True,
            "mode": "capture",
            "paused": False,
            "filename": capture_path.name,
            "speed": args.playback_speed,
            "session_db_id": featured_session_id,
            "track_name": featured_session.get("track_name") if featured_session else None,
        })

    settings["demo_mode"] = True
    captures["demo_mode"] = True

    _write_json(out_dir / "health.json", health)
    _write_json(out_dir / "status.json", status)
    _write_json(out_dir / "listener-settings.json", settings)
    _write_json(out_dir / "captures.json", captures)
    _write_json(out_dir / "pitwall-layouts.json", layouts)
    _write_json(out_dir / "seasons.json", seasons)
    _write_json(out_dir / "tracks.json", tracks)
    _write_json(out_dir / "sessions.json", sessions)
    _write_json(out_dir / "live" / "replay-captures.json", {"captures": []})
    _write_json(out_dir / "live" / "replay-laps.json", [])

    # Tracks & circuit outlines
    game_track_map: dict[str, int] = {}
    for tr in tracks:
        tid = int(tr["id"])
        detail = _fetch_json(app, f"/api/tracks/{tid}")
        outline = _fetch_json(app, f"/api/tracks/{tid}/outline")
        _write_json(out_dir / "tracks" / f"{tid}.json", detail)
        _write_json(out_dir / "tracks" / str(tid) / "outline.json", outline, compact_floats=True)
        if tr.get("game_track_id") is not None:
            game_track_map[str(tr["game_track_id"])] = tid
        if outline.get("game_track_id") is not None:
            game_track_map[str(outline["game_track_id"])] = tid
        if featured_track_id == tid:
            _write_json(out_dir / "live" / "track-outline.json", outline, compact_floats=True)

    _write_json(
        out_dir / "meta.json",
        {
            "featured_session_id": featured_session_id,
            "featured_track_id": featured_track_id,
            "broadcast_capture": capture_path.name,
            "game_track_id_to_id": game_track_map,
            "session_ids": [int(s["id"]) for s in sessions],
            "track_ids": [int(t["id"]) for t in tracks],
        },
    )

    # Sessions & analysis payloads
    db = SessionLocal()
    try:
        lap_meta_map: dict[str, Any] = {}
        exported_laps = 0
        boost_combos = (
            ("lap_time", "neutral"),
            ("lap_time", "push"),
            ("attack", "neutral"),
            ("attack", "push"),
        )

        for s in sessions:
            sid = int(s["id"])
            sdir = out_dir / "sessions" / str(sid)
            for ep, fname in (
                ("participants", "participants.json"),
                ("setups", "setups.json"),
                ("stints", "stints.json"),
                ("laps", "laps.json"),
                ("results", "results.json"),
                ("positions", "positions.json"),
                ("events", "events.json"),
                ("metrics", "metrics.json"),
                ("power-fuel", "power-fuel.json"),
                ("pace-analysis", "pace-analysis.json"),
                ("tyre-thermal", "tyre-thermal.json"),
                ("strategy/forecast", "strategy-forecast.json"),
            ):
                payload = _fetch_json(app, f"/api/sessions/{sid}/{ep}")
                _write_json(sdir / fname, payload)

            # Lightweight rival cumulative lap times + baseline rain/SC for client-side What-If simulator
            (_, _, _, _, _, rival_cum_by_lap, base_rain, base_sc) = _build_session_player_and_rivals(db, sid)
            _write_json(
                sdir / "strategy-context.json",
                {
                    "rival_cum_by_lap": {
                        str(ln): [int(r[0]) for r in rows]
                        for ln, rows in rival_cum_by_lap.items()
                    },
                    "base_rain": {str(ln): round(float(v), 1) for ln, v in base_rain.items()},
                    "base_sc": {str(ln): str(v) for ln, v in base_sc.items()},
                },
            )

            # Live Pit Wall stint summary pinned to this session
            pitwall = _fetch_json(app, "/api/live/pitwall", {"session_id": sid})
            _write_json(sdir / "live-pitwall.json", pitwall)

            # CSV export served directly via anchor link
            csv_bytes = _fetch_bytes(app, f"/api/sessions/{sid}/export", {"format": "csv"})
            _write_bytes(sdir / "export.csv", csv_bytes)

            # Boost optimizer: all 4 (mode, budget) combos + compact per-lap audit overrides
            laps_list = json.loads((sdir / "laps.json").read_text(encoding="utf-8"))
            player_audit_laps = [
                int(lp["id"])
                for lp in laps_list
                if lp.get("is_player") is not False and int(lp.get("frame_count") or 0) > 40
            ]
            lap_overrides: dict[str, Any] = {}
            for mode, budget in boost_combos:
                base_boost = _fetch_json(
                    app,
                    f"/api/sessions/{sid}/boost-analysis",
                    {"mode": mode, "budget": budget},
                )
                _write_json(
                    sdir / f"boost-{mode}-{budget}.json",
                    base_boost,
                    compact_floats=True,
                )
                if base_boost.get("available"):
                    for lid in player_audit_laps:
                        lap_boost = _fetch_json(
                            app,
                            f"/api/sessions/{sid}/boost-analysis",
                            {"mode": mode, "budget": budget, "lap_id": lid},
                        )
                        diff_keys = {
                            k: v for k, v in lap_boost.items() if base_boost.get(k) != v
                        }
                        if diff_keys:
                            lap_overrides[f"{mode}|{budget}|{lid}"] = diff_keys
            if lap_overrides:
                _write_json(sdir / "boost-lap-overrides.json", lap_overrides, compact_floats=True)

        # Export telemetry & car-state JSON for every player lap containing samples
        lap_rows = (
            db.query(Lap)
            .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
            .options(
                joinedload(Lap.participant).joinedload(SessionParticipant.driver),
                joinedload(Lap.participant)
                .joinedload(SessionParticipant.session)
                .joinedload(DBSession.track),
            )
            .filter(SessionParticipant.is_player == True)  # noqa: E712
            .order_by(Lap.id.asc())
            .all()
        )
        cs_lap_ids = {
            int(row[0])
            for row in db.query(CarStateSample.lap_id).distinct().all()
            if row[0] is not None
        }
        for lap in lap_rows:
            has_frames = int(lap.frame_count or 0) > 0
            has_cs = lap.id in cs_lap_ids
            if not has_frames and not has_cs:
                continue
            lap_meta_map[str(lap.id)] = _lap_compare_meta(lap)
            ldir = out_dir / "laps" / str(lap.id)
            telem = _fetch_json(app, f"/api/laps/{lap.id}/telemetry") if has_frames else []
            cs = _fetch_json(app, f"/api/laps/{lap.id}/car-state") if has_cs else []
            _write_json(ldir / "telemetry.json", telem, compact_floats=True)
            _write_json(ldir / "car-state.json", cs, compact_floats=True)
            exported_laps += 1

        _write_json(out_dir / "laps" / "meta.json", lap_meta_map)

        # Export compact looping live Pit Wall stream + synced strategy recommendations
        stream_bundle, stream_summary = _export_live_replay(
            capture_path,
            db,
            featured_session_id,
            featured_track_id,
            start_lap=args.start_lap,
            duration_sec=args.duration_sec,
            hz=args.hz,
            playback_speed=args.playback_speed,
            strategy_every=args.strategy_every,
        )
        stream_path = out_dir / "live" / "stream.json"
        stream_bytes = _write_json(stream_path, stream_bundle)
        stream_gz_bytes = len(gzip.compress(stream_path.read_bytes(), compresslevel=6))
    finally:
        db.close()

    # Size inventory & Cloudflare Pages 25 MB single-file check
    all_files = sorted(p for p in out_dir.rglob("*") if p.is_file())
    total_bytes = sum(p.stat().st_size for p in all_files)
    largest = max(all_files, key=lambda p: p.stat().st_size)
    largest_bytes = largest.stat().st_size

    print(f"Static demo bundle exported -> {out_dir}")
    print(f"  Sessions: {len(sessions)} | Tracks: {len(tracks)} | Player laps: {exported_laps} | Files: {len(all_files)}")
    print(
        f"  Live replay: {capture_path.name} ({stream_summary['frame_count']} frames @ {args.hz:g} Hz, "
        f"{stream_summary['duration_sec']}s, laps {stream_summary['laps_covered']}, "
        f"start P{stream_summary['start_position']} @ {stream_summary['start_speed_kph']} kph)"
    )
    print(
        f"  Live strategy: {stream_summary['strategy_snapshots']} synced calls -> {stream_summary['strategy_calls']}"
    )
    print(
        f"  live/stream.json: {stream_bytes / 1_048_576:.2f} MB raw / {stream_gz_bytes / 1_048_576:.2f} MB gzip"
    )
    print(f"  Total demo-data:  {total_bytes / 1_048_576:.2f} MB raw")
    print(f"  Largest file:     {largest.relative_to(out_dir)} ({largest_bytes / 1_048_576:.2f} MB)")
    if largest_bytes >= CLOUDFLARE_FILE_LIMIT_BYTES:
        raise SystemExit(
            f"ERROR: {largest} exceeds Cloudflare Pages 25 MB per-file limit!"
        )


if __name__ == "__main__":
    main()
