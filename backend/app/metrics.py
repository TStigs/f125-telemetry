"""Pure motorsport performance metrics & rating calculations for races and track rollups.

All formulas are deterministic, transparent, and return both 0-100 ratings (where configured)
and the exact raw inputs so the UI can display verifiable breakdowns.
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session as DBSession

from .models import (
    CarStateSample,
    Lap,
    Penalty,
    RaceEvent,
    Session as TelemetrySession,
    SessionParticipant,
    SessionResult,
    TyreStint,
)

# Balanced F1 Race Consistency curve: <= 0.15% CV = 100, -40 pts per +1.0% CV
CONSISTENCY_FLOOR_CV_PCT = 0.15
CONSISTENCY_SLOPE_PER_CV_PCT = 40.0
CONSISTENCY_LOW_SAMPLE_THRESHOLD = 5

# Pace vs. Winner curve: <= 0.0% = 100, -20 pts per +1.0% slower
PACE_SLOPE_PER_PCT = 20.0

# Optimal Execution curve: <= 0.10% off theoretical = 100, -50 pts per +1.0% gap
OPTIMAL_FLOOR_GAP_PCT = 0.10
OPTIMAL_SLOPE_PER_PCT = 50.0

# Overall Race Rating weights
OVERALL_WEIGHTS = {
    "consistency": 0.35,
    "pace": 0.35,
    "clean_driving": 0.20,
    "optimal_execution": 0.10,
}


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> int:
    return int(round(max(lo, min(hi, val))))


def is_race_session_type(session_type: Optional[str]) -> bool:
    st = (session_type or "").lower()
    if "shootout" in st or "qual" in st:
        return False
    return "race" in st or "sprint" in st


def _group_laps_into_stints(laps: list[Lap]) -> list[list[Lap]]:
    """Split chronologically ordered player laps into physical tyre stints."""
    stints: list[list[Lap]] = []
    cur: list[Lap] = []
    for lp in laps:
        if cur:
            prev = cur[-1]
            comp_changed = bool(
                lp.tyre_compound and prev.tyre_compound and lp.tyre_compound != prev.tyre_compound
            )
            wear_reset = bool(
                lp.max_tyre_wear_pct is not None
                and prev.max_tyre_wear_pct is not None
                and lp.max_tyre_wear_pct < prev.max_tyre_wear_pct - 0.5
            )
            if comp_changed or wear_reset:
                stints.append(cur)
                cur = [lp]
            else:
                cur.append(lp)
        else:
            cur.append(lp)
    if cur:
        stints.append(cur)
    return stints


def _extract_clean_flying_laps(laps: list[Lap], is_race: bool) -> list[Lap]:
    """Filter completed laps to clean flying laps (excluding Lap 1 in races, pit in/out, >107% outliers)."""
    base = [
        lp for lp in laps
        if lp.lap_status == "completed"
        and lp.lap_time_ms is not None
        and lp.lap_time_ms > 10000
        and not lp.is_pit_in_lap
        and not lp.is_pit_out_lap
        and (not is_race or lp.lap_num > 1)
    ]
    if not base:
        return []
    med = statistics.median(lp.lap_time_ms for lp in base if lp.lap_time_ms is not None)
    return [lp for lp in base if lp.lap_time_ms is not None and lp.lap_time_ms <= med * 1.07]


def _compute_consistency(laps: list[Lap], is_race: bool) -> dict[str, Any]:
    """Within-stint CV% consistency rating on the Balanced F1 Race Curve."""
    stints = _group_laps_into_stints(laps)
    clean_by_stint: list[list[int]] = []
    all_clean_times: list[int] = []

    for st in stints:
        st_candidates = [
            lp for lp in st
            if lp.lap_status == "completed"
            and lp.lap_time_ms is not None
            and lp.lap_time_ms > 10000
            and not lp.is_pit_in_lap
            and not lp.is_pit_out_lap
            and (not is_race or lp.lap_num > 1)
        ]
        if not st_candidates:
            continue
        st_med = statistics.median(lp.lap_time_ms for lp in st_candidates if lp.lap_time_ms is not None)
        st_clean = [
            int(lp.lap_time_ms)
            for lp in st_candidates
            if lp.lap_time_ms is not None and lp.lap_time_ms <= st_med * 1.07
        ]
        if st_clean:
            clean_by_stint.append(st_clean)
            all_clean_times.extend(st_clean)

    # Secondary global outlier trim across stints only if a single stint was entirely SC-slow
    if len(all_clean_times) >= 3:
        g_med = statistics.median(all_clean_times)
        filtered_stints: list[list[int]] = []
        filtered_all: list[int] = []
        for st_times in clean_by_stint:
            kept = [t for t in st_times if t <= g_med * 1.07]
            if kept:
                filtered_stints.append(kept)
                filtered_all.extend(kept)
        if len(filtered_all) >= 2:
            clean_by_stint = filtered_stints
            all_clean_times = filtered_all

    n_clean = len(all_clean_times)
    if n_clean < 2:
        return {
            "score": None,
            "std_dev_ms": None,
            "cv_pct": None,
            "median_lap_ms": round(statistics.median(all_clean_times)) if all_clean_times else None,
            "clean_laps_count": n_clean,
            "stints_evaluated": len(clean_by_stint),
            "low_sample": True,
            "formula": "Within-stint CV% (Balanced curve: 100 at ≤0.15% CV, −40 pts per +1% CV; needs ≥2 clean flying laps)",
        }

    # Pool squared deviations within each stint that has >= 2 clean laps
    sq_devs: list[float] = []
    pooled_n = 0
    for st_times in clean_by_stint:
        if len(st_times) >= 2:
            mean_t = sum(st_times) / len(st_times)
            sq_devs.extend((t - mean_t) ** 2 for t in st_times)
            pooled_n += len(st_times)

    if pooled_n >= 2:
        std_ms = math.sqrt(sum(sq_devs) / pooled_n)
    else:
        std_ms = statistics.pstdev(all_clean_times)

    med_ms = statistics.median(all_clean_times)
    cv_pct = (std_ms / med_ms) * 100.0 if med_ms > 0 else 0.0
    score = _clamp(100.0 - max(0.0, cv_pct - CONSISTENCY_FLOOR_CV_PCT) * CONSISTENCY_SLOPE_PER_CV_PCT)

    return {
        "score": score,
        "std_dev_ms": int(round(std_ms)),
        "cv_pct": round(cv_pct, 2),
        "median_lap_ms": int(round(med_ms)),
        "clean_laps_count": n_clean,
        "stints_evaluated": len(clean_by_stint),
        "low_sample": n_clean < CONSISTENCY_LOW_SAMPLE_THRESHOLD,
        "formula": (
            f"Within-stint std dev ±{std_ms / 1000:.3f}s ÷ median {med_ms / 1000:.2f}s = "
            f"{cv_pct:.2f}% CV → 100 − max(0, {cv_pct:.2f} − 0.15) × 40"
        ),
    }


def _compute_pace_vs_field(
    player_sp_id: int,
    player_finish_pos: Optional[int],
    all_participants: list[SessionParticipant],
    results_by_sp: dict[int, SessionResult],
    laps_by_sp: dict[int, list[Lap]],
    is_race: bool,
) -> dict[str, Any]:
    """Compare player clean median race pace vs. Race Winner (or fastest median car) and rank the field."""
    if not is_race:
        return {
            "score": None,
            "pace_rank": None,
            "ranked_cars": 0,
            "player_median_ms": None,
            "benchmark_median_ms": None,
            "benchmark_label": None,
            "gap_to_winner_ms": None,
            "gap_to_winner_pct": None,
            "gap_to_field_median_pct": None,
            "finish_vs_pace_rank": None,
            "formula": "Race-only metric comparing clean median flying lap against the race winner.",
        }

    med_by_sp: dict[int, float] = {}
    winner_sp_id: Optional[int] = None
    for sp in all_participants:
        sr = results_by_sp.get(sp.id)
        if sr and sr.finish_position == 1:
            winner_sp_id = sp.id
        clean = _extract_clean_flying_laps(laps_by_sp.get(sp.id, []), is_race=True)
        if clean:
            med_by_sp[sp.id] = float(statistics.median(lp.lap_time_ms for lp in clean if lp.lap_time_ms))

    if player_sp_id not in med_by_sp or len(med_by_sp) < 2:
        return {
            "score": None,
            "pace_rank": None,
            "ranked_cars": len(med_by_sp),
            "player_median_ms": int(round(med_by_sp[player_sp_id])) if player_sp_id in med_by_sp else None,
            "benchmark_median_ms": None,
            "benchmark_label": None,
            "gap_to_winner_ms": None,
            "gap_to_winner_pct": None,
            "gap_to_field_median_pct": None,
            "finish_vs_pace_rank": None,
            "formula": "Needs ≥2 cars with clean flying laps to benchmark race pace.",
        }

    player_med = med_by_sp[player_sp_id]
    ranked = sorted(med_by_sp.items(), key=lambda kv: kv[1])
    pace_rank = next(i + 1 for i, (spid, _) in enumerate(ranked) if spid == player_sp_id)

    if winner_sp_id is not None and winner_sp_id in med_by_sp:
        bench_med = med_by_sp[winner_sp_id]
        bench_label = "Race Winner"
    else:
        bench_med = ranked[0][1]
        bench_label = "Fastest Car"

    field_med = statistics.median(v for _, v in ranked)
    gap_ms = player_med - bench_med
    gap_pct = (gap_ms / bench_med) * 100.0 if bench_med > 0 else 0.0
    vs_field_pct = ((player_med - field_med) / field_med) * 100.0 if field_med > 0 else 0.0
    score = _clamp(100.0 - max(0.0, gap_pct) * PACE_SLOPE_PER_PCT)
    finish_vs_pace = (
        (pace_rank - player_finish_pos)
        if (player_finish_pos is not None and player_finish_pos > 0)
        else None
    )

    return {
        "score": score,
        "pace_rank": pace_rank,
        "ranked_cars": len(ranked),
        "player_median_ms": int(round(player_med)),
        "benchmark_median_ms": int(round(bench_med)),
        "benchmark_label": bench_label,
        "gap_to_winner_ms": int(round(gap_ms)),
        "gap_to_winner_pct": round(gap_pct, 2),
        "gap_to_field_median_pct": round(vs_field_pct, 2),
        "finish_vs_pace_rank": finish_vs_pace,
        "formula": (
            f"Median flying pace vs. {bench_label} ({gap_pct:+.2f}%) → "
            f"100 − max(0, {gap_pct:.2f}) × 20"
        ),
    }


def _compute_clean_driving(
    player_laps: list[Lap],
    player_result: Optional[SessionResult],
    player_penalties: list[Penalty],
    peak_damage_pct: float,
) -> dict[str, Any]:
    """Full Stewards Breakdown starting from 100."""
    # Prefer authoritative final classification penalty_time_ms; fallback to Penalty rows
    if player_result is not None and player_result.penalty_time_ms is not None and player_result.penalty_time_ms > 0:
        penalty_seconds = round(float(player_result.penalty_time_ms) / 1000.0, 1)
    else:
        penalty_seconds = round(
            sum(float(p.time_seconds) for p in player_penalties if p.time_seconds and p.time_seconds > 0),
            1,
        )

    collision_warnings = 0
    other_warnings = 0
    for p in player_penalties:
        ptype = (p.penalty_type or "").lower()
        itype = (p.infringement_type or "").lower()
        if ptype == "warning":
            if "collision" in itype:
                collision_warnings += 1
            else:
                other_warnings += 1

    invalid_laps = sum(
        1 for lp in player_laps if lp.lap_status == "completed" and not lp.is_valid
    )
    flashbacks = sum(int(lp.flashback_count or 0) for lp in player_laps)
    dmg = round(max(0.0, min(100.0, float(peak_damage_pct or 0.0))), 1)

    ded_penalties = penalty_seconds * 5.0
    ded_collisions = collision_warnings * 5.0
    ded_warnings = other_warnings * 3.0
    ded_invalid = invalid_laps * 4.0
    ded_damage = dmg * 0.4
    ded_flashbacks = flashbacks * 8.0

    total_deduction = (
        ded_penalties + ded_collisions + ded_warnings + ded_invalid + ded_damage + ded_flashbacks
    )
    score = _clamp(100.0 - total_deduction)
    is_clean_race = (
        penalty_seconds == 0
        and collision_warnings == 0
        and invalid_laps == 0
        and dmg < 5.0
        and flashbacks == 0
    )

    parts: list[str] = []
    if ded_penalties > 0:
        parts.append(f"−{ded_penalties:.0f} ({penalty_seconds:g}s pen)")
    if ded_collisions > 0:
        parts.append(f"−{ded_collisions:.0f} ({collision_warnings} coll warn)")
    if ded_warnings > 0:
        parts.append(f"−{ded_warnings:.0f} ({other_warnings} warn)")
    if ded_invalid > 0:
        parts.append(f"−{ded_invalid:.0f} ({invalid_laps} invalid)")
    if ded_damage > 0:
        parts.append(f"−{ded_damage:.1f} ({dmg:g}% dmg)")
    if ded_flashbacks > 0:
        parts.append(f"−{ded_flashbacks:.0f} ({flashbacks} flbk)")
    formula_str = "100 (spotless — zero penalties, warnings, damage, or invalid laps)" if not parts else "100 " + " ".join(parts)

    return {
        "score": score,
        "penalty_seconds": penalty_seconds,
        "collision_warnings": collision_warnings,
        "other_warnings": other_warnings,
        "total_warnings": collision_warnings + other_warnings,
        "invalid_laps": invalid_laps,
        "peak_damage_pct": dmg,
        "flashbacks": flashbacks,
        "is_clean_race": is_clean_race,
        "formula": formula_str,
    }


def _compute_optimal_execution(player_laps: list[Lap]) -> dict[str, Any]:
    """Compare player's best valid lap against theoretical best (min S1 + min S2 + min S3)."""
    valid_completed = [
        lp for lp in player_laps
        if lp.lap_status == "completed"
        and lp.is_valid
        and lp.lap_time_ms is not None
        and lp.lap_time_ms > 10000
    ]
    if not valid_completed:
        return {
            "score": None,
            "best_lap_ms": None,
            "theoretical_best_ms": None,
            "gap_ms": None,
            "gap_pct": None,
            "efficiency_pct": None,
            "best_s1_ms": None,
            "best_s2_ms": None,
            "best_s3_ms": None,
            "formula": "Needs completed valid laps with all 3 sector times.",
        }

    best_lap_ms = min(int(lp.lap_time_ms) for lp in valid_completed if lp.lap_time_ms)
    s1s = [int(lp.sector_1_ms) for lp in valid_completed if lp.sector_1_ms and lp.sector_1_ms > 1000]
    s2s = [int(lp.sector_2_ms) for lp in valid_completed if lp.sector_2_ms and lp.sector_2_ms > 1000]
    s3s = [int(lp.sector_3_ms) for lp in valid_completed if lp.sector_3_ms and lp.sector_3_ms > 1000]

    best_s1 = min(s1s) if s1s else None
    best_s2 = min(s2s) if s2s else None
    best_s3 = min(s3s) if s3s else None

    if best_s1 is None or best_s2 is None or best_s3 is None:
        return {
            "score": None,
            "best_lap_ms": best_lap_ms,
            "theoretical_best_ms": None,
            "gap_ms": None,
            "gap_pct": None,
            "efficiency_pct": None,
            "best_s1_ms": best_s1,
            "best_s2_ms": best_s2,
            "best_s3_ms": best_s3,
            "formula": "Needs valid S1, S2, and S3 splits to compute theoretical best lap.",
        }

    theo = best_s1 + best_s2 + best_s3
    gap_ms = max(0, best_lap_ms - theo)
    gap_pct = (gap_ms / theo) * 100.0 if theo > 0 else 0.0
    eff_pct = min(100.0, (theo / best_lap_ms) * 100.0) if best_lap_ms > 0 else 0.0
    score = _clamp(100.0 - max(0.0, gap_pct - OPTIMAL_FLOOR_GAP_PCT) * OPTIMAL_SLOPE_PER_PCT)

    return {
        "score": score,
        "best_lap_ms": best_lap_ms,
        "theoretical_best_ms": theo,
        "gap_ms": gap_ms,
        "gap_pct": round(gap_pct, 2),
        "efficiency_pct": round(eff_pct, 2),
        "best_s1_ms": best_s1,
        "best_s2_ms": best_s2,
        "best_s3_ms": best_s3,
        "formula": (
            f"Actual best vs. S1+S2+S3 theoretical (+{gap_ms / 1000:.3f}s / {gap_pct:.2f}%) → "
            f"100 − max(0, {gap_pct:.2f} − 0.10) × 50"
        ),
    }


