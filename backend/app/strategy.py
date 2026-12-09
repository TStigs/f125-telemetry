"""Deterministic motorsport strategy forecaster & What-If simulator.

Shared by both:
- Live Pit Wall Strategy Advisor (GET /api/live/strategy) — zero DB writes, works for live UDP & replay
- Post-Session Strategy Evaluator & What-If Simulator (GET /api/sessions/{id}/strategy/forecast,
  POST /api/sessions/{id}/strategy/simulate)

All calculations are transparent, deterministic, fuel-corrected, and expose explicit data-source
confidence badges (`live_session`, `track_history`, `field_and_prior`) plus formula breakdowns.
"""

from __future__ import annotations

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
    Session as TelemetrySession,
    SessionCondition,
    SessionParticipant,
    TyreStint,
)

DEFAULT_FUEL_EFFECT_S_PER_KG = 0.033
DEFAULT_FUEL_BURN_KG_PER_LAP = 1.45
SC_PIT_LOSS_FACTOR = 0.56
VSC_PIT_LOSS_FACTOR = 0.70

DRY_COMPOUNDS = ("Soft", "Medium", "Hard")
ALL_COMPOUNDS = ("Soft", "Medium", "Hard", "Inter", "Wet")

# Relative deterministic priors anchored to Medium = 0 ms, wear_mult = 1.0
COMPOUND_PRIORS: dict[str, dict[str, float]] = {
    "Soft": {
        "pace_offset_ms": -550.0,
        "wear_mult": 1.48,
        "default_wear_per_lap": 5.6,
        "deg_ms_per_pct": 28.0,
        "cliff_wear_pct": 62.0,
        "cliff_quad_ms": 5.5,
    },
    "Medium": {
        "pace_offset_ms": 0.0,
        "wear_mult": 1.00,
        "default_wear_per_lap": 3.8,
        "deg_ms_per_pct": 20.0,
        "cliff_wear_pct": 68.0,
        "cliff_quad_ms": 4.2,
    },
    "Hard": {
        "pace_offset_ms": 520.0,
        "wear_mult": 0.72,
        "default_wear_per_lap": 2.7,
        "deg_ms_per_pct": 14.0,
        "cliff_wear_pct": 75.0,
        "cliff_quad_ms": 3.2,
    },
    "Inter": {
        "pace_offset_ms": 4200.0,
        "wear_mult": 1.15,
        "default_wear_per_lap": 4.2,
        "deg_ms_per_pct": 22.0,
        "cliff_wear_pct": 65.0,
        "cliff_quad_ms": 4.0,
    },
    "Wet": {
        "pace_offset_ms": 8400.0,
        "wear_mult": 1.05,
        "default_wear_per_lap": 3.6,
        "deg_ms_per_pct": 18.0,
        "cliff_wear_pct": 70.0,
        "cliff_quad_ms": 3.5,
    },
}


def normalize_compound(raw: Optional[str]) -> str:
    """Normalize visual or Pirelli C-compound names to Soft/Medium/Hard/Inter/Wet."""
    c = (raw or "").strip().lower()
    if "inter" in c:
        return "Inter"
    if "wet" in c:
        return "Wet"
    if "soft" in c or c in ("s", "c4", "c5", "c6"):
        return "Soft"
    if "hard" in c or c in ("h", "c1", "c2"):
        return "Hard"
    if "med" in c or c in ("m", "c3"):
        return "Medium"
    return "Medium"


def is_dry_compound(compound: str) -> bool:
    return normalize_compound(compound) in DRY_COMPOUNDS


def rain_penalty_and_wear_mult(compound: str, rain_pct: float) -> tuple[float, float]:
    """Return (extra_lap_time_ms_vs_dry_baseline, wear_multiplier) at rain % (0..100).

    Calibrated to F1 25/26 crossover physics:
    - Slick ↔ Inter crossover at ~24% rain
    - Inter ↔ Wet crossover at ~64% rain
    - At 55% rain, Inters gain ~13s/lap over Slicks (justifying stopping for ≥3 wet laps)
    """
    comp = normalize_compound(compound)
    r = max(0.0, min(100.0, float(rain_pct or 0.0)))

    if comp in DRY_COMPOUNDS:
        if r <= 8.0:
            return 0.0, 1.0
        if r <= 20.0:
            return (r - 8.0) * 175.0, 0.98  # up to +2.1s at 20%
        if r <= 30.0:
            return 2100.0 + (r - 20.0) * 520.0, 0.95  # +7.3s at 30%
        if r <= 55.0:
            return 7300.0 + (r - 30.0) * 520.0, 0.92  # +20.3s at 55%
        return 20300.0 + (r - 55.0) * 620.0, 0.90

    if comp == "Inter":
        if r < 12.0:
            return 5800.0 + (12.0 - r) * 190.0, 1.70  # +8.1s bone dry + heavy graining
        if r < 24.0:
            return 4100.0 + (24.0 - r) * 140.0, 1.25  # +4.1s at 24% crossover
        if r <= 60.0:
            return 4100.0 + (r - 24.0) * 65.0, 1.00  # +4.1s -> +6.4s optimal Inter band
        if r <= 75.0:
            return 6440.0 + (r - 60.0) * 440.0, 0.96  # +13.0s at 75% (aquaplaning)
        return 13040.0 + (r - 75.0) * 520.0, 0.92

    # Wet tyre
    if r < 25.0:
        return 11800.0 + (25.0 - r) * 180.0, 1.90
    if r < 60.0:
        return 8200.0 + (60.0 - r) * 100.0, 1.30
    if r <= 85.0:
        return 8200.0 + (r - 60.0) * 55.0, 1.00  # beats Inter right above ~64%
    return 9575.0 + (r - 85.0) * 80.0, 0.96


def _ols_slope_intercept(xs: list[float], ys: list[float]) -> Optional[tuple[float, float]]:
    if len(xs) < 2 or len(xs) != len(ys):
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    ss_xx = sum((x - mx) ** 2 for x in xs)
    if ss_xx < 1e-6:
        return None
    ss_xy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = ss_xy / ss_xx
    intercept = my - slope * mx
    return slope, intercept


def _clean_laps_trim(laps: list[dict[str, Any]], is_race: bool = True) -> list[dict[str, Any]]:
    cand = [
        lp for lp in laps
        if lp.get("lap_time_ms")
        and lp["lap_time_ms"] > 15000
        and not lp.get("is_pit_in")
        and not lp.get("is_pit_out")
        and (not is_race or int(lp.get("lap_num") or 0) > 1)
    ]
    if not cand:
        return []
    med = statistics.median(float(lp["lap_time_ms"]) for lp in cand)
    return [lp for lp in cand if float(lp["lap_time_ms"]) <= med * 1.07]


def _load_track_history_baselines(
    db: Optional[DBSession],
    track_id: Optional[int],
    exclude_session_id: Optional[int] = None,
    fuel_effect_ms_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG * 1000.0,
) -> dict[str, dict[str, Any]]:
    """Aggregate player's historical race wear rate & relative pace per compound at track_id."""
    if db is None or track_id is None:
        return {}

    q = (
        db.query(TelemetrySession)
        .filter(
            TelemetrySession.track_id == track_id,
            TelemetrySession.is_archived == False,  # noqa: E712
        )
    )
    if exclude_session_id is not None:
        q = q.filter(TelemetrySession.id != exclude_session_id)
    hist_sessions = [s for s in q.all() if is_race_session_type(s.session_type)]
    if not hist_sessions:
        return {}

    hist_sids = [s.id for s in hist_sessions]
    player_sps = (
        db.query(SessionParticipant)
        .filter(
            SessionParticipant.session_id.in_(hist_sids),
            SessionParticipant.is_player == True,  # noqa: E712
        )
        .all()
    )
    if not player_sps:
        return {}

    sp_ids = [sp.id for sp in player_sps]
    all_laps = (
        db.query(Lap)
        .filter(Lap.session_participant_id.in_(sp_ids))
        .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
        .all()
    )

    wear_deltas_by_comp: dict[str, list[float]] = {}
    pace_by_comp: dict[str, list[float]] = {}
    sessions_by_comp: dict[str, set[int]] = {}
    sp_to_sid = {sp.id: sp.session_id for sp in player_sps}

    laps_by_sp: dict[int, list[Lap]] = {}
    for lp in all_laps:
        laps_by_sp.setdefault(lp.session_participant_id, []).append(lp)

    for sp_id, sp_laps in laps_by_sp.items():
        sid = sp_to_sid[sp_id]
        prev: Optional[Lap] = None
        for lp in sp_laps:
            comp = normalize_compound(lp.tyre_compound) if lp.tyre_compound else None
            if (
                comp
                and prev is not None
                and prev.tyre_compound
                and normalize_compound(prev.tyre_compound) == comp
                and lp.lap_num == prev.lap_num + 1
                and lp.max_tyre_wear_pct is not None
                and prev.max_tyre_wear_pct is not None
                and lp.max_tyre_wear_pct >= prev.max_tyre_wear_pct - 0.1
            ):
                dw = float(lp.max_tyre_wear_pct) - float(prev.max_tyre_wear_pct)
                if 0.2 <= dw <= 20.0:
                    wear_deltas_by_comp.setdefault(comp, []).append(dw)
                    sessions_by_comp.setdefault(comp, set()).add(sid)

            if (
                comp
                and lp.lap_status == "completed"
                and lp.lap_time_ms
                and lp.lap_time_ms > 15000
                and not lp.is_pit_in_lap
                and not lp.is_pit_out_lap
                and lp.lap_num > 1
            ):
                fuel_kg = float(lp.fuel_start_kg) if lp.fuel_start_kg is not None else 0.0
                if fuel_kg > 0 and lp.fuel_end_kg is not None:
                    fuel_kg = 0.5 * (fuel_kg + float(lp.fuel_end_kg))
                corr = float(lp.lap_time_ms) - fuel_kg * fuel_effect_ms_per_kg
                pace_by_comp.setdefault(comp, []).append(corr)
                sessions_by_comp.setdefault(comp, set()).add(sid)
            prev = lp

    out: dict[str, dict[str, Any]] = {}
    for comp in ALL_COMPOUNDS:
        w_list = wear_deltas_by_comp.get(comp, [])
        p_list = pace_by_comp.get(comp, [])
        if w_list or p_list:
            out[comp] = {
                "wear_per_lap": sum(w_list) / len(w_list) if w_list else None,
                "median_zero_fuel_ms": statistics.median(p_list) if len(p_list) >= 2 else None,
                "sample_laps": max(len(w_list), len(p_list)),
                "session_count": len(sessions_by_comp.get(comp, set())),
            }
    return out


