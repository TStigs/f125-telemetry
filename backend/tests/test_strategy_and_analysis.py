"""Unit tests for Phase 1 migration 004, Phase 2 strategy.py, and Phase 3 analysis.py."""

from __future__ import annotations

import gzip
import json
import os
import tempfile
import unittest

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

from backend.app.analysis import (
    compute_session_boost_analysis,
    compute_session_pace_analysis,
    compute_session_tyre_thermal,
)
from backend.app.database import BASE_DIR, create_db_engine
from backend.app.init_db import bootstrap_db
from backend.app.models import (
    CarStateSample,
    Driver,
    Lap,
    Session as TelemetrySession,
    SessionParticipant,
    SessionResult,
    Team,
    TelemetryFrame,
    Track,
    TyreStint,
)
from backend.app.strategy import (
    compute_live_strategy,
    compute_session_strategy_forecast,
    estimate_compound_models,
    rain_penalty_and_wear_mult,
    rank_strategy_plans,
    simulate_custom_strategy,
    simulate_race_plan,
)


def _alembic_cfg(db_url: str) -> Config:
    cfg = Config(os.path.join(BASE_DIR, "backend", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _seed_synthetic_race(db, *, with_20hz_boost: bool = True) -> int:
    track = Track(
        game_track_id=99,
        slug="test-circuit",
        name="Silverstone",
        length_m=3000.0,
        sector_1_end_m=1000.0,
        sector_2_end_m=2000.0,
    )
    team_p = Team(game_team_id=901, name="Apex GP", color_hex="#00ff87")
    team_r = Team(game_team_id=902, name="Rival GP", color_hex="#ef4444")
    drv_p = Driver(display_name="Player", normalized_name="player", is_ai=False)
    drv_r = Driver(display_name="Rival", normalized_name="rival", is_ai=True)
    db.add_all([track, team_p, team_r, drv_p, drv_r])
    db.flush()

    aero_json = json.dumps({
        "full": [{"start_frac": 0.05, "end_frac": 0.35, "start_m": 150.0, "end_m": 1050.0}],
        "partial": [],
    })
    sess = TelemetrySession(
        track_id=track.id,
        session_uid="synth-race-001",
        session_type="Race",
        game_year="F1 26",
        packet_format=2026,
        total_laps=12,
        track_length_m=3000.0,
        pit_stop_window_ideal_lap=5,
        pit_stop_window_latest_lap=8,
        active_aero_zones_json=aero_json,
        raw_capture_path="20261208T000000Z_synth.f1udp.gz",
    )
    db.add(sess)
    db.flush()

    sp_p = SessionParticipant(session_id=sess.id, driver_id=drv_p.id, team_id=team_p.id, car_index=0, is_player=True)
    sp_r = SessionParticipant(session_id=sess.id, driver_id=drv_r.id, team_id=team_r.id, car_index=1, is_player=False, is_ai=True)
    db.add_all([sp_p, sp_r])
    db.flush()

    db.add_all([
        SessionResult(session_participant_id=sp_p.id, grid_position=3, finish_position=2, num_pit_stops=1),
        SessionResult(session_participant_id=sp_r.id, grid_position=1, finish_position=1, num_pit_stops=1),
        TyreStint(session_participant_id=sp_p.id, stint_number=1, compound="Soft", visual_compound="Soft", start_lap=1, end_lap=6, starting_wear_pct=0.0, ending_wear_pct=36.0),
        TyreStint(session_participant_id=sp_p.id, stint_number=2, compound="Medium", visual_compound="Medium", start_lap=7, end_lap=12, starting_wear_pct=0.0, ending_wear_pct=21.0),
    ])

    for lnum in range(1, 13):
        is_stint1 = lnum <= 6
        comp = "Soft" if is_stint1 else "Medium"
        age = lnum if is_stint1 else (lnum - 6)
        wear = age * (6.0 if is_stint1 else 3.5)
        fuel_start = 18.0 - (lnum - 1) * 1.4
        fuel_end = max(0.2, fuel_start - 1.4)
        base_ms = 85000 if is_stint1 else 85400
        deg_ms = int(wear * (32 if is_stint1 else 20))
        fuel_ms = int(fuel_start * 33)
        dirty_gap = 900 if lnum in (3, 4) else 3200
        dirty_add = 450 if lnum in (3, 4) else 0
        pit_add = 20500 if lnum == 6 else 0
        lp = Lap(
            session_participant_id=sp_p.id,
            lap_num=lnum,
            lap_status="completed",
            lap_time_ms=base_ms + deg_ms + fuel_ms + dirty_add + pit_add + (3000 if lnum == 1 else 0),
            tyre_compound=comp,
            tyre_age_laps=age,
            max_tyre_wear_pct=wear,
            fuel_start_kg=fuel_start,
            fuel_end_kg=fuel_end,
            is_pit_in_lap=(lnum == 6),
            is_pit_out_lap=(lnum == 7),
            start_position=2,
            end_position=2,
            gap_to_ahead_ms=dirty_gap,
            frame_count=150 if lnum in (2, 3, 4, 8, 9) else 0,
        )
        db.add(lp)
        db.flush()

        # CarState samples including a pit-box wear reset artifact on lap 7 (old 36% -> new 0.5% -> 3.5%)
        cs_wears = [36.0, 0.5, wear] if lnum == 7 else [max(0.0, wear - 2.0), wear]
        for ci, cw in enumerate(cs_wears):
            db.add(CarStateSample(
                lap_id=lp.id,
                sample_index=ci,
                distance_m=ci * 1200.0,
                tyre_wear_fl_pct=cw,
                tyre_wear_fr_pct=round(cw * 0.78, 1),
                tyre_wear_rl_pct=round(cw * 0.82, 1),
                tyre_wear_rr_pct=round(cw * 0.72, 1),
                tyre_surface_temp_fl_c=109 if is_stint1 else 101,
                tyre_surface_temp_fr_c=95,
                tyre_surface_temp_rl_c=97,
                tyre_surface_temp_rr_c=92,
                tyre_inner_temp_fl_c=98 if is_stint1 else 95,
                tyre_inner_temp_fr_c=91,
                tyre_inner_temp_rl_c=92,
                tyre_inner_temp_rr_c=89,
                tyre_pressure_fl_psi=23.5,
                tyre_pressure_fr_psi=23.2,
                tyre_pressure_rl_psi=21.1,
                tyre_pressure_rr_psi=21.0,
                ers_store_pct=65.0,
                ers_deployed_kj=2200.0 * (ci + 1),
                ers_harvested_mguk_kj=2100.0 * (ci + 1),
                ers_deploy_mode=3 if (lnum in (2, 8) and ci == 0) else 1,
                fuel_remaining_kg=fuel_end if ci == len(cs_wears) - 1 else fuel_start,
            ))

        # Build synthetic 3000m loop with TWO straights:
        #   Long Straight A: 100m..1100m (1000m, Active Aero, slow corner exit ~150->305 kph)
        #   Heavy Braking: 1100m..1250m
        #   Short Straight B: 1700m..2060m (360m, no Active Aero, 210->265 kph)
        #   Braking B: 2060m..2180m
        if lnum in (2, 3, 4, 8, 9):
            is_boosted_lap = lnum in (2, 8)
            t_ms = 0
            for si in range(150):
                d = si * 20.0
                if 100.0 <= d <= 1100.0:
                    frac = (d - 100.0) / 1000.0
                    spd = 150.0 + frac * (162.0 if is_boosted_lap else 152.0)
                    thr, brk, gear, glat, glon = 1.0, 0.0, (4 if frac < 0.2 else 7), 0.1, 0.6
                    aero = 1 if 150.0 <= d <= 1050.0 else 0
                    mode = 3 if (is_boosted_lap and 160.0 <= d <= 700.0) else 1
                    # Simulate clipping near end of straight when not boosting
                    mguk = 310.0 if mode == 3 else (35.0 if d > 880.0 else 120.0)
                elif 1100.0 < d <= 1240.0:
                    spd = 290.0 - ((d - 1100.0) / 140.0) * 180.0
                    thr, brk, gear, glat, glon = 0.0, 0.9, 3, 0.2, -4.2
                    aero = 0
                    # Inject intentional wasted boost under braking on lap 8
                    mode = 3 if (lnum == 8 and d <= 1180.0) else 0
                    mguk = 0.0
                elif 1700.0 <= d <= 2060.0:
                    frac = (d - 1700.0) / 360.0
                    spd = 210.0 + frac * 55.0
                    thr, brk, gear, glat, glon = 1.0, 0.0, 6, 0.2, 0.4
                    aero, mode, mguk = 0, 1, 100.0
                elif 2060.0 < d <= 2180.0:
                    spd = 260.0 - ((d - 2060.0) / 120.0) * 100.0
                    thr, brk, gear, glat, glon = 0.0, 0.7, 4, 0.3, -3.1
                    aero, mode, mguk = 0, 0, 0.0
                else:
                    spd, thr, brk, gear, glat, glon = 145.0, 0.55, 0.0, 4, 2.4, 0.0
                    aero, mode, mguk = 0, 0, 25.0

                ang = (d / 3000.0) * 2.0 * 3.14159265
                import math
                wx = math.cos(ang) * 450.0
                wz = math.sin(ang) * 320.0
                dt = int(round((20.0 / max(15.0, spd / 3.6)) * 1000.0))
                t_ms += dt
                db.add(TelemetryFrame(
                    lap_id=lp.id,
                    sample_index=si,
                    frame_id=lnum * 1000 + si,
                    session_time_ms=lnum * 90000 + t_ms,
                    lap_time_ms=t_ms,
                    distance_m=d,
                    speed_kph=round(spd, 1),
                    gear=gear,
                    throttle=thr,
                    brake=brk,
                    steer=0.05 if thr == 1.0 else 0.35,
                    g_force_lat=glat,
                    g_force_lon=glon,
                    world_x_m=wx,
                    world_z_m=wz,
                    drs_active=False,
                    active_aero_mode=aero,
                    overtake_active=(lnum in (2, 3)),
                    ers_deploy_mode=mode if with_20hz_boost else None,
                    engine_power_mguk_kw=mguk if with_20hz_boost else None,
                    engine_power_ice_kw=400.0 if with_20hz_boost else None,
                ))

        # Rival completed lap
        db.add(Lap(
            session_participant_id=sp_r.id,
            lap_num=lnum,
            lap_status="completed",
            lap_time_ms=85200 + int(lnum * 110) + (20500 if lnum == 7 else 0) + (2500 if lnum == 1 else 0),
            tyre_compound="Medium" if lnum <= 7 else "Hard",
            is_pit_in_lap=(lnum == 7),
            is_pit_out_lap=(lnum == 8),
            end_position=1,
            gap_to_ahead_ms=0,
        ))

    db.commit()
    return sess.id


class TestStrategyAndAnalysis(unittest.TestCase):
    def test_alembic_004_upgrade_downgrade_and_path_normalization(self):
        with tempfile.TemporaryDirectory() as td:
            db_url = f"sqlite:///{os.path.join(td, 'mig.db')}"
            cfg = _alembic_cfg(db_url)
            command.upgrade(cfg, "003")

            eng = create_db_engine(db_url)
            with eng.begin() as conn:
                conn.execute(text(
                    "INSERT INTO sessions (session_uid, raw_capture_path, started_at, equal_car_performance, network_game, capture_status, is_archived, created_at) "
                    "VALUES ('u1', '/Users/alice/captures/20261201T000000Z_u1.f1udp.gz', '2026-12-01', 0, 0, 'ended', 0, '2026-12-01')"
                ))

            command.upgrade(cfg, "004")
            insp = inspect(eng)
            s_cols = {c["name"] for c in insp.get_columns("sessions")}
            tf_cols = {c["name"] for c in insp.get_columns("telemetry_frames")}
            self.assertTrue({"pit_stop_window_ideal_lap", "pit_stop_window_latest_lap", "active_aero_zones_json"} <= s_cols)
            self.assertTrue({"ers_deploy_mode", "engine_power_mguk_kw", "engine_power_ice_kw"} <= tf_cols)

            with eng.connect() as conn:
                stored = conn.execute(text("SELECT raw_capture_path FROM sessions WHERE session_uid='u1'")).scalar()
            self.assertEqual(stored, "20261201T000000Z_u1.f1udp.gz")

            command.downgrade(cfg, "003")
            s_cols_after = {c["name"] for c in inspect(eng).get_columns("sessions")}
            self.assertNotIn("active_aero_zones_json", s_cols_after)
            command.upgrade(cfg, "004")
            eng.dispose()

    def test_rain_crossover_and_two_compound_rule(self):
        # Dry: Soft faster than Inter
        s_dry, _ = rain_penalty_and_wear_mult("Soft", 0.0)
        i_dry, _ = rain_penalty_and_wear_mult("Inter", 0.0)
        self.assertLess(s_dry, i_dry)
        # 45% rain: Inter much faster than Soft
        s_wet, _ = rain_penalty_and_wear_mult("Soft", 45.0)
        i_wet, _ = rain_penalty_and_wear_mult("Inter", 45.0)
        self.assertLess(i_wet + 5000.0, s_wet)
        # 75% rain: Full Wet faster than Inter
        i_hvy, _ = rain_penalty_and_wear_mult("Inter", 75.0)
        w_hvy, _ = rain_penalty_and_wear_mult("Wet", 75.0)
        self.assertLess(w_hvy, i_hvy)

        models = estimate_compound_models([], fallback_lap_ms=90000.0)
        ranking = rank_strategy_plans(
            start_lap=1,
            total_laps=14,
            starting_compound="Soft",
            starting_wear_pct=0.0,
            starting_fuel_kg=20.0,
            fuel_burn_kg_per_lap=1.4,
            compound_models=models,
            pit_loss_s=21.0,
            require_two_compounds=True,
        )
        self.assertTrue(len(ranking["plans"]) >= 2)
        for p in ranking["plans"]:
            self.assertTrue(p["is_legal_compounds"])
            self.assertGreaterEqual(len(set(p["sequence"])), 2)

        # SC pit stop must reduce pit loss time vs green flag
        green = simulate_race_plan(
            start_lap=1, total_laps=12, starting_compound="Soft", starting_wear_pct=0.0,
            starting_fuel_kg=18.0, fuel_burn_kg_per_lap=1.4, stops=[{"lap": 6, "compound": "Medium"}],
            compound_models=models, pit_loss_s=22.0,
        )
        sc = simulate_race_plan(
            start_lap=1, total_laps=12, starting_compound="Soft", starting_wear_pct=0.0,
            starting_fuel_kg=18.0, fuel_burn_kg_per_lap=1.4, stops=[{"lap": 6, "compound": "Medium"}],
            compound_models=models, pit_loss_s=22.0, sc_by_lap={6: "sc"},
        )
        self.assertLess(sc["total_pit_loss_ms"], green["total_pit_loss_ms"])

    def test_session_strategy_forecast_whatif_and_live_advisor(self):
        with tempfile.TemporaryDirectory() as td:
            db_url = f"sqlite:///{os.path.join(td, 'strat.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            db = sessionmaker(bind=eng)()
            try:
                sid = _seed_synthetic_race(db)
                fc = compute_session_strategy_forecast(db, sid)
                self.assertTrue(fc["available"])
                self.assertEqual(fc["compound_models"]["Soft"]["source"], "live_session")
                self.assertEqual(fc["compound_models"]["Hard"]["source"], "field_and_prior")
                self.assertEqual(fc["game_pit_window"]["ideal_lap"], 5)

                sim_rain = simulate_custom_strategy(
                    db,
                    sid,
                    stops=[{"lap": 4, "compound": "Inter"}, {"lap": 9, "compound": "Medium"}],
                    rain_window={"enabled": True, "start_lap": 5, "end_lap": 8, "peak_rain_pct": 58.0},
                )
                self.assertIsNotNone(sim_rain["rain_crossover"])
                self.assertIn("Inter", sim_rain["optimal_plan"]["sequence"])
                self.assertEqual(len(sim_rain["lap_deltas"]), 12)

                # Live SC trigger check (zero DB writes)
                live_sc = compute_live_strategy(
                    {
                        "source": "replay",
                        "session": {"track_name": "Silverstone", "session_type": "Race", "session_category": "race", "total_laps": 13},
                        "race": {"safety_car_type": "sc", "rain_percentage": 0.0, "default_pit_loss_s": 20.5},
                        "lap": {"current_lap_num": 5, "last_lap_ms": 91000},
                        "tyres": {"compound": "Soft", "age_laps": 5, "wear_pct": {"fl": 30.0, "fr": 24.0, "rl": 22.0, "rr": 20.0}},
                        "car": {"fuel_remaining_kg": 11.5, "fuel_burn_kg_per_lap": 1.4, "fuel_remaining_laps": 0.5},
                        "driver": {"position": 3},
                        "battle": {"ahead": None, "behind": {"driver_name": "NOR", "position": 4, "gap_ms": 1400, "compound": "Soft", "age_laps": 5}},
                        "grid": [
                            {"position": 1, "gap_to_leader_ms": 0, "is_player": False},
                            {"position": 3, "gap_to_leader_ms": 3000, "is_player": True, "num_pit_stops": 0},
                            {"position": 4, "gap_to_leader_ms": 4400, "is_player": False},
                        ],
                    },
                    db=db,
                )
                self.assertEqual(live_sc["call"], "BOX UNDER SC")
                self.assertLess(live_sc["effective_pit_loss_s"], live_sc["green_pit_loss_s"])
            finally:
                db.close()
                eng.dispose()

    def test_boost_optimizer_pace_and_tyre_thermal(self):
        with tempfile.TemporaryDirectory() as td:
            db_url = f"sqlite:///{os.path.join(td, 'an.db')}"
            bootstrap_db(db_url=db_url)
            eng = create_db_engine(db_url)
            db = sessionmaker(bind=eng)()
            try:
                sid = _seed_synthetic_race(db, with_20hz_boost=True)
                boost = compute_session_boost_analysis(db, sid, mode="lap_time", budget="neutral")
                self.assertTrue(boost["available"])
                self.assertEqual(boost["signal_resolution"], "20hz_native")
                self.assertEqual(boost["mode_3_label"], "Boost")
                self.assertTrue(boost["has_mguk_power"])
                self.assertTrue(boost["has_declared_aero_zones"])
                self.assertGreaterEqual(len(boost["zones"]), 2)
                # Long Active Aero straight (100-1100m) must rank #1 over short straight (1700-2060m)
                top = boost["zones"][0]
                self.assertLess(top["start_m"], 200.0)
                self.assertTrue(top["has_active_aero"])
                self.assertGreater(top["clipping_length_m"], 0.0)
                # Empirical delta should show boosted laps faster (< 0 ms)
                self.assertIsNotNone(top["empirical_delta_ms"])
                self.assertLess(top["empirical_delta_ms"], 0)
                # Wasted boost injected during braking on lap 8 must be caught
                self.assertGreater(boost["wasted_boost"]["breakdown_sec_per_lap"]["braking_or_lift"], 0.0)

                pace = compute_session_pace_analysis(db, sid)
                self.assertTrue(pace["available"])
                ps = pace["player_summary"]
                self.assertEqual(ps["dirty_lap_count"], 2)
                self.assertGreater(ps["dirty_air_penalty_ms"], 0)

                thermal = compute_session_tyre_thermal(db, sid)
                self.assertTrue(thermal["available"])
                self.assertEqual(len(thermal["stints"]), 2)
                self.assertEqual(thermal["stints"][0]["limiting_corner"], "FL")
                # Stint 2 had pit-entry 36%->0.5% reset; wear rate must NOT collapse to 0.0
                self.assertGreater(thermal["stints"][1]["corners"]["fl"]["wear_per_lap_pct"], 2.0)
            finally:
                db.close()
                eng.dispose()


if __name__ == "__main__":
    unittest.main()