def _compute_tyre_management(
    player_laps: list[Lap],
    is_race: bool,
    track_baseline_by_compound: Optional[dict[str, tuple[float, int]]] = None,
) -> dict[str, Any]:
    """Raw factual Tyre Management metrics per stint and session (no arbitrary 0-100 score)."""
    stints_raw = _group_laps_into_stints(player_laps)
    stints_out: list[dict[str, Any]] = []
    weighted_slopes: list[tuple[float, int]] = []
    all_wear_deltas: list[float] = []
    corner_totals: dict[str, list[float]] = {"fl": [], "fr": [], "rl": [], "rr": []}

    for idx_s, st in enumerate(stints_raw, start=1):
        comp = next((lp.tyre_compound for lp in st if lp.tyre_compound), "Unknown")
        # Clean outlier-trimmed flying laps for linear degradation slope
        fly_cand = [
            lp for lp in st
            if lp.lap_status == "completed"
            and lp.lap_time_ms is not None
            and lp.lap_time_ms > 10000
            and not lp.is_pit_in_lap
            and not lp.is_pit_out_lap
            and (not is_race or lp.lap_num > 1)
        ]
        fly: list[Lap] = []
        if fly_cand:
            med = statistics.median(lp.lap_time_ms for lp in fly_cand if lp.lap_time_ms)
            fly = [lp for lp in fly_cand if lp.lap_time_ms and lp.lap_time_ms <= med * 1.07]

        slope_ms: Optional[int] = None
        if len(fly) >= 3:
            xs = [float(i) for i in range(len(fly))]
            ys = [float(lp.lap_time_ms) for lp in fly if lp.lap_time_ms is not None]
            mx = sum(xs) / len(xs)
            my = sum(ys) / len(ys)
            denom = sum((x - mx) ** 2 for x in xs)
            if denom > 0:
                slope_val = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
                slope_ms = int(round(slope_val))
                weighted_slopes.append((slope_val, len(fly)))

        # Consecutive lap-to-lap wear deltas within this stint
        w_deltas: list[float] = []
        st_corners: dict[str, list[float]] = {"fl": [], "fr": [], "rl": [], "rr": []}
        for i in range(1, len(st)):
            cur_lp, prev_lp = st[i], st[i - 1]
            if (
                cur_lp.lap_num == prev_lp.lap_num + 1
                and cur_lp.max_tyre_wear_pct is not None
                and prev_lp.max_tyre_wear_pct is not None
                and cur_lp.max_tyre_wear_pct >= prev_lp.max_tyre_wear_pct - 0.1
            ):
                dm = float(cur_lp.max_tyre_wear_pct) - float(prev_lp.max_tyre_wear_pct)
                if 0.05 <= dm <= 35.0:
                    w_deltas.append(dm)
                    all_wear_deltas.append(dm)
                for ck, cur_v, prv_v in (
                    ("fl", cur_lp.tyre_wear_fl_end_pct, prev_lp.tyre_wear_fl_end_pct),
                    ("fr", cur_lp.tyre_wear_fr_end_pct, prev_lp.tyre_wear_fr_end_pct),
                    ("rl", cur_lp.tyre_wear_rl_end_pct, prev_lp.tyre_wear_rl_end_pct),
                    ("rr", cur_lp.tyre_wear_rr_end_pct, prev_lp.tyre_wear_rr_end_pct),
                ):
                    if cur_v is not None and prv_v is not None and cur_v >= prv_v:
                        dc = float(cur_v) - float(prv_v)
                        if 0.0 <= dc <= 35.0:
                            st_corners[ck].append(dc)
                            corner_totals[ck].append(dc)

        wear_rate = round(sum(w_deltas) / len(w_deltas), 2) if w_deltas else None
        if wear_rate is None:
            # Single-lap stint fallback
            first_w = next(
                (float(lp.max_tyre_wear_pct) for lp in st if lp.lap_status == "completed" and lp.max_tyre_wear_pct and 0.1 <= lp.max_tyre_wear_pct <= 25.0),
                None,
            )
            if first_w is not None:
                wear_rate = round(first_w, 2)

        ending_wear = next(
            (round(float(lp.max_tyre_wear_pct), 1) for lp in reversed(st) if lp.max_tyre_wear_pct is not None),
            None,
        )
        st_c_avgs = [(ck, sum(vals) / len(vals)) for ck, vals in st_corners.items() if vals]
        lim_corner = max(st_c_avgs, key=lambda x: x[1])[0].upper() if st_c_avgs else None

        baseline_wear: Optional[float] = None
        baseline_sessions = 0
        wear_delta_vs_track: Optional[float] = None
        if track_baseline_by_compound and comp in track_baseline_by_compound:
            b_val, b_cnt = track_baseline_by_compound[comp]
            baseline_sessions = b_cnt
            if b_cnt >= 2:
                baseline_wear = round(b_val, 2)
                if wear_rate is not None:
                    wear_delta_vs_track = round(wear_rate - baseline_wear, 2)

        stints_out.append({
            "stint_number": idx_s,
            "compound": comp,
            "laps_count": len(st),
            "flying_laps": len(fly),
            "pace_slope_ms_per_lap": slope_ms,
            "wear_per_lap_pct": wear_rate,
            "ending_wear_pct": ending_wear,
            "limiting_corner": lim_corner,
            "track_baseline_wear_pct": baseline_wear,
            "baseline_sessions": baseline_sessions,
            "wear_delta_vs_track_pct": wear_delta_vs_track,
        })

    avg_slope_ms: Optional[int] = None
    if weighted_slopes:
        tot_w = sum(w for _, w in weighted_slopes)
        avg_slope_ms = int(round(sum(s * w for s, w in weighted_slopes) / tot_w))

    avg_wear_rate = round(sum(all_wear_deltas) / len(all_wear_deltas), 2) if all_wear_deltas else (
        stints_out[0]["wear_per_lap_pct"] if stints_out else None
    )
    valid_c = [(ck, sum(vals) / len(vals)) for ck, vals in corner_totals.items() if vals]
    limiting_corner = max(valid_c, key=lambda x: x[1])[0].upper() if valid_c else (
        stints_out[0]["limiting_corner"] if stints_out else None
    )

    primary_delta = next(
        (s["wear_delta_vs_track_pct"] for s in stints_out if s["wear_delta_vs_track_pct"] is not None),
        None,
    )

    return {
        "avg_pace_slope_ms_per_lap": avg_slope_ms,
        "avg_wear_per_lap_pct": avg_wear_rate,
        "limiting_corner": limiting_corner,
        "wear_delta_vs_track_pct": primary_delta,
        "stints": stints_out,
    }


