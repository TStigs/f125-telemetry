import asyncio
import bisect
import csv
import gzip
import io
import json
import math
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import case, func, text
from sqlalchemy.orm import Session, joinedload

from .capture_replay import CaptureReplayController
from .database import BASE_DIR, CAPTURES_DIR, DATABASE_URL, SessionLocal, get_db
from .init_db import bootstrap_db, clear_db
from .listener import (
    TRACK_PIT_LOSS_SECONDS,
    classify_session_category,
    detect_local_ip,
    detect_local_ipv4_candidates,
    get_default_allowed_sender_ip,
    get_default_udp_host,
    get_default_udp_port,
    listener,
    normalize_ipv4,
)
from .analysis import (
    compute_session_boost_analysis,
    compute_session_pace_analysis,
    compute_session_tyre_thermal,
)
from .metrics import compute_metrics_for_sessions_batch, compute_session_metrics
from .strategy import (
    DEFAULT_FUEL_EFFECT_S_PER_KG,
    compute_live_strategy,
    compute_session_strategy_forecast,
    simulate_custom_strategy,
)
from .models import (
    CarSetup,
    CarStateSample,
    Driver,
    Event,
    Lap,
    League,
    ListenerSettings,
    Penalty,
    PitStop,
    PitWallLayout,
    RaceEvent,
    Season,
    Session as DBSession,
    SessionCondition,
    SessionParticipant,
    SessionResult,
    Team,
    TelemetryFrame,
    Track,
    TyreStint,
)
from .raw_capture import FORMAT_VERSION, HEADER_STRUCT, MAGIC, is_raw_capture_enabled
from .reingest import reingest_capture_file
from .pitwall_defaults import (
    DEFAULT_PIT_WALL_LAYOUTS,
    VALID_AUTO_SWITCH_RULES,
    VALID_FIT_MODES,
    VALID_WIDGET_TYPES,
    serialize_widgets,
)


# --- Pydantic Request Schemas for User Curation & Pit Wall Layouts ---

class SessionUpdatePayload(BaseModel):
    custom_name: Optional[str] = None
    notes: Optional[str] = None
    is_archived: Optional[bool] = None
    event_id: Optional[int] = None


class LapUpdatePayload(BaseModel):
    is_bookmarked: Optional[bool] = None
    notes: Optional[str] = None


class SetupUpdatePayload(BaseModel):
    name: Optional[str] = None
    notes: Optional[str] = None


class SeasonUpdatePayload(BaseModel):
    custom_name: Optional[str] = None
    notes: Optional[str] = None
    is_archived: Optional[bool] = None


class PitWallWidgetItem(BaseModel):
    id: str = Field(..., min_length=1, max_length=80)
    type: str = Field(..., min_length=1, max_length=64)
    x: int = Field(..., ge=0, le=23)
    y: int = Field(..., ge=0, le=100)
    w: int = Field(..., ge=1, le=24)
    h: int = Field(..., ge=1, le=32)
    config: dict[str, Any] = Field(default_factory=dict)


class PitWallLayoutCreatePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: Optional[str] = Field(default=None, max_length=80)
    description: Optional[str] = None
    fit_mode: str = Field(default="fit")
    auto_switch_rule: Optional[str] = None
    grid_cols: int = Field(default=12, ge=4, le=24)
    grid_rows: int = Field(default=8, ge=2, le=32)
    sort_order: Optional[int] = None
    widgets: list[PitWallWidgetItem] = Field(default_factory=list)


class PitWallLayoutUpdatePayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    fit_mode: Optional[str] = None
    auto_switch_rule: Optional[str] = None
    clear_auto_switch_rule: bool = False
    grid_cols: Optional[int] = Field(default=None, ge=4, le=24)
    grid_rows: Optional[int] = Field(default=None, ge=2, le=32)
    sort_order: Optional[int] = None
    widgets: Optional[list[PitWallWidgetItem]] = None


class PitWallReorderPayload(BaseModel):
    layout_ids: list[int] = Field(..., min_length=1)


class PitWallImportPayload(BaseModel):
    layouts: list[PitWallLayoutCreatePayload] = Field(..., min_length=1)
    overwrite: bool = False


class ListenerSettingsUpdatePayload(BaseModel):
    udp_host: str = Field(..., min_length=1, max_length=64)
    udp_port: int = Field(..., ge=1, le=65535)
    allowed_sender_ip: Optional[str] = Field(default=None, max_length=64)
    display_host_ip: Optional[str] = Field(default=None, max_length=64)
    raw_capture_enabled: bool = False
    start_listener: Optional[bool] = None


class StrategyStopItem(BaseModel):
    lap: int = Field(..., ge=1, le=200)
    compound: str = Field(..., min_length=1, max_length=32)


class StrategyRainWindowPayload(BaseModel):
    enabled: bool = True
    start_lap: int = Field(..., ge=1, le=200)
    end_lap: int = Field(..., ge=1, le=200)
    peak_rain_pct: float = Field(default=55.0, ge=0.0, le=100.0)


class StrategySimulatePayload(BaseModel):
    starting_compound: Optional[str] = Field(default=None, max_length=32)
    stops: list[StrategyStopItem] = Field(default_factory=list, max_length=6)
    pit_loss_override_s: Optional[float] = Field(default=None, ge=8.0, le=45.0)
    fuel_effect_s_per_kg: float = Field(default=DEFAULT_FUEL_EFFECT_S_PER_KG, ge=0.0, le=0.15)
    sc_lap: Optional[int] = Field(default=None, ge=1, le=200)
    sc_type: Optional[str] = Field(default=None, max_length=16)
    rain_window: Optional[StrategyRainWindowPayload] = None


class LapReplayController:
    """Replays a recorded lap from SQLite through the live telemetry feed without writing to the DB."""

    def __init__(self):
        self.active = False
        self.lap_id: Optional[int] = None
        self.speed: float = 1.0
        self.started_at: float = 0.0
        self.frames: list[dict] = []
        self.frame_times_ms: list[int] = []
        self.duration_ms: int = 0
        self.meta: dict = {}

    def start(self, db: Session, lap_id: Optional[int] = None, speed: float = 1.0) -> dict:
        target_lap = None
        if lap_id is not None:
            target_lap = (
                db.query(Lap)
                .options(
                    joinedload(Lap.participant).joinedload(SessionParticipant.driver),
                    joinedload(Lap.participant).joinedload(SessionParticipant.team),
                    joinedload(Lap.participant)
                    .joinedload(SessionParticipant.session)
                    .joinedload(DBSession.track),
                )
                .filter_by(id=lap_id)
                .first()
            )

        if not target_lap:
            target_lap = (
                db.query(Lap)
                .options(
                    joinedload(Lap.participant).joinedload(SessionParticipant.driver),
                    joinedload(Lap.participant).joinedload(SessionParticipant.team),
                    joinedload(Lap.participant)
                    .joinedload(SessionParticipant.session)
                    .joinedload(DBSession.track),
                )
                .filter(Lap.frame_count > 0)
                .order_by(Lap.frame_count.desc(), Lap.id.desc())
                .first()
            )

        if not target_lap:
            return {"active": False, "error": "No recorded laps available to replay"}

        raw_frames = (
            db.query(TelemetryFrame)
            .filter_by(lap_id=target_lap.id)
            .order_by(TelemetryFrame.sample_index.asc())
            .all()
        )
        if not raw_frames:
            return {"active": False, "error": f"Lap #{target_lap.lap_num} has no telemetry frames"}

        car_states = (
            db.query(CarStateSample)
            .filter_by(lap_id=target_lap.id)
            .order_by(CarStateSample.sample_index.asc())
            .all()
        )
        state_times = [cs.lap_time_ms or 0 for cs in car_states]

        participant = target_lap.participant
        driver_name = (
            participant.driver.display_name
            if (participant and participant.driver)
            else (participant.driver_name_raw if participant else "Player")
        )
        team_name = (
            participant.team.name
            if (participant and participant.team)
            else (participant.team_name_raw if participant else None)
        )
        session = participant.session if participant else None
        track_name = session.track.name if (session and session.track) else "Unknown Track"

        base_ms = raw_frames[0].lap_time_ms or 0
        frames_list: list[dict] = []
        times_list: list[int] = []
        running_top_speed = 0.0
        for idx, f in enumerate(raw_frames):
            t_ms = (f.lap_time_ms - base_ms) if f.lap_time_ms is not None else int(idx * 50)
            if times_list and t_ms < times_list[-1]:
                t_ms = times_list[-1] + 16
            spd = float(f.speed_kph or 0.0)
            if spd > running_top_speed:
                running_top_speed = spd

            wear = {"fl": 0.0, "fr": 0.0, "rl": 0.0, "rr": 0.0}
            surf_temp = {"fl": 0, "fr": 0, "rl": 0, "rr": 0}
            inner_temp = {"fl": 0, "fr": 0, "rl": 0, "rr": 0}
            pressure_psi = {"fl": 0.0, "fr": 0.0, "rl": 0.0, "rr": 0.0}
            ers_pct = None
            fuel_kg = None
            fuel_laps = None
            if car_states:
                cs_pos = max(0, bisect.bisect_right(state_times, f.lap_time_ms or t_ms) - 1)
                cs = car_states[min(cs_pos, len(car_states) - 1)]
                wear = {
                    "fl": round(float(cs.tyre_wear_fl_pct or 0.0), 1),
                    "fr": round(float(cs.tyre_wear_fr_pct or 0.0), 1),
                    "rl": round(float(cs.tyre_wear_rl_pct or 0.0), 1),
                    "rr": round(float(cs.tyre_wear_rr_pct or 0.0), 1),
                }
                surf_temp = {
                    "fl": int(cs.tyre_surface_temp_fl_c or 0),
                    "fr": int(cs.tyre_surface_temp_fr_c or 0),
                    "rl": int(cs.tyre_surface_temp_rl_c or 0),
                    "rr": int(cs.tyre_surface_temp_rr_c or 0),
                }
                inner_temp = {
                    "fl": int(cs.tyre_inner_temp_fl_c or 0),
                    "fr": int(cs.tyre_inner_temp_fr_c or 0),
                    "rl": int(cs.tyre_inner_temp_rl_c or 0),
                    "rr": int(cs.tyre_inner_temp_rr_c or 0),
                }
                pressure_psi = {
                    "fl": round(float(cs.tyre_pressure_fl_psi or 0.0), 1),
                    "fr": round(float(cs.tyre_pressure_fr_psi or 0.0), 1),
                    "rl": round(float(cs.tyre_pressure_rl_psi or 0.0), 1),
                    "rr": round(float(cs.tyre_pressure_rr_psi or 0.0), 1),
                }
                ers_pct = cs.ers_store_pct
                fuel_kg = cs.fuel_remaining_kg
                fuel_laps = cs.fuel_remaining_laps

            gear = int(f.gear or 0)
            rpm = int(f.engine_rpm) if f.engine_rpm is not None else (
                int(min(12800, max(4000, (spd * 38) + (gear * 350)))) if spd > 5 else 3800
            )
            frames_list.append({
                "frame_id": f.frame_id or idx,
                "lap_time_ms": f.lap_time_ms or t_ms,
                "distance_m": round(float(f.distance_m or 0.0), 1),
                "speed_kph": round(spd, 1),
                "engine_rpm": rpm,
                "gear": gear,
                "throttle": round(float(f.throttle or 0.0), 3),
                "brake": round(float(f.brake or 0.0), 3),
                "steer": round(float(f.steer or 0.0), 3),
                "drs": bool(f.drs_active),
                "active_aero_mode": ("Straight" if f.active_aero_mode == 1 else "Corner")
                if f.active_aero_mode is not None
                else None,
                "overtake_active": bool(f.overtake_active),
                "top_speed_kph": round(running_top_speed, 1),
                "ers_store_pct": ers_pct,
                "fuel_remaining_kg": fuel_kg,
                "fuel_remaining_laps": fuel_laps,
                "wear": wear,
                "surface_temp_c": surf_temp,
                "inner_temp_c": inner_temp,
                "pressure_psi": pressure_psi,
                "position_xyz": {
                    "x": round(float(f.world_x_m or 0.0), 2),
                    "y": round(float(f.world_y_m or 0.0), 2),
                    "z": round(float(f.world_z_m or 0.0), 2),
                },
            })
            times_list.append(t_ms)

        self.frames = frames_list
        self.frame_times_ms = times_list
        self.duration_ms = max(times_list[-1], 1000)
        self.lap_id = target_lap.id
        self.speed = max(0.25, min(4.0, float(speed)))
        self.started_at = time.monotonic()
        self.meta = {
            "session_db_id": session.id if session else None,
            "track_db_id": session.track.id if (session and session.track) else None,
            "track_id": session.track.game_track_id if (session and session.track) else None,
            "lap_id": target_lap.id,
            "lap_num": target_lap.lap_num,
            "driver_name": driver_name,
            "team_name": team_name,
            "track_name": track_name,
            "session_type": session.session_type if session else "Replay",
            "session_category": classify_session_category(session.session_type if session else None),
            "session_uid": session.session_uid if session else None,
            "weather": session.weather_start if session else "Dry",
            "track_temp_c": session.track_temp_start_c if session else None,
            "air_temp_c": session.air_temp_start_c if session else None,
            "total_laps": session.total_laps if session else None,
            "track_length_m": session.track_length_m if session else None,
            "sector_1_end_m": session.track.sector_1_end_m if (session and session.track) else None,
            "sector_2_end_m": session.track.sector_2_end_m if (session and session.track) else None,
            "tyre_compound": target_lap.tyre_compound or "Soft",
            "tyre_actual_compound": target_lap.tyre_actual_compound,
            "tyre_age_laps": target_lap.tyre_age_laps or 0,
            "sector_1_ms": target_lap.sector_1_ms or 0,
            "sector_2_ms": target_lap.sector_2_ms or 0,
            "lap_time_ms": target_lap.lap_time_ms or self.duration_ms,
            "is_valid": bool(target_lap.is_valid),
        }
        self.active = True
        return {
            "active": True,
            "lap_id": self.lap_id,
            "lap_num": target_lap.lap_num,
            "driver_name": driver_name,
            "track_name": track_name,
            "frame_count": len(self.frames),
            "duration_ms": self.duration_ms,
            "speed": self.speed,
        }

    def stop(self) -> dict:
        self.active = False
        return {"active": False}

    def overlay_snapshot(self, base: dict) -> dict:
        if not self.active or not self.frames or base.get("source") == "ps5":
            base["replay"] = {"active": self.active, "lap_id": self.lap_id, "speed": self.speed}
            return base

        elapsed_ms = int((time.monotonic() - self.started_at) * 1000.0 * self.speed) % self.duration_ms
        idx = max(0, min(bisect.bisect_right(self.frame_times_ms, elapsed_ms) - 1, len(self.frames) - 1))
        f = self.frames[idx]

        s1 = self.meta["sector_1_ms"]
        s2 = self.meta["sector_2_ms"]
        cur_time = f["lap_time_ms"]
        if s1 and s2 and cur_time >= s1 + s2:
            current_sector = 3
        elif s1 and cur_time >= s1:
            current_sector = 2
        else:
            current_sector = 1

        rev_pct = int(max(0, min(100, (f["engine_rpm"] - 9500) / 30)))

        return {
            "source": "replay",
            "timestamp_ms": int(time.time() * 1000),
            "session": {
                "session_db_id": self.meta["session_db_id"],
                "track_id": self.meta.get("track_id"),
                "track_db_id": self.meta.get("track_db_id"),
                "track_name": self.meta["track_name"],
                "session_type": self.meta["session_type"],
                "session_category": self.meta.get("session_category", "practice"),
                "session_uid": self.meta["session_uid"],
                "weather": self.meta["weather"],
                "track_temp_c": self.meta["track_temp_c"],
                "air_temp_c": self.meta["air_temp_c"],
                "total_laps": self.meta["total_laps"],
                "track_length_m": self.meta["track_length_m"],
                "sector_1_end_m": self.meta.get("sector_1_end_m"),
                "sector_2_end_m": self.meta.get("sector_2_end_m"),
                "session_time_left_s": None,
                "session_duration_s": None,
            },
            "driver": {
                "name": self.meta["driver_name"],
                "team": self.meta["team_name"],
                "car_index": 0,
                "position": 1,
            },
            "car": {
                "speed_kph": f["speed_kph"],
                "gear": f["gear"],
                "engine_rpm": f["engine_rpm"],
                "rev_lights_percent": rev_pct,
                "throttle": f["throttle"],
                "brake": f["brake"],
                "steer": f["steer"],
                "drs": f["drs"],
                "drs_allowed": False,
                "drs_activation_distance_m": None,
                "active_aero_mode": f["active_aero_mode"],
                "active_aero_available": False,
                "overtake_active": f["overtake_active"],
                "overtake_available": False,
                "is_2026_regulations": f["active_aero_mode"] is not None,
                "front_brake_bias": None,
                "ers_store_pct": f["ers_store_pct"],
                "ers_deploy_mode": None,
                "ers_deploy_mode_label": None,
                "ers_deployed_kj": None,
                "ers_harvested_mguk_kj": None,
                "ers_harvested_mguh_kj": None,
                "ers_harvested_total_kj": None,
                "ers_harvest_limit_kj": None,
                "ers_deploy_limit_kj": None,
                "fuel_remaining_kg": f["fuel_remaining_kg"],
                "fuel_capacity_kg": None,
                "fuel_remaining_laps": f["fuel_remaining_laps"],
                "fuel_mix": None,
                "fuel_mix_label": None,
                "fuel_burn_kg_per_lap": None,
                "fuel_laps_in_tank": None,
            },
            "lap": {
                "current_lap_num": self.meta["lap_num"],
                "lap_time_ms": cur_time,
                "last_lap_time_ms": self.meta["lap_time_ms"],
                "sector_1_ms": s1 if (s1 and cur_time >= s1) else 0,
                "sector_2_ms": s2 if (s1 and s2 and cur_time >= s1 + s2) else 0,
                "current_sector": current_sector,
                "distance_m": f["distance_m"],
                "is_valid": self.meta["is_valid"],
                "top_speed_kph": f["top_speed_kph"],
                "pit_status": 0,
                "num_pit_stops": 0,
                "best_lap_ms": self.meta["lap_time_ms"],
                "best_sector_1_ms": s1 or None,
                "best_sector_2_ms": s2 or None,
                "best_sector_3_ms": None,
                "overall_best_s1_ms": None,
                "overall_best_s2_ms": None,
                "overall_best_s3_ms": None,
                "sector_1_status": None,
                "sector_2_status": None,
                "delta_session_best_ms": None,
                "delta_last_lap_ms": None,
                "delta_track_pb_ms": None,
                "track_pb_lap_ms": None,
            },
            "tyres": {
                "compound": self.meta["tyre_compound"],
                "actual_compound": self.meta["tyre_actual_compound"],
                "age_laps": self.meta["tyre_age_laps"],
                "wear": f["wear"],
                "surface_temp_c": f["surface_temp_c"],
                "inner_temp_c": f["inner_temp_c"],
                "pressure_psi": f["pressure_psi"],
            },
            "position_xyz": f["position_xyz"],
            "race": {
                "safety_car_status": 0,
                "safety_car_type": "none",
                "safety_car_label": "Green Flag",
                "safety_car_delta_s": 0.0,
                "yellow_flag_zones": 0,
                "rain_percentage": 0.0,
                "pit_speed_limit_kph": 80,
                "default_pit_loss_s": TRACK_PIT_LOSS_SECONDS.get(self.meta["track_name"], 21.5),
                "pit_window_ideal_lap": 0,
                "pit_window_latest_lap": 0,
                "game_pit_rejoin_position": 0,
                "player_penalties_s": 0,
                "pit_stop_should_serve_pen": False,
                "num_safety_car_periods": 0,
                "num_vsc_periods": 0,
                "num_red_flag_periods": 0,
                "player_position": 1,
                "grid_size": 0,
                "active_cars": 0,
                "gap_ahead_ms": None,
                "gap_behind_ms": None,
                "gap_leader_ms": None,
                "car_ahead": None,
                "car_behind": None,
                "standings": [],
            },
            "weather": {
                "current": self.meta["weather"],
                "track_temp_c": self.meta["track_temp_c"],
                "air_temp_c": self.meta["air_temp_c"],
                "rain_percentage": 0.0,
                "forecast_accuracy": "Perfect",
                "forecast": [],
                "crossover_alert": None,
            },
            "battle": {
                "player_recent_laps_ms": [self.meta["lap_time_ms"]] if self.meta["lap_time_ms"] else [],
                "player_avg_3_ms": self.meta["lap_time_ms"] or None,
                "ahead": None,
                "behind": None,
            },
            "track_map": {
                "track_id": self.meta.get("track_id"),
                "track_db_id": self.meta.get("track_db_id"),
                "track_name": self.meta["track_name"],
                "track_length_m": self.meta["track_length_m"],
                "sector_1_end_m": self.meta.get("sector_1_end_m"),
                "sector_2_end_m": self.meta.get("sector_2_end_m"),
                "marshal_zones": [],
                "cars": [
                    {
                        "car_index": 0,
                        "position": 1,
                        "driver_name": self.meta["driver_name"],
                        "team_short": None,
                        "team_color": "#00b0ff",
                        "is_player": True,
                        "pit_status": 0,
                        "is_retired": False,
                        "x": f["position_xyz"]["x"],
                        "z": f["position_xyz"]["z"],
                        "yaw": None,
                        "lap_distance_m": f["distance_m"],
                        "lap_progress": round(
                            (f["distance_m"] % self.meta["track_length_m"]) / self.meta["track_length_m"], 4
                        )
                        if (self.meta["track_length_m"] and self.meta["track_length_m"] > 0 and f["distance_m"] >= 0)
                        else None,
                    }
                ],
                "pit_exit_ghost": None,
            },
            "frame_id": f["frame_id"],
            "ingestion": base["ingestion"],
            "replay": {
                "active": True,
                "mode": "lap",
                "paused": False,
                "filename": None,
                "lap_id": self.lap_id,
                "lap_num": self.meta["lap_num"],
                "driver_name": self.meta["driver_name"],
                "track_name": self.meta["track_name"],
                "progress_pct": round((elapsed_ms / self.duration_ms) * 100.0, 1),
                "speed": self.speed,
            },
        }


replay_controller = LapReplayController()
capture_replay_controller = CaptureReplayController()


def _compose_live_snapshot() -> dict:
    """Compose active live telemetry snapshot with precedence: Live PS5 > Capture Replay > Lap Replay > Idle."""
    base = listener.get_live_snapshot()
    if base.get("source") == "ps5":
        base["replay"] = {
            "active": False,
            "mode": None,
            "paused": False,
            "filename": None,
            "lap_id": None,
            "speed": 1.0,
        }
        return base
    if capture_replay_controller.active:
        return capture_replay_controller.overlay_snapshot(base)
    return replay_controller.overlay_snapshot(base)


def _is_demo_mode() -> bool:
    return os.environ.get("F1_DEMO_MODE", "0").strip().lower() in ("1", "true", "yes", "on")


def _require_writable_mode(action: str = "This action") -> None:
    if _is_demo_mode():
        raise HTTPException(
            status_code=403,
            detail=f"{action} is disabled in public demo mode (read-only).",
        )


