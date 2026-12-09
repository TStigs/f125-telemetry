"""Deterministic post-session race analysis engines:

1. Hybrid Boost Optimizer (F1 26 MGU-K / manual Boost mode 3 / Active Aero / Overtake Mode,
   with F1 25 fallback):
   - Auto-segmented full-throttle acceleration zones & braking/harvest zones
   - Physics-based longitudinal time-gain sensitivity (ms saved per 100 kJ) accounting for
     carry distance to braking point, speed-dependent drag, Active Aero straight mode,
     traction-limited corner exit, and high-speed MGU-K taper / super-clipping
   - Empirical boosted vs. unboosted lap audit across the player's actual laps
   - Wasted-boost hotspot audit (braking/lift, heavy cornering, late pre-braking)
   - Energy-neutral & push-lap 1-lap boost allocation + 2D track-map colored bins

2. Fuel-Corrected Race Pace vs. Rivals:
   - Clean air vs. dirty air (<1.5s behind) tagging, pit/lap-1/SC outlier filtering
   - True fuel-corrected pace delta vs. field & closest rivals

3. Tyre Thermal & Wear-Balance Analyzer:
   - 4-corner surface vs. carcass temperature curves, optimal window bands, overheating spikes
   - Front/rear and left/right wear bias, limiting corner, 2D corner-stress outline
"""

from __future__ import annotations

import json
import math
import statistics
from typing import Any, Optional

from sqlalchemy.orm import Session as DBSession, joinedload

from .listener import TRACK_PIT_LOSS_SECONDS
from .metrics import is_race_session_type
from .models import (
    CarStateSample,
    Lap,
    PitStop,
    RaceEvent,
    Session as TelemetrySession,
    SessionParticipant,
    SessionResult,
    TelemetryFrame,
)
from .strategy import (
    DEFAULT_FUEL_BURN_KG_PER_LAP,
    DEFAULT_FUEL_EFFECT_S_PER_KG,
    normalize_compound,
)

BIN_STEP_M = 10.0

# F1 25 / F1 26 compound optimal carcass (inner) temperature bands (°C)
COMPOUND_TEMP_WINDOWS_C: dict[str, tuple[float, float, float]] = {
    # (opt_low, opt_high, overheat)
    "Soft": (84.0, 102.0, 108.0),
    "Medium": (88.0, 105.0, 112.0),
    "Hard": (90.0, 108.0, 115.0),
    "Inter": (68.0, 86.0, 94.0),
    "Wet": (58.0, 76.0, 85.0),
}


def _trim_wraparound_rows(rows: list[Any]) -> list[Any]:
    if len(rows) < 2:
        return rows
    out = []
    max_d = -1e9
    for r in rows:
        d = float(r.distance_m or 0.0)
        if max_d > 1000.0 and d < max_d - 1000.0:
            break
        if d > max_d:
            max_d = d
        out.append(r)
    return out


def _is_in_aero_zone(frac: float, zones: list[dict[str, Any]]) -> bool:
    for z in zones:
        sf = float(z.get("start_frac", 0.0))
        ef = float(z.get("end_frac", 0.0))
        if sf <= ef:
            if sf <= frac <= ef:
                return True
        else:
            # Wrap-around across Start/Finish (e.g. Silverstone Hamilton Straight 0.995 -> 0.042)
            if frac >= sf or frac <= ef:
                return True
    return False


def _sector_label(mid_m: float, s1_end: float, s2_end: float) -> str:
    if mid_m < s1_end:
        return "S1"
    if mid_m < s2_end:
        return "S2"
    return "S3"


def _merge_contiguous_bins(mask: list[bool], max_gap_bins: int, min_len_bins: int) -> list[tuple[int, int]]:
    """Return inclusive (start_bin, end_bin) spans bridging gaps <= max_gap_bins."""
    n = len(mask)
    if n == 0:
        return []
    bridged = list(mask)
    i = 0
    while i < n:
        if not bridged[i]:
            j = i
            while j < n and not bridged[j]:
                j += 1
            if i > 0 and j < n and (j - i) <= max_gap_bins:
                for k in range(i, j):
                    bridged[k] = True
            i = j
        else:
            i += 1

    spans: list[tuple[int, int]] = []
    start: Optional[int] = None
    for idx, val in enumerate(bridged):
        if val and start is None:
            start = idx
        elif not val and start is not None:
            if (idx - start) >= min_len_bins:
                spans.append((start, idx - 1))
            start = None
    if start is not None and (n - start) >= min_len_bins:
        spans.append((start, n - 1))
    return spans


def _nearest_cs_mode(cs_dists: list[float], cs_modes: list[int], dist_m: float) -> Optional[int]:
    if not cs_dists:
        return None
    # Binary search
    lo, hi = 0, len(cs_dists) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if cs_dists[mid] < dist_m:
            lo = mid + 1
        else:
            hi = mid
    best = lo
    if lo > 0 and abs(cs_dists[lo - 1] - dist_m) < abs(cs_dists[lo] - dist_m):
        best = lo - 1
    if abs(cs_dists[best] - dist_m) <= 180.0:
        return cs_modes[best]
    return None