def estimate_compound_models(
    player_laps: list[dict[str, Any]],
    rival_compound_medians: Optional[dict[str, float]] = None,
    track_history: Optional[dict[str, dict[str, Any]]] = None,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    fallback_lap_ms: float = 90000.0,
) -> dict[str, dict[str, Any]]:
    """Build deterministic 3-tier pace & wear models for Soft/Medium/Hard/Inter/Wet."""
    fuel_ms_per_kg = float(fuel_effect_s_per_kg) * 1000.0
    clean = _clean_laps_trim(player_laps, is_race=True)

    # Group clean player laps by normalized compound
    by_comp: dict[str, list[dict[str, Any]]] = {}
    for lp in clean:
        comp = normalize_compound(lp.get("compound"))
        by_comp.setdefault(comp, []).append(lp)

    # Consecutive within-stint wear deltas from ALL chronological player laps
    ordered = sorted(player_laps, key=lambda x: int(x.get("lap_num") or 0))
    obs_wear_deltas: dict[str, list[float]] = {}
    for i in range(1, len(ordered)):
        cur, prv = ordered[i], ordered[i - 1]
        c_cur = normalize_compound(cur.get("compound"))
        c_prv = normalize_compound(prv.get("compound"))
        if (
            c_cur == c_prv
            and int(cur.get("lap_num") or 0) == int(prv.get("lap_num") or 0) + 1
            and cur.get("max_wear_pct") is not None
            and prv.get("max_wear_pct") is not None
            and float(cur["max_wear_pct"]) >= float(prv["max_wear_pct"]) - 0.1
        ):
            dw = float(cur["max_wear_pct"]) - float(prv["max_wear_pct"])
            if 0.2 <= dw <= 20.0:
                obs_wear_deltas.setdefault(c_cur, []).append(dw)

    # Anchor player's implied Medium zero-fuel zero-wear pace & wear rate
    medium_pace_anchors: list[float] = []
    medium_wear_anchors: list[float] = []

    observed_fits: dict[str, dict[str, Any]] = {}
    for comp, claps in by_comp.items():
        prior = COMPOUND_PRIORS[comp]
        xs: list[float] = []
        ys: list[float] = []
        for lp in claps:
            fuel_kg = float(lp.get("fuel_mid_kg") or 0.0)
            corr_ms = float(lp["lap_time_ms"]) - fuel_kg * fuel_ms_per_kg
            w = float(lp.get("max_wear_pct") or 0.0)
            xs.append(w)
            ys.append(corr_ms)

        w_deltas = obs_wear_deltas.get(comp, [])
        wear_rate = sum(w_deltas) / len(w_deltas) if w_deltas else None
        if wear_rate is None and claps:
            # Estimate from single-lap wear / age if available
            first_w = [
                float(lp["max_wear_pct"]) / max(1, int(lp.get("tyre_age_laps") or 1))
                for lp in claps
                if lp.get("max_wear_pct") is not None and float(lp["max_wear_pct"]) > 0.3
            ]
            if first_w:
                wear_rate = max(0.5, min(15.0, statistics.median(first_w)))

        deg_ms_per_pct = prior["deg_ms_per_pct"]
        base_ms: float
        used_ols = False
        if len(xs) >= 3 and (max(xs) - min(xs)) >= 3.0:
            fit = _ols_slope_intercept(xs, ys)
            if fit is not None:
                raw_slope, raw_intercept = fit
                # Clamp slope to physically sensible non-negative tyre degradation
                if 2.0 <= raw_slope <= 115.0:
                    deg_ms_per_pct = raw_slope
                    base_ms = raw_intercept
                    used_ols = True
                else:
                    deg_ms_per_pct = max(6.0, min(95.0, 0.35 * max(0.0, raw_slope) + 0.65 * prior["deg_ms_per_pct"]))
                    base_ms = statistics.median(y - deg_ms_per_pct * x for x, y in zip(xs, ys))
            else:
                base_ms = statistics.median(y - deg_ms_per_pct * x for x, y in zip(xs, ys))
        else:
            base_ms = statistics.median(y - deg_ms_per_pct * x for x, y in zip(xs, ys))

        observed_fits[comp] = {
            "base_zero_fuel_ms": base_ms,
            "deg_ms_per_pct": deg_ms_per_pct,
            "wear_per_lap": wear_rate,
            "clean_laps": len(claps),
            "used_ols": used_ols,
        }
        if comp in DRY_COMPOUNDS:
            medium_pace_anchors.append(base_ms - prior["pace_offset_ms"])
            if wear_rate is not None and prior["wear_mult"] > 0:
                medium_wear_anchors.append(wear_rate / prior["wear_mult"])

    med_base_anchor = (
        sum(medium_pace_anchors) / len(medium_pace_anchors)
        if medium_pace_anchors
        else float(fallback_lap_ms) - 400.0
    )
    med_wear_anchor = (
        sum(medium_wear_anchors) / len(medium_wear_anchors)
        if medium_wear_anchors
        else COMPOUND_PRIORS["Medium"]["default_wear_per_lap"]
    )

    # Derive rival compound deltas if available
    rival_offsets: dict[str, float] = {}
    if rival_compound_medians:
        if "Medium" in rival_compound_medians:
            ref_med = rival_compound_medians["Medium"]
            for c_name, val in rival_compound_medians.items():
                if c_name in DRY_COMPOUNDS:
                    delta = max(-1800.0, min(1800.0, val - ref_med))
                    rival_offsets[c_name] = delta

    models: dict[str, dict[str, Any]] = {}
    for comp in ALL_COMPOUNDS:
        prior = COMPOUND_PRIORS[comp]
        obs = observed_fits.get(comp)
        hist = (track_history or {}).get(comp)

        if obs and obs["clean_laps"] >= 3:
            w_rate = obs["wear_per_lap"] or (
                hist["wear_per_lap"] if (hist and hist.get("wear_per_lap")) else med_wear_anchor * prior["wear_mult"]
            )
            conf = "high" if obs["clean_laps"] >= 5 else "medium"
            source = "live_session"
            base_ms = obs["base_zero_fuel_ms"]
            deg_pct = obs["deg_ms_per_pct"]
            note = (
                f"Observed {obs['clean_laps']} clean laps ({'OLS fit' if obs['used_ols'] else 'blended slope'}): "
                f"{w_rate:.2f}%/L wear, +{deg_pct * w_rate / 1000:.3f}s/L deg (fuel-corrected at {fuel_effect_s_per_kg:.3f}s/kg)"
            )
        elif obs and obs["clean_laps"] >= 1:
            w_rate = obs["wear_per_lap"] or (
                hist["wear_per_lap"] if (hist and hist.get("wear_per_lap")) else med_wear_anchor * prior["wear_mult"]
            )
            conf = "medium" if hist else "low"
            source = "live_session" if obs["clean_laps"] >= 2 else "field_and_prior"
            base_ms = obs["base_zero_fuel_ms"]
            deg_pct = prior["deg_ms_per_pct"]
            note = (
                f"Early stint ({obs['clean_laps']} clean lap{'s' if obs['clean_laps'] != 1 else ''}): "
                f"{w_rate:.2f}%/L wear, prior deg curve (+{deg_pct * w_rate / 1000:.3f}s/L)"
            )
        elif hist and hist.get("wear_per_lap"):
            w_rate = float(hist["wear_per_lap"])
            offset = prior["pace_offset_ms"]
            if comp in rival_offsets:
                offset = 0.5 * rival_offsets[comp] + 0.5 * offset
            base_ms = med_base_anchor + offset
            deg_pct = prior["deg_ms_per_pct"]
            conf = "medium"
            source = "track_history"
            note = (
                f"Track history ({hist['session_count']} prior race{'s' if hist['session_count'] != 1 else ''}): "
                f"{w_rate:.2f}%/L wear, offset {offset / 1000:+.2f}s vs Medium"
            )
        else:
            w_rate = med_wear_anchor * prior["wear_mult"]
            if comp in rival_offsets and comp in DRY_COMPOUNDS:
                offset = 0.55 * rival_offsets[comp] + 0.45 * prior["pace_offset_ms"]
                source_txt = "Rival field delta + Pirelli prior"
            else:
                offset = prior["pace_offset_ms"]
                source_txt = "Pirelli compound prior"
            base_ms = med_base_anchor + (0.0 if comp in ("Inter", "Wet") else offset)
            deg_pct = prior["deg_ms_per_pct"]
            conf = "low"
            source = "field_and_prior"
            note = (
                f"{source_txt}: est. {w_rate:.2f}%/L wear, "
                f"{offset / 1000:+.2f}s vs Medium anchor"
            )

        models[comp] = {
            "compound": comp,
            "base_zero_fuel_ms": round(base_ms, 1),
            "deg_ms_per_pct": round(deg_pct, 2),
            "deg_ms_per_lap": round(deg_pct * w_rate, 1),
            "wear_pct_per_lap": round(max(0.4, min(22.0, w_rate)), 2),
            "cliff_wear_pct": prior["cliff_wear_pct"],
            "cliff_quad_ms": prior["cliff_quad_ms"],
            "source": source,
            "confidence": conf,
            "clean_laps": obs["clean_laps"] if obs else 0,
            "formula_note": note,
        }

    return models