def _compute_racecraft(
    player_laps: list[Lap],
    player_result: Optional[SessionResult],
    overtakes_made: int,
    overtakes_suffered: int,
    finish_vs_pace_rank: Optional[int],
    is_race: bool,
) -> dict[str, Any]:
    """Raw factual Racecraft & Start Execution metrics."""
    grid_pos = (
        int(player_result.grid_position)
        if (player_result and player_result.grid_position and player_result.grid_position > 0)
        else None
    )
    finish_pos = (
        int(player_result.finish_position)
        if (player_result and player_result.finish_position and player_result.finish_position > 0)
        else None
    )
    lap1 = next((lp for lp in player_laps if lp.lap_num == 1), None)
    l1_end = int(lap1.end_position) if (lap1 and lap1.end_position and lap1.end_position > 0) else None
    if grid_pos is None and lap1 and lap1.start_position and lap1.start_position > 0:
        grid_pos = int(lap1.start_position)

    lap_1_gain = (grid_pos - l1_end) if (is_race and grid_pos is not None and l1_end is not None) else None
    net_gain = (grid_pos - finish_pos) if (is_race and grid_pos is not None and finish_pos is not None) else None

    return {
        "grid_position": grid_pos,
        "lap_1_end_position": l1_end,
        "lap_1_gain": lap_1_gain,
        "finish_position": finish_pos,
        "net_positions_gained": net_gain,
        "overtakes_made": int(overtakes_made) if is_race else 0,
        "overtakes_suffered": int(overtakes_suffered) if is_race else 0,
        "net_overtakes": int(overtakes_made - overtakes_suffered) if is_race else 0,
        "finish_vs_pace_rank": finish_vs_pace_rank,
    }