def compute_session_boost_analysis(
    db: DBSession,
    session_id: int,
    *,
    mode: str = "lap_time",
    budget: str = "neutral",
    lap_id: Optional[int] = None,
) -> dict[str, Any]:
    """Hybrid physics + empirical Boost / ERS deployment optimizer for a recorded session."""
    mode_norm = "attack" if str(mode).lower() == "attack" else "lap_time"
    budget_norm = "push" if str(budget).lower() == "push" else "neutral"

    sess = (
        db.query(TelemetrySession)
        .options(joinedload(TelemetrySession.track))
        .filter_by(id=session_id)
        .first()
    )
    if not sess:
        raise ValueError(f"Session {session_id} not found")

    track_name = sess.track.name if sess.track else "Unknown Track"
    is_2026 = bool(
        (sess.packet_format and int(sess.packet_format) >= 2026)
        or (sess.game_year and "26" in str(sess.game_year))
    )
    mode3_label = "Boost" if is_2026 else "Overtake"

    player = (
        db.query(SessionParticipant)
        .filter_by(session_id=session_id, is_player=True)
        .first()
    )
    if not player:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "is_2026_regulations": is_2026,
            "mode_3_label": mode3_label,
            "available": False,
            "reason": "No player telemetry participant recorded in this session.",
        }

    is_race = is_race_session_type(sess.session_type)
    all_player_laps = (
        db.query(Lap)
        .filter_by(session_participant_id=player.id)
        .order_by(Lap.lap_num.asc())
        .all()
    )
    laps_with_frames = [l for l in all_player_laps if (l.frame_count or 0) >= 80]
    if not laps_with_frames:
        # Check directly in case frame_count wasn't cached
        laps_with_frames = all_player_laps

    clean_laps = [
        l for l in laps_with_frames
        if l.lap_status == "completed"
        and l.lap_time_ms
        and l.lap_time_ms > 15000
        and not l.is_pit_in_lap
        and not l.is_pit_out_lap
        and (not is_race or l.lap_num > 1)
    ]
    if len(clean_laps) >= 3:
        med_t = statistics.median(l.lap_time_ms for l in clean_laps if l.lap_time_ms)
        trimmed_clean = [l for l in clean_laps if l.lap_time_ms and l.lap_time_ms <= med_t * 1.07]
        if trimmed_clean:
            clean_laps = trimmed_clean
    if not clean_laps:
        clean_laps = [l for l in laps_with_frames if not l.is_pit_in_lap and not l.is_pit_out_lap] or laps_with_frames

    lap_ids = [l.id for l in clean_laps]
    if lap_id is not None and lap_id not in lap_ids:
        target = next((l for l in all_player_laps if l.id == lap_id), None)
        if target:
            lap_ids.append(target.id)

    if not lap_ids:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "is_2026_regulations": is_2026,
            "mode_3_label": mode3_label,
            "available": False,
            "reason": "No completed flying laps with telemetry frames available.",
        }

    frames_raw = (
        db.query(TelemetryFrame)
        .filter(TelemetryFrame.lap_id.in_(lap_ids))
        .order_by(TelemetryFrame.lap_id.asc(), TelemetryFrame.sample_index.asc())
        .all()
    )
    if len(frames_raw) < 60:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "is_2026_regulations": is_2026,
            "mode_3_label": mode3_label,
            "available": False,
            "reason": "Need more high-frequency telemetry frames to map acceleration & boost zones.",
        }

    frames_by_lap: dict[int, list[TelemetryFrame]] = {lid: [] for lid in lap_ids}
    for f in frames_raw:
        frames_by_lap[f.lap_id].append(f)

    # Clean each lap's frames (strip out-lap negative distance & post-finish wraparound)
    clean_frames_by_lap: dict[int, list[TelemetryFrame]] = {}
    max_dist_seen = 0.0
    has_highres_mode = False
    has_mguk_kw = False
    for lid, flist in frames_by_lap.items():
        tr = _trim_wraparound_rows(flist)
        pos = [f for f in tr if (f.distance_m or 0.0) >= 0.0]
        use = pos if len(pos) >= 40 else tr
        if not use:
            continue
        clean_frames_by_lap[lid] = use
        for f in use:
            d = float(f.distance_m or 0.0)
            if d > max_dist_seen:
                max_dist_seen = d
            if f.ers_deploy_mode is not None:
                has_highres_mode = True
            if f.engine_power_mguk_kw is not None:
                has_mguk_kw = True

    track_len_m = float(sess.track_length_m or (sess.track.length_m if sess.track else None) or max_dist_seen or 5000.0)
    if max_dist_seen > track_len_m * 0.9 and max_dist_seen < track_len_m * 1.15:
        track_len_m = max(track_len_m, max_dist_seen)
    n_bins = max(50, int(math.ceil(track_len_m / BIN_STEP_M)))

    # Load 1 Hz car_state_samples for harvest averages & fallback ers_deploy_mode
    cs_raw = (
        db.query(CarStateSample)
        .filter(CarStateSample.lap_id.in_(lap_ids))
        .order_by(CarStateSample.lap_id.asc(), CarStateSample.sample_index.asc())
        .all()
    )
    cs_by_lap: dict[int, tuple[list[float], list[int]]] = {}
    harvest_per_lap: list[float] = []
    deploy_per_lap: list[float] = []
    cs_grouped: dict[int, list[CarStateSample]] = {}
    for cs in cs_raw:
        cs_grouped.setdefault(cs.lap_id, []).append(cs)
    for lid, clist in cs_grouped.items():
        cl_pos = [c for c in _trim_wraparound_rows(clist) if (c.distance_m or 0.0) >= 0.0]
        dists = [float(c.distance_m or 0.0) for c in cl_pos if c.ers_deploy_mode is not None]
        modes = [int(c.ers_deploy_mode) for c in cl_pos if c.ers_deploy_mode is not None]
        # Sort by distance for binary search
        pairs = sorted(zip(dists, modes), key=lambda p: p[0])
        cs_by_lap[lid] = ([p[0] for p in pairs], [p[1] for p in pairs])
        # Sanitize first-2-sample start-of-lap carryover
        tail = cl_pos[2:] if len(cl_pos) > 4 else cl_pos
        h_vals = [float(c.ers_harvested_mguk_kj) for c in tail if c.ers_harvested_mguk_kj is not None and c.ers_harvested_mguk_kj > 0]
        d_vals = [float(c.ers_deployed_kj) for c in tail if c.ers_deployed_kj is not None and c.ers_deployed_kj > 0]
        if h_vals:
            harvest_per_lap.append(max(h_vals))
        if d_vals:
            deploy_per_lap.append(max(d_vals))

    # Parse Active Aero zones from Session if captured
    aero_full_zones: list[dict[str, Any]] = []
    aero_partial_zones: list[dict[str, Any]] = []
    if sess.active_aero_zones_json:
        try:
            parsed_aero = json.loads(sess.active_aero_zones_json)
            aero_full_zones = parsed_aero.get("full") or []
            aero_partial_zones = parsed_aero.get("partial") or []
        except (ValueError, TypeError):
            pass

    # Sector split boundaries
    s1_end = float((sess.track.sector_1_end_m if sess.track else None) or track_len_m / 3.0)
    s2_end = float((sess.track.sector_2_end_m if sess.track else None) or (2.0 * track_len_m / 3.0))

    # Populate 10m distance bins across clean flying laps
    b_speed: list[list[float]] = [[] for _ in range(n_bins)]
    b_thr: list[list[float]] = [[] for _ in range(n_bins)]
    b_brk: list[list[float]] = [[] for _ in range(n_bins)]
    b_str: list[list[float]] = [[] for _ in range(n_bins)]
    b_gear: list[list[float]] = [[] for _ in range(n_bins)]
    b_glat: list[list[float]] = [[] for _ in range(n_bins)]
    b_glon: list[list[float]] = [[] for _ in range(n_bins)]
    b_wx: list[list[float]] = [[] for _ in range(n_bins)]
    b_wz: list[list[float]] = [[] for _ in range(n_bins)]
    b_aero_hit = [0] * n_bins
    b_aero_tot = [0] * n_bins
    b_boost_hit = [0] * n_bins
    b_boost_tot = [0] * n_bins
    b_ovtk_hit = [0] * n_bins
    b_mguk: list[list[float]] = [[] for _ in range(n_bins)]
    b_ice: list[list[float]] = [[] for _ in range(n_bins)]

    clean_id_set = {l.id for l in clean_laps}
    # Use a single cleanest reference lap for smooth world_x/world_z track outline coordinates
    ref_lap = min(
        (l for l in clean_laps if l.id in clean_frames_by_lap),
        key=lambda l: l.lap_time_ms or 9999999,
        default=None,
    )
    if ref_lap is None:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "is_2026_regulations": is_2026,
            "mode_3_label": mode3_label,
            "available": False,
            "reason": "No valid telemetry frames found in player laps.",
        }

    # Resolve frame deploy mode consistently (20Hz native or 1Hz fallback)
    def _frame_mode(f: TelemetryFrame, cs_pair: tuple[list[float], list[int]]) -> Optional[int]:
        if f.ers_deploy_mode is not None:
            return int(f.ers_deploy_mode)
        return _nearest_cs_mode(cs_pair[0], cs_pair[1], float(f.distance_m or 0.0))

    audit_lap_ids = [lap_id] if (lap_id is not None and lap_id in clean_frames_by_lap) else list(clean_id_set)

    for lid in clean_id_set:
        flist = clean_frames_by_lap.get(lid)
        if not flist:
            continue
        cs_pair = cs_by_lap.get(lid, ([], []))
        for f in flist:
            d = float(f.distance_m or 0.0)
            bi = int(d // BIN_STEP_M)
            if bi < 0 or bi >= n_bins:
                continue
            if f.speed_kph is not None:
                b_speed[bi].append(float(f.speed_kph))
            if f.throttle is not None:
                b_thr[bi].append(float(f.throttle))
            if f.brake is not None:
                b_brk[bi].append(float(f.brake))
            if f.steer is not None:
                b_str[bi].append(abs(float(f.steer)))
            if f.gear is not None:
                b_gear[bi].append(float(f.gear))
            if f.g_force_lat is not None:
                b_glat[bi].append(abs(float(f.g_force_lat)))
            if f.g_force_lon is not None:
                b_glon[bi].append(float(f.g_force_lon))
            if lid == ref_lap.id and f.world_x_m is not None and f.world_z_m is not None:
                b_wx[bi].append(float(f.world_x_m))
                b_wz[bi].append(float(f.world_z_m))
            b_aero_tot[bi] += 1
            if (is_2026 and f.active_aero_mode == 1) or (not is_2026 and bool(f.drs_active)):
                b_aero_hit[bi] += 1
            if bool(f.overtake_active):
                b_ovtk_hit[bi] += 1
            fm = _frame_mode(f, cs_pair)
            if fm is not None:
                b_boost_tot[bi] += 1
                if fm == 3:
                    b_boost_hit[bi] += 1
            if f.engine_power_mguk_kw is not None:
                b_mguk[bi].append(float(f.engine_power_mguk_kw))
            if f.engine_power_ice_kw is not None:
                b_ice[bi].append(float(f.engine_power_ice_kw))

    # Collapse per-bin medians & forward-fill sparse single empty bins
    med_speed = [statistics.median(v) if v else None for v in b_speed]
    med_thr = [statistics.median(v) if v else None for v in b_thr]
    med_brk = [statistics.median(v) if v else None for v in b_brk]
    med_str = [statistics.median(v) if v else 0.0 for v in b_str]
    med_gear = [statistics.median(v) if v else 4.0 for v in b_gear]
    med_glat = [statistics.median(v) if v else 0.0 for v in b_glat]
    med_glon = [statistics.median(v) if v else 0.0 for v in b_glon]
    med_mguk = [statistics.median(v) if v else None for v in b_mguk]
    ref_x = [sum(v) / len(v) if v else None for v in b_wx]
    ref_z = [sum(v) / len(v) if v else None for v in b_wz]

    def _fill_series(arr: list[Optional[float]], default: float) -> list[float]:
        last = next((x for x in arr if x is not None), default)
        res = []
        for x in arr:
            if x is not None:
                last = x
            res.append(last)
        return res

    spd = _fill_series(med_speed, 180.0)
    thr = _fill_series(med_thr, 0.5)
    brk = _fill_series(med_brk, 0.0)
    aero_frac = [
        (b_aero_hit[i] / b_aero_tot[i]) if b_aero_tot[i] > 0 else 0.0
        for i in range(n_bins)
    ]
    boost_frac = [
        (b_boost_hit[i] / b_boost_tot[i]) if b_boost_tot[i] > 0 else 0.0
        for i in range(n_bins)
    ]
    ovtk_frac = [
        (b_ovtk_hit[i] / b_aero_tot[i]) if b_aero_tot[i] > 0 else 0.0
        for i in range(n_bins)
    ]

    # 1. Detect Braking / Harvest zones
    brake_mask = [brk[i] >= 0.12 or med_glon[i] <= -1.15 for i in range(n_bins)]
    brake_spans = _merge_contiguous_bins(brake_mask, max_gap_bins=2, min_len_bins=3)
    car_mass_kg = 798.0 if is_2026 else 800.0
    harvest_zones: list[dict[str, Any]] = []
    for h_idx, (sb, eb) in enumerate(brake_spans, start=1):
        v_in_ms = max(spd[max(0, sb - 1)], spd[sb]) / 3.6
        v_out_ms = min(spd[sb : min(n_bins, eb + 2)]) / 3.6
        dk_kj = max(0.0, 0.5 * car_mass_kg * (v_in_ms ** 2 - v_out_ms ** 2) / 1000.0)
        # Realistic MGU-K electrical recovery share (~28% in F1 26 high-regen regs, ~18% F1 25)
        est_harvest_kj = round(min(1100.0, dk_kj * (0.28 if is_2026 else 0.18)), 1)
        mid_m = ((sb + eb) * 0.5) * BIN_STEP_M
        harvest_zones.append({
            "zone_id": f"H{h_idx}",
            "sector": _sector_label(mid_m, s1_end, s2_end),
            "start_m": round(sb * BIN_STEP_M, 0),
            "end_m": round((eb + 1) * BIN_STEP_M, 0),
            "length_m": round((eb - sb + 1) * BIN_STEP_M, 0),
            "entry_speed_kph": round(v_in_ms * 3.6, 1),
            "min_speed_kph": round(v_out_ms * 3.6, 1),
            "speed_drop_kph": round((v_in_ms - v_out_ms) * 3.6, 1),
            "peak_decel_g": round(abs(min(med_glon[sb : eb + 1])), 2),
            "est_harvest_kj": est_harvest_kj,
        })

    # Count race overtake events to gauge overtaking intensity for Attack mode
    total_race_overtakes = (
        db.query(RaceEvent)
        .filter_by(session_id=session_id, event_code="OVERTAKE")
        .count()
    )

    # 2. Detect Full-Throttle Acceleration / Boost candidate zones (>= 180m)
    accel_mask = [thr[i] >= 0.90 and brk[i] < 0.05 for i in range(n_bins)]
    accel_spans = _merge_contiguous_bins(accel_mask, max_gap_bins=2, min_len_bins=18)

    # Precompute MGU-K clipping mask (flat out >= 265 kph but MGU-K < 65 kW)
    clip_mask = [
        bool(
            has_mguk_kw
            and med_mguk[i] is not None
            and thr[i] >= 0.95
            and spd[i] >= 265.0
            and med_mguk[i] < 65.0
        )
        for i in range(n_bins)
    ]

    # Physics sensitivity per 10m bin: ms saved per 100 kJ deployed at bin i and carried to zone braking end
    bin_sensitivity = [0.0] * n_bins
    candidate_zones: list[dict[str, Any]] = []

    for z_idx, (sb, eb) in enumerate(accel_spans, start=1):
        z_start_m = sb * BIN_STEP_M
        z_end_m = (eb + 1) * BIN_STEP_M
        z_len_m = z_end_m - z_start_m

        # Wrap-around carry bonus when final straight continues straight across S/F into bin 0..k
        extra_carry_m = 0.0
        if eb >= n_bins - 3 and accel_mask[0]:
            k = 0
            while k < min(80, n_bins) and accel_mask[k]:
                k += 1
            extra_carry_m = k * BIN_STEP_M

        # Find heavy braking zone immediately following this straight (within 80m)
        next_brake = next(
            (h for h in harvest_zones if 0 <= (h["start_m"] - z_end_m) % track_len_m <= 90.0),
            None,
        )
        exit_brake_drop_kph = float(next_brake["speed_drop_kph"]) if next_brake else 0.0

        # Check Active Aero / DRS overlap
        aero_bins = 0
        for bi in range(sb, eb + 1):
            frac = ((bi + 0.5) * BIN_STEP_M) / max(1.0, track_len_m)
            in_declared = _is_in_aero_zone(frac, aero_full_zones) or _is_in_aero_zone(frac, aero_partial_zones)
            if in_declared or aero_frac[bi] >= 0.35:
                aero_bins += 1
        aero_overlap_pct = round((aero_bins / max(1, eb - sb + 1)) * 100.0, 1)
        has_active_aero = aero_overlap_pct >= 25.0

        # Trim traction-limited corner exit & wasteful late pre-braking (<130m)
        dep_sb = sb
        while dep_sb < eb - 4 and (med_gear[dep_sb] < 2.8 or (med_glat[dep_sb] > 1.9 and med_str[dep_sb] > 0.2)):
            dep_sb += 1
        tail_trim_bins = 0 if extra_carry_m >= 150.0 else min(13, max(4, (eb - dep_sb) // 5))
        dep_eb = max(dep_sb + 4, eb - tail_trim_bins)

        # Compute physics time-gain sensitivity (ms per 100 kJ) for each bin in this zone
        de_joules = 100_000.0  # 100 kJ impulse
        zone_sens_vals: list[float] = []
        for bi in range(sb, eb + 1):
            v_i = max(22.0, spd[bi] / 3.6)  # m/s
            frac = ((bi + 0.5) * BIN_STEP_M) / max(1.0, track_len_m)
            in_aero = _is_in_aero_zone(frac, aero_full_zones) or aero_frac[bi] >= 0.35

            # Full linearized F1 perturbation decay: aero drag (2*c_d/m) + constant-power tractive decay (P / (m*v^3))
            c_d_eff = 0.56 if in_aero else 0.78
            p_tot_w = 680_000.0 if is_2026 else 720_000.0
            k_drag_base = (2.0 * c_d_eff) / car_mass_kg
            # Traction efficiency gate in low speed / high cornering G
            traction_eff = 0.40 if med_gear[bi] < 2.5 else (0.72 if med_glat[bi] > 2.0 else 1.0)
            # 2026 MGU-K high-speed deployment taper above 290 kph (partially offset when Overtake active)
            taper_eff = 1.0
            if is_2026 and spd[bi] > 290.0:
                ov_relief = 0.55 * ovtk_frac[bi]
                taper_eff = max(0.32, 1.0 - ((spd[bi] - 290.0) / 85.0) * (1.0 - ov_relief))

            dv = (de_joules / (car_mass_kg * v_i)) * traction_eff * taper_eff
            dt_sec = 0.0
            for bj in range(bi, eb + 1):
                vj = max(25.0, spd[bj] / 3.6)
                k_step = k_drag_base + p_tot_w / (car_mass_kg * (vj ** 3))
                if bj > bi:
                    dv *= math.exp(-k_step * BIN_STEP_M)
                dt_sec += (dv * BIN_STEP_M) / (vj * vj)
            if extra_carry_m > 0:
                rem_steps = min(n_bins, int(extra_carry_m // BIN_STEP_M))
                for rk in range(rem_steps):
                    vj = max(25.0, spd[rk] / 3.6)
                    k_step = k_drag_base + p_tot_w / (car_mass_kg * (vj ** 3))
                    dv *= math.exp(-k_step * BIN_STEP_M)
                    dt_sec += (dv * BIN_STEP_M) / (vj * vj)

            # Active aero multiplier reflects lower marginal drag loss on straight-mode acceleration
            sens_ms = round(dt_sec * 1000.0 * (1.08 if in_aero else 1.0), 1)
            bin_sensitivity[bi] = sens_ms
            if dep_sb <= bi <= dep_eb:
                zone_sens_vals.append(sens_ms)

        avg_sens = sum(zone_sens_vals) / len(zone_sens_vals) if zone_sens_vals else 0.0
        peak_sens = max(zone_sens_vals) if zone_sens_vals else 0.0

        # Estimate zone traversal time & clipping count
        dep_time_s = sum(BIN_STEP_M / max(22.0, spd[bi] / 3.6) for bi in range(dep_sb, dep_eb + 1))
        clip_bins = sum(1 for bi in range(sb, eb + 1) if clip_mask[bi])
        clip_len_m = clip_bins * BIN_STEP_M

        # Compute Attack/Defend composite score (straight length + heavy braking overtaking zone + Active Aero)
        overtake_bonus = 1.0
        if exit_brake_drop_kph >= 120.0:
            overtake_bonus += 0.35
        elif exit_brake_drop_kph >= 75.0:
            overtake_bonus += 0.18
        if has_active_aero:
            overtake_bonus += 0.15
        if (z_len_m + extra_carry_m) >= 650.0:
            overtake_bonus += 0.22
        attack_score = round(avg_sens * overtake_bonus, 1)

        # Empirical lap-vs-lap boost audit across clean laps
        boosted_times: list[float] = []
        base_times: list[float] = []
        boosted_top_v: list[float] = []
        base_top_v: list[float] = []
        lap_boost_pcts: list[float] = []
        for lid in clean_id_set:
            flist = clean_frames_by_lap.get(lid)
            if not flist:
                continue
            cs_pair = cs_by_lap.get(lid, ([], []))
            z_frames = [f for f in flist if z_start_m <= float(f.distance_m or 0.0) <= z_end_m]
            if len(z_frames) < 6:
                continue
            t0 = z_frames[0].lap_time_ms or z_frames[0].session_time_ms
            t1 = z_frames[-1].lap_time_ms or z_frames[-1].session_time_ms
            d0 = float(z_frames[0].distance_m or 0.0)
            d1 = float(z_frames[-1].distance_m or 0.0)
            if t0 is None or t1 is None or t1 <= t0 or (d1 - d0) < z_len_m * 0.72:
                continue
            # Scale segment time proportionally to exact zone length so entry/exit frame jitter cancels
            seg_ms = (float(t1 - t0) / (d1 - d0)) * z_len_m
            top_v = max(float(f.speed_kph or 0.0) for f in z_frames)
            modes_in = [_frame_mode(f, cs_pair) for f in z_frames]
            valid_m = [m for m in modes_in if m is not None]
            if not valid_m:
                continue
            bp = sum(1 for m in valid_m if m == 3) / len(valid_m)
            lap_boost_pcts.append(bp * 100.0)
            if bp >= 0.25:
                boosted_times.append(seg_ms)
                boosted_top_v.append(top_v)
            elif bp <= 0.10:
                base_times.append(seg_ms)
                base_top_v.append(top_v)

        emp_delta_ms: Optional[int] = None
        emp_speed_gain: Optional[float] = None
        if boosted_times and base_times:
            emp_delta_ms = int(round(statistics.median(boosted_times) - statistics.median(base_times)))
            emp_speed_gain = round(statistics.median(boosted_top_v) - statistics.median(base_top_v), 1)

        mid_m = ((sb + eb) * 0.5) * BIN_STEP_M
        sec = _sector_label(mid_m, s1_end, s2_end)
        avg_mguk_vals = [med_mguk[bi] for bi in range(sb, eb + 1) if med_mguk[bi] is not None]
        avg_mguk_z = round(sum(avg_mguk_vals) / len(avg_mguk_vals), 1) if avg_mguk_vals else None
        is_primary_overtake = exit_brake_drop_kph >= 110.0 and (z_len_m + extra_carry_m) >= 520.0

        # Build concise why-explanation
        reasons = []
        eff_len = round(z_len_m + extra_carry_m, 0)
        reasons.append(f"{eff_len:.0f}m carry to braking")
        if has_active_aero:
            reasons.append("Active Aero low drag" if is_2026 else "DRS zone")
        if clip_len_m >= 80.0:
            reasons.append(f"{clip_len_m:.0f}m MGU-K clipping")
        if is_primary_overtake:
            reasons.append(f"Heavy passing zone (−{exit_brake_drop_kph:.0f} kph)")
        if extra_carry_m > 0:
            reasons.append("Carries across S/F line")

        candidate_zones.append({
            "zone_id": f"Z{z_idx}",
            "label": f"{sec} Straight ({int(round(z_start_m))}–{int(round(z_end_m))}m)",
            "sector": sec,
            "start_bin": sb,
            "end_bin": eb,
            "deploy_start_bin": dep_sb,
            "deploy_end_bin": dep_eb,
            "start_m": round(z_start_m, 0),
            "end_m": round(z_end_m, 0),
            "length_m": round(z_len_m, 0),
            "effective_carry_m": eff_len,
            "deploy_start_m": round(dep_sb * BIN_STEP_M, 0),
            "deploy_end_m": round((dep_eb + 1) * BIN_STEP_M, 0),
            "deploy_duration_s": round(dep_time_s, 2),
            "entry_speed_kph": round(spd[dep_sb], 1),
            "peak_speed_kph": round(max(spd[sb : eb + 1]), 1),
            "exit_brake_drop_kph": round(exit_brake_drop_kph, 1),
            "has_active_aero": has_active_aero,
            "active_aero_overlap_pct": aero_overlap_pct,
            "is_primary_overtake_zone": is_primary_overtake,
            "clipping_length_m": round(clip_len_m, 0),
            "avg_mguk_kw": avg_mguk_z,
            "actual_boost_usage_pct": round(sum(lap_boost_pcts) / len(lap_boost_pcts), 1) if lap_boost_pcts else 0.0,
            "physics_ms_per_100kj": round(avg_sens, 1),
            "peak_ms_per_100kj": round(peak_sens, 1),
            "attack_score": attack_score,
            "empirical_delta_ms": emp_delta_ms,
            "empirical_speed_gain_kph": emp_speed_gain,
            "empirical_boosted_laps": len(boosted_times),
            "empirical_base_laps": len(base_times),
            "reasons": reasons,
        })

    # Rank candidate zones by active mode
    sort_key = (lambda z: z["attack_score"]) if mode_norm == "attack" else (lambda z: z["physics_ms_per_100kj"])
    candidate_zones.sort(key=sort_key, reverse=True)

    # 3. Allocate 1-lap recommended manual Boost budget
    avg_harvest_kj = round(sum(harvest_per_lap) / len(harvest_per_lap), 1) if harvest_per_lap else (5200.0 if is_2026 else 1850.0)
    avg_deploy_kj = round(sum(deploy_per_lap) / len(deploy_per_lap), 1) if deploy_per_lap else (5600.0 if is_2026 else 2400.0)
    # Marginal manual Boost power delta over baseline auto deploy (~165 kW in F1 26, ~120 kW F1 25)
    marginal_boost_kw = 165.0 if is_2026 else 120.0
    if budget_norm == "push":
        budget_kj = 3400.0 if is_2026 else 2600.0
    else:
        # Energy-neutral manual boost reserve ~35% of avg lap harvest
        budget_kj = max(1100.0, min(2600.0, avg_harvest_kj * 0.36))

    remaining_kj = budget_kj
    total_est_gain_ms = 0.0
    primary_bins: set[int] = set()
    secondary_bins: set[int] = set()

    # Cap single-zone manual boost burst (~4.5s neutral / ~6.0s push) so allocation targets
    # the highest-ROI corner-exit windows across the top 3-4 straights rather than draining on one straight.
    max_burst_s = 6.0 if budget_norm == "push" else 4.2
    for rank_i, z in enumerate(candidate_zones, start=1):
        z["rank"] = rank_i
        max_zone_kj = min(z["deploy_duration_s"], max_burst_s) * marginal_boost_kw
        if remaining_kj >= 120.0 and z["physics_ms_per_100kj"] >= 4.0:
            alloc_kj = min(remaining_kj, max_zone_kj)
            alloc_s = alloc_kj / marginal_boost_kw
            gain_ms = (alloc_kj / 100.0) * z["physics_ms_per_100kj"]
            remaining_kj -= alloc_kj
            total_est_gain_ms += gain_ms
            priority = "PRIMARY" if rank_i <= 2 else "SECONDARY"
            z["priority"] = priority
            z["recommended_kj"] = round(alloc_kj, 0)
            z["recommended_seconds"] = round(alloc_s, 1)
            z["est_time_gain_ms"] = int(round(gain_ms))
            # Mark exact allocated deploy sub-window on track bins
            frac_of_win = min(1.0, alloc_s / max(0.25, z["deploy_duration_s"]))
            alloc_end_bin = z["deploy_start_bin"] + max(
                2, int(round((z["deploy_end_bin"] - z["deploy_start_bin"]) * frac_of_win))
            )
            z["recommended_end_m"] = round(min(z["deploy_end_m"], (alloc_end_bin + 1) * BIN_STEP_M), 0)
            target_set = primary_bins if priority == "PRIMARY" else secondary_bins
            for bi in range(z["deploy_start_bin"], min(n_bins, alloc_end_bin + 1)):
                target_set.add(bi)
        else:
            z["priority"] = "SAVE"
            z["recommended_kj"] = 0.0
            z["recommended_seconds"] = 0.0
            z["est_time_gain_ms"] = 0
            z["recommended_end_m"] = z["deploy_start_m"]

    # 4. Wasted-Boost Audit across audit_lap_ids
    pre_brake_bins: set[int] = set()
    for sb, _eb in brake_spans:
        for k in range(1, 13):  # 120m before braking starts
            bi = (sb - k) % n_bins
            if spd[bi] >= 255.0:
                pre_brake_bins.add(bi)

    waste_counts = {"braking_or_lift": 0, "traction_limited": 0, "pre_braking_late": 0}
    waste_sec = {"braking_or_lift": 0.0, "traction_limited": 0.0, "pre_braking_late": 0.0}
    total_boost_sec = 0.0
    waste_bin_hits = [0] * n_bins
    total_audit_laps = 0

    for lid in audit_lap_ids:
        flist = clean_frames_by_lap.get(lid)
        if not flist or len(flist) < 20:
            continue
        total_audit_laps += 1
        cs_pair = cs_by_lap.get(lid, ([], []))
        for idx_f, f in enumerate(flist):
            fm = _frame_mode(f, cs_pair)
            if fm != 3:
                continue
            dt_s = 0.05
            if idx_f > 0:
                t_cur = f.lap_time_ms or f.session_time_ms
                t_prv = flist[idx_f - 1].lap_time_ms or flist[idx_f - 1].session_time_ms
                if t_cur is not None and t_prv is not None and 5 <= (t_cur - t_prv) <= 500:
                    dt_s = (t_cur - t_prv) / 1000.0
            total_boost_sec += dt_s
            bi = min(n_bins - 1, max(0, int(float(f.distance_m or 0.0) // BIN_STEP_M)))
            f_brk = float(f.brake or 0.0)
            f_thr = float(f.throttle or 0.0)
            f_gear = int(f.gear or 0)
            f_glat = abs(float(f.g_force_lat or 0.0))
            f_str = abs(float(f.steer or 0.0))

            reason_k: Optional[str] = None
            if f_brk >= 0.10 or f_thr < 0.70:
                reason_k = "braking_or_lift"
            elif f_gear <= 2 or (f_glat > 2.2 and f_str > 0.22):
                reason_k = "traction_limited"
            elif bi in pre_brake_bins:
                reason_k = "pre_braking_late"
            if reason_k:
                waste_counts[reason_k] += 1
                waste_sec[reason_k] += dt_s
                waste_bin_hits[bi] += 1

    denom_laps = max(1, total_audit_laps)
    total_wasted_sec_per_lap = sum(waste_sec.values()) / denom_laps
    total_boost_sec_per_lap = total_boost_sec / denom_laps
    wasted_kj_per_lap = total_wasted_sec_per_lap * (240.0 if is_2026 else 140.0)
    waste_pct_of_boost = (
        (total_wasted_sec_per_lap / total_boost_sec_per_lap) * 100.0
        if total_boost_sec_per_lap > 0.05
        else 0.0
    )

    # Top wasted hotspots on the track
    hot_mask = [waste_bin_hits[i] >= max(2, total_audit_laps) for i in range(n_bins)]
    hot_spans = _merge_contiguous_bins(hot_mask, max_gap_bins=3, min_len_bins=2)
    wasted_hotspots = []
    for sb, eb in sorted(hot_spans, key=lambda sp: sum(waste_bin_hits[sp[0] : sp[1] + 1]), reverse=True)[:5]:
        mid = (sb + eb) // 2
        if brk[mid] >= 0.10 or thr[mid] < 0.70:
            cause = "Braking / Lift"
        elif med_gear[mid] <= 2.5 or med_glat[mid] > 2.1:
            cause = "Traction / Cornering"
        else:
            cause = "Late Pre-Braking"
        wasted_hotspots.append({
            "start_m": round(sb * BIN_STEP_M, 0),
            "end_m": round((eb + 1) * BIN_STEP_M, 0),
            "sector": _sector_label(mid * BIN_STEP_M, s1_end, s2_end),
            "cause": cause,
            "hits": int(sum(waste_bin_hits[sb : eb + 1])),
            "x": round(ref_x[mid], 2) if ref_x[mid] is not None else None,
            "z": round(ref_z[mid], 2) if ref_z[mid] is not None else None,
        })

    # 5. Build 2D Track-Map Overlay (downsampled ~260 points)
    stride = max(1, n_bins // 260)
    harvest_bin_set = {bi for sb, eb in brake_spans for bi in range(sb, eb + 1)}
    bin_to_zone_id: dict[int, str] = {}
    for z in candidate_zones:
        for bi in range(z["start_bin"], z["end_bin"] + 1):
            bin_to_zone_id[bi] = z["zone_id"]

    outline_points: list[dict[str, Any]] = []
    xs_all: list[float] = []
    zs_all: list[float] = []
    for bi in range(0, n_bins, stride):
        wx, wz = ref_x[bi], ref_z[bi]
        if wx is None or wz is None:
            continue
        frac = ((bi + 0.5) * BIN_STEP_M) / max(1.0, track_len_m)
        in_aero = _is_in_aero_zone(frac, aero_full_zones) or aero_frac[bi] >= 0.35
        if bi in primary_bins:
            tag = "primary_boost"
        elif bi in secondary_bins:
            tag = "secondary_boost"
        elif clip_mask[bi]:
            tag = "clipping"
        elif bi in harvest_bin_set:
            tag = "harvest"
        elif in_aero:
            tag = "active_aero"
        else:
            tag = "neutral"

        xs_all.append(wx)
        zs_all.append(wz)
        outline_points.append({
            "d": round(bi * BIN_STEP_M, 0),
            "x": round(wx, 1),
            "z": round(wz, 1),
            "tag": tag,
            "zone_id": bin_to_zone_id.get(bi),
            "sens": bin_sensitivity[bi],
            "speed_kph": round(spd[bi], 0),
            "boost_pct": round(boost_frac[bi] * 100.0, 0),
            "mguk_kw": round(med_mguk[bi], 0) if med_mguk[bi] is not None else None,
            "in_aero": in_aero,
            "wasted": waste_bin_hits[bi] >= max(2, total_audit_laps),
        })

    bounds = (
        {
            "min_x": round(min(xs_all), 1),
            "max_x": round(max(xs_all), 1),
            "min_z": round(min(zs_all), 1),
            "max_z": round(max(zs_all), 1),
        }
        if xs_all
        else None
    )

    # Strip internal bin indices from zone payload
    zones_clean = [
        {k: v for k, v in z.items() if k not in ("start_bin", "end_bin", "deploy_start_bin", "deploy_end_bin")}
        for z in candidate_zones
    ]

    return {
        "session_id": session_id,
        "track_name": track_name,
        "session_type": sess.session_type,
        "track_length_m": round(track_len_m, 1),
        "is_2026_regulations": is_2026,
        "mode_3_label": mode3_label,
        "available": True,
        "mode": mode_norm,
        "budget": budget_norm,
        "laps_analyzed": len(clean_id_set),
        "selected_lap_id": lap_id,
        "signal_resolution": "20hz_native" if has_highres_mode else "1hz_fallback",
        "has_mguk_power": has_mguk_kw,
        "has_declared_aero_zones": bool(aero_full_zones or aero_partial_zones),
        "summary": {
            "budget_kj": round(budget_kj, 0),
            "allocated_kj": round(budget_kj - remaining_kj, 0),
            "est_lap_gain_ms": int(round(total_est_gain_ms)),
            "avg_harvest_kj": avg_harvest_kj,
            "avg_deploy_kj": avg_deploy_kj,
            "top_zone_id": zones_clean[0]["zone_id"] if zones_clean else None,
            "top_zone_label": zones_clean[0]["label"] if zones_clean else None,
            "top_zone_ms_per_100kj": zones_clean[0]["physics_ms_per_100kj"] if zones_clean else None,
            "total_boost_zones": len(zones_clean),
            "total_harvest_zones": len(harvest_zones),
            "total_clipping_m": round(sum(z["clipping_length_m"] for z in zones_clean), 0),
            "race_overtakes_count": total_race_overtakes,
            "avg_overtake_mode_pct": round((sum(ovtk_frac) / max(1, len(ovtk_frac))) * 100.0, 1) if is_2026 else 0.0,
        },
        "wasted_boost": {
            "laps_audited": total_audit_laps,
            "total_boost_sec_per_lap": round(total_boost_sec_per_lap, 2),
            "wasted_sec_per_lap": round(total_wasted_sec_per_lap, 2),
            "wasted_kj_per_lap": round(wasted_kj_per_lap, 0),
            "wasted_pct_of_boost": round(waste_pct_of_boost, 1),
            "breakdown_sec_per_lap": {
                "braking_or_lift": round(waste_sec["braking_or_lift"] / denom_laps, 2),
                "traction_limited": round(waste_sec["traction_limited"] / denom_laps, 2),
                "pre_braking_late": round(waste_sec["pre_braking_late"] / denom_laps, 2),
            },
            "hotspots": wasted_hotspots,
        },
        "zones": zones_clean,
        "harvest_zones": harvest_zones,
        "active_aero_zones": {"full": aero_full_zones, "partial": aero_partial_zones},
        "track_map": {"bounds": bounds, "points": outline_points},
        "formula_notes": [
            f"Sensitivity integrates Δv = ΔE / (m·v) with m = {car_mass_kg:.0f} kg and drag decay exp(−k·Δx) across remaining flat-out carry distance to the next braking point.",
            "Lower drag decay applies inside Active Aero Straight zones (or DRS zones in F1 25); 2026 mode applies MGU-K ramp-down taper above 290 kph (partially lifted when <1s Overtake Mode is active).",
            f"Manual {mode3_label} (mode 3) signal resolution: {'20 Hz native TelemetryFrame' if has_highres_mode else '1 Hz CarStateSample fallback (re-ingest raw capture for 20 Hz precision)'}.",
        ],
    }


def compute_session_pace_analysis(
    db: DBSession,
    session_id: int,
    *,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    dirty_air_threshold_ms: int = 1500,
) -> dict[str, Any]:
    """Fuel-corrected race pace comparison vs. rivals with clean-air vs. dirty-air tagging."""
    sess = (
        db.query(TelemetrySession)
        .options(joinedload(TelemetrySession.track))
        .filter_by(id=session_id)
        .first()
    )
    if not sess:
        raise ValueError(f"Session {session_id} not found")

    track_name = sess.track.name if sess.track else "Unknown Track"
    is_race = is_race_session_type(sess.session_type)
    participants = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver), joinedload(SessionParticipant.team))
        .filter_by(session_id=session_id)
        .all()
    )
    if not participants:
        return {"session_id": session_id, "track_name": track_name, "available": False, "drivers": []}

    sp_ids = [p.id for p in participants]
    all_laps = (
        db.query(Lap)
        .filter(Lap.session_participant_id.in_(sp_ids))
        .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
        .all()
    )
    results_by_sp = {
        r.session_participant_id: r
        for r in db.query(SessionResult).filter(SessionResult.session_participant_id.in_(sp_ids)).all()
    }
    pits_by_sp: dict[int, int] = {spid: 0 for spid in sp_ids}
    for ps in db.query(PitStop).filter(PitStop.session_participant_id.in_(sp_ids)).all():
        pits_by_sp[ps.session_participant_id] = pits_by_sp.get(ps.session_participant_id, 0) + 1

    laps_by_sp: dict[int, list[Lap]] = {spid: [] for spid in sp_ids}
    max_lap_obs = 0
    for lp in all_laps:
        laps_by_sp[lp.session_participant_id].append(lp)
        if lp.lap_num > max_lap_obs:
            max_lap_obs = int(lp.lap_num)

    total_laps = max(int(sess.total_laps or 0), max_lap_obs, 1)
    player = next((p for p in participants if p.is_player), None)

    # Infer fuel burn rate from player laps (fallback to default)
    burns: list[float] = []
    p_start_fuel: Optional[float] = None
    if player:
        p_laps = laps_by_sp.get(player.id, [])
        for i in range(1, len(p_laps)):
            cur, prv = p_laps[i], p_laps[i - 1]
            if (
                cur.lap_num == prv.lap_num + 1
                and cur.fuel_end_kg is not None
                and prv.fuel_end_kg is not None
            ):
                df = float(prv.fuel_end_kg) - float(cur.fuel_end_kg)
                if 0.4 <= df <= 4.5:
                    burns.append(df)
        avg_burn = sum(burns) / len(burns) if burns else DEFAULT_FUEL_BURN_KG_PER_LAP
        for lp in p_laps:
            if lp.fuel_end_kg is not None and float(lp.fuel_end_kg) > 0.1:
                p_start_fuel = float(lp.fuel_end_kg) + lp.lap_num * avg_burn
                break
    else:
        avg_burn = DEFAULT_FUEL_BURN_KG_PER_LAP
    if p_start_fuel is None:
        p_start_fuel = total_laps * avg_burn + 0.5

    fuel_ms_per_kg = float(fuel_effect_s_per_kg) * 1000.0
    pit_loss_est_s = float(TRACK_PIT_LOSS_SECONDS.get(track_name, 21.5))

    drivers_out: list[dict[str, Any]] = []
    for sp in participants:
        sp_laps = [
            l for l in laps_by_sp.get(sp.id, [])
            if l.lap_status == "completed" and l.lap_time_ms and l.lap_time_ms > 15000
        ]
        if not sp_laps:
            continue

        flying_raw = [
            int(l.lap_time_ms) for l in sp_laps
            if not l.is_pit_in_lap and not l.is_pit_out_lap and (not is_race or l.lap_num > 1) and l.lap_time_ms
        ]
        drv_med = statistics.median(flying_raw) if flying_raw else statistics.median(int(l.lap_time_ms) for l in sp_laps if l.lap_time_ms)

        lap_points: list[dict[str, Any]] = []
        clean_raw_vals: list[float] = []
        clean_corr_vals: list[float] = []
        dirty_corr_vals: list[float] = []
        all_flying_corr: list[float] = []

        for l in sp_laps:
            raw_ms = int(l.lap_time_ms or 0)
            if sp.is_player and l.fuel_end_kg is not None:
                f_end = float(l.fuel_end_kg)
                f_start = float(l.fuel_start_kg) if (l.fuel_start_kg is not None and l.fuel_start_kg >= f_end) else (f_end + avg_burn)
                fuel_mid = 0.5 * (f_start + f_end)
            else:
                fuel_mid = max(0.0, p_start_fuel - (l.lap_num - 0.5) * avg_burn)

            fuel_corr_ms = int(round(raw_ms - fuel_mid * fuel_ms_per_kg))

            if is_race and l.lap_num == 1:
                tag = "lap_1"
            elif l.is_pit_in_lap or l.is_pit_out_lap:
                tag = "pit_in_out"
            elif raw_ms > drv_med * 1.07:
                tag = "sc_outlier"
            elif (
                is_race
                and l.gap_to_ahead_ms is not None
                and 0 < int(l.gap_to_ahead_ms) <= dirty_air_threshold_ms
            ):
                tag = "dirty_air"
            else:
                tag = "clean_air"

            if tag == "clean_air":
                clean_raw_vals.append(raw_ms)
                clean_corr_vals.append(fuel_corr_ms)
                all_flying_corr.append(fuel_corr_ms)
            elif tag == "dirty_air":
                dirty_corr_vals.append(fuel_corr_ms)
                all_flying_corr.append(fuel_corr_ms)

            lap_points.append({
                "lap_num": int(l.lap_num),
                "raw_ms": raw_ms,
                "fuel_corr_ms": fuel_corr_ms,
                "fuel_mid_kg": round(fuel_mid, 2),
                "compound": normalize_compound(l.tyre_compound),
                "position": l.end_position,
                "gap_to_ahead_ms": l.gap_to_ahead_ms,
                "tag": tag,
            })

        sr = results_by_sp.get(sp.id)
        fin_pos = int(sr.finish_position) if (sr and sr.finish_position and sr.finish_position > 0) else (
            int(sp_laps[-1].end_position) if sp_laps[-1].end_position else None
        )
        grid_pos = int(sr.grid_position) if (sr and sr.grid_position and sr.grid_position > 0) else None
        clean_med = int(round(statistics.median(clean_corr_vals))) if clean_corr_vals else None
        dirty_med = int(round(statistics.median(dirty_corr_vals))) if dirty_corr_vals else None
        overall_med = int(round(statistics.median(all_flying_corr))) if all_flying_corr else None
        dirty_pen = (dirty_med - clean_med) if (dirty_med is not None and clean_med is not None) else None
        num_pits = int(sr.num_pit_stops) if (sr and sr.num_pit_stops is not None) else pits_by_sp.get(sp.id, 0)

        drivers_out.append({
            "participant_id": sp.id,
            "driver_name": sp.driver.display_name if sp.driver else (sp.driver_name_raw or f"Car {sp.car_index}"),
            "team_name": sp.team.name if sp.team else (sp.team_name_raw or "Unknown"),
            "team_color": (sp.team.color_hex if sp.team and sp.team.color_hex else "#94a3b8"),
            "is_player": bool(sp.is_player),
            "grid_position": grid_pos,
            "finish_position": fin_pos,
            "num_pit_stops": num_pits,
            "est_pit_loss_s": round(num_pits * pit_loss_est_s, 1),
            "clean_lap_count": len(clean_corr_vals),
            "dirty_lap_count": len(dirty_corr_vals),
            "clean_raw_median_ms": int(round(statistics.median(clean_raw_vals))) if clean_raw_vals else None,
            "clean_fuel_corr_median_ms": clean_med,
            "dirty_fuel_corr_median_ms": dirty_med,
            "overall_fuel_corr_median_ms": overall_med,
            "dirty_air_penalty_ms": dirty_pen,
            "laps": lap_points,
        })

    # Compute pace ranks by overall fuel-corrected median
    ranked_ids = [
        d["participant_id"]
        for d in sorted(
            (d for d in drivers_out if d["overall_fuel_corr_median_ms"] is not None),
            key=lambda d: d["overall_fuel_corr_median_ms"],
        )
    ]
    rank_map = {pid: i + 1 for i, pid in enumerate(ranked_ids)}
    fastest_corr_ms = min(
        (d["overall_fuel_corr_median_ms"] for d in drivers_out if d["overall_fuel_corr_median_ms"] is not None),
        default=None,
    )
    for d in drivers_out:
        d["pace_rank"] = rank_map.get(d["participant_id"])
        d["delta_to_fastest_ms"] = (
            d["overall_fuel_corr_median_ms"] - fastest_corr_ms
            if (d["overall_fuel_corr_median_ms"] is not None and fastest_corr_ms is not None)
            else None
        )

    drivers_out.sort(key=lambda d: (d["finish_position"] or 99, d["pace_rank"] or 99))

    # Default selected IDs: player + race leader + 3 closest finishers to player
    player_drv = next((d for d in drivers_out if d["is_player"]), None)
    default_ids: list[int] = []
    if player_drv:
        default_ids.append(player_drv["participant_id"])
        p_pos = player_drv["finish_position"] or 5
        if drivers_out and drivers_out[0]["participant_id"] not in default_ids:
            default_ids.append(drivers_out[0]["participant_id"])
        neighbors = sorted(
            (d for d in drivers_out if d["participant_id"] not in default_ids),
            key=lambda d: abs((d["finish_position"] or 99) - p_pos),
        )
        for nb in neighbors[:3]:
            default_ids.append(nb["participant_id"])
    else:
        default_ids = [d["participant_id"] for d in drivers_out[:4]]

    return {
        "session_id": session_id,
        "track_name": track_name,
        "session_type": sess.session_type,
        "is_race": is_race,
        "available": bool(drivers_out),
        "total_laps": total_laps,
        "fuel_effect_s_per_kg": round(fuel_effect_s_per_kg, 4),
        "est_fuel_burn_kg_per_lap": round(avg_burn, 3),
        "dirty_air_threshold_ms": dirty_air_threshold_ms,
        "default_selected_ids": default_ids,
        "player_summary": (
            {
                "driver_name": player_drv["driver_name"],
                "finish_position": player_drv["finish_position"],
                "pace_rank": player_drv["pace_rank"],
                "ranked_cars": len(ranked_ids),
                "clean_fuel_corr_median_ms": player_drv["clean_fuel_corr_median_ms"],
                "dirty_fuel_corr_median_ms": player_drv["dirty_fuel_corr_median_ms"],
                "dirty_air_penalty_ms": player_drv["dirty_air_penalty_ms"],
                "clean_lap_count": player_drv["clean_lap_count"],
                "dirty_lap_count": player_drv["dirty_lap_count"],
                "delta_to_fastest_ms": player_drv["delta_to_fastest_ms"],
                "est_pit_loss_s": player_drv["est_pit_loss_s"],
            }
            if player_drv
            else None
        ),
        "drivers": drivers_out,
    }


def compute_session_tyre_thermal(db: DBSession, session_id: int) -> dict[str, Any]:
    """4-corner tyre thermal window, surface-vs-carcass spikes, wear bias, and corner stress outline."""
    sess = (
        db.query(TelemetrySession)
        .options(joinedload(TelemetrySession.track))
        .filter_by(id=session_id)
        .first()
    )
    if not sess:
        raise ValueError(f"Session {session_id} not found")

    track_name = sess.track.name if sess.track else "Unknown Track"
    player = (
        db.query(SessionParticipant)
        .filter_by(session_id=session_id, is_player=True)
        .first()
    )
    if not player:
        return {"session_id": session_id, "track_name": track_name, "available": False, "reason": "No player data."}

    player_laps = (
        db.query(Lap)
        .filter_by(session_participant_id=player.id)
        .order_by(Lap.lap_num.asc())
        .all()
    )
    lap_ids = [l.id for l in player_laps]
    if not lap_ids:
        return {"session_id": session_id, "track_name": track_name, "available": False, "reason": "No player laps."}

    cs_rows = (
        db.query(CarStateSample)
        .filter(CarStateSample.lap_id.in_(lap_ids))
        .order_by(CarStateSample.lap_id.asc(), CarStateSample.sample_index.asc())
        .all()
    )
    if not cs_rows:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "available": False,
            "reason": "No tyre temperature/wear samples recorded for this session.",
        }

    cs_by_lap: dict[int, list[CarStateSample]] = {lid: [] for lid in lap_ids}
    for cs in cs_rows:
        cs_by_lap[cs.lap_id].append(cs)

    # Group chronological player laps into physical stints
    stints_groups: list[list[Lap]] = []
    cur_grp: list[Lap] = []
    for lp in player_laps:
        if cur_grp:
            prev = cur_grp[-1]
            c_changed = normalize_compound(lp.tyre_compound) != normalize_compound(prev.tyre_compound)
            w_reset = (
                lp.max_tyre_wear_pct is not None
                and prev.max_tyre_wear_pct is not None
                and lp.max_tyre_wear_pct < prev.max_tyre_wear_pct - 2.0
            )
            if c_changed or w_reset:
                stints_groups.append(cur_grp)
                cur_grp = [lp]
            else:
                cur_grp.append(lp)
        else:
            cur_grp.append(lp)
    if cur_grp:
        stints_groups.append(cur_grp)

    corners = ("fl", "fr", "rl", "rr")
    stints_out: list[dict[str, Any]] = []
    lap_series: list[dict[str, Any]] = []

    for st_idx, st_laps in enumerate(stints_groups, start=1):
        comp = normalize_compound(next((l.tyre_compound for l in st_laps if l.tyre_compound), "Medium"))
        opt_lo, opt_hi, ovh = COMPOUND_TEMP_WINDOWS_C.get(comp, (86.0, 105.0, 112.0))

        st_samples: list[CarStateSample] = []
        for lp in st_laps:
            ls = _trim_wraparound_rows(cs_by_lap.get(lp.id, []))
            st_samples.extend(ls)
            if not ls:
                continue
            lap_entry: dict[str, Any] = {
                "lap_num": int(lp.lap_num),
                "stint_number": st_idx,
                "compound": comp,
                "is_pit": bool(lp.is_pit_in_lap or lp.is_pit_out_lap),
                "corners": {},
            }
            for ck in corners:
                s_vals = [float(getattr(x, f"tyre_surface_temp_{ck}_c")) for x in ls if getattr(x, f"tyre_surface_temp_{ck}_c") is not None]
                i_vals = [float(getattr(x, f"tyre_inner_temp_{ck}_c")) for x in ls if getattr(x, f"tyre_inner_temp_{ck}_c") is not None]
                w_vals = [float(getattr(x, f"tyre_wear_{ck}_pct")) for x in ls if getattr(x, f"tyre_wear_{ck}_pct") is not None]
                lap_entry["corners"][ck] = {
                    "surf_avg_c": round(sum(s_vals) / len(s_vals), 1) if s_vals else None,
                    "surf_max_c": round(max(s_vals), 1) if s_vals else None,
                    "inner_avg_c": round(sum(i_vals) / len(i_vals), 1) if i_vals else None,
                    "inner_max_c": round(max(i_vals), 1) if i_vals else None,
                    "wear_end_pct": round(w_vals[-1], 1) if w_vals else None,
                }
            lap_series.append(lap_entry)

        if not st_samples:
            continue

        corner_stats: dict[str, dict[str, Any]] = {}
        for ck in corners:
            s_vals = [float(getattr(x, f"tyre_surface_temp_{ck}_c")) for x in st_samples if getattr(x, f"tyre_surface_temp_{ck}_c") is not None]
            i_vals = [float(getattr(x, f"tyre_inner_temp_{ck}_c")) for x in st_samples if getattr(x, f"tyre_inner_temp_{ck}_c") is not None]
            p_vals = [float(getattr(x, f"tyre_pressure_{ck}_psi")) for x in st_samples if getattr(x, f"tyre_pressure_{ck}_psi") is not None]
            w_vals = [float(getattr(x, f"tyre_wear_{ck}_pct")) for x in st_samples if getattr(x, f"tyre_wear_{ck}_pct") is not None]
            deltas = [
                float(getattr(x, f"tyre_surface_temp_{ck}_c")) - float(getattr(x, f"tyre_inner_temp_{ck}_c"))
                for x in st_samples
                if getattr(x, f"tyre_surface_temp_{ck}_c") is not None and getattr(x, f"tyre_inner_temp_{ck}_c") is not None
            ]

            ref_temps = i_vals or s_vals
            n_t = len(ref_temps)
            cold_pct = round(sum(1 for t in ref_temps if t < opt_lo) / n_t * 100.0, 1) if n_t else 0.0
            opt_pct = round(sum(1 for t in ref_temps if opt_lo <= t <= opt_hi) / n_t * 100.0, 1) if n_t else 0.0
            hot_pct = round(sum(1 for t in ref_temps if opt_hi < t < ovh) / n_t * 100.0, 1) if n_t else 0.0
            ovh_pct = round(sum(1 for t in ref_temps if t >= ovh) / n_t * 100.0, 1) if n_t else 0.0

            w_min = min(w_vals) if w_vals else 0.0
            w_end = w_vals[-1] if w_vals else 0.0
            base_w = 0.0 if w_min < 4.5 else w_min
            w_rate = round(max(0.0, w_end - base_w) / max(1, len(st_laps)), 2)

            corner_stats[ck] = {
                "surf_avg_c": round(sum(s_vals) / len(s_vals), 1) if s_vals else None,
                "surf_max_c": round(max(s_vals), 1) if s_vals else None,
                "inner_avg_c": round(sum(i_vals) / len(i_vals), 1) if i_vals else None,
                "inner_max_c": round(max(i_vals), 1) if i_vals else None,
                "peak_surf_inner_delta_c": round(max(deltas), 1) if deltas else None,
                "avg_psi": round(sum(p_vals) / len(p_vals), 2) if p_vals else None,
                "ending_wear_pct": round(w_end, 1),
                "wear_per_lap_pct": w_rate,
                "zones_pct": {
                    "cold": cold_pct,
                    "optimal": opt_pct,
                    "hot": hot_pct,
                    "overheating": ovh_pct,
                },
            }

        front_avg = 0.5 * (corner_stats["fl"]["ending_wear_pct"] + corner_stats["fr"]["ending_wear_pct"])
        rear_avg = 0.5 * (corner_stats["rl"]["ending_wear_pct"] + corner_stats["rr"]["ending_wear_pct"])
        left_avg = 0.5 * (corner_stats["fl"]["ending_wear_pct"] + corner_stats["rl"]["ending_wear_pct"])
        right_avg = 0.5 * (corner_stats["fr"]["ending_wear_pct"] + corner_stats["rr"]["ending_wear_pct"])
        fr_bias = round(front_avg - rear_avg, 1)
        lr_bias = round(left_avg - right_avg, 1)
        lim = max(corners, key=lambda c: corner_stats[c]["ending_wear_pct"]).upper()
        lim_stat = corner_stats[lim.lower()]

        axis_note = "Front-limited" if fr_bias > 1.5 else ("Rear-limited" if fr_bias < -1.5 else "Balanced F/R")
        side_note = "left-side heavy" if lr_bias > 1.5 else ("right-side heavy" if lr_bias < -1.5 else "even L/R")
        takeaway = (
            f"{lim} limited ({lim_stat['ending_wear_pct']:.1f}%, {lim_stat['wear_per_lap_pct']:.1f}%/L) — "
            f"{axis_note} ({fr_bias:+.1f}% F−R), {side_note} ({lr_bias:+.1f}% L−R)."
        )
        if lim_stat["surf_max_c"] and lim_stat["surf_max_c"] >= ovh:
            takeaway += f" Peak {lim} surface reached {lim_stat['surf_max_c']:.0f}°C (overheat ≥{ovh:.0f}°C)."

        stints_out.append({
            "stint_number": st_idx,
            "compound": comp,
            "start_lap": int(st_laps[0].lap_num),
            "end_lap": int(st_laps[-1].lap_num),
            "laps_count": len(st_laps),
            "window_c": {"opt_low": opt_lo, "opt_high": opt_hi, "overheat": ovh},
            "limiting_corner": lim,
            "front_rear_bias_pct": fr_bias,
            "left_right_bias_pct": lr_bias,
            "takeaway": takeaway,
            "corners": corner_stats,
        })

    # 2D corner stress track outline using fastest clean lap
    ref_lap = min(
        (l for l in player_laps if l.lap_status == "completed" and l.lap_time_ms and not l.is_pit_in_lap and not l.is_pit_out_lap),
        key=lambda l: l.lap_time_ms or 9999999,
        default=player_laps[0],
    )
    stress_outline: list[dict[str, Any]] = []
    bounds = None
    ref_frames = _trim_wraparound_rows(
        db.query(TelemetryFrame)
        .filter_by(lap_id=ref_lap.id)
        .order_by(TelemetryFrame.sample_index.asc())
        .all()
    )
    pos_frames = [f for f in ref_frames if (f.distance_m or 0.0) >= 0.0 and f.world_x_m is not None and f.world_z_m is not None]
    if len(pos_frames) >= 40:
        stride = max(1, len(pos_frames) // 220)
        raw_stress = [abs(float(f.g_force_lat or 0.0)) * float(f.speed_kph or 0.0) for f in pos_frames[::stride]]
        p95 = sorted(raw_stress)[int(len(raw_stress) * 0.95)] if raw_stress else 1.0
        norm_div = max(1.0, p95)
        xs, zs = [], []
        for f, st_val in zip(pos_frames[::stride], raw_stress):
            wx, wz = float(f.world_x_m or 0.0), float(f.world_z_m or 0.0)
            xs.append(wx)
            zs.append(wz)
            stress_outline.append({
                "d": round(float(f.distance_m or 0.0), 0),
                "x": round(wx, 1),
                "z": round(wz, 1),
                "stress": round(min(1.0, st_val / norm_div), 2),
                "g_lat": round(float(f.g_force_lat or 0.0), 2),
                "speed_kph": round(float(f.speed_kph or 0.0), 0),
            })
        bounds = {
            "min_x": round(min(xs), 1),
            "max_x": round(max(xs), 1),
            "min_z": round(min(zs), 1),
            "max_z": round(max(zs), 1),
        }

    return {
        "session_id": session_id,
        "track_name": track_name,
        "session_type": sess.session_type,
        "available": bool(stints_out),
        "stints": stints_out,
        "laps": lap_series,
        "stress_map": {"bounds": bounds, "points": stress_outline},
    }
