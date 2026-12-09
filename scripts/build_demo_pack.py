"""Build a clean, self-contained demo_bundle/ directory from curated .f1udp.gz captures.

Re-ingests each session listed in demo_manifest.json using the latest Alembic schema
(including Phase 1 high-res 20 Hz MGU-K kW, manual Boost mode, pit windows, and F1 26
Active Aero zones), copies selected raw captures for Dockerfile.demo's in-memory broadcast,
and checkpoints SQLite WAL so demo_bundle/f1_telemetry_v3.db is a single portable file.

Usage:
    python scripts/build_demo_pack.py
    python scripts/build_demo_pack.py --broadcast-only   # smallest image (~42 MB total)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from backend.app.reingest import reingest_capture_file  # noqa: E402


def build_demo_pack(
    manifest_path: str,
    captures_src_dir: str,
    out_dir: str,
    broadcast_only: bool = False,
    skip_evicted: bool = False,
) -> dict:
    with open(manifest_path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)

    broadcast_file = os.path.basename(manifest.get("broadcast_capture") or "")
    sessions = manifest.get("sessions") or []
    if not sessions:
        raise ValueError("Manifest contains no sessions")

    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    out_caps = os.path.join(out_dir, "captures")
    os.makedirs(out_caps, exist_ok=True)

    db_path = os.path.join(out_dir, "f1_telemetry_v3.db")
    db_url = f"sqlite:///{db_path}"

    summaries = []
    copied_captures: list[str] = []
    skipped_evicted: list[str] = []
    for entry in sessions:
        label = entry.get("label") or "Session"
        files = entry.get("files") or []
        include_raw = bool(entry.get("include_raw_capture", False))
        for fname in files:
            safe = os.path.basename(fname)
            src = os.path.join(captures_src_dir, safe)
            if not os.path.isfile(src):
                raise FileNotFoundError(f"Missing manifest capture: {src}")
            st = os.stat(src)
            if st.st_size > 0 and getattr(st, "st_blocks", 1) == 0:
                hint = f"iCloud-evicted placeholder (0 local blocks): {src}. Run: brctl download {src}"
                if skip_evicted:
                    print(f"⚠️ Skipping [{label}] — {hint}")
                    skipped_evicted.append(safe)
                    continue
                raise RuntimeError(hint)
            print(f"🔄 Re-ingesting [{label}] {safe} ...")
            res = reingest_capture_file(src, db_url=db_url)
            summaries.append({"label": label, "file": safe, **res})
            should_copy = (safe == broadcast_file) or (include_raw and not broadcast_only)
            if should_copy:
                dst = os.path.join(out_caps, safe)
                shutil.copy2(src, dst)
                copied_captures.append(safe)

    # Checkpoint WAL and switch to DELETE mode + VACUUM for a compact single-file baked DB
    conn = sqlite3.connect(db_path)
    try:
        # Ensure sessions not copied as raw captures don't advertise missing files
        copied_set = set(copied_captures)
        for sid, rpath in conn.execute("SELECT id, raw_capture_path FROM sessions").fetchall():
            if rpath:
                bn = os.path.basename(rpath)
                conn.execute(
                    "UPDATE sessions SET raw_capture_path = ? WHERE id = ?",
                    (bn if bn in copied_set else None, sid),
                )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("VACUUM")
        counts = {
            "sessions": conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
            "laps": conn.execute("SELECT COUNT(*) FROM laps").fetchone()[0],
            "telemetry_frames": conn.execute("SELECT COUNT(*) FROM telemetry_frames").fetchone()[0],
            "frames_with_mguk": conn.execute(
                "SELECT COUNT(*) FROM telemetry_frames WHERE engine_power_mguk_kw IS NOT NULL"
            ).fetchone()[0],
            "frames_boost_mode3": conn.execute(
                "SELECT COUNT(*) FROM telemetry_frames WHERE ers_deploy_mode = 3"
            ).fetchone()[0],
        }
    finally:
        conn.close()

    for sidecar in (db_path + "-wal", db_path + "-shm"):
        if os.path.exists(sidecar):
            os.remove(sidecar)

    db_mb = round(os.path.getsize(db_path) / (1024 * 1024), 2)
    caps_mb = round(
        sum(os.path.getsize(os.path.join(out_caps, f)) for f in copied_captures) / (1024 * 1024),
        2,
    )
    meta = {
        "broadcast_capture": broadcast_file,
        "broadcast_speed": manifest.get("broadcast_speed", 1.5),
        "db_mb": db_mb,
        "captures_mb": caps_mb,
        "total_mb": round(db_mb + caps_mb, 2),
        "copied_captures": copied_captures,
        "skipped_evicted": skipped_evicted,
        "counts": counts,
    }
    with open(os.path.join(out_dir, "demo_info.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)

    print(
        f"\n✅ Demo pack ready in {out_dir}\n"
        f"   SQLite:   {db_mb} MB ({counts['sessions']} sessions, {counts['laps']} laps, "
        f"{counts['telemetry_frames']} frames, {counts['frames_with_mguk']} w/ MGU-K kW, "
        f"{counts['frames_boost_mode3']} Boost mode-3 frames)\n"
        f"   Captures: {caps_mb} MB ({len(copied_captures)} file(s): {', '.join(copied_captures)})\n"
        f"   Total:    {meta['total_mb']} MB"
    )
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Build curated demo_bundle/ for Dockerfile.demo")
    parser.add_argument(
        "--manifest",
        default=os.path.join(REPO_ROOT, "demo_manifest.json"),
        help="Path to JSON demo manifest",
    )
    parser.add_argument(
        "--captures-dir",
        default=os.path.join(REPO_ROOT, "captures"),
        help="Source directory containing raw .f1udp.gz files",
    )
    parser.add_argument(
        "--out-dir",
        default=os.path.join(REPO_ROOT, "demo_bundle"),
        help="Output bundle directory (gitignored)",
    )
    parser.add_argument(
        "--broadcast-only",
        action="store_true",
        help="Only copy the primary broadcast .f1udp.gz (keeps all manifest sessions in SQLite)",
    )
    parser.add_argument(
        "--skip-evicted",
        action="store_true",
        help="Skip cloud-evicted (0-block) macOS iCloud placeholders instead of failing",
    )
    args = parser.parse_args()
    build_demo_pack(
        manifest_path=args.manifest,
        captures_src_dir=args.captures_dir,
        out_dir=args.out_dir,
        broadcast_only=args.broadcast_only,
        skip_evicted=args.skip_evicted,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