def _compute_overall_rating(
    consistency_score: Optional[int],
    pace_score: Optional[int],
    clean_score: Optional[int],
    optimal_score: Optional[int],
    is_race: bool,
) -> dict[str, Any]:
    """Weighted Overall Race Rating (35% Consistency, 35% Pace, 20% Clean Driving, 10% Optimal)."""
    pillars = {
        "consistency": consistency_score,
        "pace": pace_score,
        "clean_driving": clean_score,
        "optimal_execution": optimal_score,
    }
    available = [(k, v, OVERALL_WEIGHTS[k]) for k, v in pillars.items() if v is not None]
    if not is_race or len(available) < 2:
        return {
            "score": None,
            "is_full_rating": False,
            "pillars_used": [k for k, _, _ in available],
            "weights": OVERALL_WEIGHTS,
            "formula": "Overall Race Rating requires a Race/Sprint session with ≥2 scored pillars.",
        }

    total_w = sum(w for _, _, w in available)
    weighted_sum = sum(v * (w / total_w) for _, v, w in available)
    score = _clamp(weighted_sum)
    is_full = len(available) == 4
    terms = " + ".join(
        f"{int(round((w / total_w) * 100))}% {k.replace('_', ' ')} ({v})"
        for k, v, w in available
    )
    return {
        "score": score,
        "is_full_rating": is_full,
        "pillars_used": [k for k, _, _ in available],
        "weights": OVERALL_WEIGHTS,
        "formula": f"{terms} = {score}",
    }