def simulate_race_plan(
    *,
    start_lap: int,
    total_laps: int,
    starting_compound: str,
    starting_wear_pct: float,
    starting_fuel_kg: float,
    fuel_burn_kg_per_lap: float,
    stops: list[dict[str, Any]],
    compound_models: dict[str, dict[str, Any]],
    pit_loss_s: float,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    already_used_compounds: Optional[list[str]] = None,
    rain_by_lap: Optional[dict[int, float]] = None,
    sc_by_lap: Optional[dict[int, str]] = None,
    traffic_penalty_per_stop_ms: float = 0.0,
) -> dict[str, Any]:
    """Deterministically simulate lap-by-lap race time & tyre wear for a stop plan."""
    clean_stops = sorted(
        [
            {"lap": int(st["lap"]), "compound": normalize_compound(st["compound"])}
            for st in stops
            if start_lap <= int(st["lap"]) < total_laps
        ],
        key=lambda x: x["lap"],
    )
    # Deduplicate same-lap stops (keep latest chosen compound)
    stop_map: dict[int, str] = {}
    for st in clean_stops:
        stop_map[st["lap"]] = st["compound"]

    cur_comp = normalize_compound(starting_compound)
    cur_wear = max(0.0, min(100.0, float(starting_wear_pct or 0.0)))
    fuel_kg = max(0.0, float(starting_fuel_kg or 0.0))
    fuel_ms_per_kg = float(fuel_effect_s_per_kg) * 1000.0

    used_compounds: set[str] = {normalize_compound(c) for c in (already_used_compounds or []) if c}
    used_compounds.add(cur_comp)

    cumulative_ms = 0.0
    lap_series: list[dict[str, Any]] = []
    stint_peaks: list[dict[str, Any]] = []
    stint_start_lap = start_lap
    stint_peak_wear = cur_wear
    total_pit_loss_ms = 0.0
    stint_sequence = [cur_comp]

    for lap_num in range(start_lap, total_laps + 1):
        m = compound_models[cur_comp]
        rain_pct = float((rain_by_lap or {}).get(lap_num, 0.0))
        sc_mode = str((sc_by_lap or {}).get(lap_num, "none")).lower()

        rain_pen_ms, rain_wear_mult = rain_penalty_and_wear_mult(cur_comp, rain_pct)
        # SC/VSC slows lap & saves ~40%/20% tyre wear
        sc_wear_mult = 0.55 if sc_mode == "sc" else (0.78 if sc_mode == "vsc" else 1.0)
        sc_lap_add_ms = 24000.0 if sc_mode == "sc" else (11000.0 if sc_mode == "vsc" else 0.0)

        wear_delta = m["wear_pct_per_lap"] * rain_wear_mult * sc_wear_mult
        mid_wear = min(100.0, cur_wear + 0.5 * wear_delta)
        end_wear = min(100.0, cur_wear + wear_delta)
        stint_peak_wear = max(stint_peak_wear, end_wear)

        mid_fuel = max(0.0, fuel_kg - 0.5 * fuel_burn_kg_per_lap)
        fuel_kg = max(0.0, fuel_kg - fuel_burn_kg_per_lap)

        deg_ms = m["deg_ms_per_pct"] * mid_wear
        cliff_over = max(0.0, mid_wear - m["cliff_wear_pct"])
        cliff_ms = m["cliff_quad_ms"] * (cliff_over ** 2)

        lap_ms = (
            m["base_zero_fuel_ms"]
            + mid_fuel * fuel_ms_per_kg
            + deg_ms
            + cliff_ms
            + rain_pen_ms
            + sc_lap_add_ms
        )

        is_pit_lap = lap_num in stop_map
        pit_add_ms = 0.0
        next_comp: Optional[str] = None
        if is_pit_lap:
            factor = SC_PIT_LOSS_FACTOR if sc_mode == "sc" else (VSC_PIT_LOSS_FACTOR if sc_mode == "vsc" else 1.0)
            pit_add_ms = pit_loss_s * 1000.0 * factor + traffic_penalty_per_stop_ms
            total_pit_loss_ms += pit_add_ms
            lap_ms += pit_add_ms
            next_comp = stop_map[lap_num]

        cumulative_ms += lap_ms
        lap_series.append({
            "lap_num": lap_num,
            "compound": cur_comp,
            "lap_time_ms": int(round(lap_ms)),
            "cumulative_ms": int(round(cumulative_ms)),
            "wear_end_pct": round(end_wear, 1),
            "fuel_end_kg": round(fuel_kg, 2),
            "rain_pct": round(rain_pct, 1),
            "sc_mode": sc_mode,
            "is_pit_lap": is_pit_lap,
            "pit_to_compound": next_comp,
            "pit_loss_ms": int(round(pit_add_ms)) if is_pit_lap else 0,
            "over_cliff": end_wear >= m["cliff_wear_pct"],
        })

        if is_pit_lap and next_comp is not None:
            stint_peaks.append({
                "compound": cur_comp,
                "start_lap": stint_start_lap,
                "end_lap": lap_num,
                "laps": lap_num - stint_start_lap + 1,
                "peak_wear_pct": round(stint_peak_wear, 1),
                "cliff_wear_pct": m["cliff_wear_pct"],
            })
            cur_comp = next_comp
            cur_wear = 0.0
            stint_start_lap = lap_num + 1
            stint_peak_wear = 0.0
            used_compounds.add(cur_comp)
            stint_sequence.append(cur_comp)
        else:
            cur_wear = end_wear

    if start_lap <= total_laps:
        stint_peaks.append({
            "compound": cur_comp,
            "start_lap": stint_start_lap,
            "end_lap": total_laps,
            "laps": total_laps - stint_start_lap + 1,
            "peak_wear_pct": round(stint_peak_wear, 1),
            "cliff_wear_pct": compound_models[cur_comp]["cliff_wear_pct"],
        })

    used_wet = bool(used_compounds & {"Inter", "Wet"})
    used_dry_count = len(used_compounds & set(DRY_COMPOUNDS))
    is_legal_compounds = used_wet or used_dry_count >= 2
    max_wear_any = max((s["peak_wear_pct"] for s in stint_peaks), default=0.0)

    label_parts = [c[0] for c in stint_sequence]
    stop_laps_str = ", ".join(f"L{lap}" for lap in sorted(stop_map.keys()))
    label = f"{' → '.join(label_parts)}" + (f" (Pit {stop_laps_str})" if stop_laps_str else " (No further stops)")

    return {
        "label": label,
        "sequence": stint_sequence,
        "stops": [{"lap": lp, "compound": stop_map[lp]} for lp in sorted(stop_map.keys())],
        "num_stops": len(stop_map),
        "total_time_ms": int(round(cumulative_ms)),
        "total_pit_loss_ms": int(round(total_pit_loss_ms)),
        "max_wear_pct": round(max_wear_any, 1),
        "is_legal_compounds": is_legal_compounds,
        "stints": stint_peaks,
        "laps": lap_series,
    }


def rank_strategy_plans(
    *,
    start_lap: int,
    total_laps: int,
    starting_compound: str,
    starting_wear_pct: float,
    starting_fuel_kg: float,
    fuel_burn_kg_per_lap: float,
    compound_models: dict[str, dict[str, Any]],
    pit_loss_s: float,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    already_used_compounds: Optional[list[str]] = None,
    rain_by_lap: Optional[dict[int, float]] = None,
    sc_by_lap: Optional[dict[int, str]] = None,
    require_two_compounds: bool = True,
    max_results: int = 5,
) -> dict[str, Any]:
    """Enumerate and rank candidate 0-stop, 1-stop, and 2-stop race strategies."""
    rem_laps = max(0, total_laps - start_lap + 1)
    if rem_laps <= 0:
        return {"plans": [], "best_plan": None, "pit_window": None}

    cur_comp = normalize_compound(starting_compound)
    used_before = {normalize_compound(c) for c in (already_used_compounds or []) if c}
    used_before.add(cur_comp)

    peak_rain = max((float(v) for v in (rain_by_lap or {}).values()), default=0.0)
    has_rain = peak_rain >= 20.0
    candidate_compounds = list(ALL_COMPOUNDS) if has_rain else list(DRY_COMPOUNDS)
    if has_rain and peak_rain < 58.0:
        candidate_compounds = ["Soft", "Medium", "Hard", "Inter"]

    best_by_seq: dict[tuple[str, ...], dict[str, Any]] = {}
    one_stop_curve: dict[int, int] = {}

    def _consider(stops_list: list[dict[str, Any]]) -> None:
        res = simulate_race_plan(
            start_lap=start_lap,
            total_laps=total_laps,
            starting_compound=cur_comp,
            starting_wear_pct=starting_wear_pct,
            starting_fuel_kg=starting_fuel_kg,
            fuel_burn_kg_per_lap=fuel_burn_kg_per_lap,
            stops=stops_list,
            compound_models=compound_models,
            pit_loss_s=pit_loss_s,
            fuel_effect_s_per_kg=fuel_effect_s_per_kg,
            already_used_compounds=list(used_before),
            rain_by_lap=rain_by_lap,
            sc_by_lap=sc_by_lap,
        )
        if require_two_compounds and not res["is_legal_compounds"]:
            return
        # Soft reject extreme >96% wear blowout plans if a safer one exists
        seq_key = tuple(res["sequence"])
        prev = best_by_seq.get(seq_key)
        if prev is None or res["total_time_ms"] < prev["total_time_ms"]:
            best_by_seq[seq_key] = res
        if len(stops_list) == 1:
            p_lap = int(stops_list[0]["lap"])
            if p_lap not in one_stop_curve or res["total_time_ms"] < one_stop_curve[p_lap]:
                one_stop_curve[p_lap] = res["total_time_ms"]

    # 0-stop (only legal if 2 compounds already used or wet/sprint rule off)
    _consider([])

    # 1-stop sweep
    min_stint = 2 if total_laps >= 8 else 1
    first_pit_min = start_lap if start_lap > 1 else min(total_laps - 1, max(1, min_stint))
    last_pit_max = max(first_pit_min, total_laps - min_stint)
    if rem_laps >= 2:
        step_1 = 1 if rem_laps <= 40 else 2
        for pit_l in range(first_pit_min, last_pit_max + 1, step_1):
            for c_next in candidate_compounds:
                _consider([{"lap": pit_l, "compound": c_next}])

    # 2-stop sweep (coarse enough to stay instantaneous on 70-lap races)
    if rem_laps >= 7:
        step_2 = 1 if rem_laps <= 16 else (2 if rem_laps <= 32 else 4)
        for p1 in range(first_pit_min, total_laps - 3, step_2):
            for p2 in range(p1 + max(2, step_2), total_laps - 1, step_2):
                for c1 in candidate_compounds:
                    for c2 in candidate_compounds:
                        # Skip identical 3-compound dry sequences (e.g. S-S-S) immediately
                        if require_two_compounds and not has_rain and len(used_before | {c1, c2}) < 2:
                            continue
                        _consider([{"lap": p1, "compound": c1}, {"lap": p2, "compound": c2}])

    ranked = sorted(best_by_seq.values(), key=lambda r: r["total_time_ms"])
    if not ranked and require_two_compounds:
        # Very short race / final lap fallback: allow 0-stop so UI always gets a valid baseline
        return rank_strategy_plans(
            start_lap=start_lap,
            total_laps=total_laps,
            starting_compound=cur_comp,
            starting_wear_pct=starting_wear_pct,
            starting_fuel_kg=starting_fuel_kg,
            fuel_burn_kg_per_lap=fuel_burn_kg_per_lap,
            compound_models=compound_models,
            pit_loss_s=pit_loss_s,
            fuel_effect_s_per_kg=fuel_effect_s_per_kg,
            already_used_compounds=list(used_before),
            rain_by_lap=rain_by_lap,
            sc_by_lap=sc_by_lap,
            require_two_compounds=False,
            max_results=max_results,
        )

    best = ranked[0] if ranked else None
    best_ms = best["total_time_ms"] if best else 0
    compact_plans: list[dict[str, Any]] = []
    for idx, p in enumerate(ranked[:max_results], start=1):
        compact_plans.append({
            "rank": idx,
            "label": p["label"],
            "sequence": p["sequence"],
            "stops": p["stops"],
            "num_stops": p["num_stops"],
            "total_time_ms": p["total_time_ms"],
            "delta_to_best_ms": p["total_time_ms"] - best_ms,
            "total_pit_loss_ms": p["total_pit_loss_ms"],
            "max_wear_pct": p["max_wear_pct"],
            "is_legal_compounds": p["is_legal_compounds"],
            "stints": p["stints"],
        })

    # Derive pit window from best plan's first stop (all 1-stop laps within +1.5s if 1-stop)
    pit_window: Optional[dict[str, Any]] = None
    if best and best["stops"]:
        ideal = int(best["stops"][0]["lap"])
        if one_stop_curve and best["num_stops"] == 1:
            min_1s = min(one_stop_curve.values())
            near = sorted(lp for lp, t_ms in one_stop_curve.items() if t_ms <= min_1s + 1500)
            earliest = near[0] if near else max(start_lap, ideal - 2)
            latest = near[-1] if near else min(total_laps - 1, ideal + 2)
        else:
            earliest = max(start_lap, ideal - 2)
            latest = min(total_laps - 1, ideal + 2)
        pit_window = {
            "earliest_lap": earliest,
            "ideal_lap": ideal,
            "latest_lap": latest,
            "target_compound": best["stops"][0]["compound"],
        }

    return {
        "plans": compact_plans,
        "best_plan": best,
        "pit_window": pit_window,
        "one_stop_curve": [
            {"lap": lp, "total_time_ms": t_ms, "delta_ms": t_ms - min(one_stop_curve.values())}
            for lp, t_ms in sorted(one_stop_curve.items())
        ] if one_stop_curve else [],
    }