def _get_default_display_host_ip() -> Optional[str]:
    raw = os.environ.get("F1_DISPLAY_HOST_IP", "").strip()
    if not raw:
        return None
    try:
        return normalize_ipv4(raw, allow_empty=True)
    except ValueError:
        return None


def _default_listener_settings() -> dict[str, Any]:
    return {
        "udp_host": get_default_udp_host(),
        "udp_port": get_default_udp_port(),
        "allowed_sender_ip": get_default_allowed_sender_ip(),
        "display_host_ip": _get_default_display_host_ip(),
        "raw_capture_enabled": is_raw_capture_enabled(),
    }


def apply_persisted_listener_settings(db: Session, target_listener=listener) -> Optional[ListenerSettings]:
    """Load saved singleton UDP settings from SQLite (if any) into the active listener."""
    row = db.query(ListenerSettings).filter_by(id=1).first()
    if not row:
        return None
    try:
        target_listener.reconfigure(
            host=row.udp_host,
            port=int(row.udp_port),
            allowed_sender_ip=row.allowed_sender_ip,
            raw_capture_enabled=bool(row.raw_capture_enabled),
            start_if_stopped=False,
            validate_bind_when_stopped=False,
        )
    except ValueError:
        pass
    return row


def _build_listener_settings_response(db: Session) -> dict[str, Any]:
    demo_mode = _is_demo_mode()
    defaults = _default_listener_settings()
    row = db.query(ListenerSettings).filter_by(id=1).first()
    live_ing = listener.get_live_snapshot().get("ingestion", {})

    detected_lan_ip = None if demo_mode else detect_local_ip()
    local_ips = [] if demo_mode else detect_local_ipv4_candidates()
    display_host_ip = (row.display_host_ip if row else None) or defaults["display_host_ip"]
    is_docker_subnet = bool(
        detected_lan_ip
        and (
            detected_lan_ip.startswith("172.17.")
            or detected_lan_ip.startswith("172.18.")
            or detected_lan_ip.startswith("172.19.")
            or detected_lan_ip.startswith("172.2")
        )
        and not display_host_ip
    )
    udp_host = row.udp_host if row else listener.host
    udp_port = int(row.udp_port) if row else int(listener.port)
    allowed_sender_ip = row.allowed_sender_ip if row else listener.allowed_sender_ip
    raw_capture_enabled = bool(row.raw_capture_enabled) if row else bool(listener.raw_writer.enabled)
    recommended_game_ip = None if demo_mode else (
        display_host_ip
        or (udp_host if udp_host != "0.0.0.0" else None)
        or detected_lan_ip
    )

    return {
        "udp_host": udp_host,
        "udp_port": udp_port,
        "allowed_sender_ip": allowed_sender_ip,
        "display_host_ip": display_host_ip,
        "raw_capture_enabled": raw_capture_enabled,
        "source": "database" if row else "default",
        "updated_at": row.updated_at.isoformat() if (row and row.updated_at) else None,
        "demo_mode": demo_mode,
        "listener_running": bool(listener.running),
        "listener_disabled_by_env": os.environ.get("F1_DISABLE_LISTENER", "0") == "1",
        "active_udp_host": listener.host,
        "active_udp_port": int(listener.port),
        "bind_error": live_ing.get("bind_error"),
        "detected_lan_ip": detected_lan_ip,
        "local_ips": local_ips,
        "recommended_game_ip": recommended_game_ip,
        "docker_subnet_warning": False if demo_mode else is_docker_subnet,
        "last_sender_ip": None if demo_mode else live_ing.get("last_sender_ip"),
        "packets_total": int(live_ing.get("packets_total") or 0),
        "packets_per_sec": int(live_ing.get("packets_per_sec") or 0),
        "filtered_packets": int(live_ing.get("filtered_packets") or 0),
        "packet_format": live_ing.get("packet_format"),
        "defaults": defaults,
    }


def _start_demo_broadcast_if_configured(db: Session) -> Optional[str]:
    """Auto-start the shared looping .f1udp.gz broadcast when running in F1_DEMO_MODE=1."""
    if not _is_demo_mode():
        return None
    cap_dir = capture_replay_controller.captures_dir
    if not os.path.isdir(cap_dir):
        return None
    preferred = os.environ.get("F1_DEMO_BROADCAST_CAPTURE", "").strip()
    target_name: Optional[str] = None
    if preferred:
        safe = os.path.basename(preferred)
        if safe.endswith(".f1udp.gz") and os.path.isfile(os.path.join(cap_dir, safe)):
            target_name = safe
    if target_name is None:
        candidates = [
            (os.path.getsize(os.path.join(cap_dir, e)), e)
            for e in os.listdir(cap_dir)
            if e.endswith(".f1udp.gz") and os.path.isfile(os.path.join(cap_dir, e))
        ]
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            target_name = candidates[0][1]
    if not target_name:
        return None
    try:
        speed = float(os.environ.get("F1_DEMO_BROADCAST_SPEED", "1.5") or "1.5")
    except ValueError:
        speed = 1.5
    speed = max(0.25, min(8.0, speed))
    uid = _extract_capture_session_uid(target_name)
    sess = (
        db.query(DBSession)
        .filter(DBSession.raw_capture_path.endswith(target_name))
        .order_by(DBSession.id.desc())
        .first()
    )
    if not sess and uid:
        sess = db.query(DBSession).filter_by(session_uid=uid).order_by(DBSession.id.desc()).first()
    try:
        min_lap = int(os.environ.get("F1_DEMO_BROADCAST_START_LAP", "2") or "2")
    except ValueError:
        min_lap = 2
    try:
        capture_replay_controller.start(
            filename=target_name,
            speed=speed,
            session_db_id=sess.id if sess else None,
            loop=True,
            skip_to_action=True,
            min_start_lap=max(1, min_lap),
        )
        return target_name
    except Exception as exc:
        print(f"⚠️ Demo broadcast auto-start failed for {target_name}: {exc}")
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    bootstrap_db()
    startup_db = SessionLocal()
    try:
        apply_persisted_listener_settings(startup_db)
        if _is_demo_mode():
            started_cap = _start_demo_broadcast_if_configured(startup_db)
            if started_cap:
                print(f"📺 Demo broadcast active: {started_cap}")
    finally:
        startup_db.close()
    listener.finalize_stale_sessions()
    if os.environ.get("F1_DISABLE_LISTENER", "0") != "1" and not _is_demo_mode():
        listener.start()
    yield
    capture_replay_controller.stop()
    listener.stop()


app = FastAPI(title="F1 Telemetry & Season Hub API (v3)", lifespan=lifespan)

_raw_cors_origins = os.environ.get("F1_CORS_ORIGINS", "*").strip()
_cors_origins = [o.strip() for o in _raw_cors_origins.split(",") if o.strip()] or ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


FRONTEND_DIST_DIR = os.environ.get(
    "F1_FRONTEND_DIST_DIR",
    os.path.join(BASE_DIR, "frontend", "dist"),
)
_FRONTEND_INDEX = os.path.join(FRONTEND_DIST_DIR, "index.html")
_FRONTEND_ASSETS = os.path.join(FRONTEND_DIST_DIR, "assets")
if os.path.isdir(_FRONTEND_ASSETS):
    app.mount("/assets", StaticFiles(directory=_FRONTEND_ASSETS), name="frontend-assets")