def compute_metrics_for_sessions_batch(
    db: DBSession,
    sessions: list[TelemetrySession],
    track_baseline_map: Optional[dict[tuple[int, bool, str], tuple[float, int]]] = None,
) -> dict[int, dict[str, Any]]:
    """Batch-compute full performance metrics for a list of sessions with zero N+1 queries."""
    if not sessions:
        return {}

    session_ids = [s.id for s in sessions]
    sess_by_id = {s.id: s for s in sessions}

    all_participants = (
        db.query(SessionParticipant)
        .filter(SessionParticipant.session_id.in_(session_ids))
        .all()
    )
    parts_by_session: dict[int, list[SessionParticipant]] = {sid: [] for sid in session_ids}
    player_sp_by_session: dict[int, SessionParticipant] = {}
    all_sp_ids: list[int] = []
    player_sp_ids: list[int] = []

    for sp in all_participants:
        parts_by_session[sp.session_id].append(sp)
        all_sp_ids.append(sp.id)
        if sp.is_player:
            player_sp_by_session[sp.session_id] = sp
            player_sp_ids.append(sp.id)

    results_by_sp: dict[int, SessionResult] = {}
    laps_by_sp: dict[int, list[Lap]] = {spid: [] for spid in all_sp_ids}
    penalties_by_sp: dict[int, list[Penalty]] = {spid: [] for spid in player_sp_ids}
    peak_damage_by_sp: dict[int, float] = {spid: 0.0 for spid in player_sp_ids}
    overtakes_made_by_sess: dict[int, int] = {sid: 0 for sid in session_ids}
    overtakes_suffered_by_sess: dict[int, int] = {sid: 0 for sid in session_ids}

    if all_sp_ids:
        for sr in db.query(SessionResult).filter(SessionResult.session_participant_id.in_(all_sp_ids)).all():
            results_by_sp[sr.session_participant_id] = sr
        for lp in (
            db.query(Lap)
            .filter(Lap.session_participant_id.in_(all_sp_ids))
            .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
            .all()
        ):
            laps_by_sp[lp.session_participant_id].append(lp)

    if player_sp_ids:
        for pen in db.query(Penalty).filter(Penalty.session_participant_id.in_(player_sp_ids)).all():
            penalties_by_sp[pen.session_participant_id].append(pen)

        # Single aggregated query for peak wing/floor/diffuser/sidepod damage per player participant
        dmg_rows = (
            db.query(
                Lap.session_participant_id,
                func.max(CarStateSample.front_left_wing_damage),
                func.max(CarStateSample.front_right_wing_damage),
                func.max(CarStateSample.rear_wing_damage),
                func.max(CarStateSample.floor_damage),
                func.max(CarStateSample.diffuser_damage),
                func.max(CarStateSample.sidepod_damage),
            )
            .join(CarStateSample, CarStateSample.lap_id == Lap.id)
            .filter(Lap.session_participant_id.in_(player_sp_ids))
            .group_by(Lap.session_participant_id)
            .all()
        )
        for spid, flw, frw, rw, flr, dif, sdp in dmg_rows:
            peak_damage_by_sp[spid] = float(
                max(flw or 0, frw or 0, rw or 0, flr or 0, dif or 0, sdp or 0)
            )

        # Overtakes made & suffered from Packet 3 OVERTAKE events
        ovtk_rows = (
            db.query(RaceEvent.session_id, RaceEvent.participant_id, RaceEvent.other_participant_id)
            .filter(
                RaceEvent.session_id.in_(session_ids),
                RaceEvent.event_code == "OVERTAKE",
            )
            .all()
        )
        for sid, pid, opid in ovtk_rows:
            p_sp = player_sp_by_session.get(sid)
            if not p_sp:
                continue
            if pid == p_sp.id:
                overtakes_made_by_sess[sid] += 1
            elif opid == p_sp.id:
                overtakes_suffered_by_sess[sid] += 1

    # If no explicit track baseline was supplied, build one per (track_id, is_race, compound)
    # so race stint wear compares against other races rather than slow qualifying cooldown laps.
    if track_baseline_map is None:
        comp_wear_sessions: dict[tuple[int, bool, str], list[float]] = {}
        for sid, p_sp in player_sp_by_session.items():
            sess = sess_by_id[sid]
            if sess.track_id is None:
                continue
            sess_is_race = is_race_session_type(sess.session_type)
            p_laps = laps_by_sp.get(p_sp.id, [])
            per_comp: dict[str, list[float]] = {}
            for st in _group_laps_into_stints(p_laps):
                cname = next((lp.tyre_compound for lp in st if lp.tyre_compound), None)
                if not cname:
                    continue
                for i in range(1, len(st)):
                    cur_lp, prev_lp = st[i], st[i - 1]
                    if (
                        cur_lp.lap_num == prev_lp.lap_num + 1
                        and cur_lp.max_tyre_wear_pct is not None
                        and prev_lp.max_tyre_wear_pct is not None
                        and cur_lp.max_tyre_wear_pct >= prev_lp.max_tyre_wear_pct - 0.1
                    ):
                        dm = float(cur_lp.max_tyre_wear_pct) - float(prev_lp.max_tyre_wear_pct)
                        if 0.05 <= dm <= 35.0:
                            per_comp.setdefault(cname, []).append(dm)
            for cname, vals in per_comp.items():
                comp_wear_sessions.setdefault((sess.track_id, sess_is_race, cname), []).append(
                    sum(vals) / len(vals)
                )
        track_baseline_map = {
            k: (sum(v) / len(v), len(v)) for k, v in comp_wear_sessions.items()
        }

    out: dict[int, dict[str, Any]] = {}
    for s in sessions:
        p_sp = player_sp_by_session.get(s.id)
        if not p_sp:
            continue
        is_race = is_race_session_type(s.session_type)
        p_laps = laps_by_sp.get(p_sp.id, [])
        p_res = results_by_sp.get(p_sp.id)
        p_pens = penalties_by_sp.get(p_sp.id, [])
        p_dmg = peak_damage_by_sp.get(p_sp.id, 0.0)
        p_fin = (
            int(p_res.finish_position)
            if (p_res and p_res.finish_position and p_res.finish_position > 0)
            else None
        )

        consistency = _compute_consistency(p_laps, is_race=is_race)
        pace = _compute_pace_vs_field(
            player_sp_id=p_sp.id,
            player_finish_pos=p_fin,
            all_participants=parts_by_session.get(s.id, []),
            results_by_sp=results_by_sp,
            laps_by_sp=laps_by_sp,
            is_race=is_race,
        )
        clean_driving = _compute_clean_driving(
            player_laps=p_laps,
            player_result=p_res,
            player_penalties=p_pens,
            peak_damage_pct=p_dmg,
        )
        optimal = _compute_optimal_execution(p_laps)

        track_comp_baseline = (
            {
                cname: val
                for (tid, b_is_race, cname), val in track_baseline_map.items()
                if tid == s.track_id and b_is_race == is_race
            }
            if s.track_id is not None
            else {}
        )
        tyre_mgmt = _compute_tyre_management(
            player_laps=p_laps,
            is_race=is_race,
            track_baseline_by_compound=track_comp_baseline,
        )
        racecraft = _compute_racecraft(
            player_laps=p_laps,
            player_result=p_res,
            overtakes_made=overtakes_made_by_sess.get(s.id, 0),
            overtakes_suffered=overtakes_suffered_by_sess.get(s.id, 0),
            finish_vs_pace_rank=pace.get("finish_vs_pace_rank"),
            is_race=is_race,
        )
        overall = _compute_overall_rating(
            consistency_score=consistency["score"],
            pace_score=pace["score"],
            clean_score=clean_driving["score"],
            optimal_score=optimal["score"],
            is_race=is_race,
        )

        out[s.id] = {
            "session_id": s.id,
            "session_type": s.session_type,
            "is_race": is_race,
            "overall_rating": overall,
            "consistency": consistency,
            "pace_vs_field": pace,
            "clean_driving": clean_driving,
            "optimal_execution": optimal,
            "tyre_management": tyre_mgmt,
            "racecraft": racecraft,
        }

    return out