def _compute_undercut_overcut_pair(
    rival_ahead: Optional[dict[str, Any]],
    rival_behind: Optional[dict[str, Any]],
    player_compound: str,
    player_wear_pct: float,
    target_new_compound: str,
    compound_models: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Estimate undercut attack vs. rival ahead and undercut defense vs. rival behind."""
    p_mod = compound_models[normalize_compound(player_compound)]
    n_mod = compound_models[normalize_compound(target_new_compound)]

    # Fresh tyre pace gain over player's current worn tyre (2-lap out-lap + prime lap net)
    player_old_deg_ms = p_mod["deg_ms_per_pct"] * player_wear_pct + p_mod["cliff_quad_ms"] * (
        max(0.0, player_wear_pct - p_mod["cliff_wear_pct"]) ** 2
    )
    compound_delta_ms = p_mod["base_zero_fuel_ms"] - n_mod["base_zero_fuel_ms"]
    # Conservative out-lap warmup penalty (-350 ms)
    fresh_gain_1lap_ms = player_old_deg_ms + compound_delta_ms - 350.0

    attack: Optional[dict[str, Any]] = None
    if rival_ahead and rival_ahead.get("gap_ms") and int(rival_ahead["gap_ms"]) > 0:
        gap_ms = int(rival_ahead["gap_ms"])
        r_comp = normalize_compound(rival_ahead.get("compound") or player_compound)
        r_age = int(rival_ahead.get("age_laps") or 0)
        r_mod = compound_models[r_comp]
        est_r_wear = min(90.0, r_age * r_mod["wear_pct_per_lap"])
        r_deg_ms = r_mod["deg_ms_per_pct"] * est_r_wear
        # Net 1-lap undercut gain if we pit 1 lap before rival ahead
        net_1l_gain_ms = int(round(r_deg_ms + (r_mod["base_zero_fuel_ms"] - n_mod["base_zero_fuel_ms"]) - 350.0))
        net_2l_gain_ms = int(round(net_1l_gain_ms + r_deg_ms * 0.9))
        if gap_ms <= 4500 and net_1l_gain_ms >= gap_ms * 0.75:
            verdict = "STRONG UNDERCUT"
            reason = f"Fresh {target_new_compound} gains ~{net_1l_gain_ms / 1000:.2f}s/L vs {r_age}L {r_comp}"
        elif gap_ms <= 3500 and net_2l_gain_ms >= gap_ms * 0.85:
            verdict = "MARGINAL UNDERCUT"
            reason = f"2-lap undercut ~{net_2l_gain_ms / 1000:.2f}s vs {gap_ms / 1000:.2f}s gap"
        elif player_wear_pct < 30.0 and est_r_wear < 25.0:
            verdict = "PREFER OVERCUT"
            reason = "Low deg on current stint; extend for clear air and lighter fuel"
        else:
            verdict = "HOLD"
            reason = f"Gap {gap_ms / 1000:.2f}s exceeds 1-lap undercut power (~{max(0, net_1l_gain_ms) / 1000:.2f}s)"
        attack = {
            "driver_name": rival_ahead.get("driver_name"),
            "position": rival_ahead.get("position"),
            "gap_ms": gap_ms,
            "rival_compound": r_comp,
            "rival_age_laps": r_age,
            "est_1lap_gain_ms": net_1l_gain_ms,
            "est_2lap_gain_ms": net_2l_gain_ms,
            "verdict": verdict,
            "reason": reason,
        }

    defense: Optional[dict[str, Any]] = None
    if rival_behind and rival_behind.get("gap_ms") and int(rival_behind["gap_ms"]) > 0:
        gap_ms = int(rival_behind["gap_ms"])
        threat_ms = int(round(max(0.0, fresh_gain_1lap_ms + 250.0)))
        buffer_ms = gap_ms - threat_ms
        if player_wear_pct >= 18.0 and threat_ms >= 500 and gap_ms <= 3000 and buffer_ms <= 400:
            verdict = "COVER NOW"
            reason = f"P{rival_behind.get('position')} within {gap_ms / 1000:.2f}s; fresh rubber worth ~{threat_ms / 1000:.2f}s"
        elif player_wear_pct >= 15.0 and threat_ms >= 350 and gap_ms <= 4500 and buffer_ms <= 1200:
            verdict = "WATCH UNDERCUT"
            reason = f"Only +{max(0, buffer_ms) / 1000:.2f}s buffer against 1-lap undercut"
        elif player_wear_pct < 15.0:
            verdict = "SAFE"
            reason = f"Fresh current tyres ({player_wear_pct:.0f}% wear) — no undercut power yet"
        else:
            verdict = "SAFE"
            reason = f"+{buffer_ms / 1000:.2f}s margin to car behind"
        defense = {
            "driver_name": rival_behind.get("driver_name"),
            "position": rival_behind.get("position"),
            "gap_ms": gap_ms,
            "rival_compound": normalize_compound(rival_behind.get("compound") or player_compound),
            "rival_age_laps": int(rival_behind.get("age_laps") or 0),
            "threat_1lap_ms": threat_ms,
            "buffer_ms": buffer_ms,
            "verdict": verdict,
            "reason": reason,
        }

    return {"attack_ahead": attack, "defend_behind": defense}


def _estimate_rejoin_pos_from_grid(
    grid: list[dict[str, Any]],
    player_pos: Optional[int],
    pit_loss_ms: float,
) -> Optional[dict[str, Any]]:
    if not grid or not player_pos:
        return None
    player_row = next((r for r in grid if r.get("is_player")), None)
    if not player_row:
        return None
    p_leader = int(player_row.get("gap_leader_ms") if player_row.get("gap_leader_ms") is not None else (player_row.get("gap_to_leader_ms") or 0))
    proj_leader = p_leader + int(round(pit_loss_ms))
    ahead_count = 0
    traffic_gap_ms: Optional[int] = None
    for row in grid:
        if row.get("is_player") or row.get("is_retired"):
            continue
        r_pos = int(row.get("position") or 99)
        if r_pos <= 0:
            continue
        r_gap = int(row.get("gap_leader_ms") if row.get("gap_leader_ms") is not None else (row.get("gap_to_leader_ms") or 0))
        if r_pos < player_pos or r_gap < proj_leader:
            ahead_count += 1
            diff = proj_leader - r_gap
            if 0 <= diff and (traffic_gap_ms is None or diff < traffic_gap_ms):
                traffic_gap_ms = diff
    rejoin_pos = ahead_count + 1
    in_traffic = traffic_gap_ms is not None and traffic_gap_ms < 2200
    return {
        "rejoin_position": rejoin_pos,
        "positions_lost": max(0, rejoin_pos - player_pos),
        "in_traffic": in_traffic,
        "gap_to_car_ahead_ms": traffic_gap_ms,
    }


def _build_session_player_and_rivals(
    db: DBSession,
    session_id: int,
) -> tuple[
    TelemetrySession,
    Optional[SessionParticipant],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, float],
    dict[int, list[tuple[int, int, str]]],
    dict[int, float],
    dict[int, str],
]:
    sess = (
        db.query(TelemetrySession)
        .options(joinedload(TelemetrySession.track))
        .filter_by(id=session_id)
        .first()
    )
    if not sess:
        raise ValueError(f"Session {session_id} not found")

    participants = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver))
        .filter_by(session_id=session_id)
        .all()
    )
    player = next((p for p in participants if p.is_player), None)
    if not player:
        return sess, None, [], [], {}, {}, {}, {}

    sp_ids = [p.id for p in participants]
    all_laps = (
        db.query(Lap)
        .filter(Lap.session_participant_id.in_(sp_ids))
        .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
        .all()
    )
    laps_by_sp: dict[int, list[Lap]] = {spid: [] for spid in sp_ids}
    for lp in all_laps:
        laps_by_sp[lp.session_participant_id].append(lp)

    p_laps_raw = laps_by_sp.get(player.id, [])
    p_lap_ids = [lp.id for lp in p_laps_raw]
    end_fuel_by_lap: dict[int, float] = {}
    if p_lap_ids:
        cs_rows = (
            db.query(CarStateSample.lap_id, CarStateSample.fuel_remaining_kg)
            .filter(CarStateSample.lap_id.in_(p_lap_ids), CarStateSample.fuel_remaining_kg.isnot(None))
            .order_by(CarStateSample.lap_id.asc(), CarStateSample.sample_index.asc())
            .all()
        )
        for lid, fkg in cs_rows:
            end_fuel_by_lap[lid] = float(fkg)

    p_laps_dicts: list[dict[str, Any]] = []
    for lp in p_laps_raw:
        f_start = float(lp.fuel_start_kg) if lp.fuel_start_kg is not None else None
        f_end = float(lp.fuel_end_kg) if lp.fuel_end_kg is not None else end_fuel_by_lap.get(lp.id)
        # Guard lap 1 partial garage fuel artifact (e.g. fuel_start_kg < fuel_end_kg on race grid)
        if f_start is not None and f_end is not None and f_start < f_end:
            f_start = f_end + DEFAULT_FUEL_BURN_KG_PER_LAP
        f_mid = (
            0.5 * (f_start + f_end)
            if (f_start is not None and f_end is not None)
            else (f_end if f_end is not None else f_start)
        )
        p_laps_dicts.append({
            "lap_id": lp.id,
            "lap_num": int(lp.lap_num),
            "lap_status": lp.lap_status,
            "lap_time_ms": int(lp.lap_time_ms) if lp.lap_time_ms else None,
            "compound": normalize_compound(lp.tyre_compound),
            "tyre_age_laps": int(lp.tyre_age_laps) if lp.tyre_age_laps is not None else None,
            "max_wear_pct": float(lp.max_tyre_wear_pct) if lp.max_tyre_wear_pct is not None else None,
            "fuel_start_kg": f_start,
            "fuel_end_kg": f_end,
            "fuel_mid_kg": f_mid,
            "is_pit_in": bool(lp.is_pit_in_lap),
            "is_pit_out": bool(lp.is_pit_out_lap),
            "start_position": lp.start_position,
            "end_position": lp.end_position,
            "gap_to_leader_ms": lp.gap_to_leader_ms,
            "gap_to_ahead_ms": lp.gap_to_ahead_ms,
        })

    # Detect actual executed pit stops via TyreStint transitions or PitStop rows
    actual_stops: list[dict[str, Any]] = []
    pit_rows = (
        db.query(PitStop)
        .filter_by(session_participant_id=player.id)
        .order_by(PitStop.lap_num.asc())
        .all()
    )
    stint_rows = (
        db.query(TyreStint)
        .filter_by(session_participant_id=player.id)
        .order_by(TyreStint.stint_number.asc())
        .all()
    )
    if len(stint_rows) >= 2:
        for i in range(1, len(stint_rows)):
            prev_st, next_st = stint_rows[i - 1], stint_rows[i]
            stop_lap = int(prev_st.end_lap or max(1, (next_st.start_lap or 2) - 1))
            if stop_lap >= 1:
                actual_stops.append({
                    "lap": stop_lap,
                    "compound": normalize_compound(next_st.visual_compound or next_st.compound),
                })
    elif pit_rows:
        for ps in pit_rows:
            next_lp = next((l for l in p_laps_dicts if l["lap_num"] > ps.lap_num), None)
            if next_lp:
                actual_stops.append({"lap": int(ps.lap_num), "compound": next_lp["compound"]})
    else:
        for i in range(1, len(p_laps_dicts)):
            prv, cur = p_laps_dicts[i - 1], p_laps_dicts[i]
            comp_changed = cur["compound"] != prv["compound"]
            wear_reset = (
                cur["max_wear_pct"] is not None
                and prv["max_wear_pct"] is not None
                and cur["max_wear_pct"] < prv["max_wear_pct"] - 5.0
            )
            if comp_changed or wear_reset:
                actual_stops.append({"lap": prv["lap_num"], "compound": cur["compound"]})

    # Rival compound clean pace medians & per-lap cumulative times for rejoin position lookup
    rival_times_by_comp: dict[str, list[float]] = {}
    rival_cum_by_lap: dict[int, list[tuple[int, int, str]]] = {}
    for sp in participants:
        if sp.is_player:
            continue
        r_name = sp.driver.display_name if sp.driver else (sp.driver_name_raw or f"Car {sp.car_index}")
        sp_laps = laps_by_sp.get(sp.id, [])
        cum = 0
        for lp in sp_laps:
            if lp.lap_status == "completed" and lp.lap_time_ms and lp.lap_time_ms > 15000:
                cum += int(lp.lap_time_ms)
                rival_cum_by_lap.setdefault(int(lp.lap_num), []).append((cum, sp.id, r_name))
                if not lp.is_pit_in_lap and not lp.is_pit_out_lap and lp.lap_num > 1 and lp.tyre_compound:
                    c_norm = normalize_compound(lp.tyre_compound)
                    rival_times_by_comp.setdefault(c_norm, []).append(float(lp.lap_time_ms))

    rival_compound_medians = {
        c: statistics.median(vals) for c, vals in rival_times_by_comp.items() if len(vals) >= 4
    }

    # Map session_conditions onto lap numbers by session_time_ms
    cond_rows = (
        db.query(SessionCondition)
        .filter_by(session_id=session_id)
        .order_by(SessionCondition.sample_index.asc())
        .all()
    )
    rain_by_lap: dict[int, float] = {}
    sc_by_lap: dict[int, str] = {}
    if cond_rows and p_laps_raw:
        for lp in p_laps_raw:
            t_ref = lp.ended_session_time_ms or lp.started_session_time_ms
            if t_ref is None:
                continue
            nearest = min(cond_rows, key=lambda c: abs((c.session_time_ms or 0) - t_ref))
            if nearest.rain_percentage is not None:
                rain_by_lap[int(lp.lap_num)] = float(nearest.rain_percentage)
            if nearest.safety_car_status == 1:
                sc_by_lap[int(lp.lap_num)] = "sc"
            elif nearest.safety_car_status == 2:
                sc_by_lap[int(lp.lap_num)] = "vsc"

    return (
        sess,
        player,
        p_laps_dicts,
        actual_stops,
        rival_compound_medians,
        rival_cum_by_lap,
        rain_by_lap,
        sc_by_lap,
    )


def _infer_fuel_params(player_laps: list[dict[str, Any]], total_laps: int) -> tuple[float, float]:
    """Return (starting_fuel_kg_lap1, avg_burn_kg_per_lap)."""
    burns: list[float] = []
    ordered = sorted(player_laps, key=lambda l: l["lap_num"])
    for i in range(1, len(ordered)):
        cur, prv = ordered[i], ordered[i - 1]
        if (
            cur["lap_num"] == prv["lap_num"] + 1
            and cur.get("fuel_end_kg") is not None
            and prv.get("fuel_end_kg") is not None
        ):
            diff = float(prv["fuel_end_kg"]) - float(cur["fuel_end_kg"])
            if 0.4 <= diff <= 4.5:
                burns.append(diff)
    avg_burn = sum(burns) / len(burns) if burns else DEFAULT_FUEL_BURN_KG_PER_LAP

    start_fuel: Optional[float] = None
    for lp in ordered:
        if lp.get("fuel_end_kg") is not None and float(lp["fuel_end_kg"]) > 0.1:
            start_fuel = float(lp["fuel_end_kg"]) + lp["lap_num"] * avg_burn
            break
    if start_fuel is None:
        start_fuel = max(2.0, total_laps * avg_burn + 0.5)
    return round(start_fuel, 2), round(avg_burn, 3)


def _apply_synthetic_overrides(
    base_rain: dict[int, float],
    base_sc: dict[int, str],
    total_laps: int,
    sc_lap: Optional[int] = None,
    sc_type: Optional[str] = None,
    rain_window: Optional[dict[str, Any]] = None,
) -> tuple[dict[int, float], dict[int, str]]:
    rain_map = dict(base_rain)
    sc_map = dict(base_sc)
    if sc_lap is not None and 1 <= int(sc_lap) <= total_laps:
        kind = "sc" if str(sc_type or "sc").lower() == "sc" else "vsc"
        sc_map[int(sc_lap)] = kind
        if kind == "sc" and int(sc_lap) + 1 <= total_laps:
            sc_map.setdefault(int(sc_lap) + 1, "sc")
    if rain_window and rain_window.get("enabled", True):
        r_start = max(1, int(rain_window.get("start_lap", 1)))
        r_end = min(total_laps, int(rain_window.get("end_lap", total_laps)))
        peak = max(0.0, min(100.0, float(rain_window.get("peak_rain_pct", 55.0))))
        if r_start <= r_end and peak > 0:
            span = max(1, r_end - r_start)
            for lp in range(r_start, r_end + 1):
                # Smooth ramp-up / ramp-down shower curve
                if span <= 2:
                    val = peak
                else:
                    pos = (lp - r_start) / span
                    env = math.sin(math.pi * pos)
                    val = peak * (0.45 + 0.55 * env)
                rain_map[lp] = max(rain_map.get(lp, 0.0), round(val, 1))
    return rain_map, sc_map


def _estimate_stop_rejoin_post_session(
    plan_laps: list[dict[str, Any]],
    rival_cum_by_lap: dict[int, list[tuple[int, int, str]]],
) -> list[dict[str, Any]]:
    rejoins: list[dict[str, Any]] = []
    for lp in plan_laps:
        if not lp["is_pit_lap"]:
            continue
        lnum = int(lp["lap_num"])
        p_cum = int(lp["cumulative_ms"])
        rivals = rival_cum_by_lap.get(lnum, [])
        if not rivals:
            rejoins.append({"lap": lnum, "compound": lp["pit_to_compound"], "rejoin_position": None, "in_traffic": False})
            continue
        ahead = [r for r in rivals if r[0] < p_cum]
        rejoin_pos = len(ahead) + 1
        closest_gap = min((p_cum - r[0] for r in ahead), default=None)
        rejoins.append({
            "lap": lnum,
            "compound": lp["pit_to_compound"],
            "rejoin_position": rejoin_pos,
            "in_traffic": closest_gap is not None and closest_gap < 2200,
            "gap_to_car_ahead_ms": closest_gap,
        })
    return rejoins


def compute_session_strategy_forecast(
    db: DBSession,
    session_id: int,
    *,
    pit_loss_override_s: Optional[float] = None,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    sc_lap: Optional[int] = None,
    sc_type: Optional[str] = None,
    rain_window: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Post-session deterministic strategy report comparing Actual execution vs Optimal plans."""
    (
        sess,
        player,
        p_laps,
        actual_stops,
        rival_medians,
        rival_cum_by_lap,
        base_rain,
        base_sc,
    ) = _build_session_player_and_rivals(db, session_id)

    track_name = sess.track.name if sess.track else "Unknown Track"
    is_race = is_race_session_type(sess.session_type)
    default_pit_loss_s = float(TRACK_PIT_LOSS_SECONDS.get(track_name, 21.5))
    pit_loss_s = float(pit_loss_override_s) if pit_loss_override_s is not None else default_pit_loss_s

    completed = [l for l in p_laps if l["lap_status"] == "completed" and l["lap_time_ms"]]
    observed_max_lap = max((l["lap_num"] for l in completed), default=0)
    total_laps = int(sess.total_laps or observed_max_lap or 0)

    if not player or not completed or total_laps < 2:
        return {
            "session_id": session_id,
            "track_name": track_name,
            "session_type": sess.session_type,
            "is_race": is_race,
            "available": False,
            "reason": "Need at least 2 completed player laps to forecast strategy.",
            "total_laps": total_laps,
            "pit_loss_s": pit_loss_s,
            "default_pit_loss_s": default_pit_loss_s,
            "fuel_effect_s_per_kg": fuel_effect_s_per_kg,
            "compound_models": {},
            "actual_plan": None,
            "optimal_plan": None,
            "ranked_plans": [],
            "one_stop_curve": [],
            "pit_window": None,
            "game_pit_window": {
                "ideal_lap": sess.pit_stop_window_ideal_lap,
                "latest_lap": sess.pit_stop_window_latest_lap,
            },
            "verdict": None,
            "formula_notes": [],
        }

    # Evaluate across the full scheduled race distance (or observed laps if sprint/ended early)
    eval_laps = max(observed_max_lap, total_laps) if (total_laps <= observed_max_lap + 3) else observed_max_lap
    eval_laps = max(2, eval_laps)

    track_hist = _load_track_history_baselines(
        db,
        sess.track_id,
        exclude_session_id=session_id,
        fuel_effect_ms_per_kg=fuel_effect_s_per_kg * 1000.0,
    )
    fallback_lap = statistics.median(l["lap_time_ms"] for l in completed if l["lap_time_ms"])
    comp_models = estimate_compound_models(
        p_laps,
        rival_compound_medians=rival_medians,
        track_history=track_hist,
        fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        fallback_lap_ms=fallback_lap,
    )

    start_fuel_kg, burn_per_lap = _infer_fuel_params(p_laps, eval_laps)
    starting_compound = p_laps[0]["compound"] if p_laps else "Soft"
    rain_map, sc_map = _apply_synthetic_overrides(
        base_rain, base_sc, eval_laps, sc_lap=sc_lap, sc_type=sc_type, rain_window=rain_window
    )
    require_two = is_race and eval_laps >= 6

    # Model the player's actual stop sequence using the exact same deterministic model (apples-to-apples!)
    actual_modeled = simulate_race_plan(
        start_lap=1,
        total_laps=eval_laps,
        starting_compound=starting_compound,
        starting_wear_pct=0.0,
        starting_fuel_kg=start_fuel_kg,
        fuel_burn_kg_per_lap=burn_per_lap,
        stops=[s for s in actual_stops if 1 <= s["lap"] < eval_laps],
        compound_models=comp_models,
        pit_loss_s=pit_loss_s,
        fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        rain_by_lap=rain_map,
        sc_by_lap=sc_map,
    )
    actual_modeled["rejoins"] = _estimate_stop_rejoin_post_session(actual_modeled["laps"], rival_cum_by_lap)

    # Also attach real recorded cumulative times where available
    real_cum = 0
    real_laps_map: dict[int, tuple[int, int]] = {}
    for l in sorted(completed, key=lambda x: x["lap_num"]):
        real_cum += int(l["lap_time_ms"])
        real_laps_map[l["lap_num"]] = (int(l["lap_time_ms"]), real_cum)
    actual_modeled["recorded_total_time_ms"] = real_cum if observed_max_lap == eval_laps else None

    ranking = rank_strategy_plans(
        start_lap=1,
        total_laps=eval_laps,
        starting_compound=starting_compound,
        starting_wear_pct=0.0,
        starting_fuel_kg=start_fuel_kg,
        fuel_burn_kg_per_lap=burn_per_lap,
        compound_models=comp_models,
        pit_loss_s=pit_loss_s,
        fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        rain_by_lap=rain_map,
        sc_by_lap=sc_map,
        require_two_compounds=require_two,
        max_results=6,
    )
    best_plan = ranking["best_plan"]
    if best_plan:
        best_plan["rejoins"] = _estimate_stop_rejoin_post_session(best_plan["laps"], rival_cum_by_lap)

    # Verdict comparing Actual vs Optimal
    verdict: Optional[dict[str, Any]] = None
    if best_plan:
        delta_ms = actual_modeled["total_time_ms"] - best_plan["total_time_ms"]
        if not actual_stops and best_plan["stops"]:
            headline = f"Optimal required {best_plan['num_stops']} stop(s)"
            tone = "warn"
        elif delta_ms <= 600:
            headline = "Optimal Strategy Executed"
            tone = "good"
        elif actual_modeled["num_stops"] == best_plan["num_stops"] and actual_stops and best_plan["stops"]:
            lap_diff = actual_stops[0]["lap"] - best_plan["stops"][0]["lap"]
            if lap_diff < 0:
                headline = f"Pitted {abs(lap_diff)}L Early vs. Optimal"
            elif lap_diff > 0:
                headline = f"Pitted {lap_diff}L Late vs. Optimal"
            else:
                headline = f"Alternate Compound Faster ({'→'.join(c[0] for c in best_plan['sequence'])})"
            tone = "ok" if delta_ms <= 2000 else "warn"
        else:
            headline = f"{best_plan['num_stops']}-Stop Faster by {delta_ms / 1000:.2f}s"
            tone = "warn"
        verdict = {
            "headline": headline,
            "tone": tone,
            "delta_vs_optimal_ms": int(delta_ms),
            "actual_label": actual_modeled["label"],
            "optimal_label": best_plan["label"],
            "is_partial_race": observed_max_lap < total_laps,
        }

    # Overall confidence derived from used compounds
    used_confs = [comp_models[c]["confidence"] for c in set(actual_modeled["sequence"])]
    overall_conf = (
        "high" if ("high" in used_confs and "low" not in used_confs)
        else ("medium" if ("high" in used_confs or "medium" in used_confs) else "low")
    )

    peak_rain = max(rain_map.values(), default=0.0)
    rain_crossover = None
    if peak_rain >= 22.0:
        first_inter = next((lp for lp in sorted(rain_map) if rain_map[lp] >= 24.0), None)
        first_wet = next((lp for lp in sorted(rain_map) if rain_map[lp] >= 62.0), None)
        dry_again = (
            next((lp for lp in sorted(rain_map) if lp > (first_inter or 0) and rain_map[lp] <= 18.0), None)
            if first_inter
            else None
        )
        rain_crossover = {
            "peak_rain_pct": round(peak_rain, 1),
            "inter_lap": first_inter,
            "wet_lap": first_wet,
            "slick_return_lap": dry_again,
        }

    formula_notes = [
        f"Fuel-corrected pace: zero-fuel lap = lap_time − fuel_mid_kg × {fuel_effect_s_per_kg:.3f} s/kg (est. burn {burn_per_lap:.2f} kg/L from {start_fuel_kg:.1f} kg).",
        f"Pit lane net loss: {pit_loss_s:.1f}s green flag ({pit_loss_s * VSC_PIT_LOSS_FACTOR:.1f}s VSC, {pit_loss_s * SC_PIT_LOSS_FACTOR:.1f}s SC).",
        f"Dry two-compound rule: {'enforced' if require_two else 'relaxed (short/non-race session)'}; quadratic tyre cliff triggers above 62% (S) / 68% (M) / 75% (H).",
    ]
    if observed_max_lap < total_laps:
        formula_notes.append(
            f"Note: recorded {observed_max_lap} of {total_laps} scheduled laps; evaluated over {eval_laps} laps."
        )

    return {
        "session_id": session_id,
        "track_name": track_name,
        "session_type": sess.session_type,
        "is_race": is_race,
        "available": True,
        "evaluated_laps": eval_laps,
        "observed_laps": observed_max_lap,
        "total_laps": total_laps,
        "starting_compound": starting_compound,
        "starting_fuel_kg": start_fuel_kg,
        "fuel_burn_kg_per_lap": burn_per_lap,
        "pit_loss_s": round(pit_loss_s, 1),
        "default_pit_loss_s": round(default_pit_loss_s, 1),
        "fuel_effect_s_per_kg": round(fuel_effect_s_per_kg, 4),
        "confidence": overall_conf,
        "compound_models": comp_models,
        "actual_stops": actual_stops,
        "actual_plan": actual_modeled,
        "optimal_plan": best_plan,
        "ranked_plans": ranking["plans"],
        "one_stop_curve": ranking["one_stop_curve"],
        "pit_window": ranking["pit_window"],
        "game_pit_window": {
            "ideal_lap": sess.pit_stop_window_ideal_lap,
            "latest_lap": sess.pit_stop_window_latest_lap,
        },
        "rain_crossover": rain_crossover,
        "verdict": verdict,
        "formula_notes": formula_notes,
    }


def simulate_custom_strategy(
    db: DBSession,
    session_id: int,
    *,
    starting_compound: Optional[str] = None,
    stops: list[dict[str, Any]],
    pit_loss_override_s: Optional[float] = None,
    fuel_effect_s_per_kg: float = DEFAULT_FUEL_EFFECT_S_PER_KG,
    sc_lap: Optional[int] = None,
    sc_type: Optional[str] = None,
    rain_window: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Stateless What-If simulation comparing user's custom stop plan vs Actual and Optimal."""
    base = compute_session_strategy_forecast(
        db,
        session_id,
        pit_loss_override_s=pit_loss_override_s,
        fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        sc_lap=sc_lap,
        sc_type=sc_type,
        rain_window=rain_window,
    )
    if not base["available"]:
        return {**base, "custom_plan": None, "lap_deltas": []}

    (_, _, _, _, _, rival_cum_by_lap, base_rain, base_sc) = _build_session_player_and_rivals(db, session_id)
    eval_laps = int(base["evaluated_laps"])
    rain_map, sc_map = _apply_synthetic_overrides(
        base_rain, base_sc, eval_laps, sc_lap=sc_lap, sc_type=sc_type, rain_window=rain_window
    )
    s_comp = normalize_compound(starting_compound or base["starting_compound"])
    custom = simulate_race_plan(
        start_lap=1,
        total_laps=eval_laps,
        starting_compound=s_comp,
        starting_wear_pct=0.0,
        starting_fuel_kg=float(base["starting_fuel_kg"]),
        fuel_burn_kg_per_lap=float(base["fuel_burn_kg_per_lap"]),
        stops=stops,
        compound_models=base["compound_models"],
        pit_loss_s=float(base["pit_loss_s"]),
        fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        rain_by_lap=rain_map,
        sc_by_lap=sc_map,
    )
    custom["rejoins"] = _estimate_stop_rejoin_post_session(custom["laps"], rival_cum_by_lap)

    act_plan = base["actual_plan"]
    opt_plan = base["optimal_plan"]
    custom["delta_vs_actual_ms"] = custom["total_time_ms"] - act_plan["total_time_ms"] if act_plan else None
    custom["delta_vs_optimal_ms"] = custom["total_time_ms"] - opt_plan["total_time_ms"] if opt_plan else None

    lap_deltas: list[dict[str, Any]] = []
    act_by_l = {l["lap_num"]: l for l in (act_plan["laps"] if act_plan else [])}
    opt_by_l = {l["lap_num"]: l for l in (opt_plan["laps"] if opt_plan else [])}
    for cl in custom["laps"]:
        ln = cl["lap_num"]
        al = act_by_l.get(ln)
        ol = opt_by_l.get(ln)
        lap_deltas.append({
            "lap_num": ln,
            "custom_vs_actual_ms": cl["cumulative_ms"] - al["cumulative_ms"] if al else 0,
            "optimal_vs_actual_ms": ol["cumulative_ms"] - al["cumulative_ms"] if (ol and al) else 0,
            "custom_wear_pct": cl["wear_end_pct"],
            "actual_wear_pct": al["wear_end_pct"] if al else 0.0,
            "custom_compound": cl["compound"],
            "actual_compound": al["compound"] if al else None,
            "rain_pct": cl["rain_pct"],
            "sc_mode": cl["sc_mode"],
            "custom_pit": cl["is_pit_lap"],
            "actual_pit": al["is_pit_lap"] if al else False,
        })

    return {
        **base,
        "custom_plan": custom,
        "lap_deltas": lap_deltas,
    }


def compute_live_strategy(
    live_snap: dict[str, Any],
    db: Optional[DBSession] = None,
    parser: Optional[Any] = None,
    pit_loss_override_s: Optional[float] = None,
) -> dict[str, Any]:
    """Zero-DB-write live Pit Wall strategy recommendation for UDP or .f1udp.gz replay."""
    source = live_snap.get("source", "idle")
    sess_meta = live_snap.get("session") or {}
    race_meta = live_snap.get("race") or {}
    lap_meta = live_snap.get("lap") or {}
    tyres_meta = live_snap.get("tyres") or {}
    car_meta = live_snap.get("car") or {}
    battle_meta = live_snap.get("battle") or {}
    weather_meta = live_snap.get("weather") or {}
    grid = race_meta.get("standings") or live_snap.get("grid") or []
    weather_fc = weather_meta.get("forecast") or live_snap.get("weather_forecast") or []
    crossover = weather_meta.get("crossover_alert") or live_snap.get("weather_crossover")

    track_name = sess_meta.get("track_name") or "Unknown Track"
    session_type = sess_meta.get("session_type") or ""
    session_category = sess_meta.get("session_category") or ""
    total_laps = int(sess_meta.get("total_laps") or 0)
    cur_lap = max(1, int(lap_meta.get("current_lap_num") or 1))
    is_race = session_category == "race" or is_race_session_type(session_type)

    default_pit_loss_s = float(race_meta.get("default_pit_loss_s") or TRACK_PIT_LOSS_SECONDS.get(track_name, 21.5))
    pit_loss_s = float(pit_loss_override_s) if pit_loss_override_s is not None else default_pit_loss_s

    if source == "idle" or not track_name or track_name == "Unknown Track":
        return {
            "active": False,
            "source": source,
            "is_race": False,
            "call": "WAITING",
            "call_tone": "muted",
            "call_detail": "Connect F1 25/26 UDP or start a session replay for live strategy calls.",
            "plans": [],
        }

    if not is_race or total_laps < 2:
        return {
            "active": True,
            "source": source,
            "track_name": track_name,
            "session_type": session_type,
            "is_race": False,
            "call": "NON-RACE",
            "call_tone": "muted",
            "call_detail": f"{session_type or 'Session'} active — live pit strategy activates during Race & Sprint sessions.",
            "plans": [],
        }

    cur_comp = normalize_compound(tyres_meta.get("compound"))
    wear_map = tyres_meta.get("wear") or tyres_meta.get("wear_pct") or {}
    cur_wear = max(
        float(wear_map.get("fl") or 0.0),
        float(wear_map.get("fr") or 0.0),
        float(wear_map.get("rl") or 0.0),
        float(wear_map.get("rr") or 0.0),
    )
    tyre_age = int(tyres_meta.get("age_laps") or 0)
    fuel_kg = float(car_meta.get("fuel_remaining_kg") or 0.0)
    burn_rate = float(car_meta.get("fuel_burn_kg_per_lap") or DEFAULT_FUEL_BURN_KG_PER_LAP)
    if burn_rate <= 0.2 or burn_rate > 5.0:
        burn_rate = DEFAULT_FUEL_BURN_KG_PER_LAP
    rem_laps = max(0, total_laps - cur_lap + 1)
    if fuel_kg <= 0.0:
        fuel_kg = rem_laps * burn_rate

    # Gather completed player laps safely without DB writes
    player_laps_dicts: list[dict[str, Any]] = []
    already_used: set[str] = {cur_comp}
    sess_db_id = sess_meta.get("session_db_id")

    # Prefer in-memory parser history when replaying a capture so future laps don't leak!
    if parser is not None and source == "replay":
        state_lock = getattr(parser, "_state_lock", None)
        p_hist_items: list[dict[str, Any]] = []
        if state_lock is not None:
            with state_lock:
                p_idx = getattr(parser, "_live_player_car_index", None)
                hist_map = getattr(parser, "_live_car_lap_history", {}) or {}
                raw_entry = hist_map.get(p_idx) if p_idx is not None else None
                if isinstance(raw_entry, dict):
                    p_hist_items = [dict(v) for v in raw_entry.values() if isinstance(v, dict)]
                elif isinstance(raw_entry, list):
                    p_hist_items = [dict(v) for v in raw_entry if isinstance(v, dict)]
        else:
            p_idx = getattr(parser, "_live_player_car_index", None)
            hist_map = getattr(parser, "_live_car_lap_history", {}) or {}
            raw_entry = hist_map.get(p_idx) if p_idx is not None else None
            if isinstance(raw_entry, dict):
                p_hist_items = [dict(v) for v in raw_entry.values() if isinstance(v, dict)]
            elif isinstance(raw_entry, list):
                p_hist_items = [dict(v) for v in raw_entry if isinstance(v, dict)]

        for item in sorted(p_hist_items, key=lambda x: int(x.get("lap_num") or 0)):
            ln = int(item.get("lap_num") or 0)
            if ln <= 0 or ln >= cur_lap:
                continue
            c_name = normalize_compound(item.get("compound") or cur_comp)
            already_used.add(c_name)
            player_laps_dicts.append({
                "lap_num": ln,
                "lap_time_ms": item.get("lap_time_ms"),
                "compound": c_name,
                "max_wear_pct": item.get("max_wear_pct"),
                "tyre_age_laps": item.get("tyre_age_laps"),
                "fuel_mid_kg": fuel_kg + max(0, cur_lap - ln) * burn_rate,
                "is_pit_in": bool(item.get("is_pit_in")),
                "is_pit_out": bool(item.get("is_pit_out")),
            })

    track_db_id: Optional[int] = None
    if db is not None and sess_db_id:
        db_sess = db.query(TelemetrySession).filter_by(id=int(sess_db_id)).first()
        if db_sess:
            track_db_id = db_sess.track_id
            if not player_laps_dicts and source == "ps5":
                sp = db.query(SessionParticipant).filter_by(session_id=db_sess.id, is_player=True).first()
                if sp:
                    for lp in db.query(Lap).filter_by(session_participant_id=sp.id).order_by(Lap.lap_num.asc()).all():
                        if lp.lap_num >= cur_lap:
                            continue
                        c_name = normalize_compound(lp.tyre_compound or cur_comp)
                        already_used.add(c_name)
                        if lp.lap_status == "completed" and lp.lap_time_ms:
                            player_laps_dicts.append({
                                "lap_num": int(lp.lap_num),
                                "lap_time_ms": int(lp.lap_time_ms),
                                "compound": c_name,
                                "max_wear_pct": float(lp.max_tyre_wear_pct) if lp.max_tyre_wear_pct is not None else None,
                                "tyre_age_laps": lp.tyre_age_laps,
                                "fuel_mid_kg": float(lp.fuel_end_kg or fuel_kg),
                                "is_pit_in": bool(lp.is_pit_in_lap),
                                "is_pit_out": bool(lp.is_pit_out_lap),
                            })

    # Detect prior stint via grid num_pit_stops when replay started mid-race
    player_grid_row = next((r for r in grid if r.get("is_player")), None)
    num_pits_done = int((player_grid_row or {}).get("num_pit_stops") or 0)
    if num_pits_done >= 1 and len(already_used) == 1 and cur_comp in DRY_COMPOUNDS:
        # Assume earlier stint ran a different dry compound (typical Soft->Medium / Med->Hard)
        already_used.add("Soft" if cur_comp != "Soft" else "Medium")

    # Infer observed wear rate directly from current tyre_wear / tyre_age when lap history lacks wear
    track_hist = _load_track_history_baselines(db, track_db_id, exclude_session_id=sess_db_id)
    last_lap_ms = float(
        lap_meta.get("last_lap_time_ms")
        or lap_meta.get("last_lap_ms")
        or lap_meta.get("best_lap_time_ms")
        or lap_meta.get("best_lap_ms")
        or battle_meta.get("player_avg_3_ms")
        or 90000.0
    )
    if last_lap_ms < 20000.0:
        last_lap_ms = 90000.0

    comp_models = estimate_compound_models(
        player_laps_dicts,
        track_history=track_hist,
        fallback_lap_ms=last_lap_ms,
    )
    if tyre_age >= 2 and cur_wear >= 2.0 and comp_models[cur_comp]["clean_laps"] < 2:
        live_rate = max(0.5, min(18.0, cur_wear / float(tyre_age)))
        comp_models[cur_comp]["wear_pct_per_lap"] = round(live_rate, 2)
        comp_models[cur_comp]["deg_ms_per_lap"] = round(comp_models[cur_comp]["deg_ms_per_pct"] * live_rate, 1)
        comp_models[cur_comp]["source"] = "live_session"
        comp_models[cur_comp]["confidence"] = "medium" if tyre_age >= 4 else "low"
        comp_models[cur_comp]["formula_note"] = (
            f"Live stint ratio: {cur_wear:.1f}% wear ÷ {tyre_age}L = {live_rate:.2f}%/L"
        )

    # Project weather forecast samples (time_offset_min -> lap numbers using last_lap_ms)
    rain_by_lap: dict[int, float] = {}
    cur_rain = float(race_meta.get("rain_percentage") or 0.0)
    avg_lap_min = max(0.6, last_lap_ms / 60000.0)
    for lp_n in range(cur_lap, total_laps + 1):
        dt_min = (lp_n - cur_lap) * avg_lap_min
        if weather_fc:
            nearest_fc = min(weather_fc, key=lambda s: abs(float(s.get("time_offset_min") or 0.0) - dt_min))
            rain_by_lap[lp_n] = float(nearest_fc.get("rain_percentage") or cur_rain)
        else:
            rain_by_lap[lp_n] = cur_rain

    sc_type = str(race_meta.get("safety_car_type") or "none").lower()
    sc_by_lap = {cur_lap: sc_type} if sc_type in ("sc", "vsc") else {}

    require_two = total_laps >= 6
    ranking = rank_strategy_plans(
        start_lap=cur_lap,
        total_laps=total_laps,
        starting_compound=cur_comp,
        starting_wear_pct=cur_wear,
        starting_fuel_kg=fuel_kg,
        fuel_burn_kg_per_lap=burn_rate,
        compound_models=comp_models,
        pit_loss_s=pit_loss_s,
        already_used_compounds=list(already_used),
        rain_by_lap=rain_by_lap,
        sc_by_lap=sc_by_lap,
        require_two_compounds=require_two,
        max_results=3,
    )

    best_plan = ranking["best_plan"]
    pit_window = ranking["pit_window"]
    target_comp = pit_window["target_compound"] if pit_window else ("Medium" if cur_comp != "Medium" else "Hard")

    # Compare "Box This Lap" vs "Stay Out"
    box_now_ms: Optional[int] = None
    stay_out_ms: Optional[int] = None
    if cur_lap < total_laps:
        box_now_sim = simulate_race_plan(
            start_lap=cur_lap,
            total_laps=total_laps,
            starting_compound=cur_comp,
            starting_wear_pct=cur_wear,
            starting_fuel_kg=fuel_kg,
            fuel_burn_kg_per_lap=burn_rate,
            stops=[{"lap": cur_lap, "compound": target_comp}],
            compound_models=comp_models,
            pit_loss_s=pit_loss_s,
            already_used_compounds=list(already_used),
            rain_by_lap=rain_by_lap,
            sc_by_lap=sc_by_lap,
        )
        box_now_ms = box_now_sim["total_time_ms"]
        if best_plan and best_plan["stops"] and best_plan["stops"][0]["lap"] == cur_lap:
            next_sim = simulate_race_plan(
                start_lap=cur_lap,
                total_laps=total_laps,
                starting_compound=cur_comp,
                starting_wear_pct=cur_wear,
                starting_fuel_kg=fuel_kg,
                fuel_burn_kg_per_lap=burn_rate,
                stops=[{"lap": min(total_laps - 1, cur_lap + 1), "compound": target_comp}],
                compound_models=comp_models,
                pit_loss_s=pit_loss_s,
                already_used_compounds=list(already_used),
                rain_by_lap=rain_by_lap,
                sc_by_lap=sc_by_lap,
            )
            stay_out_ms = next_sim["total_time_ms"]
        elif best_plan:
            stay_out_ms = best_plan["total_time_ms"]

    eff_factor = SC_PIT_LOSS_FACTOR if sc_type == "sc" else (VSC_PIT_LOSS_FACTOR if sc_type == "vsc" else 1.0)
    eff_pit_loss_s = pit_loss_s * eff_factor
    rejoin = _estimate_rejoin_pos_from_grid(
        grid,
        race_meta.get("player_position") or (live_snap.get("driver") or {}).get("position"),
        eff_pit_loss_s * 1000.0,
    )

    uc = _compute_undercut_overcut_pair(
        battle_meta.get("ahead"),
        battle_meta.get("behind"),
        cur_comp,
        cur_wear,
        target_comp,
        comp_models,
    )

    # Synthesize unmistakable primary Pit Wall call
    cliff = comp_models[cur_comp]["cliff_wear_pct"]
    laps_to_cliff = (
        max(0.0, (cliff - cur_wear) / max(0.3, comp_models[cur_comp]["wear_pct_per_lap"]))
        if cur_wear < cliff
        else 0.0
    )
    game_ideal = int(race_meta.get("pit_window_ideal_lap") or 0) or None
    game_latest = int(race_meta.get("pit_window_latest_lap") or 0) or None
    next_stop_lap = pit_window["ideal_lap"] if pit_window else None

    call = "STAY OUT"
    call_tone = "ok"
    call_detail = f"Run to checkered flag on {cur_comp} (est. {laps_to_cliff:.1f}L to cliff)."

    if cur_rain >= 62.0 and cur_comp != "Wet" and cur_lap < total_laps:
        call = "BOX FOR WETS"
        call_tone = "crit"
        call_detail = f"Rain {cur_rain:.0f}% — heavy standing water crossover reached."
    elif cur_rain >= 26.0 and cur_comp in DRY_COMPOUNDS and cur_lap < total_laps:
        call = "BOX FOR INTERS"
        call_tone = "warn"
        call_detail = f"Rain {cur_rain:.0f}% — slick-to-intermediate crossover active."
    elif cur_rain <= 12.0 and cur_comp in ("Inter", "Wet") and cur_lap < total_laps:
        call = "BOX FOR SLICKS"
        call_tone = "warn"
        call_detail = f"Track drying ({cur_rain:.0f}%) — switch to {target_comp}."
    elif sc_type in ("sc", "vsc") and next_stop_lap is not None and (next_stop_lap - cur_lap) <= 5 and cur_lap < total_laps:
        saved_s = pit_loss_s - eff_pit_loss_s
        call = f"BOX UNDER {sc_type.upper()}"
        call_tone = "purple"
        call_detail = f"Save ~{saved_s:.1f}s pit loss ({eff_pit_loss_s:.1f}s net) — fit {target_comp}."
    elif cur_wear >= cliff and cur_lap < total_laps:
        call = "BOX NOW"
        call_tone = "crit"
        call_detail = f"{cur_comp} wear {cur_wear:.1f}% reached cliff ({cliff:.0f}%) — switch to {target_comp}."
    elif (
        uc["defend_behind"]
        and uc["defend_behind"]["verdict"] == "COVER NOW"
        and next_stop_lap is not None
        and (next_stop_lap - cur_lap) <= 2
        and cur_lap < total_laps
    ):
        call = "COVER UNDERCUT"
        call_tone = "warn"
        call_detail = f"{uc['defend_behind']['reason']} — box for {target_comp}."
    elif next_stop_lap is not None and cur_lap >= next_stop_lap and cur_lap < total_laps:
        call = "BOX NOW"
        call_tone = "warn"
        call_detail = f"Ideal pit lap L{next_stop_lap} reached — fit {target_comp}."
    elif (
        uc["attack_ahead"]
        and uc["attack_ahead"]["verdict"] == "STRONG UNDERCUT"
        and next_stop_lap is not None
        and (next_stop_lap - cur_lap) <= 2
        and cur_lap < total_laps
    ):
        call = "UNDERCUT OPEN"
        call_tone = "blue"
        call_detail = f"{uc['attack_ahead']['reason']} — box for {target_comp}."
    elif pit_window and cur_lap >= pit_window["earliest_lap"] and cur_lap < total_laps:
        call = "WINDOW OPEN"
        call_tone = "blue"
        call_detail = (
            f"Target L{pit_window['ideal_lap']} (window L{pit_window['earliest_lap']}–L{pit_window['latest_lap']}) "
            f"→ {target_comp}."
        )
    elif next_stop_lap is not None:
        in_laps = max(1, next_stop_lap - cur_lap)
        call = "STAY OUT"
        call_tone = "ok"
        call_detail = f"Box in {in_laps}L (target L{next_stop_lap} → {target_comp}). Wear {cur_wear:.1f}%."

    fuel_margin_laps = car_meta.get("fuel_remaining_laps")
    fuel_note = None
    if fuel_margin_laps is not None:
        fm = float(fuel_margin_laps)
        if fm < 0:
            fuel_note = f"Fuel deficit {fm:.2f}L — lift & coast needed"
        elif fm < 0.35:
            fuel_note = f"Fuel tight (+{fm:.2f}L margin)"

    return {
        "active": True,
        "source": source,
        "track_name": track_name,
        "session_type": session_type,
        "is_race": True,
        "current_lap": cur_lap,
        "total_laps": total_laps,
        "laps_remaining": rem_laps,
        "current_compound": cur_comp,
        "current_wear_pct": round(cur_wear, 1),
        "tyre_age_laps": tyre_age,
        "laps_to_cliff": round(laps_to_cliff, 1),
        "safety_car_type": sc_type,
        "effective_pit_loss_s": round(eff_pit_loss_s, 1),
        "green_pit_loss_s": round(pit_loss_s, 1),
        "confidence": comp_models[cur_comp]["confidence"],
        "data_source": comp_models[cur_comp]["source"],
        "call": call,
        "call_tone": call_tone,
        "call_detail": call_detail,
        "fuel_note": fuel_note,
        "weather_crossover": crossover,
        "pit_window": pit_window,
        "game_pit_window": {
            "ideal_lap": game_ideal,
            "latest_lap": game_latest,
            "rejoin_position": int(race_meta.get("game_pit_rejoin_position") or 0) or None,
        },
        "rejoin_if_box_now": rejoin,
        "box_now_delta_ms": (box_now_ms - stay_out_ms) if (box_now_ms is not None and stay_out_ms is not None) else None,
        "undercut": uc,
        "plans": ranking["plans"],
        "compound_model_active": comp_models[cur_comp],
    }