class _SecurityAndCacheHeadersMiddleware:
    """Pure ASGI header middleware (avoids BaseHTTPMiddleware overhead on 20 Hz SSE streams)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_hashed_asset = (scope.get("path") or "").startswith("/assets/")

        async def _send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                keys = {k.lower() for k, _ in headers}
                if b"x-content-type-options" not in keys:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if b"referrer-policy" not in keys:
                    headers.append((b"referrer-policy", b"strict-origin-when-cross-origin"))
                if is_hashed_asset and b"cache-control" not in keys:
                    headers.append((b"cache-control", b"public, max-age=31536000, immutable"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send_with_headers)


app.add_middleware(_SecurityAndCacheHeadersMiddleware)


@app.get("/")
def root(request: Request):
    accept = (request.headers.get("accept") or "").lower()
    if os.path.isfile(_FRONTEND_INDEX) and "text/html" in accept:
        return FileResponse(_FRONTEND_INDEX, media_type="text/html")
    return {
        "status": "ok",
        "schema_version": "v3",
        "demo_mode": _is_demo_mode(),
        "message": "F1 Telemetry & Season Hub API Server is active",
        "endpoints": {
            "docs": "/docs",
            "health": "/api/health",
            "status": "/api/status",
            "seasons": "/api/seasons",
            "sessions": "/api/sessions",
        },
    }


@app.get("/favicon.svg", include_in_schema=False)
def serve_favicon():
    fav = os.path.join(FRONTEND_DIST_DIR, "favicon.svg")
    if os.path.isfile(fav):
        return FileResponse(fav, media_type="image/svg+xml")
    raise HTTPException(status_code=404, detail="Not found")


@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "schema_version": "v3",
        "message": "F1 Telemetry Backend is running",
        "listener_running": listener.running,
        "current_track": listener.current_track_name,
    }


@app.post("/api/database/reset")
def reset_db_endpoint():
    _require_writable_mode("Database reset")
    if os.environ.get("F1_ALLOW_DB_RESET", "0") != "1":
        raise HTTPException(
            status_code=403,
            detail="Database reset is disabled by default to protect recorded history. Set F1_ALLOW_DB_RESET=1 to enable.",
        )
    clear_db()
    listener.reset_session_caches()
    return {"status": "success", "message": "Database reset cleanly via Alembic downgrade/upgrade."}


@app.get("/api/status")
def get_status(db: Session = Depends(get_db)):
    frames_count = db.query(func.count(TelemetryFrame.id)).scalar() or 0
    demo_mode = _is_demo_mode()
    featured_sid: Optional[int] = None
    if capture_replay_controller.active and capture_replay_controller.session_db_id:
        featured_sid = capture_replay_controller.session_db_id
    else:
        feat = (
            db.query(DBSession.id)
            .filter(DBSession.is_archived == False, DBSession.session_type.ilike("%race%"))  # noqa: E712
            .order_by(DBSession.id.desc())
            .first()
        )
        if feat:
            featured_sid = int(feat[0])
    return {
        "status": "connected" if frames_count > 0 else "waiting_for_data",
        "listener_active": listener.running,
        "udp_host": None if demo_mode else listener.host,
        "udp_port": listener.port,
        "current_track": listener.current_track_name,
        "demo_mode": demo_mode,
        "demo_broadcast_filename": capture_replay_controller.filename if (demo_mode and capture_replay_controller.active) else None,
        "demo_featured_session_id": featured_sid,
        "raw_capture_enabled": bool(listener.raw_writer.enabled),
        "counts": {
            "leagues": db.query(func.count(League.id)).scalar() or 0,
            "seasons": db.query(func.count(Season.id)).scalar() or 0,
            "events": db.query(func.count(Event.id)).scalar() or 0,
            "sessions": db.query(func.count(DBSession.id)).scalar() or 0,
            "drivers": db.query(func.count(Driver.id)).scalar() or 0,
            "tracks": db.query(func.count(Track.id)).scalar() or 0,
            "teams": db.query(func.count(Team.id)).scalar() or 0,
            "participants": db.query(func.count(SessionParticipant.id)).scalar() or 0,
            "laps": db.query(func.count(Lap.id)).scalar() or 0,
            "telemetry_frames": frames_count,
            "car_state_samples": db.query(func.count(CarStateSample.id)).scalar() or 0,
            "car_setups": db.query(func.count(CarSetup.id)).scalar() or 0,
            "tyre_stints": db.query(func.count(TyreStint.id)).scalar() or 0,
            "pit_stops": db.query(func.count(PitStop.id)).scalar() or 0,
            "penalties": db.query(func.count(Penalty.id)).scalar() or 0,
            "race_events": db.query(func.count(RaceEvent.id)).scalar() or 0,
            "session_results": db.query(func.count(SessionResult.id)).scalar() or 0,
        },
    }


@app.post("/api/listener/start")
def start_listener():
    if _is_demo_mode():
        raise HTTPException(status_code=403, detail="Listener controls are disabled in demo mode.")
    success = listener.start()
    return {
        "success": success,
        "running": listener.running,
        "udp_host": listener.host,
        "udp_port": listener.port,
        "error": listener.bind_error,
    }


@app.post("/api/listener/stop")
def stop_listener():
    if _is_demo_mode():
        raise HTTPException(status_code=403, detail="Listener controls are disabled in demo mode.")
    listener.stop()
    return {
        "success": True,
        "running": listener.running,
        "udp_host": listener.host,
        "udp_port": listener.port,
        "error": None,
    }


@app.get("/api/listener/settings")
def get_listener_settings(db: Session = Depends(get_db)):
    return _build_listener_settings_response(db)


@app.put("/api/listener/settings")
def update_listener_settings(
    payload: ListenerSettingsUpdatePayload,
    db: Session = Depends(get_db),
):
    if _is_demo_mode():
        raise HTTPException(status_code=403, detail="Connection settings are read-only in demo mode.")

    try:
        norm_host = normalize_ipv4(payload.udp_host) or "0.0.0.0"
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Bind IP: {exc}") from exc

    try:
        norm_sender = normalize_ipv4(payload.allowed_sender_ip, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Allowed Sender IP: {exc}") from exc

    try:
        norm_display = normalize_ipv4(payload.display_host_ip, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Display Host IP: {exc}") from exc

    disabled_by_env = os.environ.get("F1_DISABLE_LISTENER", "0") == "1"
    if payload.start_listener is True and disabled_by_env:
        raise HTTPException(
            status_code=409,
            detail="Cannot start listener while F1_DISABLE_LISTENER=1 is set in the environment.",
        )

    ok, err = listener.reconfigure(
        host=norm_host,
        port=int(payload.udp_port),
        allowed_sender_ip=norm_sender,
        raw_capture_enabled=bool(payload.raw_capture_enabled),
        start_if_stopped=bool(payload.start_listener is True),
        validate_bind_when_stopped=not disabled_by_env,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=err or "Failed to apply UDP listener settings.")

    if payload.start_listener is False and listener.running:
        listener.stop()

    now_utc = datetime.now(timezone.utc)
    row = db.query(ListenerSettings).filter_by(id=1).first()
    if row is None:
        row = ListenerSettings(
            id=1,
            udp_host=norm_host,
            udp_port=int(payload.udp_port),
            allowed_sender_ip=norm_sender,
            display_host_ip=norm_display,
            raw_capture_enabled=bool(payload.raw_capture_enabled),
            updated_at=now_utc,
        )
        db.add(row)
    else:
        row.udp_host = norm_host
        row.udp_port = int(payload.udp_port)
        row.allowed_sender_ip = norm_sender
        row.display_host_ip = norm_display
        row.raw_capture_enabled = bool(payload.raw_capture_enabled)
        row.updated_at = now_utc
    db.commit()
    return _build_listener_settings_response(db)


@app.post("/api/listener/settings/reset")
def reset_listener_settings(db: Session = Depends(get_db)):
    if _is_demo_mode():
        raise HTTPException(status_code=403, detail="Connection settings are read-only in demo mode.")

    defaults = _default_listener_settings()
    disabled_by_env = os.environ.get("F1_DISABLE_LISTENER", "0") == "1"
    ok, err = listener.reconfigure(
        host=defaults["udp_host"],
        port=int(defaults["udp_port"]),
        allowed_sender_ip=defaults["allowed_sender_ip"],
        raw_capture_enabled=bool(defaults["raw_capture_enabled"]),
        start_if_stopped=False,
        validate_bind_when_stopped=not disabled_by_env,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=err or "Failed to restore default UDP listener settings.")

    row = db.query(ListenerSettings).filter_by(id=1).first()
    if row is not None:
        db.delete(row)
        db.commit()
    return _build_listener_settings_response(db)


_sse_cache_ts: float = 0.0
_sse_cache_frame: bytes = b""
_live_strategy_cache_ts: float = 0.0
_live_strategy_cache_payload: Optional[dict[str, Any]] = None


def _get_cached_sse_frame(ttl_s: float = 0.045) -> bytes:
    """Serialize the 20 Hz SSE snapshot once per tick and fan out identical bytes to all viewers."""
    global _sse_cache_ts, _sse_cache_frame
    now_m = time.monotonic()
    if _sse_cache_frame and (now_m - _sse_cache_ts) < ttl_s:
        return _sse_cache_frame
    snapshot = _compose_live_snapshot()
    frame = f"data: {json.dumps(snapshot, separators=(',', ':'))}\n\n".encode("utf-8")
    _sse_cache_ts = now_m
    _sse_cache_frame = frame
    return frame


@app.get("/api/live")
def get_live_snapshot():
    return _compose_live_snapshot()


@app.get("/api/live/stream")
async def stream_live_telemetry(request: Request):
    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            yield _get_cached_sse_frame()
            await asyncio.sleep(0.05)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/live/replay/start")
def start_live_replay(
    lap_id: Optional[int] = Query(default=None),
    speed: float = Query(default=1.0, ge=0.25, le=4.0),
    db: Session = Depends(get_db),
):
    _require_writable_mode("Replay control")
    capture_replay_controller.stop()
    return replay_controller.start(db, lap_id=lap_id, speed=speed)


@app.post("/api/live/replay/stop")
def stop_live_replay():
    _require_writable_mode("Replay control")
    capture_replay_controller.stop()
    return replay_controller.stop()


def _extract_capture_session_uid(filename: str) -> Optional[str]:
    """Parse session_uid from '<YYYYMMDDTHHMMSSZ>_<uid>.f1udp.gz'."""
    stem = filename[:-len(".f1udp.gz")] if filename.endswith(".f1udp.gz") else filename
    if "_" in stem:
        uid = stem.split("_", 1)[1].strip()
        return uid or None
    return None


@app.get("/api/live/replay/captures")
def list_replayable_captures(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """List raw .f1udp.gz session captures available for full-grid offline Pit Wall replay."""
    cap_dir = capture_replay_controller.captures_dir
    if not os.path.isdir(cap_dir):
        return []

    files: list[tuple[float, str, str, int]] = []
    for entry in os.listdir(cap_dir):
        if not entry.endswith(".f1udp.gz"):
            continue
        full_path = os.path.join(cap_dir, entry)
        if not os.path.isfile(full_path):
            continue
        try:
            st = os.stat(full_path)
            if st.st_size < 16:
                continue
            files.append((st.st_mtime, entry, full_path, st.st_size))
        except OSError:
            continue

    files.sort(key=lambda item: item[0], reverse=True)
    files = files[:limit]

    # Cross-reference with SQLite sessions for friendly track/session labels
    all_sessions = (
        db.query(DBSession)
        .options(joinedload(DBSession.track))
        .order_by(DBSession.id.desc())
        .limit(200)
        .all()
    )
    by_basename: dict[str, DBSession] = {}
    by_uid: dict[str, DBSession] = {}
    for s in all_sessions:
        if s.raw_capture_path:
            by_basename[os.path.basename(s.raw_capture_path)] = s
        if s.session_uid and s.session_uid not in by_uid:
            by_uid[s.session_uid] = s

    lap_counts_by_sess: dict[int, int] = {}
    matched_sess_ids = {
        s.id for s in (
            by_basename.get(entry) or by_uid.get(_extract_capture_session_uid(entry) or "")
            for _, entry, _, _ in files
        )
        if s is not None
    }
    if matched_sess_ids:
        rows = (
            db.query(SessionParticipant.session_id, func.count(Lap.id))
            .join(Lap, Lap.session_participant_id == SessionParticipant.id)
            .filter(
                SessionParticipant.session_id.in_(matched_sess_ids),
                SessionParticipant.is_player == True,  # noqa: E712
            )
            .group_by(SessionParticipant.session_id)
            .all()
        )
        lap_counts_by_sess = {int(sid): int(cnt) for sid, cnt in rows}

    out = []
    for mtime, entry, _full_path, size_bytes in files:
        uid = _extract_capture_session_uid(entry)
        sess = by_basename.get(entry) or (by_uid.get(uid) if uid else None)
        track_name = None
        if sess:
            track_name = sess.custom_name or (sess.track.name if sess.track else None)
        out.append({
            "filename": entry,
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024.0 * 1024.0), 2),
            "modified_at": datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(),
            "session_id": sess.id if sess else None,
            "session_uid": uid,
            "track_name": track_name,
            "session_type": sess.session_type if sess else None,
            "total_laps": sess.total_laps if sess else None,
            "player_laps": lap_counts_by_sess.get(sess.id, 0) if sess else 0,
            "is_active": capture_replay_controller.active and capture_replay_controller.filename == entry,
        })
    return out


@app.post("/api/live/replay/capture/start")
def start_capture_replay(
    filename: str = Query(..., min_length=1),
    speed: float = Query(default=1.0, ge=0.25, le=8.0),
    loop: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    """Stream a raw .f1udp.gz capture into the live Pit Wall purely in memory (zero DB writes)."""
    _require_writable_mode("Capture replay control")
    try:
        full_path = capture_replay_controller.resolve_capture_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # Resolve matching DB session (read-only) so stint history & session inspect link work
    uid = _extract_capture_session_uid(os.path.basename(full_path))
    sess = (
        db.query(DBSession)
        .filter(DBSession.raw_capture_path.endswith(os.path.basename(full_path)))
        .order_by(DBSession.id.desc())
        .first()
    )
    if not sess and uid:
        sess = db.query(DBSession).filter_by(session_uid=uid).order_by(DBSession.id.desc()).first()

    replay_controller.stop()
    return capture_replay_controller.start(
        filename=os.path.basename(full_path),
        speed=speed,
        session_db_id=sess.id if sess else None,
        loop=loop,
    )


@app.post("/api/live/replay/capture/pause")
def toggle_capture_replay_pause(paused: Optional[bool] = Query(default=None)):
    _require_writable_mode("Capture replay control")
    if not capture_replay_controller.active:
        raise HTTPException(status_code=400, detail="No capture replay is currently active")
    return capture_replay_controller.set_paused(paused)


@app.post("/api/live/replay/capture/speed")
def update_capture_replay_speed(speed: float = Query(..., ge=0.25, le=8.0)):
    _require_writable_mode("Capture replay control")
    if not capture_replay_controller.active:
        raise HTTPException(status_code=400, detail="No capture replay is currently active")
    return capture_replay_controller.set_speed(speed)


# --- Capture Storage Manager Endpoints (Self-Hosted Privacy & Lifecycle) ---

def _get_sqlite_disk_bytes(db: Session) -> int:
    url = str(db.get_bind().url) if db.get_bind() is not None else DATABASE_URL
    if not url.startswith("sqlite:///"):
        return 0
    path = url[len("sqlite:///"):]
    if not path or path == ":memory:":
        return 0
    total = 0
    for suffix in ("", "-wal", "-shm"):
        fp = path + suffix
        if os.path.isfile(fp):
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _safe_delete_capture_file(filename: str) -> bool:
    """Safely delete a .f1udp.gz file strictly inside CAPTURES_DIR."""
    try:
        full_path = capture_replay_controller.resolve_capture_path(filename)
    except (ValueError, FileNotFoundError):
        return False
    if capture_replay_controller.active and capture_replay_controller.filename == os.path.basename(full_path):
        capture_replay_controller.stop()
    if listener.raw_writer.current_path and os.path.abspath(listener.raw_writer.current_path) == full_path:
        listener.raw_writer.close()
    try:
        os.remove(full_path)
        return True
    except OSError:
        return False


@app.get("/api/captures")
def list_capture_storage(db: Session = Depends(get_db)):
    """Return SQLite + .f1udp.gz disk footprint and per-file metadata for the Storage Manager."""
    demo_mode = _is_demo_mode()
    cap_dir = capture_replay_controller.captures_dir
    files = list_replayable_captures(limit=100, db=db)

    linked_basenames = {
        os.path.basename(r[0])
        for r in db.query(DBSession.raw_capture_path).filter(DBSession.raw_capture_path.isnot(None)).all()
        if r[0]
    }
    total_cap_bytes = 0
    orphan_count = 0
    orphan_bytes = 0
    enriched: list[dict[str, Any]] = []
    for item in files:
        sz = int(item["size_bytes"])
        total_cap_bytes += sz
        is_orphan = item["session_id"] is None and item["filename"] not in linked_basenames
        if is_orphan:
            orphan_count += 1
            orphan_bytes += sz
        enriched.append({
            **item,
            "is_orphan": is_orphan,
        })

    db_bytes = _get_sqlite_disk_bytes(db)
    return {
        "demo_mode": demo_mode,
        "raw_capture_enabled": bool(listener.raw_writer.enabled),
        "captures_dir_display": None if demo_mode else os.path.abspath(cap_dir),
        "db_size_bytes": db_bytes,
        "db_size_mb": round(db_bytes / (1024.0 * 1024.0), 2),
        "captures_count": len(enriched),
        "captures_size_bytes": total_cap_bytes,
        "captures_size_mb": round(total_cap_bytes / (1024.0 * 1024.0), 2),
        "orphan_count": orphan_count,
        "orphan_size_mb": round(orphan_bytes / (1024.0 * 1024.0), 2),
        "max_upload_mb": int(os.environ.get("F1_MAX_CAPTURE_UPLOAD_MB", "250") or "250"),
        "files": enriched,
    }


@app.get("/api/captures/{filename}/download")
def download_capture_file(filename: str):
    """Download a recorded .f1udp.gz capture file (self-hosted only)."""
    _require_writable_mode("Capture file download")
    try:
        full_path = capture_replay_controller.resolve_capture_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(
        full_path,
        media_type="application/gzip",
        filename=os.path.basename(full_path),
    )


@app.delete("/api/captures/{filename}")
def delete_capture_file_endpoint(filename: str, db: Session = Depends(get_db)):
    """Delete a single .f1udp.gz capture file from disk while keeping SQLite telemetry intact."""
    _require_writable_mode("Capture file deletion")
    try:
        full_path = capture_replay_controller.resolve_capture_path(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    safe_name = os.path.basename(full_path)
    deleted = _safe_delete_capture_file(safe_name)
    if not deleted:
        raise HTTPException(status_code=500, detail="Could not delete capture file")

    linked_rows = (
        db.query(DBSession)
        .filter(DBSession.raw_capture_path.endswith(safe_name))
        .all()
    )
    for row in linked_rows:
        row.raw_capture_path = None
    if linked_rows:
        db.commit()

    return {"deleted": True, "filename": safe_name, "unlinked_sessions": len(linked_rows)}


@app.post("/api/captures/prune-orphans")
def prune_orphan_captures(db: Session = Depends(get_db)):
    """Delete all .f1udp.gz files in CAPTURES_DIR that have no matching session in SQLite."""
    _require_writable_mode("Orphan capture pruning")
    info = list_capture_storage(db=db)
    removed: list[str] = []
    freed_bytes = 0
    for item in info["files"]:
        if item["is_orphan"]:
            if _safe_delete_capture_file(item["filename"]):
                removed.append(item["filename"])
                freed_bytes += int(item["size_bytes"])
    return {
        "deleted_count": len(removed),
        "freed_mb": round(freed_bytes / (1024.0 * 1024.0), 2),
        "deleted_files": removed,
    }


@app.post("/api/captures/upload", status_code=201)
async def upload_capture_file(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=160),
    reingest: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Stream-upload a shared .f1udp.gz file (validated against F1UDP01 magic header; self-hosted only)."""
    _require_writable_mode("Capture file upload")
    raw_name = os.path.basename(filename.replace("\\", "/")).strip()
    if not raw_name.endswith(".f1udp.gz"):
        raise HTTPException(status_code=400, detail="Filename must end with .f1udp.gz")
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name[:-len(".f1udp.gz")]).strip("._") or "imported"
    safe_name = f"{stem[:96]}.f1udp.gz"

    max_mb = max(1, int(os.environ.get("F1_MAX_CAPTURE_UPLOAD_MB", "250") or "250"))
    max_bytes = max_mb * 1024 * 1024

    cap_dir = capture_replay_controller.captures_dir
    os.makedirs(cap_dir, exist_ok=True)
    dest_path = os.path.abspath(os.path.join(cap_dir, safe_name))
    base_dir = os.path.abspath(cap_dir)
    if not dest_path.startswith(base_dir + os.sep):
        raise HTTPException(status_code=400, detail="Invalid capture filename")

    if os.path.exists(dest_path):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_name = f"{stamp}_{safe_name}"
        dest_path = os.path.abspath(os.path.join(cap_dir, safe_name))

    tmp_fd, tmp_path = tempfile.mkstemp(prefix=".upload_", suffix=".f1udp.gz", dir=cap_dir)
    total_written = 0
    try:
        with os.fdopen(tmp_fd, "wb") as out_fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Capture exceeds max upload size of {max_mb} MB.",
                    )
                out_fh.write(chunk)

        if total_written < 16:
            raise HTTPException(status_code=400, detail="Uploaded file is empty or too small.")

        # Validate gzip stream & F1UDP01 binary header
        try:
            with gzip.open(tmp_path, "rb") as gz:
                hdr = gz.read(HEADER_STRUCT.size)
            if len(hdr) < HEADER_STRUCT.size:
                raise HTTPException(status_code=400, detail="Invalid capture: truncated header.")
            magic, version, _flags = HEADER_STRUCT.unpack(hdr)
            if magic != MAGIC or version != FORMAT_VERSION:
                raise HTTPException(status_code=400, detail="Invalid capture: unrecognized F1UDP01 header.")
        except HTTPException:
            raise
        except (OSError, EOFError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid gzip capture file: {exc}") from exc

        os.replace(tmp_path, dest_path)
    except BaseException:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    reingest_summary = None
    if reingest:
        from sqlalchemy.orm import sessionmaker as _sm
        bind = db.get_bind()
        reingest_summary = reingest_capture_file(
            dest_path,
            session_factory=_sm(autocommit=False, autoflush=False, bind=bind),
        )

    return {
        "uploaded": True,
        "filename": safe_name,
        "size_bytes": total_written,
        "size_mb": round(total_written / (1024.0 * 1024.0), 2),
        "reingested": bool(reingest),
        "reingest_summary": reingest_summary,
    }


# --- Track Outline Endpoints (for Live 2D Track Map) ---

_track_outline_cache: dict[tuple[int, int], dict] = {}


def _downsample_outline_points(
    raw_pts: list[tuple[float, float, float]], max_points: int = 280
) -> list[dict]:
    """Deduplicate, sort monotonically by lap distance, and evenly downsample (d, x, z) points."""
    if not raw_pts:
        return []
    ordered = sorted(raw_pts, key=lambda p: p[0])
    # Filter tiny distance jitter
    filtered: list[tuple[float, float, float]] = []
    for d, x, z in ordered:
        if not filtered or d >= filtered[-1][0] + 4.0:
            filtered.append((d, x, z))
    if len(filtered) <= max_points:
        chosen = filtered
    else:
        step = (len(filtered) - 1) / float(max_points - 1)
        chosen = [filtered[int(round(i * step))] for i in range(max_points)]
    return [{"d": round(d, 1), "x": round(x, 1), "z": round(z, 1)} for d, x, z in chosen]


def _compute_outline_bounds(points: list[dict]) -> Optional[dict]:
    if not points:
        return None
    xs = [p["x"] for p in points]
    zs = [p["z"] for p in points]
    return {
        "min_x": round(min(xs), 1),
        "max_x": round(max(xs), 1),
        "min_z": round(min(zs), 1),
        "max_z": round(max(zs), 1),
    }


def _build_track_outline(db: Session, track: Track) -> dict:
    bind_key = id(db.get_bind())
    cache_key = (bind_key, track.id)
    cached = _track_outline_cache.get(cache_key)
    if cached is not None and len(cached.get("points", [])) >= 20:
        return cached

    # Prefer a valid completed player lap with rich telemetry frames; fallback to any lap on this track
    best_lap = (
        db.query(Lap)
        .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
        .join(DBSession, SessionParticipant.session_id == DBSession.id)
        .filter(
            DBSession.track_id == track.id,
            SessionParticipant.is_player == True,  # noqa: E712
            Lap.is_valid == True,  # noqa: E712
            Lap.lap_status == "completed",
            Lap.frame_count >= 50,
        )
        .order_by(Lap.frame_count.desc(), Lap.lap_time_ms.asc())
        .first()
    )
    if best_lap is None:
        best_lap = (
            db.query(Lap)
            .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
            .join(DBSession, SessionParticipant.session_id == DBSession.id)
            .filter(DBSession.track_id == track.id, Lap.frame_count >= 20)
            .order_by(Lap.frame_count.desc(), Lap.id.desc())
            .first()
        )

    points: list[dict] = []
    source = "empty"
    if best_lap is not None:
        frames = (
            db.query(TelemetryFrame)
            .filter(TelemetryFrame.lap_id == best_lap.id)
            .order_by(TelemetryFrame.sample_index.asc())
            .all()
        )
        trimmed = _trim_post_finish_wraparound(frames)
        raw_pts = [
            (float(f.distance_m), float(f.world_x_m), float(f.world_z_m))
            for f in trimmed
            if (
                f.distance_m is not None
                and float(f.distance_m) >= 0.0
                and f.world_x_m is not None
                and f.world_z_m is not None
                and (float(f.world_x_m) != 0.0 or float(f.world_z_m) != 0.0)
            )
        ]
        points = _downsample_outline_points(raw_pts, max_points=280)
        if points:
            source = "db"

    payload = {
        "track_id": track.id,
        "game_track_id": track.game_track_id,
        "track_name": track.name,
        "length_m": track.length_m,
        "sector_1_end_m": track.sector_1_end_m,
        "sector_2_end_m": track.sector_2_end_m,
        "source": source,
        "point_count": len(points),
        "bounds": _compute_outline_bounds(points),
        "points": points,
    }
    if len(points) >= 20:
        _track_outline_cache[cache_key] = payload
    return payload


@app.get("/api/tracks/{track_id}/outline")
def get_track_outline(track_id: int, db: Session = Depends(get_db)):
    """Return a downsampled 2D (x, z, distance_m) circuit outline derived from recorded telemetry frames."""
    track = db.query(Track).filter_by(id=track_id).first()
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")
    return _build_track_outline(db, track)


@app.get("/api/live/track-outline")
def get_live_track_outline(
    track_id: Optional[int] = Query(default=None),
    game_track_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Resolve the active live/replay circuit outline from SQLite, falling back to live-traced points."""
    snap = _compose_live_snapshot()
    sess_meta = snap.get("session") or {}
    t_db_id = track_id or sess_meta.get("track_db_id")
    t_game_id = game_track_id if game_track_id is not None else sess_meta.get("track_id")
    t_name = sess_meta.get("track_name")

    track = None
    if t_db_id is not None:
        track = db.query(Track).filter_by(id=t_db_id).first()
    if track is None and t_game_id is not None:
        track = db.query(Track).filter_by(game_track_id=t_game_id).first()
    if track is None and t_name:
        track = db.query(Track).filter_by(name=t_name).first()

    if track is not None:
        outline = _build_track_outline(db, track)
        if outline["point_count"] >= 20:
            return outline

    # Fallback to in-memory live-traced coordinates (works on brand-new unseen circuits)
    live_pts = (
        capture_replay_controller.get_live_track_trace()
        if capture_replay_controller.active and snap.get("source") == "replay"
        else listener.get_live_track_trace()
    )
    return {
        "track_id": track.id if track else None,
        "game_track_id": t_game_id,
        "track_name": t_name or (track.name if track else None),
        "length_m": sess_meta.get("track_length_m") or (track.length_m if track else None),
        "sector_1_end_m": sess_meta.get("sector_1_end_m") or (track.sector_1_end_m if track else None),
        "sector_2_end_m": sess_meta.get("sector_2_end_m") or (track.sector_2_end_m if track else None),
        "source": "live_trace" if live_pts else "empty",
        "point_count": len(live_pts),
        "bounds": _compute_outline_bounds(live_pts),
        "points": live_pts,
    }


# --- Customizable Pit Wall Layouts CRUD (SQLite-backed for multi-device sync) ---

def _ensure_pitwall_defaults(db: Session) -> None:
    if db.query(PitWallLayout).count() == 0:
        for preset in DEFAULT_PIT_WALL_LAYOUTS:
            db.add(
                PitWallLayout(
                    slug=preset["slug"],
                    name=preset["name"],
                    description=preset.get("description"),
                    fit_mode=preset["fit_mode"],
                    auto_switch_rule=preset.get("auto_switch_rule"),
                    grid_cols=preset["grid_cols"],
                    grid_rows=preset["grid_rows"],
                    sort_order=preset["sort_order"],
                    is_builtin=True,
                    layout_json=serialize_widgets(preset["widgets"]),
                )
            )
        db.commit()


def _serialize_pitwall_layout(row: PitWallLayout) -> dict:
    try:
        widgets = json.loads(row.layout_json) if row.layout_json else []
        if not isinstance(widgets, list):
            widgets = []
    except Exception:
        widgets = []
    return {
        "id": row.id,
        "slug": row.slug,
        "name": row.name,
        "description": row.description,
        "fit_mode": row.fit_mode,
        "auto_switch_rule": row.auto_switch_rule,
        "grid_cols": row.grid_cols,
        "grid_rows": row.grid_rows,
        "sort_order": row.sort_order,
        "is_builtin": bool(row.is_builtin),
        "widgets": widgets,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _normalize_auto_switch_rule(rule: Optional[str]) -> Optional[str]:
    if rule is None:
        return None
    cleaned = rule.strip().lower()
    if cleaned in ("", "none", "null"):
        return None
    if cleaned not in VALID_AUTO_SWITCH_RULES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid auto_switch_rule {rule!r}. Allowed: race, quali, practice, time_trial, or null.",
        )
    return cleaned


def _validate_pitwall_widgets(widgets: list[PitWallWidgetItem], grid_cols: int) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[str] = set()
    for w in widgets:
        if w.type not in VALID_WIDGET_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown Pit Wall widget type {w.type!r}.",
            )
        if w.id in seen_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Duplicate widget id {w.id!r} in layout.",
            )
        seen_ids.add(w.id)
        clamped_x = min(w.x, max(0, grid_cols - 1))
        clamped_w = min(w.w, max(1, grid_cols - clamped_x))
        out.append({
            "id": w.id,
            "type": w.type,
            "x": clamped_x,
            "y": w.y,
            "w": clamped_w,
            "h": w.h,
            "config": w.config or {},
        })
    return out


def _make_unique_layout_slug(db: Session, base_name: str, preferred_slug: Optional[str] = None) -> str:
    raw = (preferred_slug or base_name).strip().lower()
    base = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")[:64] or "pitwall-page"
    candidate = base
    suffix = 2
    while db.query(PitWallLayout.id).filter_by(slug=candidate).first() is not None:
        candidate = f"{base[:58]}-{suffix}"
        suffix += 1
    return candidate


@app.get("/api/pitwall/layouts")
def list_pitwall_layouts(db: Session = Depends(get_db)):
    """Return all saved Live Pit Wall pages ordered by tab sort_order (auto-seeds 4 defaults if empty)."""
    _ensure_pitwall_defaults(db)
    rows = (
        db.query(PitWallLayout)
        .order_by(PitWallLayout.sort_order.asc(), PitWallLayout.id.asc())
        .all()
    )
    return [_serialize_pitwall_layout(r) for r in rows]


@app.post("/api/pitwall/layouts", status_code=201)
def create_pitwall_layout(payload: PitWallLayoutCreatePayload, db: Session = Depends(get_db)):
    """Create a new custom Live Pit Wall page persisted in SQLite for cross-device sync."""
    _require_writable_mode("Saving Pit Wall layouts")
    _ensure_pitwall_defaults(db)
    fit_mode = payload.fit_mode.strip().lower()
    if fit_mode not in VALID_FIT_MODES:
        raise HTTPException(status_code=400, detail="fit_mode must be 'fit' or 'scroll'")
    rule = _normalize_auto_switch_rule(payload.auto_switch_rule)
    widgets_clean = _validate_pitwall_widgets(payload.widgets, payload.grid_cols)

    if rule is not None:
        db.query(PitWallLayout).filter(PitWallLayout.auto_switch_rule == rule).update(
            {PitWallLayout.auto_switch_rule: None}, synchronize_session=False
        )

    sort_order = payload.sort_order
    if sort_order is None:
        max_order = db.query(func.max(PitWallLayout.sort_order)).scalar()
        sort_order = (max_order + 1) if max_order is not None else 0

    slug = _make_unique_layout_slug(db, payload.name, payload.slug)
    row = PitWallLayout(
        slug=slug,
        name=payload.name.strip(),
        description=payload.description.strip() if payload.description else None,
        fit_mode=fit_mode,
        auto_switch_rule=rule,
        grid_cols=payload.grid_cols,
        grid_rows=payload.grid_rows,
        sort_order=sort_order,
        is_builtin=False,
        layout_json=serialize_widgets(widgets_clean),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_pitwall_layout(row)


@app.put("/api/pitwall/layouts/{layout_id}")
def update_pitwall_layout(
    layout_id: int,
    payload: PitWallLayoutUpdatePayload,
    db: Session = Depends(get_db),
):
    _require_writable_mode("Updating Pit Wall layouts")
    """Update a Live Pit Wall page's name, grid dimensions, fit mode, auto-switch rule, or widget layout."""
    row = db.query(PitWallLayout).filter_by(id=layout_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Pit Wall layout not found")

    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Layout name cannot be empty")
        row.name = cleaned_name
    if payload.description is not None:
        row.description = payload.description.strip() or None
    if payload.fit_mode is not None:
        fm = payload.fit_mode.strip().lower()
        if fm not in VALID_FIT_MODES:
            raise HTTPException(status_code=400, detail="fit_mode must be 'fit' or 'scroll'")
        row.fit_mode = fm
    if payload.grid_cols is not None:
        row.grid_cols = payload.grid_cols
    if payload.grid_rows is not None:
        row.grid_rows = payload.grid_rows
    if payload.sort_order is not None:
        row.sort_order = payload.sort_order

    if payload.clear_auto_switch_rule:
        row.auto_switch_rule = None
    elif payload.auto_switch_rule is not None:
        rule = _normalize_auto_switch_rule(payload.auto_switch_rule)
        if rule is not None:
            db.query(PitWallLayout).filter(
                PitWallLayout.auto_switch_rule == rule,
                PitWallLayout.id != row.id,
            ).update({PitWallLayout.auto_switch_rule: None}, synchronize_session=False)
        row.auto_switch_rule = rule

    if payload.widgets is not None:
        widgets_clean = _validate_pitwall_widgets(payload.widgets, row.grid_cols)
        row.layout_json = serialize_widgets(widgets_clean)

    db.commit()
    db.refresh(row)
    return _serialize_pitwall_layout(row)


@app.delete("/api/pitwall/layouts/{layout_id}")
def delete_pitwall_layout(layout_id: int, db: Session = Depends(get_db)):
    """Delete a saved Live Pit Wall page (always preserving at least one remaining page)."""
    _require_writable_mode("Deleting Pit Wall layouts")
    row = db.query(PitWallLayout).filter_by(id=layout_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Pit Wall layout not found")
    total = db.query(PitWallLayout).count()
    if total <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the last remaining Pit Wall page")
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": layout_id}


@app.post("/api/pitwall/layouts/reorder")
def reorder_pitwall_layouts(payload: PitWallReorderPayload, db: Session = Depends(get_db)):
    """Update tab ordering for Pit Wall pages."""
    _require_writable_mode("Reordering Pit Wall layouts")
    rows = db.query(PitWallLayout).all()
    by_id = {r.id: r for r in rows}
    order_idx = 0
    seen: set[int] = set()
    for lid in payload.layout_ids:
        if lid in by_id and lid not in seen:
            by_id[lid].sort_order = order_idx
            seen.add(lid)
            order_idx += 1
    for r in sorted(rows, key=lambda x: (x.sort_order, x.id)):
        if r.id not in seen:
            r.sort_order = order_idx
            order_idx += 1
    db.commit()
    ordered = (
        db.query(PitWallLayout)
        .order_by(PitWallLayout.sort_order.asc(), PitWallLayout.id.asc())
        .all()
    )
    return [_serialize_pitwall_layout(r) for r in ordered]


@app.post("/api/pitwall/layouts/import")
def import_pitwall_layouts(payload: PitWallImportPayload, db: Session = Depends(get_db)):
    """Import one or more JSON Pit Wall layouts (optionally overwriting matching slugs)."""
    _require_writable_mode("Importing Pit Wall layouts")
    _ensure_pitwall_defaults(db)
    imported: list[PitWallLayout] = []
    max_order = db.query(func.max(PitWallLayout.sort_order)).scalar()
    next_order = (max_order + 1) if max_order is not None else 0

    for item in payload.layouts:
        fit_mode = item.fit_mode.strip().lower()
        if fit_mode not in VALID_FIT_MODES:
            raise HTTPException(status_code=400, detail="fit_mode must be 'fit' or 'scroll'")
        rule = _normalize_auto_switch_rule(item.auto_switch_rule)
        widgets_clean = _validate_pitwall_widgets(item.widgets, item.grid_cols)

        existing = (
            db.query(PitWallLayout).filter_by(slug=item.slug).first()
            if (payload.overwrite and item.slug)
            else None
        )
        if rule is not None:
            q = db.query(PitWallLayout).filter(PitWallLayout.auto_switch_rule == rule)
            if existing is not None:
                q = q.filter(PitWallLayout.id != existing.id)
            q.update({PitWallLayout.auto_switch_rule: None}, synchronize_session=False)

        if existing is not None:
            existing.name = item.name.strip()
            existing.description = item.description.strip() if item.description else None
            existing.fit_mode = fit_mode
            existing.auto_switch_rule = rule
            existing.grid_cols = item.grid_cols
            existing.grid_rows = item.grid_rows
            existing.layout_json = serialize_widgets(widgets_clean)
            imported.append(existing)
        else:
            slug = _make_unique_layout_slug(db, item.name, item.slug)
            row = PitWallLayout(
                slug=slug,
                name=item.name.strip(),
                description=item.description.strip() if item.description else None,
                fit_mode=fit_mode,
                auto_switch_rule=rule,
                grid_cols=item.grid_cols,
                grid_rows=item.grid_rows,
                sort_order=item.sort_order if item.sort_order is not None else next_order,
                is_builtin=False,
                layout_json=serialize_widgets(widgets_clean),
            )
            next_order += 1
            db.add(row)
            db.flush()
            imported.append(row)

    db.commit()
    for r in imported:
        db.refresh(r)
    return {
        "imported_count": len(imported),
        "layouts": [_serialize_pitwall_layout(r) for r in imported],
    }


@app.post("/api/pitwall/layouts/reset-defaults")
def reset_pitwall_defaults(
    wipe_custom: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    _require_writable_mode("Resetting Pit Wall layouts")
    """Restore the 4 built-in Pit Wall starter pages (preserving custom pages unless wipe_custom=true)."""
    if wipe_custom:
        db.query(PitWallLayout).delete(synchronize_session=False)
        db.flush()

    for preset in DEFAULT_PIT_WALL_LAYOUTS:
        rule = preset.get("auto_switch_rule")
        if rule is not None:
            db.query(PitWallLayout).filter(
                PitWallLayout.auto_switch_rule == rule,
                PitWallLayout.slug != preset["slug"],
            ).update({PitWallLayout.auto_switch_rule: None}, synchronize_session=False)

        existing = db.query(PitWallLayout).filter_by(slug=preset["slug"]).first()
        if existing:
            existing.name = preset["name"]
            existing.description = preset.get("description")
            existing.fit_mode = preset["fit_mode"]
            existing.auto_switch_rule = rule
            existing.grid_cols = preset["grid_cols"]
            existing.grid_rows = preset["grid_rows"]
            existing.sort_order = preset["sort_order"]
            existing.is_builtin = True
            existing.layout_json = serialize_widgets(preset["widgets"])
        else:
            db.add(
                PitWallLayout(
                    slug=preset["slug"],
                    name=preset["name"],
                    description=preset.get("description"),
                    fit_mode=preset["fit_mode"],
                    auto_switch_rule=rule,
                    grid_cols=preset["grid_cols"],
                    grid_rows=preset["grid_rows"],
                    sort_order=preset["sort_order"],
                    is_builtin=True,
                    layout_json=serialize_widgets(preset["widgets"]),
                )
            )

    db.commit()
    rows = (
        db.query(PitWallLayout)
        .order_by(PitWallLayout.sort_order.asc(), PitWallLayout.id.asc())
        .all()
    )
    return [_serialize_pitwall_layout(r) for r in rows]


@app.get("/api/live/replay/laps")
def get_replayable_laps(limit: int = Query(default=30, ge=1, le=100), db: Session = Depends(get_db)):
    """List recent recorded laps with frame-by-frame telemetry available for Pit Wall replay."""
    rows = (
        db.query(Lap)
        .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
        .join(DBSession, SessionParticipant.session_id == DBSession.id)
        .options(
            joinedload(Lap.participant).joinedload(SessionParticipant.driver),
            joinedload(Lap.participant).joinedload(SessionParticipant.session).joinedload(DBSession.track),
        )
        .filter(
            Lap.frame_count > 0,
            DBSession.is_archived == False,  # noqa: E712
        )
        .order_by(DBSession.id.desc(), SessionParticipant.is_player.desc(), Lap.lap_num.desc())
        .limit(limit)
        .all()
    )
    out = []
    for l in rows:
        sp = l.participant
        sess = sp.session if sp else None
        track_name = (sess.track.name if (sess and sess.track) else "Unknown Track")
        driver_name = (
            sp.driver.display_name
            if (sp and sp.driver)
            else (sp.driver_name_raw if sp else "Player")
        )
        out.append({
            "lap_id": l.id,
            "session_id": sess.id if sess else None,
            "track_name": (sess.custom_name or track_name) if sess else track_name,
            "session_type": sess.session_type if sess else "Session",
            "lap_num": l.lap_num,
            "lap_time_ms": l.lap_time_ms,
            "lap_status": l.lap_status,
            "is_valid": bool(l.is_valid),
            "tyre_compound": l.tyre_compound,
            "driver_name": driver_name,
            "frame_count": int(l.frame_count or 0),
        })
    return out


def _compute_corner_wear_rate(series: list[float], starting_val: float) -> float | None:
    """Compute wear gained per lap (% / lap), preferring lap-to-lap deltas when >= 2 samples exist."""
    valid = [v for v in series if v is not None and v >= 0.0]
    if not valid:
        return None
    if len(valid) >= 2:
        deltas = [valid[i] - valid[i - 1] for i in range(1, len(valid)) if valid[i] >= valid[i - 1]]
        positive_deltas = [d for d in deltas if d > 0.0]
        if positive_deltas:
            return round(sum(positive_deltas) / len(positive_deltas), 2)
    single_gain = valid[-1] - max(0.0, starting_val)
    return round(single_gain, 2) if single_gain > 0.0 else 0.0


@app.get("/api/live/strategy")
def get_live_strategy_endpoint(
    pit_loss_override_s: Optional[float] = Query(default=None, ge=8.0, le=45.0),
    db: Session = Depends(get_db),
):
    """Return zero-DB-write live Pit Wall strategy forecast, pit window, and undercut/overcut call."""
    global _live_strategy_cache_ts, _live_strategy_cache_payload
    now_m = time.monotonic()
    if pit_loss_override_s is None and _is_demo_mode():
        if _live_strategy_cache_payload is not None and (now_m - _live_strategy_cache_ts) < 1.0:
            return _live_strategy_cache_payload
    live_snap = _compose_live_snapshot()
    active_parser = capture_replay_controller.get_parser() if live_snap.get("source") == "replay" else listener
    result = compute_live_strategy(
        live_snap,
        db=db,
        parser=active_parser,
        pit_loss_override_s=pit_loss_override_s,
    )
    if pit_loss_override_s is None and _is_demo_mode():
        _live_strategy_cache_ts = now_m
        _live_strategy_cache_payload = result
    return result


@app.get("/api/live/pitwall")
def get_live_pitwall(
    session_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Return personal tyre stints, corner wear progression, and wear rates for the Live Pit Wall."""
    live_snap = _compose_live_snapshot()
    live_source = live_snap.get("source", "idle")

    target_session_id = session_id
    context_mode = "latest"
    if target_session_id is not None:
        context_mode = "selected"
    elif live_source == "ps5" and listener.current_session_db_id:
        target_session_id = listener.current_session_db_id
        context_mode = "ps5"
    elif live_source == "replay" and live_snap.get("session", {}).get("session_db_id"):
        target_session_id = live_snap["session"]["session_db_id"]
        context_mode = "replay"
    else:
        latest_player_session = (
            db.query(DBSession.id)
            .join(SessionParticipant, SessionParticipant.session_id == DBSession.id)
            .filter(
                DBSession.is_archived == False,  # noqa: E712
                SessionParticipant.is_player == True,  # noqa: E712
            )
            .order_by(DBSession.id.desc())
            .first()
        )
        if latest_player_session:
            target_session_id = latest_player_session[0]
        else:
            latest_any = (
                db.query(DBSession.id)
                .filter(DBSession.is_archived == False)  # noqa: E712
                .order_by(DBSession.id.desc())
                .first()
            )
            target_session_id = latest_any[0] if latest_any else None

    if target_session_id is None:
        return {
            "context_mode": context_mode,
            "session_id": None,
            "track_name": None,
            "session_type": None,
            "total_laps": 0,
            "driver_name": None,
            "team_name": None,
            "stints": [],
            "pit_stops": [],
        }

    sess = (
        db.query(DBSession)
        .options(joinedload(DBSession.track))
        .filter_by(id=target_session_id)
        .first()
    )
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    player = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver), joinedload(SessionParticipant.team))
        .filter_by(session_id=sess.id, is_player=True)
        .first()
    )
    if not player:
        return {
            "context_mode": context_mode,
            "session_id": sess.id,
            "track_name": sess.track.name if sess.track else "Unknown Track",
            "session_type": sess.session_type,
            "total_laps": int(sess.total_laps or 0),
            "driver_name": None,
            "team_name": None,
            "stints": [],
            "pit_stops": [],
        }

    driver_name = (
        player.driver.display_name
        if player.driver
        else (player.driver_name_raw or "Player")
    )
    team_name = player.team.name if player.team else (player.team_name_raw or "Unknown Team")

    player_laps = (
        db.query(Lap)
        .filter_by(session_participant_id=player.id)
        .order_by(Lap.lap_num.asc())
        .all()
    )
    player_stints = (
        db.query(TyreStint)
        .filter_by(session_participant_id=player.id)
        .order_by(TyreStint.stint_number.asc())
        .all()
    )
    raw_pit_stops = (
        db.query(PitStop)
        .filter_by(session_participant_id=player.id)
        .order_by(PitStop.lap_num.asc())
        .all()
    )

    # Fetch the end-of-lap CarStateSample for every player lap in one query (zero N+1)
    lap_ids = [l.id for l in player_laps]
    latest_cs_by_lap: dict[int, CarStateSample] = {}
    if lap_ids:
        max_cs_subq = (
            db.query(
                CarStateSample.lap_id.label("lap_id"),
                func.max(CarStateSample.sample_index).label("max_idx"),
            )
            .filter(CarStateSample.lap_id.in_(lap_ids))
            .group_by(CarStateSample.lap_id)
            .subquery()
        )
        cs_rows = (
            db.query(CarStateSample)
            .join(
                max_cs_subq,
                (CarStateSample.lap_id == max_cs_subq.c.lap_id)
                & (CarStateSample.sample_index == max_cs_subq.c.max_idx),
            )
            .all()
        )
        for cs in cs_rows:
            latest_cs_by_lap[cs.lap_id] = cs

    # Filter out Practice/Qualifying Lap 1 garage roll-out pit records
    sess_type_lower = (sess.session_type or "").lower()
    is_non_race = any(tok in sess_type_lower for tok in ("practice", "qualifying", "quali", "time trial", "shootout"))
    pit_stops_out = []
    for ps in raw_pit_stops:
        if is_non_race and ps.lap_num <= 1 and not (ps.stationary_time_ms and ps.stationary_time_ms > 0):
            continue
        pit_stops_out.append({
            "id": ps.id,
            "lap_num": ps.lap_num,
            "stationary_time_ms": ps.stationary_time_ms,
            "total_pit_lane_time_ms": ps.total_pit_lane_time_ms,
            "tyre_stint_before_id": ps.tyre_stint_before_id,
            "tyre_stint_after_id": ps.tyre_stint_after_id,
        })

    # Build normalized stint buckets (fallback to a single inferred stint if player has laps without TyreStint rows)
    stint_specs: list[dict] = []
    if player_stints:
        for idx, st in enumerate(player_stints):
            stint_specs.append({
                "stint_id": st.id,
                "stint_number": st.stint_number,
                "visual_compound": st.visual_compound or st.compound or "Soft",
                "actual_compound": st.compound,
                "start_lap": st.start_lap or 1,
                "end_lap": st.end_lap,
                "starting_wear_pct": st.starting_wear_pct,
                "ending_wear_pct": st.ending_wear_pct,
                "is_new_tyre": bool(st.is_new_tyre),
                "is_current": idx == len(player_stints) - 1,
            })
    elif player_laps:
        first_lap = player_laps[0]
        last_lap = player_laps[-1]
        stint_specs.append({
            "stint_id": 0,
            "stint_number": 1,
            "visual_compound": first_lap.tyre_compound or "Soft",
            "actual_compound": first_lap.tyre_actual_compound,
            "start_lap": first_lap.lap_num,
            "end_lap": last_lap.lap_num,
            "starting_wear_pct": 0.0,
            "ending_wear_pct": last_lap.max_tyre_wear_pct,
            "is_new_tyre": (first_lap.tyre_age_laps or 0) <= 1,
            "is_current": True,
        })

    stints_out: list[dict] = []
    for spec in stint_specs:
        s_start = int(spec["start_lap"] or 1)
        s_end = int(spec["end_lap"]) if spec["end_lap"] is not None else None

        stint_laps_models = [
            l
            for l in player_laps
            if l.lap_num >= s_start and (s_end is None or spec["is_current"] or l.lap_num <= s_end)
        ]
        # If there is a later stint, cap laps strictly before the next stint's start_lap
        next_stint_idx = spec["stint_number"]
        if next_stint_idx < len(stint_specs):
            next_start = int(stint_specs[next_stint_idx]["start_lap"] or 9999)
            stint_laps_models = [l for l in stint_laps_models if l.lap_num < next_start]

        computed_end = max(
            [s_end or s_start] + [l.lap_num for l in stint_laps_models]
        )

        # Resolve per-lap corner wear & wear deltas inside this stint
        start_wear = float(spec["starting_wear_pct"]) if spec["starting_wear_pct"] is not None else 0.0
        # If starting_wear_pct was seeded from end-of-lap-1 wear on a new tyre, start from 0.0
        if spec["is_new_tyre"] and stint_laps_models:
            first_lap_wear = float(stint_laps_models[0].max_tyre_wear_pct or 0.0)
            if first_lap_wear > 0 and abs(start_wear - first_lap_wear) < 0.2:
                start_wear = 0.0

        laps_out: list[dict] = []
        prev_max_wear = start_wear
        fl_series: list[float] = []
        fr_series: list[float] = []
        rl_series: list[float] = []
        rr_series: list[float] = []
        max_series: list[float] = []
        # Separate completed-lap series so partial/active laps don't drag down wear-per-lap rates
        completed_fl_series: list[float] = []
        completed_fr_series: list[float] = []
        completed_rl_series: list[float] = []
        completed_rr_series: list[float] = []
        completed_max_series: list[float] = []

        for l in stint_laps_models:
            is_completed = l.lap_status == "completed"
            cs = latest_cs_by_lap.get(l.id)
            if cs is not None:
                wear_fl = round(float(cs.tyre_wear_fl_pct or 0.0), 1)
                wear_fr = round(float(cs.tyre_wear_fr_pct or 0.0), 1)
                wear_rl = round(float(cs.tyre_wear_rl_pct or 0.0), 1)
                wear_rr = round(float(cs.tyre_wear_rr_pct or 0.0), 1)
                lap_max_wear = round(max(wear_fl, wear_fr, wear_rl, wear_rr, float(l.max_tyre_wear_pct or 0.0)), 1)
                fl_series.append(wear_fl)
                fr_series.append(wear_fr)
                rl_series.append(wear_rl)
                rr_series.append(wear_rr)
                if is_completed:
                    completed_fl_series.append(wear_fl)
                    completed_fr_series.append(wear_fr)
                    completed_rl_series.append(wear_rl)
                    completed_rr_series.append(wear_rr)
                wear_dict = {"fl": wear_fl, "fr": wear_fr, "rl": wear_rl, "rr": wear_rr}
            else:
                lap_max_wear = round(float(l.max_tyre_wear_pct or 0.0), 1)
                wear_dict = None

            if lap_max_wear > 0.0:
                max_series.append(lap_max_wear)
                if is_completed:
                    completed_max_series.append(lap_max_wear)

            wear_delta = round(max(0.0, lap_max_wear - prev_max_wear), 1) if lap_max_wear > 0.0 else None
            if lap_max_wear > 0.0:
                prev_max_wear = lap_max_wear

            laps_out.append({
                "lap_id": l.id,
                "lap_num": l.lap_num,
                "lap_time_ms": l.lap_time_ms,
                "lap_status": l.lap_status,
                "is_valid": bool(l.is_valid),
                "is_pit_in_lap": bool(l.is_pit_in_lap),
                "is_pit_out_lap": bool(l.is_pit_out_lap),
                "max_wear_pct": lap_max_wear,
                "wear_delta_pct": wear_delta,
                "wear": wear_dict,
                "fuel_remaining_kg": round(float(cs.fuel_remaining_kg), 2) if (cs and cs.fuel_remaining_kg is not None) else None,
            })

        ending_wear = (
            max_series[-1]
            if max_series
            else round(float(spec["ending_wear_pct"] or 0.0), 1)
        )
        rate_max_source = completed_max_series if len(completed_max_series) >= 2 else max_series
        avg_wear_per_lap = _compute_corner_wear_rate(rate_max_source, start_wear)

        use_completed_corners = len(completed_fl_series) >= 2
        corner_wear_rate = {
            "fl": _compute_corner_wear_rate(completed_fl_series if use_completed_corners else fl_series, 0.0),
            "fr": _compute_corner_wear_rate(completed_fr_series if use_completed_corners else fr_series, 0.0),
            "rl": _compute_corner_wear_rate(completed_rl_series if use_completed_corners else rl_series, 0.0),
            "rr": _compute_corner_wear_rate(completed_rr_series if use_completed_corners else rr_series, 0.0),
        }
        latest_corners = (
            {
                "fl": fl_series[-1],
                "fr": fr_series[-1],
                "rl": rl_series[-1],
                "rr": rr_series[-1],
            }
            if fl_series
            else None
        )
        limiting_corner = None
        if latest_corners:
            limiting_corner = max(
                latest_corners.keys(),
                key=lambda c: (latest_corners[c], corner_wear_rate.get(c) or 0.0),
            ).upper()

        completed_valid_times = [
            l.lap_time_ms
            for l in stint_laps_models
            if l.lap_status == "completed" and l.lap_time_ms and l.lap_time_ms > 10000 and l.is_valid
        ]
        completed_any_times = [
            l.lap_time_ms
            for l in stint_laps_models
            if l.lap_status == "completed" and l.lap_time_ms and l.lap_time_ms > 10000
        ]
        pace_pool = completed_valid_times or completed_any_times
        best_lap_ms = min(pace_pool) if pace_pool else None
        avg_lap_ms = int(round(sum(pace_pool) / len(pace_pool))) if pace_pool else None

        stints_out.append({
            "stint_id": spec["stint_id"],
            "stint_number": spec["stint_number"],
            "visual_compound": spec["visual_compound"],
            "actual_compound": spec["actual_compound"],
            "start_lap": s_start,
            "end_lap": computed_end,
            "laps_count": max(1, computed_end - s_start + 1),
            "starting_wear_pct": round(start_wear, 1),
            "ending_wear_pct": round(ending_wear, 1),
            "avg_wear_per_lap_pct": avg_wear_per_lap,
            "latest_corner_wear": latest_corners,
            "corner_wear_rate": corner_wear_rate,
            "limiting_corner": limiting_corner,
            "best_lap_ms": best_lap_ms,
            "avg_lap_ms": avg_lap_ms,
            "is_new_tyre": spec["is_new_tyre"],
            "is_current": spec["is_current"],
            "laps": laps_out,
        })

    max_observed_lap = max(
        [int(sess.total_laps or 0)] + [s["end_lap"] for s in stints_out]
    )

    return {
        "context_mode": context_mode,
        "session_id": sess.id,
        "track_name": sess.track.name if sess.track else "Unknown Track",
        "session_type": sess.session_type,
        "total_laps": int(sess.total_laps or 0),
        "max_observed_lap": max_observed_lap,
        "driver_name": driver_name,
        "team_name": team_name,
        "stints": stints_out,
        "pit_stops": pit_stops_out,
    }


# --- Seasons & Career Endpoints ---

@app.get("/api/seasons")
def get_seasons(
    include_archived: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    q = db.query(Season).options(joinedload(Season.events).joinedload(Event.track))
    if not include_archived:
        q = q.filter(Season.is_archived == False)  # noqa: E712
    seasons = q.order_by(Season.id.desc()).all()

    results = []
    for sn in seasons:
        standings_rows = db.execute(
            text(
                "SELECT driver_id, driver_name, is_player, latest_team_name, races_entered, "
                "total_points, wins, podiums, poles, fastest_laps, dnfs "
                "FROM v_season_standings WHERE season_id = :sid "
                "ORDER BY total_points DESC, wins DESC"
            ),
            {"sid": sn.id},
        ).mappings().all()
        results.append({
            "id": sn.id,
            "name": sn.custom_name or sn.name,
            "raw_name": sn.name,
            "custom_name": sn.custom_name,
            "game_year": sn.game_year,
            "game_mode": sn.game_mode,
            "season_number": sn.season_number,
            "status": sn.status,
            "notes": sn.notes,
            "is_archived": sn.is_archived,
            "event_count": len([e for e in sn.events if not e.is_archived]),
            "events": [
                {
                    "id": e.id,
                    "name": e.custom_name or e.name,
                    "round_number": e.round_number,
                    "track_name": e.track.name if e.track else None,
                    "status": e.status,
                }
                for e in sorted(sn.events, key=lambda x: (x.round_number or 999, x.id))
                if not e.is_archived
            ],
            "standings": [dict(r) for r in standings_rows],
        })
    return results


@app.patch("/api/seasons/{season_id}")
def update_season(season_id: int, payload: SeasonUpdatePayload, db: Session = Depends(get_db)):
    _require_writable_mode("Editing seasons")
    sn = db.query(Season).filter_by(id=season_id).first()
    if not sn:
        raise HTTPException(status_code=404, detail="Season not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(sn, k, v)
    db.commit()
    db.refresh(sn)
    return {
        "id": sn.id,
        "name": sn.custom_name or sn.name,
        "custom_name": sn.custom_name,
        "notes": sn.notes,
        "is_archived": sn.is_archived,
    }


# --- Track-Level Aggregation & Trend Analytics Endpoints ---

def _session_category(session_type: Optional[str]) -> str:
    st = (session_type or "").lower()
    if "shootout" in st or "qual" in st:
        return "Qualifying"
    if "race" in st or "sprint" in st:
        return "Race"
    if "practice" in st:
        return "Practice"
    if "time trial" in st:
        return "Time Trial"
    return "Other"


def _compute_clean_lap_times(laps: list[Lap]) -> tuple[list[Lap], list[int]]:
    """Return valid completed laps and outlier-trimmed clean flying lap times (ms)."""
    valid_completed = [
        l for l in laps
        if l.lap_status == "completed"
        and l.is_valid
        and l.lap_time_ms is not None
        and l.lap_time_ms > 10000
    ]
    if not valid_completed:
        return [], []

    non_pit = [l for l in valid_completed if not l.is_pit_in_lap and not l.is_pit_out_lap]
    pool = non_pit if non_pit else valid_completed
    best_ms = min(l.lap_time_ms for l in pool if l.lap_time_ms is not None)
    clean = [l.lap_time_ms for l in pool if l.lap_time_ms is not None and l.lap_time_ms <= best_ms * 1.15]
    if not clean:
        clean = [l.lap_time_ms for l in pool if l.lap_time_ms is not None]
    return valid_completed, clean


def _aggregate_track_sessions(
    db: Session,
    sessions: list[DBSession],
    live_session_db_id: Optional[int],
) -> dict[int, dict]:
    """Batch-aggregate player pace, results, tyre wear, fuel, and trend rows grouped by track_id (zero N+1)."""
    if not sessions:
        return {}

    session_metrics_map = compute_metrics_for_sessions_batch(db, sessions)
    session_ids = [s.id for s in sessions]
    player_sps = (
        db.query(SessionParticipant)
        .filter(
            SessionParticipant.session_id.in_(session_ids),
            SessionParticipant.is_player == True,  # noqa: E712
        )
        .all()
    )
    sp_by_session: dict[int, SessionParticipant] = {sp.session_id: sp for sp in player_sps}
    sp_ids = [sp.id for sp in player_sps]

    results_by_sp: dict[int, SessionResult] = {}
    laps_by_sp: dict[int, list[Lap]] = {sid: [] for sid in sp_ids}
    stints_by_sp: dict[int, list[TyreStint]] = {sid: [] for sid in sp_ids}

    if sp_ids:
        for sr in db.query(SessionResult).filter(SessionResult.session_participant_id.in_(sp_ids)).all():
            results_by_sp[sr.session_participant_id] = sr
        for lp in (
            db.query(Lap)
            .filter(Lap.session_participant_id.in_(sp_ids))
            .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
            .all()
        ):
            laps_by_sp[lp.session_participant_id].append(lp)
        for st in (
            db.query(TyreStint)
            .filter(TyreStint.session_participant_id.in_(sp_ids))
            .order_by(TyreStint.session_participant_id.asc(), TyreStint.stint_number.asc())
            .all()
        ):
            stints_by_sp[st.session_participant_id].append(st)

    # Group sessions by track_id (oldest -> newest for clean trend chronology)
    sessions_by_track: dict[int, list[DBSession]] = {}
    for s in sorted(sessions, key=lambda x: (x.started_at or x.id, x.id)):
        if s.track_id is None:
            continue
        sessions_by_track.setdefault(s.track_id, []).append(s)

    compound_order = {"Soft": 0, "Medium": 1, "Hard": 2, "Inter": 3, "Wet": 4}
    out_by_track: dict[int, dict] = {}

    for tid, track_sessions in sessions_by_track.items():
        track_obj = track_sessions[-1].track
        track_name = track_obj.name if track_obj else f"Track #{tid}"

        total_laps = 0
        completed_valid_total = 0
        all_clean_times: list[int] = []
        best_lap_ms: Optional[int] = None
        best_lap_session_id: Optional[int] = None
        best_lap_session_type: Optional[str] = None
        best_lap_compound: Optional[str] = None
        best_s1: Optional[int] = None
        best_s2: Optional[int] = None
        best_s3: Optional[int] = None
        max_top_speed: Optional[float] = None

        race_finishes: list[int] = []
        race_grids: list[int] = []
        race_gains: list[int] = []
        wins = 0
        podiums = 0
        total_points = 0.0
        race_count = 0
        quali_count = 0
        practice_count = 0

        track_wear_deltas: list[float] = []
        track_wear_fallbacks: list[float] = []
        track_corner_deltas: dict[str, list[float]] = {"fl": [], "fr": [], "rl": [], "rr": []}
        track_fuel_burns: list[float] = []
        track_ers_deployed: list[float] = []

        compound_stats: dict[str, dict] = {}
        session_trends: list[dict] = []
        top_laps_pool: list[dict] = []

        def _ensure_comp(comp_name: str) -> dict:
            if comp_name not in compound_stats:
                compound_stats[comp_name] = {
                    "compound": comp_name,
                    "stints_count": 0,
                    "laps_count": 0,
                    "all_valid_times": [],
                    "flying_times": [],
                    "wear_deltas": [],
                    "wear_fallbacks": [],
                    "corner_deltas": {"fl": [], "fr": [], "rl": [], "rr": []},
                    "max_stint_laps": 0,
                }
            return compound_stats[comp_name]

        for s in track_sessions:
            cat = _session_category(s.session_type)
            is_race = cat == "Race"
            if is_race:
                race_count += 1
            elif cat == "Qualifying":
                quali_count += 1
            elif cat == "Practice":
                practice_count += 1

            sp = sp_by_session.get(s.id)
            sr = results_by_sp.get(sp.id) if sp else None
            laps = laps_by_sp.get(sp.id, []) if sp else []
            stints = stints_by_sp.get(sp.id, []) if sp else []

            total_laps += len(laps)
            valid_completed, clean_times = _compute_clean_lap_times(laps)
            completed_valid_total += len(valid_completed)
            all_clean_times.extend(clean_times)

            sess_best_ms: Optional[int] = None
            sess_best_s1: Optional[int] = None
            sess_best_s2: Optional[int] = None
            sess_best_s3: Optional[int] = None
            sess_top_speed: Optional[float] = None

            for lp in valid_completed:
                ms = lp.lap_time_ms
                if ms is not None:
                    if sess_best_ms is None or ms < sess_best_ms:
                        sess_best_ms = ms
                    if best_lap_ms is None or ms < best_lap_ms:
                        best_lap_ms = ms
                        best_lap_session_id = s.id
                        best_lap_session_type = s.session_type
                        best_lap_compound = lp.tyre_compound
                if lp.sector_1_ms and lp.sector_1_ms > 1000:
                    if sess_best_s1 is None or lp.sector_1_ms < sess_best_s1:
                        sess_best_s1 = lp.sector_1_ms
                    if best_s1 is None or lp.sector_1_ms < best_s1:
                        best_s1 = lp.sector_1_ms
                if lp.sector_2_ms and lp.sector_2_ms > 1000:
                    if sess_best_s2 is None or lp.sector_2_ms < sess_best_s2:
                        sess_best_s2 = lp.sector_2_ms
                    if best_s2 is None or lp.sector_2_ms < best_s2:
                        best_s2 = lp.sector_2_ms
                if lp.sector_3_ms and lp.sector_3_ms > 1000:
                    if sess_best_s3 is None or lp.sector_3_ms < sess_best_s3:
                        sess_best_s3 = lp.sector_3_ms
                    if best_s3 is None or lp.sector_3_ms < best_s3:
                        best_s3 = lp.sector_3_ms
                top_laps_pool.append({
                    "lap_id": lp.id,
                    "session_id": s.id,
                    "session_label": s.custom_name or s.session_type or "Session",
                    "session_type": s.session_type or "Unknown",
                    "started_at": s.started_at.isoformat() if s.started_at else None,
                    "lap_num": lp.lap_num,
                    "lap_time_ms": ms,
                    "sector_1_ms": lp.sector_1_ms,
                    "sector_2_ms": lp.sector_2_ms,
                    "sector_3_ms": lp.sector_3_ms,
                    "tyre_compound": lp.tyre_compound,
                    "top_speed_kph": round(float(lp.top_speed_kph), 1) if lp.top_speed_kph else None,
                    "weather": s.weather_start or "Dry",
                })

            if sess_best_ms is None and sr and sr.best_lap_time_ms and sr.best_lap_time_ms > 10000:
                sess_best_ms = sr.best_lap_time_ms
                if best_lap_ms is None or sess_best_ms < best_lap_ms:
                    best_lap_ms = sess_best_ms
                    best_lap_session_id = s.id
                    best_lap_session_type = s.session_type

            sess_avg_ms = round(sum(clean_times) / len(clean_times)) if clean_times else None

            # Map lap_num -> stint compound fallback
            def _stint_compound_for_lap(lnum: int) -> Optional[str]:
                for st in stints:
                    if st.start_lap <= lnum and (st.end_lap is None or lnum <= st.end_lap):
                        return st.visual_compound or st.compound
                return None

            # Count stints & max stint length per compound
            for st in stints:
                cname = st.visual_compound or st.compound
                if not cname:
                    continue
                c_entry = _ensure_comp(cname)
                c_entry["stints_count"] += 1
                if st.end_lap is not None and st.start_lap is not None:
                    s_len = max(1, st.end_lap - st.start_lap + 1)
                    if s_len > c_entry["max_stint_laps"]:
                        c_entry["max_stint_laps"] = s_len
                    if (
                        st.ending_wear_pct is not None
                        and st.ending_wear_pct > 0
                        and st.starting_wear_pct is not None
                        and st.ending_wear_pct > st.starting_wear_pct
                    ):
                        rate_fb = (st.ending_wear_pct - st.starting_wear_pct) / s_len
                        if 0.05 <= rate_fb <= 35.0:
                            c_entry["wear_fallbacks"].append(rate_fb)
                            track_wear_fallbacks.append(rate_fb)

            # Walk player laps in order for wear deltas, corner deltas, fuel burn, top speed, ERS
            sess_wear_deltas: list[float] = []
            sess_wear_fallbacks: list[float] = []
            sess_fuel_burns: list[float] = []
            sess_max_wear: Optional[float] = None
            sess_compounds: list[str] = []
            prev_lap: Optional[Lap] = None
            prev_comp: Optional[str] = None

            for lp in laps:
                if lp.top_speed_kph and 40.0 <= lp.top_speed_kph <= 420.0:
                    spd = round(float(lp.top_speed_kph), 1)
                    if sess_top_speed is None or spd > sess_top_speed:
                        sess_top_speed = spd
                    if max_top_speed is None or spd > max_top_speed:
                        max_top_speed = spd

                if lp.max_tyre_wear_pct is not None:
                    if sess_max_wear is None or lp.max_tyre_wear_pct > sess_max_wear:
                        sess_max_wear = lp.max_tyre_wear_pct

                cname = lp.tyre_compound or _stint_compound_for_lap(lp.lap_num)
                if cname:
                    if cname not in sess_compounds:
                        sess_compounds.append(cname)
                    c_entry = _ensure_comp(cname)
                    c_entry["laps_count"] += 1
                    if (
                        lp.lap_status == "completed"
                        and lp.is_valid
                        and lp.lap_time_ms is not None
                        and lp.lap_time_ms > 10000
                    ):
                        c_entry["all_valid_times"].append(lp.lap_time_ms)
                        if not lp.is_pit_in_lap and not lp.is_pit_out_lap:
                            c_entry["flying_times"].append(lp.lap_time_ms)

                # Consecutive lap-to-lap wear delta (skip resets after pit stops)
                same_stint = (
                    prev_lap is not None
                    and lp.lap_num == prev_lap.lap_num + 1
                    and (not cname or not prev_comp or cname == prev_comp)
                    and lp.max_tyre_wear_pct is not None
                    and prev_lap.max_tyre_wear_pct is not None
                    and lp.max_tyre_wear_pct >= prev_lap.max_tyre_wear_pct - 0.1
                )
                if same_stint and prev_lap is not None:
                    d_max = float(lp.max_tyre_wear_pct) - float(prev_lap.max_tyre_wear_pct)
                    if 0.05 <= d_max <= 35.0:
                        sess_wear_deltas.append(d_max)
                        track_wear_deltas.append(d_max)
                        if cname:
                            _ensure_comp(cname)["wear_deltas"].append(d_max)
                    corner_pairs = (
                        ("fl", lp.tyre_wear_fl_end_pct, prev_lap.tyre_wear_fl_end_pct),
                        ("fr", lp.tyre_wear_fr_end_pct, prev_lap.tyre_wear_fr_end_pct),
                        ("rl", lp.tyre_wear_rl_end_pct, prev_lap.tyre_wear_rl_end_pct),
                        ("rr", lp.tyre_wear_rr_end_pct, prev_lap.tyre_wear_rr_end_pct),
                    )
                    for ck, cur_v, prv_v in corner_pairs:
                        if cur_v is not None and prv_v is not None and cur_v >= prv_v:
                            dc = float(cur_v) - float(prv_v)
                            if 0.0 <= dc <= 35.0:
                                track_corner_deltas[ck].append(dc)
                                if cname:
                                    _ensure_comp(cname)["corner_deltas"][ck].append(dc)
                elif (
                    lp.lap_status == "completed"
                    and lp.max_tyre_wear_pct is not None
                    and 0.1 <= lp.max_tyre_wear_pct <= 25.0
                    and (lp.tyre_age_laps is None or lp.tyre_age_laps <= 1)
                ):
                    sess_wear_fallbacks.append(float(lp.max_tyre_wear_pct))
                    track_wear_fallbacks.append(float(lp.max_tyre_wear_pct))
                    if cname:
                        _ensure_comp(cname)["wear_fallbacks"].append(float(lp.max_tyre_wear_pct))

                if (
                    lp.lap_status == "completed"
                    and lp.fuel_start_kg is not None
                    and lp.fuel_end_kg is not None
                    and lp.fuel_start_kg > lp.fuel_end_kg
                ):
                    burn = float(lp.fuel_start_kg) - float(lp.fuel_end_kg)
                    if 0.1 <= burn <= 10.0:
                        sess_fuel_burns.append(burn)
                        track_fuel_burns.append(burn)

                if lp.lap_status == "completed" and lp.ers_deployed_kj is not None and 0 < lp.ers_deployed_kj <= 10000:
                    track_ers_deployed.append(float(lp.ers_deployed_kj))

                prev_lap = lp
                prev_comp = cname

            sess_wear_src = sess_wear_deltas if sess_wear_deltas else sess_wear_fallbacks
            sess_avg_wear = round(sum(sess_wear_src) / len(sess_wear_src), 2) if sess_wear_src else None
            sess_avg_fuel = round(sum(sess_fuel_burns) / len(sess_fuel_burns), 2) if sess_fuel_burns else None

            finish_pos = sr.finish_position if (sr and sr.finish_position and sr.finish_position > 0) else None
            grid_pos = sr.grid_position if (sr and sr.grid_position and sr.grid_position > 0) else None
            pos_gained = (grid_pos - finish_pos) if (finish_pos is not None and grid_pos is not None) else None
            points_val = float(sr.points_awarded or 0.0) if sr else 0.0

            if is_race and finish_pos is not None:
                race_finishes.append(finish_pos)
                if finish_pos == 1:
                    wins += 1
                if finish_pos <= 3:
                    podiums += 1
                total_points += points_val
                if grid_pos is not None:
                    race_grids.append(grid_pos)
                    race_gains.append(grid_pos - finish_pos)

            sm = session_metrics_map.get(s.id)
            sm_overall = sm["overall_rating"]["score"] if sm else None
            sm_cons_score = sm["consistency"]["score"] if sm else None
            sm_cons_cv = sm["consistency"]["cv_pct"] if sm else None
            sm_pace_score = sm["pace_vs_field"]["score"] if sm else None
            sm_pace_rank = sm["pace_vs_field"]["pace_rank"] if sm else None
            sm_pace_gap_pct = sm["pace_vs_field"]["gap_to_winner_pct"] if sm else None
            sm_clean_score = sm["clean_driving"]["score"] if sm else None
            sm_is_clean = sm["clean_driving"]["is_clean_race"] if sm else None
            sm_opt_score = sm["optimal_execution"]["score"] if sm else None
            sm_l1_gain = sm["racecraft"]["lap_1_gain"] if sm else None
            sm_ovtk_made = sm["racecraft"]["overtakes_made"] if sm else 0
            sm_ovtk_suff = sm["racecraft"]["overtakes_suffered"] if sm else 0
            sm_deg_slope = sm["tyre_management"]["avg_pace_slope_ms_per_lap"] if sm else None

            session_trends.append({
                "session_id": s.id,
                "label": s.custom_name or s.session_type or "Session",
                "custom_name": s.custom_name,
                "session_type": s.session_type or "Unknown",
                "category": cat,
                "is_race": is_race,
                "started_at": s.started_at.isoformat() if s.started_at else None,
                "weather": s.weather_start or "Dry",
                "track_temp_c": s.track_temp_start_c,
                "ai_difficulty": s.ai_difficulty,
                "game_year": s.game_year,
                "is_live_now": bool(live_session_db_id is not None and live_session_db_id == s.id),
                "is_archived": bool(s.is_archived),
                "lap_count": len(laps),
                "completed_laps": len(valid_completed),
                "best_lap_ms": sess_best_ms,
                "avg_lap_ms": sess_avg_ms,
                "best_s1_ms": sess_best_s1,
                "best_s2_ms": sess_best_s2,
                "best_s3_ms": sess_best_s3,
                "top_speed_kph": sess_top_speed,
                "finish_position": finish_pos,
                "grid_position": grid_pos,
                "positions_gained": pos_gained,
                "points_awarded": round(points_val, 1) if is_race else None,
                "num_pit_stops": sr.num_pit_stops if sr else None,
                "result_status": sr.result_status if sr else None,
                "avg_wear_per_lap_pct": sess_avg_wear,
                "max_tyre_wear_pct": round(sess_max_wear, 1) if sess_max_wear is not None else None,
                "compounds_used": sess_compounds,
                "avg_fuel_burn_kg_per_lap": sess_avg_fuel,
                "overall_rating": sm_overall,
                "consistency_score": sm_cons_score,
                "consistency_cv_pct": sm_cons_cv,
                "pace_score": sm_pace_score,
                "pace_rank": sm_pace_rank,
                "pace_gap_to_winner_pct": sm_pace_gap_pct,
                "clean_score": sm_clean_score,
                "is_clean_race": sm_is_clean,
                "optimal_score": sm_opt_score,
                "lap_1_gain": sm_l1_gain,
                "overtakes_made": sm_ovtk_made,
                "overtakes_suffered": sm_ovtk_suff,
                "stint_deg_ms_per_lap": sm_deg_slope,
            })

        # Track-wide derived metrics
        avg_lap_ms = round(sum(all_clean_times) / len(all_clean_times)) if all_clean_times else None
        consistency_std_ms: Optional[int] = None
        if len(all_clean_times) >= 2 and avg_lap_ms is not None:
            variance = sum((t - avg_lap_ms) ** 2 for t in all_clean_times) / len(all_clean_times)
            consistency_std_ms = round(math.sqrt(variance))

        theoretical_best_ms = (
            best_s1 + best_s2 + best_s3
            if (best_s1 is not None and best_s2 is not None and best_s3 is not None)
            else None
        )

        wear_src = track_wear_deltas if track_wear_deltas else track_wear_fallbacks
        avg_wear_per_lap = round(sum(wear_src) / len(wear_src), 2) if wear_src else None
        avg_corner_wear = {
            ck: (round(sum(vals) / len(vals), 2) if vals else None)
            for ck, vals in track_corner_deltas.items()
        }
        valid_corners = [(ck, v) for ck, v in avg_corner_wear.items() if v is not None]
        limiting_corner = max(valid_corners, key=lambda x: x[1])[0].upper() if valid_corners else None

        # Pace trend delta (latest session best vs earliest session best)
        best_series = [r["best_lap_ms"] for r in session_trends if r["best_lap_ms"] is not None]
        pace_trend_delta_ms = (best_series[-1] - best_series[0]) if len(best_series) >= 2 else None

        # Compound breakdown
        compound_breakdown: list[dict] = []
        avg_wear_by_compound: dict[str, float] = {}
        for cname, cdata in sorted(
            compound_stats.items(),
            key=lambda kv: (compound_order.get(kv[0], 99), kv[0]),
        ):
            cw_src = cdata["wear_deltas"] if cdata["wear_deltas"] else cdata["wear_fallbacks"]
            c_wear_rate = round(sum(cw_src) / len(cw_src), 2) if cw_src else None
            if c_wear_rate is not None:
                avg_wear_by_compound[cname] = c_wear_rate
            c_corner_rates = {
                ck: (round(sum(vals) / len(vals), 2) if vals else None)
                for ck, vals in cdata["corner_deltas"].items()
            }
            c_valid_corners = [(ck, v) for ck, v in c_corner_rates.items() if v is not None]
            c_lim = max(c_valid_corners, key=lambda x: x[1])[0].upper() if c_valid_corners else None

            c_all_times = cdata["all_valid_times"]
            c_best = min(c_all_times) if c_all_times else None
            c_avg_pool = cdata["flying_times"] if cdata["flying_times"] else c_all_times
            c_avg_ref = min(c_avg_pool) if c_avg_pool else None
            c_clean = [t for t in c_avg_pool if c_avg_ref is not None and t <= c_avg_ref * 1.15] if c_avg_pool else []
            c_avg = round(sum(c_clean) / len(c_clean)) if c_clean else None

            compound_breakdown.append({
                "compound": cname,
                "stints_count": cdata["stints_count"],
                "laps_count": cdata["laps_count"],
                "best_lap_ms": c_best,
                "avg_lap_ms": c_avg,
                "avg_wear_per_lap_pct": c_wear_rate,
                "corner_wear_rate": c_corner_rates,
                "limiting_corner": c_lim,
                "max_stint_laps": cdata["max_stint_laps"] or cdata["laps_count"],
                "estimated_laps_to_70_pct": round(70.0 / c_wear_rate, 1) if (c_wear_rate and c_wear_rate > 0.1) else None,
            })

        # Top 10 fastest laps across all sessions at this track
        top_laps_pool.sort(key=lambda x: x["lap_time_ms"] or 999999999)
        top_laps = []
        for idx_l, row in enumerate(top_laps_pool[:10]):
            top_laps.append({
                **row,
                "rank": idx_l + 1,
                "delta_to_best_ms": (row["lap_time_ms"] - best_lap_ms) if (best_lap_ms and row["lap_time_ms"]) else 0,
            })

        # Track-level performance rating rollups
        overall_vals = [r["overall_rating"] for r in session_trends if r["overall_rating"] is not None]
        cons_vals = [r["consistency_score"] for r in session_trends if r["consistency_score"] is not None]
        cons_cv_vals = [r["consistency_cv_pct"] for r in session_trends if r["consistency_cv_pct"] is not None]
        pace_vals = [r["pace_score"] for r in session_trends if r["pace_score"] is not None]
        pace_gap_vals = [r["pace_gap_to_winner_pct"] for r in session_trends if r["pace_gap_to_winner_pct"] is not None]
        clean_vals = [r["clean_score"] for r in session_trends if r["clean_score"] is not None]
        opt_vals = [r["optimal_score"] for r in session_trends if r["optimal_score"] is not None]
        race_clean_flags = [r["is_clean_race"] for r in session_trends if r["is_race"] and r["is_clean_race"] is not None]
        l1_gain_vals = [r["lap_1_gain"] for r in session_trends if r["is_race"] and r["lap_1_gain"] is not None]
        net_ovtk_vals = [
            (r["overtakes_made"] - r["overtakes_suffered"])
            for r in session_trends
            if r["is_race"] and (r["overtakes_made"] > 0 or r["overtakes_suffered"] > 0)
        ]
        deg_vals = [r["stint_deg_ms_per_lap"] for r in session_trends if r["stint_deg_ms_per_lap"] is not None]

        latest_sess = track_sessions[-1]
        out_by_track[tid] = {
            "track": {
                "id": tid,
                "slug": track_obj.slug if track_obj else f"track_{tid}",
                "name": track_name,
                "country": track_obj.country if track_obj else None,
                "length_m": track_obj.length_m if track_obj else latest_sess.track_length_m,
                "sector_1_end_m": track_obj.sector_1_end_m if track_obj else None,
                "sector_2_end_m": track_obj.sector_2_end_m if track_obj else None,
                "default_pit_loss_s": TRACK_PIT_LOSS_SECONDS.get(track_name, 21.5),
            },
            "summary": {
                "session_count": len(track_sessions),
                "race_count": race_count,
                "quali_count": quali_count,
                "practice_count": practice_count,
                "total_laps": total_laps,
                "completed_valid_laps": completed_valid_total,
                "best_lap_ms": best_lap_ms,
                "best_lap_session_id": best_lap_session_id,
                "best_lap_session_type": best_lap_session_type,
                "best_lap_compound": best_lap_compound,
                "theoretical_best_ms": theoretical_best_ms,
                "best_sector_1_ms": best_s1,
                "best_sector_2_ms": best_s2,
                "best_sector_3_ms": best_s3,
                "avg_lap_ms": avg_lap_ms,
                "consistency_std_ms": consistency_std_ms,
                "pace_trend_delta_ms": pace_trend_delta_ms,
                "top_speed_kph": max_top_speed,
                "avg_finish_position": round(sum(race_finishes) / len(race_finishes), 1) if race_finishes else None,
                "best_finish_position": min(race_finishes) if race_finishes else None,
                "avg_grid_position": round(sum(race_grids) / len(race_grids), 1) if race_grids else None,
                "avg_positions_gained": round(sum(race_gains) / len(race_gains), 1) if race_gains else None,
                "wins": wins,
                "podiums": podiums,
                "total_points": round(total_points, 1),
                "avg_wear_per_lap_pct": avg_wear_per_lap,
                "avg_wear_by_compound": avg_wear_by_compound,
                "avg_corner_wear_per_lap": avg_corner_wear,
                "limiting_corner": limiting_corner,
                "avg_fuel_burn_kg_per_lap": (
                    round(sum(track_fuel_burns) / len(track_fuel_burns), 2) if track_fuel_burns else None
                ),
                "avg_ers_deployed_kj": (
                    round(sum(track_ers_deployed) / len(track_ers_deployed), 1) if track_ers_deployed else None
                ),
                "avg_overall_rating": round(sum(overall_vals) / len(overall_vals), 1) if overall_vals else None,
                "avg_consistency_score": round(sum(cons_vals) / len(cons_vals), 1) if cons_vals else None,
                "avg_consistency_cv_pct": round(sum(cons_cv_vals) / len(cons_cv_vals), 2) if cons_cv_vals else None,
                "avg_pace_score": round(sum(pace_vals) / len(pace_vals), 1) if pace_vals else None,
                "avg_pace_gap_to_winner_pct": round(sum(pace_gap_vals) / len(pace_gap_vals), 2) if pace_gap_vals else None,
                "avg_clean_score": round(sum(clean_vals) / len(clean_vals), 1) if clean_vals else None,
                "avg_optimal_score": round(sum(opt_vals) / len(opt_vals), 1) if opt_vals else None,
                "clean_race_rate_pct": (
                    round((sum(1 for f in race_clean_flags if f) / len(race_clean_flags)) * 100.0, 0)
                    if race_clean_flags
                    else None
                ),
                "avg_lap_1_gain": round(sum(l1_gain_vals) / len(l1_gain_vals), 1) if l1_gain_vals else None,
                "avg_net_overtakes": round(sum(net_ovtk_vals) / len(net_ovtk_vals), 1) if net_ovtk_vals else None,
                "avg_stint_deg_ms_per_lap": round(sum(deg_vals) / len(deg_vals)) if deg_vals else None,
                "last_session_at": latest_sess.started_at.isoformat() if latest_sess.started_at else None,
                "last_session_id": latest_sess.id,
                "last_session_type": latest_sess.session_type,
                "has_live_session": any(r["is_live_now"] for r in session_trends),
            },
            "compound_breakdown": compound_breakdown,
            "session_trends": session_trends,
            "top_laps": top_laps,
        }

    return out_by_track


@app.get("/api/tracks")
def get_tracks_summary(
    include_archived: bool = Query(default=False),
    category: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Return all tracks with aggregated pace, race results, tyre wear, and recent session previews."""
    q = db.query(DBSession).options(joinedload(DBSession.track))
    if not include_archived:
        q = q.filter(DBSession.is_archived == False)  # noqa: E712
    all_sessions = q.order_by(DBSession.id.asc()).all()

    if category and category.lower() != "all":
        cat_norm = category.lower()
        all_sessions = [s for s in all_sessions if _session_category(s.session_type).lower() == cat_norm]

    live_snap = listener.get_live_snapshot()
    live_session_db_id = (
        listener.current_session_db_id if live_snap.get("source") == "ps5" else None
    )

    agg = _aggregate_track_sessions(db, all_sessions, live_session_db_id=live_session_db_id)
    results = []
    for entry in agg.values():
        results.append({
            **entry["track"],
            **entry["summary"],
            "sessions": list(reversed(entry["session_trends"])),
        })

    # Sort by most recently driven track first
    results.sort(key=lambda r: (r["last_session_id"] or 0), reverse=True)
    return results


@app.get("/api/tracks/{track_id}")
def get_track_analytics(
    track_id: int,
    include_archived: bool = Query(default=False),
    category: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Return full track-level trend analytics, compound wear breakdown, top laps, and session history."""
    track = db.query(Track).filter_by(id=track_id).first()
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")

    q = db.query(DBSession).options(joinedload(DBSession.track)).filter(DBSession.track_id == track_id)
    if not include_archived:
        q = q.filter(DBSession.is_archived == False)  # noqa: E712
    all_track_sessions = q.order_by(DBSession.id.asc()).all()

    categories_available = sorted(
        list({_session_category(s.session_type) for s in all_track_sessions}),
        key=lambda c: {"Race": 0, "Qualifying": 1, "Practice": 2, "Time Trial": 3, "Other": 4}.get(c, 9),
    )

    filtered_sessions = all_track_sessions
    if category and category.lower() != "all":
        cat_norm = category.lower()
        filtered_sessions = [s for s in all_track_sessions if _session_category(s.session_type).lower() == cat_norm]

    live_snap = listener.get_live_snapshot()
    live_session_db_id = (
        listener.current_session_db_id if live_snap.get("source") == "ps5" else None
    )

    agg = _aggregate_track_sessions(db, filtered_sessions, live_session_db_id=live_session_db_id)
    if track_id not in agg:
        return {
            "track": {
                "id": track.id,
                "slug": track.slug,
                "name": track.name,
                "country": track.country,
                "length_m": track.length_m,
                "sector_1_end_m": track.sector_1_end_m,
                "sector_2_end_m": track.sector_2_end_m,
                "default_pit_loss_s": TRACK_PIT_LOSS_SECONDS.get(track.name, 21.5),
            },
            "categories_available": categories_available,
            "summary": {
                "session_count": 0,
                "race_count": 0,
                "quali_count": 0,
                "practice_count": 0,
                "total_laps": 0,
                "completed_valid_laps": 0,
                "best_lap_ms": None,
                "best_lap_session_id": None,
                "best_lap_session_type": None,
                "best_lap_compound": None,
                "theoretical_best_ms": None,
                "best_sector_1_ms": None,
                "best_sector_2_ms": None,
                "best_sector_3_ms": None,
                "avg_lap_ms": None,
                "consistency_std_ms": None,
                "pace_trend_delta_ms": None,
                "top_speed_kph": None,
                "avg_finish_position": None,
                "best_finish_position": None,
                "avg_grid_position": None,
                "avg_positions_gained": None,
                "wins": 0,
                "podiums": 0,
                "total_points": 0.0,
                "avg_wear_per_lap_pct": None,
                "avg_wear_by_compound": {},
                "avg_corner_wear_per_lap": {"fl": None, "fr": None, "rl": None, "rr": None},
                "limiting_corner": None,
                "avg_fuel_burn_kg_per_lap": None,
                "avg_ers_deployed_kj": None,
                "avg_overall_rating": None,
                "avg_consistency_score": None,
                "avg_consistency_cv_pct": None,
                "avg_pace_score": None,
                "avg_pace_gap_to_winner_pct": None,
                "avg_clean_score": None,
                "avg_optimal_score": None,
                "clean_race_rate_pct": None,
                "avg_lap_1_gain": None,
                "avg_net_overtakes": None,
                "avg_stint_deg_ms_per_lap": None,
                "last_session_at": None,
                "last_session_id": None,
                "last_session_type": None,
                "has_live_session": False,
            },
            "compound_breakdown": [],
            "session_trends": [],
            "top_laps": [],
        }

    payload = agg[track_id]
    payload["categories_available"] = categories_available
    return payload


# --- Sessions & Full-Grid Endpoints (Zero N+1!) ---

@app.get("/api/sessions")
def get_sessions(
    include_archived: bool = Query(default=False),
    game_mode: Optional[str] = Query(default=None),
    track_id: Optional[int] = Query(default=None),
    season_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    # Single aggregated query for lap counts and best valid completed lap per session
    valid_lap_ms = case(
        (
            (Lap.lap_time_ms.isnot(None))
            & (Lap.lap_time_ms > 10000)
            & (Lap.is_valid == True)  # noqa: E712
            & (Lap.lap_status == "completed"),
            Lap.lap_time_ms,
        ),
        else_=None,
    )
    player_lap_count = func.sum(case((SessionParticipant.is_player == True, 1), else_=0))  # noqa: E712

    agg_subq = (
        db.query(
            SessionParticipant.session_id.label("session_id"),
            func.count(Lap.id).label("total_laps_recorded"),
            player_lap_count.label("player_lap_count"),
            func.min(valid_lap_ms).label("best_lap_ms"),
        )
        .join(Lap, Lap.session_participant_id == SessionParticipant.id)
        .group_by(SessionParticipant.session_id)
        .subquery()
    )

    q = (
        db.query(
            DBSession,
            agg_subq.c.total_laps_recorded,
            agg_subq.c.player_lap_count,
            agg_subq.c.best_lap_ms,
        )
        .outerjoin(agg_subq, agg_subq.c.session_id == DBSession.id)
        .options(
            joinedload(DBSession.track),
            joinedload(DBSession.event).joinedload(Event.track),
            joinedload(DBSession.event).joinedload(Event.season),
        )
    )

    if not include_archived:
        q = q.filter(DBSession.is_archived == False)  # noqa: E712
    if game_mode:
        q = q.filter(DBSession.game_mode == game_mode)
    if track_id is not None:
        q = q.filter(DBSession.track_id == track_id)
    if season_id is not None:
        q = q.join(Event, DBSession.event_id == Event.id).filter(Event.season_id == season_id)

    live_snap = listener.get_live_snapshot()
    live_session_db_id = (
        listener.current_session_db_id if live_snap.get("source") == "ps5" else None
    )

    rows = q.order_by(DBSession.id.desc()).all()
    results = []
    for s, total_laps_rec, player_laps, best_lap_ms in rows:
        event_name = (
            (s.event.custom_name or s.event.name)
            if s.event
            else (s.game_mode or "Standalone Session")
        )
        track_name = s.track.name if s.track else "Unknown Track"
        if track_name == "Unknown Track" and s.event and s.event.track:
            track_name = s.event.track.name

        results.append({
            "id": s.id,
            "session_uid": s.session_uid,
            "session_type": s.session_type or "Unknown",
            "game_mode": s.game_mode,
            "game_year": s.game_year,
            "packet_format": s.packet_format,
            "ai_difficulty": s.ai_difficulty,
            "event_id": s.event_id,
            "season_id": s.event.season_id if s.event else None,
            "event_name": event_name,
            "track_id": s.track_id,
            "track_name": track_name,
            "custom_name": s.custom_name,
            "notes": s.notes,
            "is_archived": s.is_archived,
            "capture_status": s.capture_status,
            "is_live_now": bool(live_session_db_id is not None and live_session_db_id == s.id),
            "raw_capture_path": os.path.basename(s.raw_capture_path) if s.raw_capture_path else None,
            "pit_stop_window_ideal_lap": s.pit_stop_window_ideal_lap,
            "pit_stop_window_latest_lap": s.pit_stop_window_latest_lap,
            "total_laps": s.total_laps,
            "weather": s.weather_start or "Dry",
            "track_temp": s.track_temp_start_c,
            "air_temp": s.air_temp_start_c,
            "lap_count": int(player_laps or total_laps_rec or 0),
            "total_grid_laps": int(total_laps_rec or 0),
            "best_lap_ms": best_lap_ms,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "ended_at": s.ended_at.isoformat() if s.ended_at else None,
        })
    return results


@app.patch("/api/sessions/{session_id}")
def update_session(session_id: int, payload: SessionUpdatePayload, db: Session = Depends(get_db)):
    _require_writable_mode("Editing sessions")
    s = db.query(DBSession).filter_by(id=session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(s, k, v)
    db.commit()
    db.refresh(s)
    return {
        "id": s.id,
        "custom_name": s.custom_name,
        "notes": s.notes,
        "is_archived": s.is_archived,
        "event_id": s.event_id,
    }


@app.delete("/api/sessions/{session_id}")
def delete_session(
    session_id: int,
    delete_capture: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Safely delete a single recorded session and cascade all child telemetry/laps/stints."""
    _require_writable_mode("Deleting sessions")
    s = db.query(DBSession).filter_by(id=session_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")

    cap_basename = os.path.basename(s.raw_capture_path) if s.raw_capture_path else None
    if replay_controller.active and replay_controller.meta.get("session_db_id") == session_id:
        replay_controller.stop()
    if listener.current_session_db_id == session_id:
        listener.reset_session_caches()

    db.delete(s)
    db.commit()

    capture_deleted = False
    if delete_capture and cap_basename:
        capture_deleted = _safe_delete_capture_file(cap_basename)

    return {"deleted": True, "session_id": session_id, "capture_deleted": capture_deleted}


@app.get("/api/sessions/{session_id}/participants")
def get_session_participants(session_id: int, db: Session = Depends(get_db)):
    participants = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver), joinedload(SessionParticipant.team))
        .filter_by(session_id=session_id)
        .order_by(SessionParticipant.car_index.asc())
        .all()
    )
    return [
        {
            "id": p.id,
            "car_index": p.car_index,
            "driver_name": p.driver.display_name if p.driver else (p.driver_name_raw or "Unknown Driver"),
            "team": p.team.name if p.team else (p.team_name_raw or "Unknown Team"),
            "team_color": p.team.color_hex if p.team else "#CCCCCC",
            "is_player": p.is_player,
            "is_ai": p.is_ai,
            "race_number": p.race_number,
            "starting_tyre_compound": p.starting_tyre_compound,
            "telemetry_restricted": p.telemetry_restricted,
        }
        for p in participants
    ]


@app.get("/api/sessions/{session_id}/setups")
def get_session_setups(session_id: int, db: Session = Depends(get_db)):
    setups = (
        db.query(CarSetup)
        .join(SessionParticipant, CarSetup.session_participant_id == SessionParticipant.id)
        .options(joinedload(CarSetup.participant).joinedload(SessionParticipant.driver))
        .filter(SessionParticipant.session_id == session_id)
        .order_by(CarSetup.id.desc())
        .all()
    )
    return [
        {
            "id": s.id,
            "name": s.name,
            "notes": s.notes,
            "setup_hash": s.setup_hash,
            "driver_name": (
                s.participant.driver.display_name
                if (s.participant and s.participant.driver)
                else "Player"
            ),
            "captured_session_time_ms": s.captured_session_time_ms,
            "front_wing": s.front_wing,
            "rear_wing": s.rear_wing,
            "on_throttle_diff": s.on_throttle_diff,
            "off_throttle_diff": s.off_throttle_diff,
            "front_camber": s.front_camber,
            "rear_camber": s.rear_camber,
            "front_toe": s.front_toe,
            "rear_toe": s.rear_toe,
            "front_suspension": s.front_suspension,
            "rear_suspension": s.rear_suspension,
            "front_anti_roll_bar": s.front_anti_roll_bar,
            "rear_anti_roll_bar": s.rear_anti_roll_bar,
            "front_ride_height": s.front_ride_height,
            "rear_ride_height": s.rear_ride_height,
            "brake_pressure": s.brake_pressure,
            "front_brake_bias": s.front_brake_bias,
            "engine_braking": s.engine_braking,
            "front_left_tyre_pressure": s.front_left_tyre_pressure,
            "front_right_tyre_pressure": s.front_right_tyre_pressure,
            "rear_left_tyre_pressure": s.rear_left_tyre_pressure,
            "rear_right_tyre_pressure": s.rear_right_tyre_pressure,
            "ballast": s.ballast,
            "fuel_load": s.fuel_load,
        }
        for s in setups
    ]


@app.patch("/api/setups/{setup_id}")
def update_setup(setup_id: int, payload: SetupUpdatePayload, db: Session = Depends(get_db)):
    _require_writable_mode("Editing car setups")
    s = db.query(CarSetup).filter_by(id=setup_id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Car setup not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(s, k, v)
    db.commit()
    db.refresh(s)
    return {"id": s.id, "name": s.name, "notes": s.notes}


@app.get("/api/sessions/{session_id}/laps")
def get_session_laps(
    session_id: int,
    player_only: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Single-query lap listing using precomputed lap aggregates (no TelemetryFrame scans)."""
    q = (
        db.query(Lap)
        .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
        .options(
            joinedload(Lap.participant).joinedload(SessionParticipant.driver),
            joinedload(Lap.participant).joinedload(SessionParticipant.team),
        )
        .filter(SessionParticipant.session_id == session_id)
    )
    if player_only:
        q = q.filter(SessionParticipant.is_player == True)  # noqa: E712

    laps = q.order_by(SessionParticipant.is_player.desc(), Lap.lap_num.asc(), Lap.id.asc()).all()

    valid_times = [
        l.lap_time_ms
        for l in laps
        if l.lap_time_ms and l.lap_time_ms > 10000 and l.is_valid and l.lap_status == "completed"
    ]
    fastest_time = min(valid_times) if valid_times else None

    results = []
    for lap in laps:
        if (lap.frame_count or 0) == 0 and len(laps) > 1 and (not lap.lap_time_ms or lap.lap_time_ms == 0):
            continue
        p = lap.participant
        driver_name = (
            p.driver.display_name
            if (p and p.driver)
            else (p.driver_name_raw if p else "Host Player")
        )
        results.append({
            "id": lap.id,
            "session_participant_id": lap.session_participant_id,
            "car_index": p.car_index if p else None,
            "is_player": bool(p.is_player) if p else False,
            "lap_num": lap.lap_num,
            "lap_status": lap.lap_status or "completed",
            "driver_name": driver_name,
            "team_name": p.team.name if (p and p.team) else (p.team_name_raw if p else None),
            "lap_time_ms": lap.lap_time_ms,
            "sector_1_ms": lap.sector_1_ms,
            "sector_2_ms": lap.sector_2_ms,
            "sector_3_ms": lap.sector_3_ms,
            "sector_1_valid": lap.sector_1_valid,
            "sector_2_valid": lap.sector_2_valid,
            "sector_3_valid": lap.sector_3_valid,
            "tyre_compound": lap.tyre_compound or "Soft",
            "tyre_actual_compound": lap.tyre_actual_compound,
            "tyre_age_laps": lap.tyre_age_laps,
            "start_position": lap.start_position,
            "end_position": lap.end_position,
            "gap_to_leader_ms": lap.gap_to_leader_ms,
            "gap_to_ahead_ms": lap.gap_to_ahead_ms,
            "is_pit_in_lap": lap.is_pit_in_lap,
            "is_pit_out_lap": lap.is_pit_out_lap,
            "flashback_count": lap.flashback_count,
            "car_setup_id": lap.car_setup_id,
            "is_valid": lap.is_valid,
            "is_fastest": (
                lap.lap_status == "completed" and lap.lap_time_ms == fastest_time
            ) if fastest_time else False,
            "top_speed": round(float(lap.top_speed_kph or 0.0), 1),
            "max_wear": round(float(lap.max_tyre_wear_pct or 0.0), 1),
            "fuel_start_kg": lap.fuel_start_kg,
            "fuel_end_kg": lap.fuel_end_kg,
            "ers_deployed_kj": lap.ers_deployed_kj,
            "frame_count": int(lap.frame_count or 0),
            "is_bookmarked": lap.is_bookmarked,
            "notes": lap.notes,
        })
    return results


@app.patch("/api/laps/{lap_id}")
def update_lap(lap_id: int, payload: LapUpdatePayload, db: Session = Depends(get_db)):
    _require_writable_mode("Editing lap annotations")
    lap = db.query(Lap).filter_by(id=lap_id).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Lap not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(lap, k, v)
    db.commit()
    db.refresh(lap)
    return {"id": lap.id, "is_bookmarked": lap.is_bookmarked, "notes": lap.notes}


@app.get("/api/sessions/{session_id}/stints")
def get_session_stints(session_id: int, db: Session = Depends(get_db)):
    """Full-grid tyre stints and pit stops for broadcast-style strategy timelines."""
    sess = db.query(DBSession).filter_by(id=session_id).first()
    stints = db.execute(
        text(
            "SELECT * FROM v_race_stints WHERE session_id = :sid "
            "ORDER BY COALESCE(finish_position, 999) ASC, is_player DESC, car_index ASC, stint_number ASC"
        ),
        {"sid": session_id},
    ).mappings().all()

    pits = (
        db.query(PitStop)
        .join(SessionParticipant, PitStop.session_participant_id == SessionParticipant.id)
        .options(joinedload(PitStop.participant).joinedload(SessionParticipant.driver))
        .filter(SessionParticipant.session_id == session_id)
        .order_by(PitStop.lap_num.asc())
        .all()
    )
    stint_dicts = [dict(r) for r in stints]
    max_stint_lap = max((int(s["end_lap"] or 0) for s in stint_dicts), default=0)
    total_laps = max(int(sess.total_laps or 0) if sess else 0, max_stint_lap)
    return {
        "session_id": session_id,
        "session_type": sess.session_type if sess else None,
        "total_laps": total_laps,
        "stints": stint_dicts,
        "pit_stops": [
            {
                "id": ps.id,
                "session_participant_id": ps.session_participant_id,
                "driver_name": (
                    ps.participant.driver.display_name
                    if (ps.participant and ps.participant.driver)
                    else (ps.participant.driver_name_raw if ps.participant else "Unknown")
                ),
                "lap_num": ps.lap_num,
                "pit_entry_session_time_ms": ps.pit_entry_session_time_ms,
                "pit_exit_session_time_ms": ps.pit_exit_session_time_ms,
                "stationary_time_ms": ps.stationary_time_ms,
                "total_pit_lane_time_ms": ps.total_pit_lane_time_ms,
                "tyre_stint_before_id": ps.tyre_stint_before_id,
                "tyre_stint_after_id": ps.tyre_stint_after_id,
            }
            for ps in pits
        ],
    }


@app.get("/api/sessions/{session_id}/strategy/forecast")
def get_session_strategy_forecast_endpoint(
    session_id: int,
    pit_loss_override_s: Optional[float] = Query(default=None, ge=8.0, le=45.0),
    fuel_effect_s_per_kg: float = Query(default=DEFAULT_FUEL_EFFECT_S_PER_KG, ge=0.0, le=0.15),
    db: Session = Depends(get_db),
):
    """Compare executed pit strategy against deterministic optimal 1-stop / 2-stop race plans."""
    try:
        return compute_session_strategy_forecast(
            db,
            session_id,
            pit_loss_override_s=pit_loss_override_s,
            fuel_effect_s_per_kg=fuel_effect_s_per_kg,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/sessions/{session_id}/strategy/simulate")
def simulate_session_strategy_endpoint(
    session_id: int,
    payload: StrategySimulatePayload,
    db: Session = Depends(get_db),
):
    """Stateless What-If strategy simulation (allowed in demo mode — zero DB writes)."""
    try:
        return simulate_custom_strategy(
            db,
            session_id,
            starting_compound=payload.starting_compound,
            stops=[{"lap": s.lap, "compound": s.compound} for s in payload.stops],
            pit_loss_override_s=payload.pit_loss_override_s,
            fuel_effect_s_per_kg=payload.fuel_effect_s_per_kg,
            sc_lap=payload.sc_lap,
            sc_type=payload.sc_type,
            rain_window=payload.rain_window.model_dump() if payload.rain_window else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/sessions/{session_id}/boost-analysis")
def get_session_boost_analysis_endpoint(
    session_id: int,
    mode: str = Query(default="lap_time", pattern="^(lap_time|attack)$"),
    budget: str = Query(default="neutral", pattern="^(neutral|push)$"),
    lap_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
):
    """Hybrid physics + empirical Boost/ERS deployment optimizer & 2D track-map overlay."""
    try:
        return compute_session_boost_analysis(
            db, session_id, mode=mode, budget=budget, lap_id=lap_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/sessions/{session_id}/pace-analysis")
def get_session_pace_analysis_endpoint(
    session_id: int,
    fuel_effect_s_per_kg: float = Query(default=DEFAULT_FUEL_EFFECT_S_PER_KG, ge=0.0, le=0.15),
    dirty_air_threshold_ms: int = Query(default=1500, ge=300, le=5000),
    db: Session = Depends(get_db),
):
    """Fuel-corrected race pace comparison vs. rivals with clean-air vs. dirty-air tagging."""
    try:
        return compute_session_pace_analysis(
            db,
            session_id,
            fuel_effect_s_per_kg=fuel_effect_s_per_kg,
            dirty_air_threshold_ms=dirty_air_threshold_ms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/sessions/{session_id}/tyre-thermal")
def get_session_tyre_thermal_endpoint(
    session_id: int,
    db: Session = Depends(get_db),
):
    """4-corner tyre thermal windows, surface-vs-carcass spikes, wear balance, and corner stress outline."""
    try:
        return compute_session_tyre_thermal(db, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/sessions/{session_id}/events")
def get_session_events(session_id: int, db: Session = Depends(get_db)):
    participants = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver), joinedload(SessionParticipant.team))
        .filter_by(session_id=session_id)
        .all()
    )
    part_info: dict[int, dict] = {}
    for p in participants:
        d_name = p.driver.display_name if p.driver else (p.driver_name_raw or f"Car #{p.car_index + 1}")
        part_info[p.id] = {
            "driver_name": d_name,
            "race_number": p.race_number,
            "is_player": bool(p.is_player),
            "team_name": p.team.name if p.team else p.team_name_raw,
        }

    events = (
        db.query(RaceEvent)
        .filter_by(session_id=session_id)
        .order_by(RaceEvent.session_time_ms.asc(), RaceEvent.id.asc())
        .all()
    )
    penalties = (
        db.query(Penalty)
        .join(SessionParticipant, Penalty.session_participant_id == SessionParticipant.id)
        .filter(SessionParticipant.session_id == session_id)
        .order_by(Penalty.lap_num.asc(), Penalty.id.asc())
        .all()
    )
    conditions = (
        db.query(SessionCondition)
        .filter_by(session_id=session_id)
        .order_by(SessionCondition.sample_index.asc())
        .all()
    )
    return {
        "session_id": session_id,
        "race_events": [
            {
                "id": ev.id,
                "session_time_ms": ev.session_time_ms,
                "lap_num": ev.lap_num,
                "event_code": ev.event_code,
                "participant_id": ev.participant_id,
                "driver_name": part_info.get(ev.participant_id, {}).get("driver_name") if ev.participant_id else None,
                "race_number": part_info.get(ev.participant_id, {}).get("race_number") if ev.participant_id else None,
                "is_player": part_info.get(ev.participant_id, {}).get("is_player", False) if ev.participant_id else False,
                "other_participant_id": ev.other_participant_id,
                "other_driver_name": part_info.get(ev.other_participant_id, {}).get("driver_name") if ev.other_participant_id else None,
                "other_is_player": part_info.get(ev.other_participant_id, {}).get("is_player", False) if ev.other_participant_id else False,
                "payload": json.loads(ev.payload_json) if ev.payload_json else None,
            }
            for ev in events
        ],
        "penalties": [
            {
                "id": p.id,
                "session_participant_id": p.session_participant_id,
                "driver_name": part_info.get(p.session_participant_id, {}).get("driver_name", "Unknown"),
                "race_number": part_info.get(p.session_participant_id, {}).get("race_number"),
                "is_player": part_info.get(p.session_participant_id, {}).get("is_player", False),
                "lap_num": p.lap_num,
                "session_time_ms": p.session_time_ms,
                "penalty_type": p.penalty_type,
                "infringement_type": p.infringement_type,
                "time_seconds": p.time_seconds,
                "position_penalty": p.position_penalty,
                "served": p.served,
                "notes": p.notes,
            }
            for p in penalties
        ],
        "conditions": [
            {
                "sample_index": c.sample_index,
                "session_time_ms": c.session_time_ms,
                "weather_code": c.weather_code,
                "weather_name": c.weather_name,
                "air_temp_c": c.air_temp_c,
                "track_temp_c": c.track_temp_c,
                "rain_percentage": c.rain_percentage,
                "safety_car_status": c.safety_car_status,
            }
            for c in conditions
        ],
    }


@app.get("/api/sessions/{session_id}/metrics")
def get_session_performance_metrics(session_id: int, db: Session = Depends(get_db)):
    """Return scored race performance ratings (Consistency, Pace, Clean Driving, Optimal, Overall) and raw Tyre/Racecraft metrics."""
    sess = db.query(DBSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    return compute_session_metrics(db, sess)


@app.get("/api/sessions/{session_id}/results")
def get_session_results(session_id: int, db: Session = Depends(get_db)):
    rows = (
        db.query(SessionResult)
        .join(SessionParticipant, SessionResult.session_participant_id == SessionParticipant.id)
        .options(
            joinedload(SessionResult.participant).joinedload(SessionParticipant.driver),
            joinedload(SessionResult.participant).joinedload(SessionParticipant.team),
        )
        .filter(SessionParticipant.session_id == session_id)
        .order_by(SessionResult.classification_position.asc(), SessionResult.id.asc())
        .all()
    )
    winner = next((r for r in rows if r.finish_position == 1 and r.total_time_ms and r.total_time_ms > 0), None)
    winner_time_ms = winner.total_time_ms if winner else None
    winner_laps = winner.laps_completed if winner else None

    out = []
    for r in rows:
        p = r.participant
        gap_ms = None
        laps_down = 0
        if winner_time_ms and r.total_time_ms and r.total_time_ms > 0:
            if winner_laps and r.laps_completed and r.laps_completed < winner_laps:
                laps_down = winner_laps - r.laps_completed
            elif r.finish_position == 1:
                gap_ms = 0
            else:
                gap_ms = max(0, int(r.total_time_ms - winner_time_ms))

        out.append({
            "id": r.id,
            "session_participant_id": r.session_participant_id,
            "car_index": p.car_index if p else None,
            "race_number": p.race_number if p else None,
            "driver_name": (
                p.driver.display_name
                if (p and p.driver)
                else (p.driver_name_raw if p else "Unknown")
            ),
            "team_name": (
                p.team.name
                if (p and p.team)
                else (p.team_name_raw if p else None)
            ),
            "team_color": (p.team.color_hex if (p and p.team and p.team.color_hex) else "#9ca3af"),
            "is_player": bool(p.is_player) if p else False,
            "grid_position": r.grid_position,
            "finish_position": r.finish_position,
            "classification_position": r.classification_position,
            "positions_gained": (
                int(r.grid_position - r.finish_position)
                if (r.grid_position and r.finish_position)
                else None
            ),
            "laps_completed": r.laps_completed,
            "num_pit_stops": r.num_pit_stops,
            "num_penalties": r.num_penalties,
            "total_time_ms": r.total_time_ms,
            "gap_to_winner_ms": gap_ms,
            "laps_down": laps_down,
            "best_lap_time_ms": r.best_lap_time_ms,
            "points_awarded": r.points_awarded,
            "penalty_time_ms": r.penalty_time_ms,
            "result_status": r.result_status,
            "result_reason": r.result_reason,
            "is_fastest_lap": r.is_fastest_lap,
        })
    return out


@app.get("/api/sessions/{session_id}/positions")
def get_session_positions(session_id: int, db: Session = Depends(get_db)):
    """Full-grid lap-by-lap race position progression (Lap 0 = Grid, Lap 1..N = End-of-lap position)."""
    sess = db.query(DBSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    participants = (
        db.query(SessionParticipant)
        .options(
            joinedload(SessionParticipant.driver),
            joinedload(SessionParticipant.team),
            joinedload(SessionParticipant.result),
        )
        .filter_by(session_id=session_id)
        .all()
    )
    sp_ids = [p.id for p in participants]
    laps_by_sp: dict[int, list[Lap]] = {sid: [] for sid in sp_ids}
    if sp_ids:
        all_laps = (
            db.query(Lap)
            .filter(Lap.session_participant_id.in_(sp_ids))
            .order_by(Lap.session_participant_id.asc(), Lap.lap_num.asc())
            .all()
        )
        for l in all_laps:
            laps_by_sp[l.session_participant_id].append(l)

    drivers_out = []
    max_lap = 0
    max_pos = 0

    for p in participants:
        res = p.result
        p_laps = laps_by_sp.get(p.id, [])
        pos_map: dict[int, int] = {}

        # Lap 0 = starting grid position
        grid_pos = (
            res.grid_position
            if (res and res.grid_position and res.grid_position > 0)
            else (p_laps[0].start_position if (p_laps and p_laps[0].start_position) else None)
        )
        if grid_pos and grid_pos > 0:
            pos_map[0] = int(grid_pos)

        for idx, l in enumerate(p_laps):
            lap_n = int(l.lap_num)
            if l.start_position and l.start_position > 0 and lap_n == 1 and 0 not in pos_map:
                pos_map[0] = int(l.start_position)
            end_p = l.end_position
            if not end_p and idx + 1 < len(p_laps) and p_laps[idx + 1].start_position:
                end_p = p_laps[idx + 1].start_position
            if end_p and end_p > 0:
                pos_map[lap_n] = int(end_p)

        # Anchor official finish position on final completed lap
        if res and res.finish_position and res.finish_position > 0:
            fin_lap = int(res.laps_completed or (max(pos_map.keys()) if pos_map else 0))
            if fin_lap > 0:
                pos_map[fin_lap] = int(res.finish_position)

        if not pos_map:
            continue

        points = [{"lap": k, "position": pos_map[k]} for k in sorted(pos_map.keys())]
        max_lap = max(max_lap, points[-1]["lap"])
        max_pos = max(max_pos, max(pt["position"] for pt in points))

        driver_name = p.driver.display_name if p.driver else (p.driver_name_raw or f"Car #{p.car_index + 1}")
        team_name = p.team.name if p.team else (p.team_name_raw or "Unknown Team")
        team_color = (p.team.color_hex if (p.team and p.team.color_hex) else "#9ca3af")

        drivers_out.append({
            "session_participant_id": p.id,
            "car_index": p.car_index,
            "race_number": p.race_number,
            "driver_name": driver_name,
            "team_name": team_name,
            "team_color": team_color,
            "is_player": bool(p.is_player),
            "grid_position": grid_pos,
            "finish_position": res.finish_position if res else points[-1]["position"],
            "result_status": res.result_status if res else None,
            "positions": points,
        })

    drivers_out.sort(
        key=lambda d: (
            d["finish_position"] if d["finish_position"] is not None else 999,
            0 if d["is_player"] else 1,
            d["car_index"],
        )
    )

    return {
        "session_id": session_id,
        "total_laps": max(int(sess.total_laps or 0), max_lap),
        "grid_size": max(len(drivers_out), max_pos),
        "drivers": drivers_out,
    }


# --- Telemetry & Car State Endpoints ---

_ERS_DEPLOY_MODES = {
    0: "None",
    1: "Medium",
    2: "Hotlap",
    3: "Overtake",
}

_FUEL_MIX_NAMES = {
    0: "Lean",
    1: "Standard",
    2: "Rich",
    3: "Max",
}


def _sanitize_ers_counters(samples: list[CarStateSample]) -> list[tuple[float | None, float | None]]:
    """Return (ers_deployed_kj, ers_harvested_kj) per sample with start-of-lap carryover spikes zeroed.

    Because Packet 2 (LapData) can cross the start/finish line slightly before Packet 7 (CarStatus)
    resets the per-lap cumulative ERS counters, the first ~1-2 samples right after 0m may still
    carry the previous lap's total before dropping back near 0.
    """
    n = len(samples)
    deployed = [float(s.ers_deployed_kj) if s.ers_deployed_kj is not None else None for s in samples]
    harvested = [
        float(s.ers_harvested_mguk_kj) if s.ers_harvested_mguk_kj is not None else None
        for s in samples
    ]

    for series in (deployed, harvested):
        # Look for a steep drop within the first few samples after S/F (0m .. 250m)
        reset_idx = None
        for i in range(min(n - 1, 6)):
            d_i = float(samples[i].distance_m or 0.0)
            if d_i < -20.0:
                continue
            if d_i > 250.0:
                break
            cur_v = series[i]
            nxt_v = series[i + 1]
            if cur_v is not None and nxt_v is not None and cur_v > nxt_v + 200.0:
                reset_idx = i
                break
        if reset_idx is not None:
            for j in range(reset_idx + 1):
                if float(samples[j].distance_m or 0.0) >= -20.0:
                    series[j] = 0.0

    return list(zip(deployed, harvested))


@app.get("/api/sessions/{session_id}/power-fuel")
def get_session_power_fuel(session_id: int, db: Session = Depends(get_db)):
    """Return per-lap ERS deployment/harvesting and fuel load/burn analytics for the player."""
    sess = (
        db.query(DBSession)
        .options(joinedload(DBSession.track))
        .filter_by(id=session_id)
        .first()
    )
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")

    player = (
        db.query(SessionParticipant)
        .options(joinedload(SessionParticipant.driver))
        .filter_by(session_id=session_id, is_player=True)
        .first()
    )
    if not player:
        return {
            "session_id": session_id,
            "track_name": sess.track.name if sess.track else "Unknown Track",
            "session_type": sess.session_type,
            "driver_name": None,
            "summary": None,
            "laps": [],
        }

    driver_name = (
        player.driver.display_name
        if player.driver
        else (player.driver_name_raw or "Player")
    )

    player_laps = (
        db.query(Lap)
        .filter_by(session_participant_id=player.id)
        .order_by(Lap.lap_num.asc())
        .all()
    )
    lap_ids = [l.id for l in player_laps]
    samples_by_lap: dict[int, list[CarStateSample]] = {lid: [] for lid in lap_ids}
    if lap_ids:
        all_samples = (
            db.query(CarStateSample)
            .filter(CarStateSample.lap_id.in_(lap_ids))
            .order_by(CarStateSample.lap_id.asc(), CarStateSample.sample_index.asc())
            .all()
        )
        for s in all_samples:
            samples_by_lap[s.lap_id].append(s)

    laps_out: list[dict] = []
    for l in player_laps:
        lap_samples = _trim_post_finish_wraparound(samples_by_lap.get(l.id, []))
        if not lap_samples:
            continue

        # If a lap includes an out-lap (< -50m) plus a full flying lap (> 100m), summarize the flying portion
        has_outlap = (
            float(lap_samples[0].distance_m or 0.0) < -50.0
            and float(lap_samples[-1].distance_m or 0.0) > 100.0
        )
        summary_samples = (
            [s for s in lap_samples if float(s.distance_m or 0.0) >= 0.0]
            if has_outlap
            else lap_samples
        )
        if len(summary_samples) < 2:
            summary_samples = lap_samples

        sanitized_ers = _sanitize_ers_counters(summary_samples)
        dep_vals = [d for d, _ in sanitized_ers if d is not None]
        harv_vals = [h for _, h in sanitized_ers if h is not None]

        ers_pcts = [float(s.ers_store_pct) for s in summary_samples if s.ers_store_pct is not None]
        fuel_vals = [float(s.fuel_remaining_kg) for s in summary_samples if s.fuel_remaining_kg is not None]
        fuel_laps_vals = [
            float(s.fuel_remaining_laps) for s in summary_samples if s.fuel_remaining_laps is not None
        ]

        mode_counts = {"None": 0, "Medium": 0, "Hotlap": 0, "Overtake": 0}
        mode_total = 0
        mix_counts: dict[str, int] = {}
        for s in summary_samples:
            if s.ers_deploy_mode is not None:
                m_label = _ERS_DEPLOY_MODES.get(int(s.ers_deploy_mode), "None")
                mode_counts[m_label] = mode_counts.get(m_label, 0) + 1
                mode_total += 1
            if s.fuel_mix is not None:
                mix_label = _FUEL_MIX_NAMES.get(int(s.fuel_mix), "Standard")
                mix_counts[mix_label] = mix_counts.get(mix_label, 0) + 1

        deploy_mode_pct = {
            k: round((v / mode_total) * 100.0, 1) if mode_total > 0 else 0.0
            for k, v in mode_counts.items()
        }
        dominant_mix = max(mix_counts.items(), key=lambda kv: kv[1])[0] if mix_counts else None

        ers_deployed_kj = round(max(dep_vals), 1) if dep_vals else None
        ers_harvested_kj = round(max(harv_vals), 1) if harv_vals else None
        ers_net_kj = (
            round(ers_harvested_kj - ers_deployed_kj, 1)
            if (ers_deployed_kj is not None and ers_harvested_kj is not None)
            else None
        )

        fuel_start = round(fuel_vals[0], 2) if fuel_vals else (round(float(l.fuel_start_kg), 2) if l.fuel_start_kg is not None else None)
        fuel_end = round(fuel_vals[-1], 2) if fuel_vals else (round(float(l.fuel_end_kg), 2) if l.fuel_end_kg is not None else None)
        fuel_used = (
            round(max(0.0, fuel_start - fuel_end), 2)
            if (fuel_start is not None and fuel_end is not None)
            else None
        )

        ers_start_pct = round(ers_pcts[0], 1) if ers_pcts else None
        ers_end_pct = round(ers_pcts[-1], 1) if ers_pcts else None
        ers_delta_pct = (
            round(ers_end_pct - ers_start_pct, 1)
            if (ers_start_pct is not None and ers_end_pct is not None)
            else None
        )

        laps_out.append({
            "lap_id": l.id,
            "lap_num": l.lap_num,
            "lap_status": l.lap_status,
            "lap_time_ms": l.lap_time_ms,
            "is_valid": bool(l.is_valid),
            "sample_count": len(lap_samples),
            "has_outlap": has_outlap,
            "ers_start_pct": ers_start_pct,
            "ers_end_pct": ers_end_pct,
            "ers_min_pct": round(min(ers_pcts), 1) if ers_pcts else None,
            "ers_max_pct": round(max(ers_pcts), 1) if ers_pcts else None,
            "ers_delta_pct": ers_delta_pct,
            "ers_deployed_kj": ers_deployed_kj,
            "ers_harvested_kj": ers_harvested_kj,
            "ers_net_kj": ers_net_kj,
            "deploy_mode_pct": deploy_mode_pct,
            "fuel_start_kg": fuel_start,
            "fuel_end_kg": fuel_end,
            "fuel_used_kg": fuel_used,
            "fuel_remaining_laps_end": round(fuel_laps_vals[-1], 2) if fuel_laps_vals else None,
            "dominant_fuel_mix": dominant_mix,
        })

    # Compute session-wide averages across completed laps (falling back to all laps if none completed yet)
    completed_pool = [r for r in laps_out if r["lap_status"] == "completed"]
    # Prefer clean flying laps (without out-lap) when computing per-lap burn/ERS averages
    clean_pool = [r for r in completed_pool if not r["has_outlap"]] or completed_pool or laps_out

    fuel_burns = [r["fuel_used_kg"] for r in clean_pool if r["fuel_used_kg"] is not None and r["fuel_used_kg"] > 0]
    dep_pool = [r["ers_deployed_kj"] for r in clean_pool if r["ers_deployed_kj"] is not None]
    harv_pool = [r["ers_harvested_kj"] for r in clean_pool if r["ers_harvested_kj"] is not None]
    net_pool = [r["ers_net_kj"] for r in clean_pool if r["ers_net_kj"] is not None]

    # Starting/ending fuel across the entire recorded session (including out-lap start if present)
    all_fuel_samples = [
        float(s.fuel_remaining_kg)
        for l in player_laps
        for s in _trim_post_finish_wraparound(samples_by_lap.get(l.id, []))
        if s.fuel_remaining_kg is not None
    ]
    starting_fuel = round(all_fuel_samples[0], 2) if all_fuel_samples else None
    ending_fuel = round(all_fuel_samples[-1], 2) if all_fuel_samples else None
    ending_laps_rem = next(
        (r["fuel_remaining_laps_end"] for r in reversed(laps_out) if r["fuel_remaining_laps_end"] is not None),
        None,
    )

    summary = (
        {
            "total_laps_with_data": len(laps_out),
            "starting_fuel_kg": starting_fuel,
            "ending_fuel_kg": ending_fuel,
            "total_fuel_used_kg": round(max(0.0, starting_fuel - ending_fuel), 2)
            if (starting_fuel is not None and ending_fuel is not None)
            else None,
            "avg_fuel_burn_kg_per_lap": round(sum(fuel_burns) / len(fuel_burns), 2)
            if fuel_burns
            else None,
            "ending_fuel_laps_remaining": ending_laps_rem,
            "avg_ers_deployed_kj": round(sum(dep_pool) / len(dep_pool), 1) if dep_pool else None,
            "avg_ers_harvested_kj": round(sum(harv_pool) / len(harv_pool), 1) if harv_pool else None,
            "avg_ers_net_kj": round(sum(net_pool) / len(net_pool), 1) if net_pool else None,
        }
        if laps_out
        else None
    )

    is_2026_regs = bool(
        (sess.packet_format and int(sess.packet_format) >= 2026)
        or (sess.game_year and "26" in str(sess.game_year))
    )
    return {
        "session_id": session_id,
        "track_name": sess.track.name if sess.track else "Unknown Track",
        "session_type": sess.session_type,
        "game_year": sess.game_year,
        "is_2026_regulations": is_2026_regs,
        "ers_mode_3_label": "Boost" if is_2026_regs else "Overtake",
        "driver_name": driver_name,
        "summary": summary,
        "laps": laps_out,
    }

def _trim_post_finish_wraparound(chronological_frames: list[TelemetryFrame]) -> list[TelemetryFrame]:
    """Stop at a post-checkered-flag wraparound (e.g. 7007m -> 3m AI cooldown lap appended to final lap)."""
    if len(chronological_frames) < 2:
        return chronological_frames
    trimmed: list[TelemetryFrame] = []
    max_dist_seen = -1e9
    for f in chronological_frames:
        d = float(f.distance_m or 0.0)
        if max_dist_seen > 1000.0 and d < max_dist_seen - 1000.0:
            break
        if d > max_dist_seen:
            max_dist_seen = d
        trimmed.append(f)
    return trimmed


@app.get("/api/laps/{lap_id}/telemetry")
def get_lap_telemetry(lap_id: int, db: Session = Depends(get_db)):
    raw_frames = (
        db.query(TelemetryFrame)
        .filter_by(lap_id=lap_id)
        .order_by(TelemetryFrame.sample_index.asc())
        .all()
    )
    frames = sorted(
        _trim_post_finish_wraparound(raw_frames),
        key=lambda f: (float(f.distance_m or 0.0), int(f.sample_index or 0)),
    )
    return [
        {
            "id": f.id,
            "frame_id": f.frame_id,
            "sample_index": f.sample_index,
            "session_time_ms": f.session_time_ms,
            "lap_time_ms": f.lap_time_ms,
            "distance": round(f.distance_m or 0.0, 1),
            "speed": round(f.speed_kph or 0.0, 1),
            "engine_rpm": f.engine_rpm,
            "gear": f.gear,
            "throttle": round(f.throttle or 0.0, 3),
            "brake": round(f.brake or 0.0, 3),
            "steer": round(f.steer or 0.0, 3),
            "g_force_lat": f.g_force_lat,
            "g_force_lon": f.g_force_lon,
            "x_coord": round(f.world_x_m or 0.0, 2),
            "y_coord": round(f.world_y_m or 0.0, 2),
            "z_coord": round(f.world_z_m or 0.0, 2),
            "drs_active": f.drs_active,
            "active_aero_mode": f.active_aero_mode,
            "overtake_active": f.overtake_active,
            "ers_deploy_mode": f.ers_deploy_mode,
            "engine_power_mguk_kw": f.engine_power_mguk_kw,
            "engine_power_ice_kw": f.engine_power_ice_kw,
        }
        for f in frames
    ]


def _prepare_monotonic_frames(raw_frames: list[TelemetryFrame]) -> list[TelemetryFrame]:
    """Trim post-finish wraparound, strip negative out-lap distance when flying frames exist, and deduplicate."""
    if not raw_frames:
        return []
    trimmed = _trim_post_finish_wraparound(raw_frames)
    pos_frames = [f for f in trimmed if (f.distance_m or 0.0) >= 0.0]
    working = pos_frames if len(pos_frames) >= 2 else trimmed
    ordered = sorted(working, key=lambda f: (float(f.distance_m or 0.0), int(f.sample_index or 0)))

    dedup: list[TelemetryFrame] = []
    for f in ordered:
        d = float(f.distance_m or 0.0)
        if dedup and abs(d - float(dedup[-1].distance_m or 0.0)) < 1e-4:
            dedup[-1] = f
        else:
            dedup.append(f)
    return dedup


def _interp_frame_at_distance(
    frames: list[TelemetryFrame], distances: list[float], target_d: float
) -> dict:
    """Linearly interpolate continuous telemetry channels (and nearest-neighbor gear) at target_d."""
    idx = bisect.bisect_right(distances, target_d)
    if idx <= 0:
        f = frames[0]
        return {
            "lap_time_ms": float(f.lap_time_ms or 0),
            "speed": float(f.speed_kph or 0.0),
            "throttle": float(f.throttle or 0.0),
            "brake": float(f.brake or 0.0),
            "steer": float(f.steer or 0.0),
            "gear": int(f.gear or 0),
            "rpm": int(f.engine_rpm) if f.engine_rpm is not None else None,
            "x": float(f.world_x_m or 0.0),
            "z": float(f.world_z_m or 0.0),
        }
    if idx >= len(frames):
        f = frames[-1]
        return {
            "lap_time_ms": float(f.lap_time_ms or 0),
            "speed": float(f.speed_kph or 0.0),
            "throttle": float(f.throttle or 0.0),
            "brake": float(f.brake or 0.0),
            "steer": float(f.steer or 0.0),
            "gear": int(f.gear or 0),
            "rpm": int(f.engine_rpm) if f.engine_rpm is not None else None,
            "x": float(f.world_x_m or 0.0),
            "z": float(f.world_z_m or 0.0),
        }

    f0 = frames[idx - 1]
    f1 = frames[idx]
    d0 = distances[idx - 1]
    d1 = distances[idx]
    span = d1 - d0
    t = (target_d - d0) / span if span > 1e-6 else 0.0

    def lerp(v0: float | None, v1: float | None) -> float:
        a = float(v0 or 0.0)
        b = float(v1 or 0.0)
        return a + (b - a) * t

    nearest = f0 if t < 0.5 else f1
    rpm_val = (
        int(round(lerp(f0.engine_rpm, f1.engine_rpm)))
        if (f0.engine_rpm is not None and f1.engine_rpm is not None)
        else (int(nearest.engine_rpm) if nearest.engine_rpm is not None else None)
    )
    return {
        "lap_time_ms": lerp(f0.lap_time_ms, f1.lap_time_ms),
        "speed": lerp(f0.speed_kph, f1.speed_kph),
        "throttle": lerp(f0.throttle, f1.throttle),
        "brake": lerp(f0.brake, f1.brake),
        "steer": lerp(f0.steer, f1.steer),
        "gear": int(nearest.gear or 0),
        "rpm": rpm_val,
        "x": lerp(f0.world_x_m, f1.world_x_m),
        "z": lerp(f0.world_z_m, f1.world_z_m),
    }


def _lap_compare_meta(lap: Lap) -> dict:
    sp = lap.participant
    sess = sp.session if sp else None
    driver_name = (
        sp.driver.display_name
        if (sp and sp.driver)
        else (sp.driver_name_raw if sp else "Host Player")
    )
    return {
        "lap_id": lap.id,
        "session_id": sess.id if sess else None,
        "track_name": (sess.track.name if (sess and sess.track) else "Unknown Track"),
        "session_type": sess.session_type if sess else None,
        "lap_num": lap.lap_num,
        "driver_name": driver_name,
        "lap_time_ms": lap.lap_time_ms,
        "sector_1_ms": lap.sector_1_ms,
        "sector_2_ms": lap.sector_2_ms,
        "sector_3_ms": lap.sector_3_ms,
        "tyre_compound": lap.tyre_compound or "Soft",
        "is_valid": bool(lap.is_valid),
        "frame_count": int(lap.frame_count or 0),
    }


def _prepare_monotonic_car_states(
    raw_samples: list[CarStateSample],
) -> tuple[list[dict], list[float]]:
    """Trim wraparound, strip out-lap if flying samples exist, sanitize ERS counters, and sort by distance."""
    if not raw_samples:
        return [], []
    trimmed = _trim_post_finish_wraparound(raw_samples)
    pos = [s for s in trimmed if (s.distance_m or 0.0) >= 0.0]
    working = pos if len(pos) >= 2 else trimmed
    sanitized = _sanitize_ers_counters(working)

    paired = []
    for s, (dep_kj, harv_kj) in zip(working, sanitized):
        paired.append({
            "distance_m": float(s.distance_m or 0.0),
            "sample_index": int(s.sample_index or 0),
            "ers_store_pct": float(s.ers_store_pct) if s.ers_store_pct is not None else None,
            "ers_deployed_kj": float(dep_kj) if dep_kj is not None else None,
            "ers_harvested_kj": float(harv_kj) if harv_kj is not None else None,
            "ers_mode": _ERS_DEPLOY_MODES.get(int(s.ers_deploy_mode), "None")
            if s.ers_deploy_mode is not None
            else None,
            "fuel_kg": float(s.fuel_remaining_kg) if s.fuel_remaining_kg is not None else None,
        })

    paired.sort(key=lambda r: (r["distance_m"], r["sample_index"]))
    dedup: list[dict] = []
    for r in paired:
        if dedup and abs(r["distance_m"] - dedup[-1]["distance_m"]) < 1e-4:
            dedup[-1] = r
        else:
            dedup.append(r)
    return dedup, [r["distance_m"] for r in dedup]


def _interp_car_state_at_distance(
    rows: list[dict], distances: list[float], target_d: float
) -> dict | None:
    if not rows:
        return None
    idx = bisect.bisect_right(distances, target_d)
    if idx <= 0:
        return rows[0]
    if idx >= len(rows):
        return rows[-1]

    r0 = rows[idx - 1]
    r1 = rows[idx]
    span = distances[idx] - distances[idx - 1]
    t = (target_d - distances[idx - 1]) / span if span > 1e-6 else 0.0
    nearest = r0 if t < 0.5 else r1

    def lerp_opt(v0: float | None, v1: float | None) -> float | None:
        if v0 is not None and v1 is not None:
            return v0 + (v1 - v0) * t
        return nearest_val if (nearest_val := (v0 if t < 0.5 else v1)) is not None else (v0 or v1)

    return {
        "ers_store_pct": lerp_opt(r0["ers_store_pct"], r1["ers_store_pct"]),
        "ers_deployed_kj": lerp_opt(r0["ers_deployed_kj"], r1["ers_deployed_kj"]),
        "ers_harvested_kj": lerp_opt(r0["ers_harvested_kj"], r1["ers_harvested_kj"]),
        "ers_mode": nearest["ers_mode"],
        "fuel_kg": lerp_opt(r0["fuel_kg"], r1["fuel_kg"]),
    }


@app.get("/api/laps/compare")
def compare_two_laps(
    lap_a: int = Query(..., description="Reference lap ID"),
    lap_b: int = Query(..., description="Comparison lap ID"),
    step_m: float = Query(default=10.0, ge=2.0, le=50.0),
    include_car_state: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Distance-interpolated 2-lap comparison with live time delta (delta_ms = time_b - time_a)."""
    laps_rows = (
        db.query(Lap)
        .options(
            joinedload(Lap.participant).joinedload(SessionParticipant.driver),
            joinedload(Lap.participant).joinedload(SessionParticipant.session).joinedload(DBSession.track),
        )
        .filter(Lap.id.in_([lap_a, lap_b]))
        .all()
    )
    laps_by_id = {l.id: l for l in laps_rows}
    if lap_a not in laps_by_id or lap_b not in laps_by_id:
        raise HTTPException(status_code=404, detail="One or both laps were not found")

    model_a = laps_by_id[lap_a]
    model_b = laps_by_id[lap_b]

    raw_a = (
        db.query(TelemetryFrame)
        .filter_by(lap_id=lap_a)
        .order_by(TelemetryFrame.sample_index.asc())
        .all()
    )
    raw_b = (
        db.query(TelemetryFrame)
        .filter_by(lap_id=lap_b)
        .order_by(TelemetryFrame.sample_index.asc())
        .all()
    )
    frames_a = _prepare_monotonic_frames(raw_a)
    frames_b = _prepare_monotonic_frames(raw_b)

    if len(frames_a) < 2 or len(frames_b) < 2:
        raise HTTPException(
            status_code=400,
            detail="Both laps must have frame-by-frame telemetry to compare",
        )

    cs_rows_a: list[dict] = []
    cs_dists_a: list[float] = []
    cs_rows_b: list[dict] = []
    cs_dists_b: list[float] = []
    if include_car_state:
        raw_cs_a = (
            db.query(CarStateSample)
            .filter_by(lap_id=lap_a)
            .order_by(CarStateSample.sample_index.asc())
            .all()
        )
        raw_cs_b = (
            db.query(CarStateSample)
            .filter_by(lap_id=lap_b)
            .order_by(CarStateSample.sample_index.asc())
            .all()
        )
        cs_rows_a, cs_dists_a = _prepare_monotonic_car_states(raw_cs_a)
        cs_rows_b, cs_dists_b = _prepare_monotonic_car_states(raw_cs_b)

    dist_a = [float(f.distance_m or 0.0) for f in frames_a]
    dist_b = [float(f.distance_m or 0.0) for f in frames_b]

    start_m = max(dist_a[0], dist_b[0])
    end_m = min(dist_a[-1], dist_b[-1])
    if end_m - start_m < 10.0:
        raise HTTPException(
            status_code=400,
            detail="Selected laps do not have enough overlapping track distance to compare",
        )

    grid: list[float] = []
    cur = start_m
    while cur < end_m - 1e-3:
        grid.append(cur)
        cur += step_m
    grid.append(end_m)

    # Anchor start-of-grid time offsets to 0 so slight start-distance differences don't bias the delta
    base_a = _interp_frame_at_distance(frames_a, dist_a, start_m)["lap_time_ms"]
    base_b = _interp_frame_at_distance(frames_b, dist_b, start_m)["lap_time_ms"]

    points: list[dict] = []
    max_gain_ms = 0
    max_gain_dist = start_m
    max_loss_ms = 0
    max_loss_dist = start_m
    top_speed_a = 0.0
    top_speed_b = 0.0
    full_thr_a = 0
    full_thr_b = 0
    braking_a = 0
    braking_b = 0

    for d in grid:
        ia = _interp_frame_at_distance(frames_a, dist_a, d)
        ib = _interp_frame_at_distance(frames_b, dist_b, d)
        rel_a = ia["lap_time_ms"] - base_a
        rel_b = ib["lap_time_ms"] - base_b
        delta_ms = int(round(rel_b - rel_a))

        if delta_ms < max_gain_ms:
            max_gain_ms = delta_ms
            max_gain_dist = d
        if delta_ms > max_loss_ms:
            max_loss_ms = delta_ms
            max_loss_dist = d
        if ia["speed"] > top_speed_a:
            top_speed_a = ia["speed"]
        if ib["speed"] > top_speed_b:
            top_speed_b = ib["speed"]
        if ia["throttle"] >= 0.98:
            full_thr_a += 1
        if ib["throttle"] >= 0.98:
            full_thr_b += 1
        if ia["brake"] >= 0.05:
            braking_a += 1
        if ib["brake"] >= 0.05:
            braking_b += 1

        pt = {
            "distance": round(d, 1),
            "delta_ms": delta_ms,
            "speed_a": round(ia["speed"], 1),
            "speed_b": round(ib["speed"], 1),
            "throttle_a": round(ia["throttle"], 3),
            "throttle_b": round(ib["throttle"], 3),
            "brake_a": round(ia["brake"], 3),
            "brake_b": round(ib["brake"], 3),
            "gear_a": ia["gear"],
            "gear_b": ib["gear"],
            "rpm_a": ia["rpm"],
            "rpm_b": ib["rpm"],
            "x_a": round(ia["x"], 2),
            "z_a": round(ia["z"], 2),
            "x_b": round(ib["x"], 2),
            "z_b": round(ib["z"], 2),
        }
        if include_car_state:
            csa = _interp_car_state_at_distance(cs_rows_a, cs_dists_a, d)
            csb = _interp_car_state_at_distance(cs_rows_b, cs_dists_b, d)
            pt.update({
                "ers_soc_a": round(csa["ers_store_pct"], 1) if (csa and csa["ers_store_pct"] is not None) else None,
                "ers_soc_b": round(csb["ers_store_pct"], 1) if (csb and csb["ers_store_pct"] is not None) else None,
                "ers_deployed_a": round(csa["ers_deployed_kj"], 1) if (csa and csa["ers_deployed_kj"] is not None) else None,
                "ers_deployed_b": round(csb["ers_deployed_kj"], 1) if (csb and csb["ers_deployed_kj"] is not None) else None,
                "ers_harvested_a": round(csa["ers_harvested_kj"], 1) if (csa and csa["ers_harvested_kj"] is not None) else None,
                "ers_harvested_b": round(csb["ers_harvested_kj"], 1) if (csb and csb["ers_harvested_kj"] is not None) else None,
                "ers_mode_a": csa["ers_mode"] if csa else None,
                "ers_mode_b": csb["ers_mode"] if csb else None,
                "fuel_a": round(csa["fuel_kg"], 2) if (csa and csa["fuel_kg"] is not None) else None,
                "fuel_b": round(csb["fuel_kg"], 2) if (csb and csb["fuel_kg"] is not None) else None,
            })
        points.append(pt)

    n_pts = max(1, len(points))

    def sector_delta(a_ms: int | None, b_ms: int | None) -> int | None:
        if a_ms and b_ms and a_ms > 0 and b_ms > 0:
            return int(b_ms - a_ms)
        return None

    ers_summary = None
    if include_car_state and (cs_rows_a or cs_rows_b):
        dep_a = max((r["ers_deployed_kj"] for r in cs_rows_a if r["ers_deployed_kj"] is not None), default=None)
        dep_b = max((r["ers_deployed_kj"] for r in cs_rows_b if r["ers_deployed_kj"] is not None), default=None)
        harv_a = max((r["ers_harvested_kj"] for r in cs_rows_a if r["ers_harvested_kj"] is not None), default=None)
        harv_b = max((r["ers_harvested_kj"] for r in cs_rows_b if r["ers_harvested_kj"] is not None), default=None)
        soc_a_vals = [r["ers_store_pct"] for r in cs_rows_a if r["ers_store_pct"] is not None]
        soc_b_vals = [r["ers_store_pct"] for r in cs_rows_b if r["ers_store_pct"] is not None]
        ers_summary = {
            "ers_start_a_pct": round(soc_a_vals[0], 1) if soc_a_vals else None,
            "ers_end_a_pct": round(soc_a_vals[-1], 1) if soc_a_vals else None,
            "ers_start_b_pct": round(soc_b_vals[0], 1) if soc_b_vals else None,
            "ers_end_b_pct": round(soc_b_vals[-1], 1) if soc_b_vals else None,
            "ers_deployed_a_kj": round(dep_a, 1) if dep_a is not None else None,
            "ers_deployed_b_kj": round(dep_b, 1) if dep_b is not None else None,
            "ers_deployed_delta_kj": round(dep_b - dep_a, 1) if (dep_a is not None and dep_b is not None) else None,
            "ers_harvested_a_kj": round(harv_a, 1) if harv_a is not None else None,
            "ers_harvested_b_kj": round(harv_b, 1) if harv_b is not None else None,
            "ers_harvested_delta_kj": round(harv_b - harv_a, 1) if (harv_a is not None and harv_b is not None) else None,
            "ers_net_a_kj": round(harv_a - dep_a, 1) if (dep_a is not None and harv_a is not None) else None,
            "ers_net_b_kj": round(harv_b - dep_b, 1) if (dep_b is not None and harv_b is not None) else None,
        }

    return {
        "lap_a": _lap_compare_meta(model_a),
        "lap_b": _lap_compare_meta(model_b),
        "step_m": step_m,
        "start_distance_m": round(start_m, 1),
        "end_distance_m": round(end_m, 1),
        "summary": {
            "final_delta_ms": points[-1]["delta_ms"],
            "sector_deltas_ms": {
                "s1": sector_delta(model_a.sector_1_ms, model_b.sector_1_ms),
                "s2": sector_delta(model_a.sector_2_ms, model_b.sector_2_ms),
                "s3": sector_delta(model_a.sector_3_ms, model_b.sector_3_ms),
            },
            "max_gain_ms": max_gain_ms,
            "max_gain_dist_m": round(max_gain_dist, 1),
            "max_loss_ms": max_loss_ms,
            "max_loss_dist_m": round(max_loss_dist, 1),
            "top_speed_a": round(top_speed_a, 1),
            "top_speed_b": round(top_speed_b, 1),
            "top_speed_delta": round(top_speed_b - top_speed_a, 1),
            "full_throttle_pct_a": round((full_thr_a / n_pts) * 100.0, 1),
            "full_throttle_pct_b": round((full_thr_b / n_pts) * 100.0, 1),
            "braking_pct_a": round((braking_a / n_pts) * 100.0, 1),
            "braking_pct_b": round((braking_b / n_pts) * 100.0, 1),
            "ers": ers_summary,
        },
        "points": points,
    }


@app.get("/api/laps/{lap_id}/car-state")
def get_lap_car_state(lap_id: int, db: Session = Depends(get_db)):
    raw_samples = (
        db.query(CarStateSample)
        .filter_by(lap_id=lap_id)
        .order_by(CarStateSample.sample_index.asc())
        .all()
    )
    samples = _trim_post_finish_wraparound(raw_samples)
    sanitized_ers = _sanitize_ers_counters(samples)
    return [
        {
            "id": s.id,
            "sample_index": s.sample_index,
            "frame_id": s.frame_id,
            "session_time_ms": s.session_time_ms,
            "lap_time_ms": s.lap_time_ms,
            "distance_m": round(s.distance_m or 0.0, 1),
            "tyre_wear": {
                "fl": s.tyre_wear_fl_pct,
                "fr": s.tyre_wear_fr_pct,
                "rl": s.tyre_wear_rl_pct,
                "rr": s.tyre_wear_rr_pct,
            },
            "tyre_surface_temp_c": {
                "fl": s.tyre_surface_temp_fl_c,
                "fr": s.tyre_surface_temp_fr_c,
                "rl": s.tyre_surface_temp_rl_c,
                "rr": s.tyre_surface_temp_rr_c,
            },
            "tyre_inner_temp_c": {
                "fl": s.tyre_inner_temp_fl_c,
                "fr": s.tyre_inner_temp_fr_c,
                "rl": s.tyre_inner_temp_rl_c,
                "rr": s.tyre_inner_temp_rr_c,
            },
            "brake_temp_c": {
                "fl": s.brake_temp_fl_c,
                "fr": s.brake_temp_fr_c,
                "rl": s.brake_temp_rl_c,
                "rr": s.brake_temp_rr_c,
            },
            "tyre_pressure_psi": {
                "fl": s.tyre_pressure_fl_psi,
                "fr": s.tyre_pressure_fr_psi,
                "rl": s.tyre_pressure_rl_psi,
                "rr": s.tyre_pressure_rr_psi,
            },
            "ers_store_pct": s.ers_store_pct,
            "ers_deployed_kj": round(dep_kj, 1) if dep_kj is not None else None,
            "ers_harvested_mguk_kj": round(harv_kj, 1) if harv_kj is not None else None,
            "ers_deploy_mode": s.ers_deploy_mode,
            "ers_deploy_mode_label": _ERS_DEPLOY_MODES.get(int(s.ers_deploy_mode), "None")
            if s.ers_deploy_mode is not None
            else None,
            "fuel_remaining_kg": s.fuel_remaining_kg,
            "fuel_remaining_laps": s.fuel_remaining_laps,
            "fuel_mix": s.fuel_mix,
            "fuel_mix_label": _FUEL_MIX_NAMES.get(int(s.fuel_mix), "Standard")
            if s.fuel_mix is not None
            else None,
            "damage": {
                "fl_wing": s.front_left_wing_damage,
                "fr_wing": s.front_right_wing_damage,
                "rear_wing": s.rear_wing_damage,
                "floor": s.floor_damage,
                "diffuser": s.diffuser_damage,
                "sidepod": s.sidepod_damage,
            },
        }
        for s, (dep_kj, harv_kj) in zip(samples, sanitized_ers)
    ]


# --- External Analysis Export Endpoints (CSV / JSON / Parquet) ---

def _rows_to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    if not rows:
        return ""
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def _rows_to_parquet_bytes(rows: list[dict]) -> bytes:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise HTTPException(
            status_code=501,
            detail="Parquet export requires pyarrow (pip install pyarrow). Use format=csv or format=json.",
        ) from exc
    table = pa.Table.from_pylist(rows)
    sink = io.BytesIO()
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue()


@app.get("/api/laps/{lap_id}/export")
def export_lap_telemetry(
    lap_id: int,
    format: str = Query(default="csv", pattern="^(csv|json|parquet)$"),
    db: Session = Depends(get_db),
):
    lap = db.query(Lap).filter_by(id=lap_id).first()
    if not lap:
        raise HTTPException(status_code=404, detail="Lap not found")
    rows = get_lap_telemetry(lap_id, db=db)
    if format == "json":
        return rows
    if format == "parquet":
        data = _rows_to_parquet_bytes(rows)
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="lap_{lap_id}_telemetry.parquet"'},
        )
    csv_text = _rows_to_csv(rows)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="lap_{lap_id}_telemetry.csv"'},
    )


@app.get("/api/sessions/{session_id}/export")
def export_session_laps(
    session_id: int,
    format: str = Query(default="csv", pattern="^(csv|json|parquet)$"),
    db: Session = Depends(get_db),
):
    sess = db.query(DBSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found")
    rows = get_session_laps(session_id, player_only=False, db=db)
    if format == "json":
        return rows
    if format == "parquet":
        data = _rows_to_parquet_bytes(rows)
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="session_{session_id}_laps.parquet"'},
        )
    csv_text = _rows_to_csv(rows)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="session_{session_id}_laps.csv"'},
    )