def compute_session_metrics(db: DBSession, session: TelemetrySession) -> dict[str, Any]:
    """Compute metrics for a single session, pulling same-track sessions for compound wear baselines."""
    peer_sessions = [session]
    if session.track_id is not None:
        others = (
            db.query(TelemetrySession)
            .filter(
                TelemetrySession.track_id == session.track_id,
                TelemetrySession.id != session.id,
                TelemetrySession.is_archived == False,  # noqa: E712
            )
            .all()
        )
        peer_sessions = [session, *others]

    batch = compute_metrics_for_sessions_batch(db, peer_sessions)
    return batch.get(
        session.id,
        {
            "session_id": session.id,
            "session_type": session.session_type,
            "is_race": is_race_session_type(session.session_type),
            "overall_rating": {"score": None, "is_full_rating": False, "pillars_used": [], "weights": OVERALL_WEIGHTS, "formula": "No player telemetry recorded."},
            "consistency": {"score": None, "std_dev_ms": None, "cv_pct": None, "median_lap_ms": None, "clean_laps_count": 0, "stints_evaluated": 0, "low_sample": True, "formula": "No laps recorded."},
            "pace_vs_field": {"score": None, "pace_rank": None, "ranked_cars": 0, "player_median_ms": None, "benchmark_median_ms": None, "benchmark_label": None, "gap_to_winner_ms": None, "gap_to_winner_pct": None, "gap_to_field_median_pct": None, "finish_vs_pace_rank": None, "formula": "No field pace recorded."},
            "clean_driving": {"score": None, "penalty_seconds": 0, "collision_warnings": 0, "other_warnings": 0, "total_warnings": 0, "invalid_laps": 0, "peak_damage_pct": 0.0, "flashbacks": 0, "is_clean_race": False, "formula": "No telemetry recorded."},
            "optimal_execution": {"score": None, "best_lap_ms": None, "theoretical_best_ms": None, "gap_ms": None, "gap_pct": None, "efficiency_pct": None, "best_s1_ms": None, "best_s2_ms": None, "best_s3_ms": None, "formula": "No sector times recorded."},
            "tyre_management": {"avg_pace_slope_ms_per_lap": None, "avg_wear_per_lap_pct": None, "limiting_corner": None, "wear_delta_vs_track_pct": None, "stints": []},
            "racecraft": {"grid_position": None, "lap_1_end_position": None, "lap_1_gain": None, "finish_position": None, "net_positions_gained": None, "overtakes_made": 0, "overtakes_suffered": 0, "net_overtakes": 0, "finish_vs_pace_rank": None},
        },
    )
