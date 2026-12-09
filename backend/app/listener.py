import bisect
import ctypes
import errno
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session as DBSession

from f1.packets import (
    PacketEventData,
    PacketSessionData,
    PacketSessionHistoryData,
    SESSIONS,
    TRACKS,
)

from .database import SessionLocal
from .models import (
    CarSetup,
    CarStateSample,
    Driver,
    Event,
    Lap,
    Penalty,
    PitStop,
    RaceEvent,
    ScoringSystem,
    Season,
    SeasonEntry,
    Session,
    SessionCondition,
    SessionParticipant,
    SessionResult,
    Team,
    TelemetryFrame,
    Track,
    TyreStint,
)
from .raw_capture import RawCaptureWriter


# --- F1 25 (22-car) & F1 26 Season Pack (24-car) Binary Struct Definitions ---

class F125PacketHeader(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("packet_format", ctypes.c_uint16),
        ("game_year", ctypes.c_uint8),
        ("game_major_version", ctypes.c_uint8),
        ("game_minor_version", ctypes.c_uint8),
        ("packet_version", ctypes.c_uint8),
        ("packet_id", ctypes.c_uint8),
        ("session_uid", ctypes.c_uint64),
        ("session_time", ctypes.c_float),
        ("frame_identifier", ctypes.c_uint32),
        ("overall_frame_identifier", ctypes.c_uint32),
        ("player_car_index", ctypes.c_uint8),
        ("secondary_player_car_index", ctypes.c_uint8),
    ]


class F125LiveryColour(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("red", ctypes.c_uint8),
        ("green", ctypes.c_uint8),
        ("blue", ctypes.c_uint8),
    ]


class F125ParticipantData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("ai_controlled", ctypes.c_uint8),
        ("driver_id", ctypes.c_uint8),
        ("network_id", ctypes.c_uint8),
        ("team_id", ctypes.c_uint8),
        ("my_team", ctypes.c_uint8),
        ("race_number", ctypes.c_uint8),
        ("nationality", ctypes.c_uint8),
        ("name", ctypes.c_char * 32),
        ("your_telemetry", ctypes.c_uint8),
        ("show_online_names", ctypes.c_uint8),
        ("tech_level", ctypes.c_uint16),
        ("platform", ctypes.c_uint8),
        ("num_colours", ctypes.c_uint8),
        ("livery_colours", F125LiveryColour * 4),
    ]


class F125PacketParticipantsData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_active_cars", ctypes.c_uint8),
        ("participants", F125ParticipantData * 22),
    ]


class F125CarMotionData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("world_position_x", ctypes.c_float),
        ("world_position_y", ctypes.c_float),
        ("world_position_z", ctypes.c_float),
        ("world_velocity_x", ctypes.c_float),
        ("world_velocity_y", ctypes.c_float),
        ("world_velocity_z", ctypes.c_float),
        ("world_forward_dir_x", ctypes.c_int16),
        ("world_forward_dir_y", ctypes.c_int16),
        ("world_forward_dir_z", ctypes.c_int16),
        ("world_right_dir_x", ctypes.c_int16),
        ("world_right_dir_y", ctypes.c_int16),
        ("world_right_dir_z", ctypes.c_int16),
        ("g_force_lateral", ctypes.c_float),
        ("g_force_longitudinal", ctypes.c_float),
        ("g_force_vertical", ctypes.c_float),
        ("yaw", ctypes.c_float),
        ("pitch", ctypes.c_float),
        ("roll", ctypes.c_float),
    ]


class F125PacketMotionData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_motion_data", F125CarMotionData * 22),
    ]


class F125CarTelemetryData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("speed", ctypes.c_uint16),
        ("throttle", ctypes.c_float),
        ("steer", ctypes.c_float),
        ("brake", ctypes.c_float),
        ("clutch", ctypes.c_uint8),
        ("gear", ctypes.c_int8),
        ("engine_rpm", ctypes.c_uint16),
        ("drs", ctypes.c_uint8),
        ("rev_lights_percent", ctypes.c_uint8),
        ("rev_lights_bit_value", ctypes.c_uint16),
        ("brakes_temperature", ctypes.c_uint16 * 4),
        ("tyres_surface_temperature", ctypes.c_uint8 * 4),
        ("tyres_inner_temperature", ctypes.c_uint8 * 4),
        ("engine_temperature", ctypes.c_uint16),
        ("tyres_pressure", ctypes.c_float * 4),
        ("surface_type", ctypes.c_uint8 * 4),
    ]


class F125PacketCarTelemetryData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_telemetry_data", F125CarTelemetryData * 22),
        ("mfd_panel_index", ctypes.c_uint8),
        ("mfd_panel_index_secondary_player", ctypes.c_uint8),
        ("suggested_gear", ctypes.c_int8),
    ]


class F125CarStatusData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("traction_control", ctypes.c_uint8),
        ("anti_lock_brakes", ctypes.c_uint8),
        ("fuel_mix", ctypes.c_uint8),
        ("front_brake_bias", ctypes.c_uint8),
        ("pit_limiter_status", ctypes.c_uint8),
        ("fuel_in_tank", ctypes.c_float),
        ("fuel_capacity", ctypes.c_float),
        ("fuel_remaining_laps", ctypes.c_float),
        ("max_rpm", ctypes.c_uint16),
        ("idle_rpm", ctypes.c_uint16),
        ("max_gears", ctypes.c_uint8),
        ("drs_allowed", ctypes.c_uint8),
        ("drs_activation_distance", ctypes.c_uint16),
        ("actual_tyre_compound", ctypes.c_uint8),
        ("visual_tyre_compound", ctypes.c_uint8),
        ("tyre_age_laps", ctypes.c_uint8),
        ("vehicle_fia_flags", ctypes.c_int8),
        ("engine_power_ice", ctypes.c_float),
        ("engine_power_mguk", ctypes.c_float),
        ("ers_store_energy", ctypes.c_float),
        ("ers_deploy_mode", ctypes.c_uint8),
        ("ers_harvested_this_lap_mguk", ctypes.c_float),
        ("ers_harvested_this_lap_mguh", ctypes.c_float),
        ("ers_deployed_this_lap", ctypes.c_float),
        ("network_paused", ctypes.c_uint8),
    ]


class F125PacketCarStatusData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_status_data", F125CarStatusData * 22),
    ]


class F125CarDamageData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("tyres_wear", ctypes.c_float * 4),
        ("tyres_damage", ctypes.c_uint8 * 4),
        ("brakes_damage", ctypes.c_uint8 * 4),
        ("tyre_blisters", ctypes.c_uint8 * 4),
        ("front_left_wing_damage", ctypes.c_uint8),
        ("front_right_wing_damage", ctypes.c_uint8),
        ("rear_wing_damage", ctypes.c_uint8),
        ("floor_damage", ctypes.c_uint8),
        ("diffuser_damage", ctypes.c_uint8),
        ("sidepod_damage", ctypes.c_uint8),
        ("drs_fault", ctypes.c_uint8),
        ("ers_fault", ctypes.c_uint8),
        ("gear_box_damage", ctypes.c_uint8),
        ("engine_damage", ctypes.c_uint8),
        ("engine_mguh_wear", ctypes.c_uint8),
        ("engine_es_wear", ctypes.c_uint8),
        ("engine_ce_wear", ctypes.c_uint8),
        ("engine_ice_wear", ctypes.c_uint8),
        ("engine_mguk_wear", ctypes.c_uint8),
        ("engine_tc_wear", ctypes.c_uint8),
        ("engine_blown", ctypes.c_uint8),
        ("engine_seized", ctypes.c_uint8),
    ]


class F125PacketCarDamageData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_damage_data", F125CarDamageData * 22),
    ]


class F125LapData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("last_lap_time_in_ms", ctypes.c_uint32),
        ("current_lap_time_in_ms", ctypes.c_uint32),
        ("sector1_time_ms_part", ctypes.c_uint16),
        ("sector1_time_minutes_part", ctypes.c_uint8),
        ("sector2_time_ms_part", ctypes.c_uint16),
        ("sector2_time_minutes_part", ctypes.c_uint8),
        ("delta_to_car_in_front_ms_part", ctypes.c_uint16),
        ("delta_to_car_in_front_minutes_part", ctypes.c_uint8),
        ("delta_to_race_leader_ms_part", ctypes.c_uint16),
        ("delta_to_race_leader_minutes_part", ctypes.c_uint8),
        ("lap_distance", ctypes.c_float),
        ("total_distance", ctypes.c_float),
        ("safety_car_delta", ctypes.c_float),
        ("car_position", ctypes.c_uint8),
        ("current_lap_num", ctypes.c_uint8),
        ("pit_status", ctypes.c_uint8),
        ("num_pit_stops", ctypes.c_uint8),
        ("sector", ctypes.c_uint8),
        ("current_lap_invalid", ctypes.c_uint8),
        ("penalties", ctypes.c_uint8),
        ("total_warnings", ctypes.c_uint8),
        ("corner_cutting_warnings", ctypes.c_uint8),
        ("num_unserved_drive_through_pens", ctypes.c_uint8),
        ("num_unserved_stop_go_pens", ctypes.c_uint8),
        ("grid_position", ctypes.c_uint8),
        ("driver_status", ctypes.c_uint8),
        ("result_status", ctypes.c_uint8),
        ("pit_lane_timer_active", ctypes.c_uint8),
        ("pit_lane_time_in_lane_in_ms", ctypes.c_uint16),
        ("pit_stop_timer_in_ms", ctypes.c_uint16),
        ("pit_stop_should_serve_pen", ctypes.c_uint8),
        ("speed_trap_fastest_speed", ctypes.c_float),
        ("speed_trap_fastest_lap", ctypes.c_uint8),
    ]


class F125PacketLapData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("lap_data", F125LapData * 22),
        ("time_trial_pb_car_idx", ctypes.c_uint8),
        ("time_trial_rival_car_idx", ctypes.c_uint8),
    ]


class F125CarSetupData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("front_wing", ctypes.c_uint8),
        ("rear_wing", ctypes.c_uint8),
        ("on_throttle", ctypes.c_uint8),
        ("off_throttle", ctypes.c_uint8),
        ("front_camber", ctypes.c_float),
        ("rear_camber", ctypes.c_float),
        ("front_toe", ctypes.c_float),
        ("rear_toe", ctypes.c_float),
        ("front_suspension", ctypes.c_uint8),
        ("rear_suspension", ctypes.c_uint8),
        ("front_anti_roll_bar", ctypes.c_uint8),
        ("rear_anti_roll_bar", ctypes.c_uint8),
        ("front_suspension_height", ctypes.c_uint8),
        ("rear_suspension_height", ctypes.c_uint8),
        ("brake_pressure", ctypes.c_uint8),
        ("brake_bias", ctypes.c_uint8),
        ("engine_braking", ctypes.c_uint8),
        ("rear_left_tyre_pressure", ctypes.c_float),
        ("rear_right_tyre_pressure", ctypes.c_float),
        ("front_left_tyre_pressure", ctypes.c_float),
        ("front_right_tyre_pressure", ctypes.c_float),
        ("ballast", ctypes.c_uint8),
        ("fuel_load", ctypes.c_float),
    ]


class F125PacketCarSetupData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_setups", F125CarSetupData * 22),
        ("next_front_wing_value", ctypes.c_float),
    ]


class F126FinalClassificationData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("position", ctypes.c_uint8),
        ("num_laps", ctypes.c_uint8),
        ("grid_position", ctypes.c_uint8),
        ("points", ctypes.c_uint8),
        ("num_pit_stops", ctypes.c_uint8),
        ("result_status", ctypes.c_uint8),
        ("result_reason", ctypes.c_uint8),
        ("best_lap_time_in_ms", ctypes.c_uint32),
        ("total_race_time", ctypes.c_double),
        ("penalties_time", ctypes.c_uint8),
        ("num_penalties", ctypes.c_uint8),
        ("num_tyre_stints", ctypes.c_uint8),
        ("tyre_stints_actual", ctypes.c_uint8 * 8),
        ("tyre_stints_visual", ctypes.c_uint8 * 8),
        ("tyre_stints_end_laps", ctypes.c_uint8 * 8),
    ]


class F125PacketFinalClassificationData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_cars", ctypes.c_uint8),
        ("classification_data", F126FinalClassificationData * 22),
    ]


class F125PacketLapPositionsData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_laps", ctypes.c_uint8),
        ("lap_start", ctypes.c_uint8),
        ("position_for_vehicle_idx", ctypes.c_uint8 * (50 * 22)),
    ]


# --- F1 2026 Season Pack (24-car UDP format) ---

class F126CarTelemetryData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("speed", ctypes.c_uint16),
        ("throttle", ctypes.c_float),
        ("steer", ctypes.c_float),
        ("brake", ctypes.c_float),
        ("clutch", ctypes.c_uint8),
        ("gear", ctypes.c_int8),
        ("engine_rpm", ctypes.c_uint16),
        ("drs", ctypes.c_uint8),
        ("rev_lights_percent", ctypes.c_uint8),
        ("rev_lights_bit_value", ctypes.c_uint16),
        ("brakes_temperature", ctypes.c_uint16 * 4),
        ("tyres_surface_temperature", ctypes.c_uint8 * 4),
        ("tyres_inner_temperature", ctypes.c_uint8 * 4),
        ("engine_temperature", ctypes.c_uint8),
        ("tyres_pressure", ctypes.c_float * 4),
        ("surface_type", ctypes.c_uint8 * 4),
    ]


class F126PacketCarTelemetryData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_telemetry_data", F126CarTelemetryData * 24),
        ("mfd_panel_index", ctypes.c_uint8),
        ("mfd_panel_index_secondary_player", ctypes.c_uint8),
        ("suggested_gear", ctypes.c_int8),
    ]


class F126CarStatusData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("traction_control", ctypes.c_uint8),
        ("anti_lock_brakes", ctypes.c_uint8),
        ("fuel_mix", ctypes.c_uint8),
        ("front_brake_bias", ctypes.c_uint8),
        ("pit_limiter_status", ctypes.c_uint8),
        ("fuel_in_tank", ctypes.c_float),
        ("fuel_capacity", ctypes.c_float),
        ("fuel_remaining_laps", ctypes.c_float),
        ("max_rpm", ctypes.c_uint16),
        ("idle_rpm", ctypes.c_uint16),
        ("max_gears", ctypes.c_uint8),
        ("drs_allowed", ctypes.c_uint8),
        ("drs_activation_distance", ctypes.c_uint16),
        ("actual_tyre_compound", ctypes.c_uint8),
        ("visual_tyre_compound", ctypes.c_uint8),
        ("tyre_age_laps", ctypes.c_uint8),
        ("vehicle_fia_flags", ctypes.c_int8),
        ("engine_power_ice", ctypes.c_float),
        ("engine_power_mguk", ctypes.c_float),
        ("ers_store_energy", ctypes.c_float),
        ("ers_deploy_mode", ctypes.c_uint8),
        ("ers_harvested_this_lap_mguk", ctypes.c_float),
        ("ers_harvested_this_lap_mguh", ctypes.c_float),
        ("ers_harvest_limit_per_lap", ctypes.c_float),
        ("ers_deployed_this_lap", ctypes.c_float),
        ("network_paused", ctypes.c_uint8),
    ]


class F126PacketCarStatusData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_status_data", F126CarStatusData * 24),
    ]


class F126CarMotionData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("world_position_x", ctypes.c_float),
        ("world_position_y", ctypes.c_float),
        ("world_position_z", ctypes.c_float),
        ("world_velocity_x", ctypes.c_float),
        ("world_velocity_y", ctypes.c_float),
        ("world_velocity_z", ctypes.c_float),
        ("world_forward_dir_x", ctypes.c_int16),
        ("world_forward_dir_y", ctypes.c_int16),
        ("world_forward_dir_z", ctypes.c_int16),
        ("world_right_dir_x", ctypes.c_int16),
        ("world_right_dir_y", ctypes.c_int16),
        ("world_right_dir_z", ctypes.c_int16),
        ("g_force_lateral", ctypes.c_int16),
        ("g_force_longitudinal", ctypes.c_int16),
        ("g_force_vertical", ctypes.c_int16),
        ("yaw", ctypes.c_float),
        ("pitch", ctypes.c_float),
        ("roll", ctypes.c_float),
    ]


class F126PacketMotionData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_motion_data", F126CarMotionData * 24),
    ]


class F126MarshalZone(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("zone_start", ctypes.c_float),
        ("zone_flag", ctypes.c_int8),
    ]


class F126ActiveAeroZone(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("zone_start", ctypes.c_float),
        ("zone_end", ctypes.c_float),
    ]


class F126DRSZone(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("zone_start", ctypes.c_float),
        ("zone_end", ctypes.c_float),
    ]


class F126WeatherForecastSample(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("session_type", ctypes.c_uint8),
        ("time_offset", ctypes.c_uint8),
        ("weather", ctypes.c_uint8),
        ("track_temperature", ctypes.c_int8),
        ("track_temperature_change", ctypes.c_int8),
        ("air_temperature", ctypes.c_int8),
        ("air_temperature_change", ctypes.c_int8),
        ("rain_percentage", ctypes.c_uint8),
    ]


class F126PacketSessionData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("weather", ctypes.c_uint8),
        ("track_temperature", ctypes.c_int8),
        ("air_temperature", ctypes.c_int8),
        ("total_laps", ctypes.c_uint8),
        ("track_length", ctypes.c_uint16),
        ("session_type", ctypes.c_uint8),
        ("track_id", ctypes.c_int8),
        ("formula", ctypes.c_uint8),
        ("session_time_left", ctypes.c_uint16),
        ("session_duration", ctypes.c_uint16),
        ("pit_speed_limit", ctypes.c_uint8),
        ("game_paused", ctypes.c_uint8),
        ("is_spectating", ctypes.c_uint8),
        ("spectator_car_index", ctypes.c_uint8),
        ("sli_pro_native_support", ctypes.c_uint8),
        ("num_marshal_zones", ctypes.c_uint8),
        ("marshal_zones", F126MarshalZone * 21),
        ("safety_car_status", ctypes.c_uint8),
        ("network_game", ctypes.c_uint8),
        ("num_weather_forecast_samples", ctypes.c_uint8),
        ("weather_forecast_samples", F126WeatherForecastSample * 64),
        ("forecast_accuracy", ctypes.c_uint8),
        ("ai_difficulty", ctypes.c_uint8),
        ("season_link_identifier", ctypes.c_uint32),
        ("weekend_link_identifier", ctypes.c_uint32),
        ("session_link_identifier", ctypes.c_uint32),
        ("pit_stop_window_ideal_lap", ctypes.c_uint8),
        ("pit_stop_window_latest_lap", ctypes.c_uint8),
        ("pit_stop_rejoin_position", ctypes.c_uint8),
        ("steering_assist", ctypes.c_uint8),
        ("braking_assist", ctypes.c_uint8),
        ("gearbox_assist", ctypes.c_uint8),
        ("pit_assist", ctypes.c_uint8),
        ("pit_release_assist", ctypes.c_uint8),
        ("ers_assist", ctypes.c_uint8),
        ("drs_assist", ctypes.c_uint8),
        ("dynamic_racing_line", ctypes.c_uint8),
        ("dynamic_racing_line_type", ctypes.c_uint8),
        ("game_mode", ctypes.c_uint8),
        ("rule_set", ctypes.c_uint8),
        ("time_of_day", ctypes.c_uint32),
        ("session_length", ctypes.c_uint8),
        ("speed_units_lead_player", ctypes.c_uint8),
        ("temperature_units_lead_player", ctypes.c_uint8),
        ("speed_units_secondary_player", ctypes.c_uint8),
        ("temperature_units_secondary_player", ctypes.c_uint8),
        ("num_safety_car_periods", ctypes.c_uint8),
        ("num_virtual_safety_car_periods", ctypes.c_uint8),
        ("num_red_flag_periods", ctypes.c_uint8),
        ("equal_car_performance", ctypes.c_uint8),
        ("recovery_mode", ctypes.c_uint8),
        ("flashback_limit", ctypes.c_uint8),
        ("surface_type", ctypes.c_uint8),
        ("low_fuel_mode", ctypes.c_uint8),
        ("race_starts", ctypes.c_uint8),
        ("tyre_temperature", ctypes.c_uint8),
        ("pit_lane_tyre_sim", ctypes.c_uint8),
        ("car_damage", ctypes.c_uint8),
        ("car_damage_rate", ctypes.c_uint8),
        ("collisions", ctypes.c_uint8),
        ("collisions_off_for_first_lap_only", ctypes.c_uint8),
        ("mp_unsafe_pit_release", ctypes.c_uint8),
        ("mp_off_for_griefing", ctypes.c_uint8),
        ("corner_cutting_stringency", ctypes.c_uint8),
        ("parc_ferme_rules", ctypes.c_uint8),
        ("pit_stop_experience", ctypes.c_uint8),
        ("safety_car", ctypes.c_uint8),
        ("safety_car_experience", ctypes.c_uint8),
        ("formation_lap", ctypes.c_uint8),
        ("formation_lap_experience", ctypes.c_uint8),
        ("red_flags", ctypes.c_uint8),
        ("affects_licence_level_solo", ctypes.c_uint8),
        ("affects_licence_level_mp", ctypes.c_uint8),
        ("num_sessions_in_weekend", ctypes.c_uint8),
        ("weekend_structure", ctypes.c_uint8 * 12),
        ("sector2_lap_distance_start", ctypes.c_float),
        ("sector3_lap_distance_start", ctypes.c_float),
        ("active_aero_track_status", ctypes.c_uint8),
        ("num_active_aero_zones_full", ctypes.c_uint8),
        ("active_aero_zones_full", F126ActiveAeroZone * 8),
        ("num_active_aero_zones_partial", ctypes.c_uint8),
        ("active_aero_zones_partial", F126ActiveAeroZone * 8),
        ("num_drs_zones", ctypes.c_uint8),
        ("drs_zones", F126DRSZone * 4),
        ("start_reaction_time", ctypes.c_float),
        ("anti_lock_brakes_assist", ctypes.c_uint8),
        ("traction_control_assist", ctypes.c_uint8),
        ("dynamic_racing_line_hi_vis", ctypes.c_uint8),
        ("dynamic_racing_line_colour_blind", ctypes.c_uint8),
        ("recurring_rewind_prompt", ctypes.c_uint8),
    ]


class F126PacketLapData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("lap_data", F125LapData * 24),
        ("time_trial_pb_car_idx", ctypes.c_uint8),
        ("time_trial_rival_car_idx", ctypes.c_uint8),
    ]


class F126ParticipantData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("ai_controlled", ctypes.c_uint8),
        ("driver_id", ctypes.c_uint16),
        ("network_id", ctypes.c_uint16),
        ("team_id", ctypes.c_uint16),
        ("my_team", ctypes.c_uint8),
        ("race_number", ctypes.c_uint8),
        ("nationality", ctypes.c_uint8),
        ("name", ctypes.c_char * 32),
        ("your_telemetry", ctypes.c_uint8),
        ("show_online_names", ctypes.c_uint8),
        ("tech_level", ctypes.c_uint16),
        ("platform", ctypes.c_uint8),
        ("num_colours", ctypes.c_uint8),
        ("livery_colours", F125LiveryColour * 4),
    ]


class F126PacketParticipantsData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_active_cars", ctypes.c_uint8),
        ("participants", F126ParticipantData * 24),
    ]


class F126PacketFinalClassificationData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_cars", ctypes.c_uint8),
        ("classification_data", F126FinalClassificationData * 24),
    ]


class F126PacketCarSetupData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_setups", F125CarSetupData * 24),
        ("next_front_wing_value", ctypes.c_float),
    ]


class F126PacketCarDamageData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_damage_data", F125CarDamageData * 24),
    ]


class F126PacketLapPositionsData(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("num_laps", ctypes.c_uint8),
        ("lap_start", ctypes.c_uint8),
        ("position_for_vehicle_idx", ctypes.c_uint8 * (50 * 24)),
    ]


class F126CarTelemetry2Data(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("active_aero_mode", ctypes.c_uint8),
        ("active_aero_available", ctypes.c_uint8),
        ("active_aero_activation_distance", ctypes.c_uint16),
        ("overtake_available", ctypes.c_uint8),
        ("overtake_active", ctypes.c_uint8),
        ("overtake_activation_distance", ctypes.c_uint16),
        ("is_2026_regulations", ctypes.c_uint8),
        ("driving_wrong_way", ctypes.c_uint8),
    ]


class F126PacketCarTelemetry2Data(ctypes.Structure):
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("header", F125PacketHeader),
        ("car_telemetry2_data", F126CarTelemetry2Data * 24),
    ]


PACKET_ID_TO_TYPE = {
    0: F125PacketMotionData,
    1: PacketSessionData,
    2: F125PacketLapData,
    3: PacketEventData,
    4: F125PacketParticipantsData,
    5: F125PacketCarSetupData,
    6: F125PacketCarTelemetryData,
    7: F125PacketCarStatusData,
    8: F125PacketFinalClassificationData,
    10: F125PacketCarDamageData,
    11: PacketSessionHistoryData,
    15: F125PacketLapPositionsData,
}

PACKET_ID_TO_TYPE_2026 = {
    0: F126PacketMotionData,
    1: F126PacketSessionData,
    2: F126PacketLapData,
    3: PacketEventData,
    4: F126PacketParticipantsData,
    5: F126PacketCarSetupData,
    6: F126PacketCarTelemetryData,
    7: F126PacketCarStatusData,
    8: F126PacketFinalClassificationData,
    10: F126PacketCarDamageData,
    11: PacketSessionHistoryData,
    15: F126PacketLapPositionsData,
    16: F126PacketCarTelemetry2Data,
}

EXPECTED_PACKET_SIZES = {
    0: 1349,
    1: 753,
    2: 1285,
    3: 45,
    4: 1284,
    5: 1133,
    6: 1352,
    7: 1239,
    8: 1042,
    9: 954,
    10: 1041,
    11: 1460,
    12: 231,
    13: 273,
    14: 101,
    15: 1131,
}

EXPECTED_PACKET_SIZES_2026 = {
    0: 1325,
    1: 926,
    2: 1399,
    3: 45,
    4: 1470,
    5: 1233,
    6: 1448,
    7: 1445,
    8: 1134,
    9: 1062,
    10: 1133,
    11: 1460,
    12: 231,
    13: 273,
    14: 104,
    15: 1231,
    16: 269,
}


def safe_resolve(packet_bytes: bytes):
    try:
        if len(packet_bytes) < ctypes.sizeof(F125PacketHeader):
            return None
        header = F125PacketHeader.from_buffer_copy(packet_bytes[: ctypes.sizeof(F125PacketHeader)])
        pid = header.packet_id
        is_2026 = int(header.packet_format) >= 2026
        type_map = PACKET_ID_TO_TYPE_2026 if is_2026 else PACKET_ID_TO_TYPE

        cls = type_map.get(pid)
        if cls:
            struct_size = ctypes.sizeof(cls)
            if len(packet_bytes) < struct_size:
                packet_bytes = packet_bytes.ljust(struct_size, b"\x00")
            return cls.from_buffer_copy(packet_bytes[:struct_size])
    except Exception:
        pass
    return None


# --- Lookup Maps ---

TRACKS_2026 = {
    **TRACKS,
    0: "Melbourne",
    2: "Shanghai",
    3: "Sakhir (Bahrain)",
    4: "Catalunya",
    5: "Monaco",
    6: "Montreal",
    7: "Silverstone",
    9: "Hungaroring",
    10: "Spa",
    11: "Monza",
    12: "Singapore",
    13: "Suzuka",
    14: "Abu Dhabi",
    15: "Texas",
    16: "Brazil",
    17: "Austria",
    19: "Mexico",
    20: "Baku (Azerbaijan)",
    26: "Zandvoort",
    27: "Imola",
    29: "Jeddah",
    30: "Miami",
    31: "Las Vegas",
    32: "Losail",
    39: "Silverstone (Reverse)",
    40: "Austria (Reverse)",
    41: "Zandvoort (Reverse)",
    42: "Madrid",
}

# Typical green-flag total pit-stop time loss (pit lane + stationary stop minus normal lap speed)
TRACK_PIT_LOSS_SECONDS: dict[str, float] = {
    "Melbourne": 19.5,
    "Shanghai": 22.5,
    "Sakhir (Bahrain)": 23.0,
    "Catalunya": 22.0,
    "Monaco": 19.5,
    "Montreal": 18.5,
    "Silverstone": 20.5,
    "Silverstone (Reverse)": 20.5,
    "Hungaroring": 21.5,
    "Spa": 22.5,
    "Monza": 24.0,
    "Singapore": 28.5,
    "Suzuka": 22.5,
    "Abu Dhabi": 21.5,
    "Texas": 20.5,
    "Brazil": 21.0,
    "Austria": 20.0,
    "Austria (Reverse)": 20.0,
    "Mexico": 22.0,
    "Baku (Azerbaijan)": 20.5,
    "Zandvoort": 21.0,
    "Zandvoort (Reverse)": 21.0,
    "Imola": 27.5,
    "Jeddah": 20.0,
    "Miami": 21.0,
    "Las Vegas": 20.5,
    "Losail": 26.0,
    "Madrid": 21.5,
}

SAFETY_CAR_LABELS: dict[int, str] = {
    0: "Green Flag",
    1: "Safety Car",
    2: "Virtual Safety Car",
    3: "Formation Lap",
}

SESSIONS_2026 = {
    **SESSIONS,
    0: "Unknown",
    1: "Practice 1",
    2: "Practice 2",
    3: "Practice 3",
    4: "Short Practice",
    5: "Qualifying 1",
    6: "Qualifying 2",
    7: "Qualifying 3",
    8: "Short Qualifying",
    9: "One-Shot Qualifying",
    10: "Sprint Shootout 1",
    11: "Sprint Shootout 2",
    12: "Sprint Shootout 3",
    13: "Short Sprint Shootout",
    14: "One-Shot Sprint Shootout",
    15: "Race",
    16: "Race 2",
    17: "Race 3",
    18: "Time Trial",
}

GAME_MODES = {
    0: "Event Mode",
    3: "Grand Prix",
    4: "Grand Prix '23",
    5: "Time Trial",
    6: "Splitscreen",
    7: "Online Custom",
    8: "Online League",
    11: "Career Invitational",
    12: "Championship Invitational",
    13: "Championship",
    14: "Online Championship",
    15: "Online Weekly Event",
    17: "Story Mode",
    19: "Career '22",
    20: "Co-op Career '22",
    21: "Career '23",
    22: "Co-op Career '23",
    23: "Driver Career '24",
    24: "Co-op Career '24",
    25: "MyTeam Career '24",
    26: "Curated Career '24",
    27: "Driver Career '25",
    28: "Co-op Career '25",
    29: "MyTeam Career '25",
    30: "Curated Career '25",
    31: "Driver Career '26",
    32: "Co-op Career '26",
    33: "MyTeam Career '26",
    75: "Story Mode 2",
    127: "Benchmark",
}

RULE_SETS = {
    0: "Practice & Qualifying",
    1: "Race",
    2: "Time Trial",
    4: "Time Attack",
    6: "Checkpoint Challenge",
    8: "Autocross",
    9: "Drift",
    10: "Average Speed Zone",
    11: "Rival Duel",
}

PLATFORMS_MAP = {
    1: "Steam",
    3: "PS5",
    4: "Xbox",
    6: "EA App",
    255: "Unknown",
}

RESULT_STATUS_MAP = {
    0: "invalid",
    1: "inactive",
    2: "active",
    3: "finished",
    4: "dnf",
    5: "dsq",
    6: "not_classified",
    7: "retired",
}

RETIREMENT_REASON_MAP = {
    0: "invalid",
    1: "retired",
    2: "finished",
    3: "terminal_damage",
    4: "inactive",
    5: "not_enough_laps",
    6: "black_flagged",
    7: "red_flagged",
    8: "mechanical_failure",
    9: "session_skipped",
    10: "session_simulated",
}

SAFETY_CAR_TYPES = {
    0: "none",
    1: "full_sc",
    2: "vsc",
    3: "formation_lap",
}

SAFETY_CAR_EVENT_TYPES = {
    0: "deployed",
    1: "returning",
    2: "returned",
    3: "resume_race",
}

PENALTY_TYPES = {
    0: "drive_through",
    1: "stop_go",
    2: "grid_penalty",
    3: "penalty_reminder",
    4: "time_penalty",
    5: "warning",
    6: "disqualified",
    7: "removed_from_formation_lap",
    8: "parked_too_long_timer",
    9: "tyre_regulations",
    10: "this_lap_invalidated",
    11: "this_and_next_lap_invalidated",
    12: "this_lap_invalidated_without_reason",
    13: "this_and_next_lap_invalidated_without_reason",
    14: "this_and_previous_lap_invalidated",
    15: "this_and_previous_lap_invalidated_without_reason",
    16: "retired",
    17: "black_flag_timer",
}

INFRINGEMENT_TYPES = {
    0: "blocking_by_slow_driving",
    1: "blocking_by_wrong_way_driving",
    2: "reversing_off_the_start_line",
    3: "big_collision",
    4: "small_collision",
    5: "collision_failed_to_hand_back_position_single",
    6: "collision_failed_to_hand_back_position_multiple",
    7: "corner_cutting_gained_time",
    8: "corner_cutting_overtake_single",
    9: "corner_cutting_overtake_multiple",
    10: "crossed_pit_exit_lane",
    11: "ignoring_blue_flags",
    12: "ignoring_yellow_flags",
    13: "ignoring_drive_through",
    14: "too_many_drive_throughs",
    15: "drive_through_reminder_serve_within_n_laps",
    16: "drive_through_reminder_serve_this_lap",
    17: "pit_lane_speeding",
    18: "parked_for_too_long",
    19: "ignoring_tyre_regulations",
    20: "too_many_penalties",
    21: "multiple_warnings",
    22: "approaching_disqualification",
    23: "tyre_regulations_select_single",
    24: "tyre_regulations_select_multiple",
    25: "lap_invalidated_corner_cutting",
    26: "lap_invalidated_running_wide",
    27: "corner_cutting_ran_wide_gained_time_minor",
    28: "corner_cutting_ran_wide_gained_time_significant",
    29: "corner_cutting_ran_wide_gained_time_extreme",
    30: "lap_invalidated_wall_riding",
    31: "lap_invalidated_flashback_used",
    32: "lap_invalidated_reset_to_track",
    33: "blocking_the_pitlane",
    34: "jump_start",
    35: "safety_car_to_car_collision",
    36: "safety_car_illegal_overtake",
    37: "safety_car_exceeding_allowed_pace",
    38: "virtual_safety_car_exceeding_allowed_pace",
    39: "formation_lap_below_allowed_speed",
    40: "formation_lap_parking",
    41: "retired_mechanical_failure",
    42: "retired_terminally_damaged",
    43: "safety_car_falling_too_far_back",
    44: "black_flag_timer",
    45: "unserved_stop_go_penalty",
    46: "unserved_drive_through_penalty",
    47: "engine_component_change",
    48: "gearbox_change",
    49: "parc_ferme_change",
    50: "league_grid_penalty",
    51: "retry_penalty",
    52: "illegal_time_gain",
    53: "mandatory_pitstop",
    54: "attribute_assigned",
}

DRIVERS_MAP = {
    0: "Carlos Sainz", 2: "Daniel Ricciardo", 3: "Fernando Alonso", 4: "Felipe Massa",
    7: "Lewis Hamilton", 9: "Max Verstappen", 10: "Nico Hülkenberg", 11: "Kevin Magnussen",
    14: "Sergio Pérez", 15: "Valtteri Bottas", 17: "Esteban Ocon", 19: "Lance Stroll",
    20: "Arron Barnes", 21: "Martin Giles", 22: "Alex Murray", 23: "Lucas Roth",
    24: "Igor Correia", 25: "Sophie Levasseur", 26: "Jonas Schiffer", 27: "Alain Forest",
    50: "George Russell", 54: "Lando Norris", 58: "Charles Leclerc", 59: "Pierre Gasly",
    62: "Alexander Albon", 77: "Ayrton Senna", 80: "Guanyu Zhou", 90: "Michael Schumacher",
    94: "Yuki Tsunoda", 102: "Aidan Jackson", 109: "Jenson Button", 110: "David Coulthard",
    112: "Oscar Piastri", 113: "Liam Lawson", 125: "Mark Webber", 126: "Jacques Villeneuve",
    132: "Logan Sargeant", 136: "Jack Doohan", 147: "Oliver Bearman", 148: "Jak Crawford",
    149: "Isack Hadjar", 160: "Paul Aron", 161: "Gabriel Bortoleto", 162: "Franco Colapinto",
    165: "Andrea-Kimi Antonelli", 170: "Sonny Hayes", 171: "Joshua Pearce",
    186: "Luke Browning", 188: "Arvid Lindblad", 189: "Dino Beganovic",
    190: "Leonardo Fornaroli", 193: "Sebastián Montoya", 194: "Alexander Dunne",
    202: "Colton Herta", 203: "Rafael Câmara",
    255: "Network Player", 65535: "Network Player",
}

DRIVER_SURNAME_MAP = {
    "HULKENBERG": "Nico Hülkenberg", "APINTO": "Franco Colapinto", "COLAPINTO": "Franco Colapinto",
    "VERSTAPPEN": "Max Verstappen", "HAMILTON": "Lewis Hamilton", "RUSSELL": "George Russell",
    "NORRIS": "Lando Norris", "LECLERC": "Charles Leclerc", "SAINZ": "Carlos Sainz",
    "PIASTRI": "Oscar Piastri", "PEREZ": "Sergio Pérez", "ALBON": "Alexander Albon",
    "GASLY": "Pierre Gasly", "TSUNODA": "Yuki Tsunoda", "ALONSO": "Fernando Alonso",
    "STROLL": "Lance Stroll", "BOTTAS": "Valtteri Bottas", "ZHOU": "Guanyu Zhou",
    "MAGNUSSEN": "Kevin Magnussen", "OCON": "Esteban Ocon", "BEARMAN": "Oliver Bearman",
    "LAWSON": "Liam Lawson", "BORTOLETO": "Gabriel Bortoleto", "ANTONELLI": "Kimi Antonelli",
    "PROST": "Alain Prost", "SENNA": "Ayrton Senna",
}

VISUAL_TYRE_COMPOUNDS = {
    16: "Soft", 17: "Medium", 18: "Hard", 7: "Intermediate", 8: "Wet",
    9: "Dry", 10: "Wet", 11: "Super Soft", 12: "Soft", 13: "Medium",
    14: "Hard", 15: "Wet", 19: "Super Soft", 20: "Soft", 21: "Medium", 22: "Hard",
}

ACTUAL_TYRE_COMPOUNDS = {
    16: "C5", 17: "C4", 18: "C3", 19: "C2", 20: "C1", 21: "C0", 22: "C6",
    7: "Intermediate", 8: "Wet", 9: "Dry", 10: "Wet", 11: "Super Soft",
    12: "Soft", 13: "Medium", 14: "Hard", 15: "Wet",
}

TEAMS_MAP = {
    0: ("Mercedes", "MER", "#27F4D2"),
    1: ("Ferrari", "FER", "#E8002D"),
    2: ("Red Bull Racing", "RBR", "#3671C6"),
    3: ("Williams", "WIL", "#64C4FF"),
    4: ("Aston Martin", "AMR", "#229971"),
    5: ("Alpine", "ALP", "#0093CC"),
    6: ("RB", "RB", "#6692FF"),
    7: ("Haas", "HAA", "#B6BABD"),
    8: ("McLaren", "MCL", "#FF8000"),
    9: ("Sauber", "SAU", "#52E252"),
    41: ("F1 Generic", "F1G", "#CCCCCC"),
    104: ("F1 Custom Team", "CUS", "#CCCCCC"),
    129: ("Konnersport", "KON", "#E5C100"),
    142: ("APXGP '24", "APX", "#D4AF37"),
    154: ("APXGP '25", "APX", "#D4AF37"),
    155: ("Konnersport '24", "KON", "#E5C100"),
    185: ("Mercedes '24", "MER", "#27F4D2"),
    186: ("Ferrari '24", "FER", "#E8002D"),
    187: ("Red Bull Racing '24", "RBR", "#3671C6"),
    188: ("Williams '24", "WIL", "#64C4FF"),
    189: ("Aston Martin '24", "AMR", "#229971"),
    190: ("Alpine '24", "ALP", "#0093CC"),
    191: ("RB '24", "RB", "#6692FF"),
    192: ("Haas '24", "HAA", "#B6BABD"),
    193: ("McLaren '24", "MCL", "#FF8000"),
    194: ("Sauber '24", "SAU", "#52E252"),
    476: ("Mercedes '26", "MER", "#27F4D2"),
    477: ("Ferrari '26", "FER", "#E8002D"),
    478: ("Red Bull Racing '26", "RBR", "#3671C6"),
    479: ("Williams '26", "WIL", "#64C4FF"),
    480: ("Aston Martin '26", "AMR", "#229971"),
    481: ("Alpine '26", "ALP", "#0093CC"),
    482: ("RB '26", "RB", "#6692FF"),
    483: ("Haas '26", "HAA", "#B6BABD"),
    484: ("McLaren '26", "MCL", "#FF8000"),
    485: ("Audi '26", "AUD", "#F50537"),
    486: ("Cadillac '26", "CAD", "#C8A951"),
}

PACKET_NAMES = {
    0: "Motion",
    1: "Session",
    2: "Lap Data",
    3: "Event",
    4: "Participants",
    5: "Car Setups",
    6: "Car Telemetry",
    7: "Car Status",
    8: "Final Class.",
    9: "Lobby Info",
    10: "Car Damage",
    11: "Session History",
    12: "Tyre Sets",
    13: "Motion Ex",
    14: "Time Trial",
    15: "Lap Positions",
    16: "Car Telemetry 2",
}

HANDLED_PACKET_IDS = {0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 15, 16}

WEATHER_NAMES = {
    0: "Clear",
    1: "Light Cloud",
    2: "Overcast",
    3: "Light Rain",
    4: "Heavy Rain",
    5: "Storm",
}

FUEL_MIX_LABELS = {
    0: "Lean",
    1: "Standard",
    2: "Rich",
    3: "Max",
}

ERS_DEPLOY_MODE_LABELS = {
    0: "None",
    1: "Medium",
    2: "Hotlap",
    3: "Overtake",
}

MARSHAL_FLAG_LABELS = {
    -1: "unknown",
    0: "none",
    1: "green",
    2: "blue",
    3: "yellow",
}

TEMP_CHANGE_LABELS = {
    0: "up",
    1: "down",
    2: "steady",
}

FORECAST_ACCURACY_LABELS = {
    0: "Perfect",
    1: "Approximate",
}


def classify_session_category(session_type: Optional[str]) -> str:
    """Map an F1 session type label into a Pit Wall auto-switch bucket."""
    s = (session_type or "").lower()
    if "time trial" in s:
        return "time_trial"
    if "quali" in s or "shootout" in s:
        return "quali"
    if "practice" in s:
        return "practice"
    if "race" in s or "sprint" in s:
        return "race"
    return "practice"


def _interpolate_trace_time(trace: list[tuple[float, int]], dist_m: float) -> Optional[int]:
    """Linearly interpolate reference lap time (ms) at dist_m from sorted (distance_m, lap_time_ms) trace."""
    if len(trace) < 2 or dist_m < trace[0][0] or dist_m > trace[-1][0]:
        return None
    idx = bisect.bisect_right(trace, (dist_m, 10**12))
    if idx <= 0:
        return trace[0][1]
    if idx >= len(trace):
        return trace[-1][1]
    d0, t0 = trace[idx - 1]
    d1, t1 = trace[idx]
    if d1 <= d0:
        return t0
    frac = (dist_m - d0) / (d1 - d0)
    return int(round(t0 + frac * (t1 - t0)))


def _interpolate_outline_xz(
    points: list[tuple[float, float, float]], dist_m: float, track_len_m: float
) -> Optional[tuple[float, float]]:
    """Interpolate (x, z) along a sorted [(distance_m, x, z)] circuit outline with lap wraparound."""
    if len(points) < 2 or track_len_m <= 0:
        return None
    d = dist_m % track_len_m
    idx = bisect.bisect_right(points, (d, float("inf"), float("inf")))
    if idx <= 0:
        d0, x0, z0 = points[-1]
        d1, x1, z1 = points[0]
        span = (track_len_m - d0) + d1
        if span <= 0:
            return (round(x1, 1), round(z1, 1))
        frac = ((track_len_m - d0) + d) / span
        return (round(x0 + frac * (x1 - x0), 1), round(z0 + frac * (z1 - z0), 1))
    if idx >= len(points):
        d0, x0, z0 = points[-1]
        d1, x1, z1 = points[0]
        span = (track_len_m - d0) + d1
        if span <= 0:
            return (round(x0, 1), round(z0, 1))
        frac = (d - d0) / span
        return (round(x0 + frac * (x1 - x0), 1), round(z0 + frac * (z1 - z0), 1))
    d0, x0, z0 = points[idx - 1]
    d1, x1, z1 = points[idx]
    if d1 <= d0:
        return (round(x0, 1), round(z0, 1))
    frac = (d - d0) / (d1 - d0)
    return (round(x0 + frac * (x1 - x0), 1), round(z0 + frac * (z1 - z0), 1))


def _compute_weather_crossover(current_rain_pct: float, forecast: list[dict]) -> Optional[dict]:
    """Detect an upcoming dry<->wet crossover in the session weather forecast."""
    if not forecast:
        return None
    currently_wet = current_rain_pct >= 40.0
    for sample in forecast:
        offset = int(sample.get("time_offset_min", 0))
        if offset <= 0:
            continue
        rain = float(sample.get("rain_percentage", 0))
        if not currently_wet and rain >= 40.0:
            return {
                "direction": "wetting",
                "target_tyre": "Wet" if rain >= 70.0 else "Intermediate",
                "in_minutes": offset,
                "rain_percentage": round(rain, 1),
            }
        if currently_wet and rain <= 20.0:
            return {
                "direction": "drying",
                "target_tyre": "Dry",
                "in_minutes": offset,
                "rain_percentage": round(rain, 1),
            }
    return None


def compute_setup_hash(setup_dict: dict) -> str:
    canonical = json.dumps(
        {k: setup_dict[k] for k in sorted(setup_dict.keys())},
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _resolve_compounds(visual_code: int, actual_code: int) -> tuple[str, str]:
    if visual_code in VISUAL_TYRE_COMPOUNDS:
        visual = VISUAL_TYRE_COMPOUNDS[visual_code]
    elif actual_code in ACTUAL_TYRE_COMPOUNDS:
        visual = ACTUAL_TYRE_COMPOUNDS[actual_code]
    elif visual_code in ACTUAL_TYRE_COMPOUNDS:
        visual = ACTUAL_TYRE_COMPOUNDS[visual_code]
    else:
        visual = "Soft"
    actual = ACTUAL_TYRE_COMPOUNDS.get(actual_code, visual)
    return visual, actual


def normalize_ipv4(value: Optional[str], *, allow_empty: bool = False) -> Optional[str]:
    """Validate and canonicalize an IPv4 address string."""
    cleaned = (value or "").strip()
    if not cleaned:
        if allow_empty:
            return None
        raise ValueError("IP address cannot be empty.")
    try:
        return str(ipaddress.IPv4Address(cleaned))
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"Invalid IPv4 address: {cleaned!r}") from exc


def get_default_udp_host() -> str:
    raw = os.environ.get("F1_UDP_HOST", "0.0.0.0").strip()
    if not raw:
        return "0.0.0.0"
    try:
        return normalize_ipv4(raw) or "0.0.0.0"
    except ValueError:
        return "0.0.0.0"


def get_default_udp_port() -> int:
    raw = os.environ.get("F1_UDP_PORT", "20777").strip()
    try:
        port = int(raw)
    except ValueError:
        return 20777
    return port if 1 <= port <= 65535 else 20777


def get_default_allowed_sender_ip() -> Optional[str]:
    raw = os.environ.get("F1_UDP_ALLOWED_SENDER_IP", "").strip()
    if not raw:
        return None
    try:
        return normalize_ipv4(raw, allow_empty=True)
    except ValueError:
        return None


def detect_local_ip() -> Optional[str]:
    """Return the primary local LAN IPv4 address without sending network traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else None
    except OSError:
        return None
    finally:
        sock.close()


def detect_local_ipv4_candidates() -> list[str]:
    """Return deduplicated non-loopback local IPv4 addresses on this machine."""
    found: list[str] = []
    primary = detect_local_ip()
    if primary:
        found.append(primary)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)
        for info in infos:
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in found:
                found.append(ip)
    except OSError:
        pass
    return found


def format_udp_bind_error(host: str, port: int, exc: OSError) -> str:
    code = getattr(exc, "errno", None)
    if code == errno.EADDRNOTAVAIL:
        return (
            f"Cannot bind to {host}:{port} — that IP does not belong to this computer. "
            "Use 0.0.0.0 to listen on all local interfaces, and put your console/PC IP in Allowed Sender IP instead."
        )
    if code == errno.EADDRINUSE:
        return (
            f"UDP port {port} is already in use by another app (for example SimHub or another listener). "
            "Pick another port or close the other app."
        )
    if code == errno.EACCES:
        return (
            f"Permission denied binding to UDP port {port}. "
            "Use an unprivileged port between 1024 and 65535."
        )
    return f"Could not bind UDP socket on {host}:{port}: {exc}"


def test_udp_bind(host: str, port: int) -> Optional[str]:
    """Try binding an ephemeral UDP socket on (host, port); returns error message or None."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
        return None
    except OSError as exc:
        return format_udp_bind_error(host, port, exc)
    finally:
        try:
            probe.close()
        except OSError:
            pass


def _capture_basename(path: Optional[str]) -> Optional[str]:
    return os.path.basename(path) if path else None


class DirectTelemetryListener:
    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        allowed_sender_ip: Optional[str] = None,
        raw_capture_enabled: Optional[bool] = None,
        captures_dir: Optional[str] = None,
        memory_only: bool = False,
    ):
        self.host = get_default_udp_host() if host is None else host
        self.port = get_default_udp_port() if port is None else int(port)
        self.allowed_sender_ip: Optional[str] = (
            get_default_allowed_sender_ip()
            if allowed_sender_ip is None
            else normalize_ipv4(allowed_sender_ip, allow_empty=True)
        )
        self.memory_only = bool(memory_only)
        self.running = False
        self.thread = None
        self.sock = None
        self.bind_error: Optional[str] = None
        self.last_sender_ip: Optional[str] = None
        self.filtered_packets: int = 0
        self._state_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self.raw_writer = RawCaptureWriter(
            captures_dir=captures_dir,
            enabled=False if self.memory_only else raw_capture_enabled,
        )

        self._init_runtime_state()

    def _init_runtime_state(self):
        self.current_session_uid: Optional[str] = None
        self._header_session_uid: Optional[str] = None
        self.current_session_db_id: Optional[int] = None
        self.current_season_db_id: Optional[int] = None
        self.current_track_id: Optional[int] = None
        self.current_track_db_id: Optional[int] = None
        self.current_track_name: str = "Unknown Track"
        self.current_active_lap_id: Optional[int] = None
        self.current_setup_id: Optional[int] = None
        self._session_temps_saved: bool = False
        self._current_raw_capture_path: Optional[str] = None

        self.player_state = {
            "tw_rl": 0.0, "tw_rr": 0.0, "tw_fl": 0.0, "tw_fr": 0.0,
            "stemp_rl": None, "stemp_rr": None, "stemp_fl": None, "stemp_fr": None,
            "itemp_rl": None, "itemp_rr": None, "itemp_fl": None, "itemp_fr": None,
            "btemp_rl": None, "btemp_rr": None, "btemp_fl": None, "btemp_fr": None,
            "psi_rl": None, "psi_rr": None, "psi_fl": None, "psi_fr": None,
            "world_x_m": 0.0, "world_y_m": 0.0, "world_z_m": 0.0,
            "g_force_lat": None, "g_force_lon": None,
            "distance_m": 0.0, "lap_time_ms": 0, "session_time_ms": 0,
            "driver_status": None, "result_status": 2, "game_paused": False,
            "drs_active": False, "active_aero_mode": None, "overtake_active": False,
            "ers_store_pct": None, "ers_deployed_kj": None, "ers_harvested_mguk_kj": None,
            "ers_deploy_mode": None, "engine_power_mguk_kw": None, "engine_power_ice_kw": None,
            "fuel_remaining_kg": None, "fuel_remaining_laps": None, "fuel_mix": None,
            "fl_wing_dmg": None, "fr_wing_dmg": None, "rear_wing_dmg": None,
            "floor_dmg": None, "diffuser_dmg": None, "sidepod_dmg": None,
        }

        self.participant_ids: dict[int, int] = {}
        self.driver_ids: dict[int, int] = {}
        self.active_laps: dict[int, int] = {}
        self.latest_tyre_compounds: dict[int, str] = {}
        self.latest_actual_compounds: dict[int, str] = {}
        self.latest_tyre_ages: dict[int, int] = {}
        self.lap_sample_indices: dict[int, int] = {}
        self.car_state_sample_indices: dict[int, int] = {}
        self.lap_top_speeds: dict[int, float] = {}
        self.lap_frame_counts: dict[int, int] = {}
        self.lap_fuel_starts: dict[int, float] = {}
        self.completed_lap_ids: set[int] = set()

        self.frame_buffer: dict[int, dict] = {}
        self._pending_frames: list[dict] = []
        self._pending_car_states: list[dict] = []
        self._last_flush_at: float = time.monotonic()
        self._last_car_state_game_ms: dict[int, int] = {}
        self._last_lap_db_sync: float = 0.0
        self._last_lap_synced_state: dict[int, tuple] = {}
        self._last_status_signature = None
        self._last_setup_hash: Optional[str] = None
        self._last_condition_signature = None
        self._last_session_extra_sig: Optional[tuple] = None
        self._live_active_aero_zones: dict[str, list[dict]] = {"full": [], "partial": []}
        self._last_condition_game_ms: int = -999999
        self._condition_sample_idx: int = 0
        self._history_signatures: dict[int, tuple] = {}
        self._lap_positions_signature = None
        self._car_pit_state: dict[int, dict] = {}
        self._car_lap_meta: dict[int, dict] = {}
        self._live_participants: dict[int, dict] = {}
        self._live_grid: dict[int, dict] = {}
        self._live_player_car_index: Optional[int] = None
        self._recent_flashback_frames: deque[int] = deque(maxlen=16)

        # Phase 1 enriched in-memory Pit Wall state
        self._live_car_positions: dict[int, dict] = {}
        self._live_marshal_zones: list[dict] = []
        self._live_weather_forecast: list[dict] = []
        self._live_forecast_accuracy: str = "Perfect"
        self._live_session_type_code: Optional[int] = None
        self._live_car_lap_history: dict[int, dict[int, dict]] = {}  # car_idx -> {lap_num: {lap_time_ms, s1, s2, s3, valid}}
        self._live_car_last_seen_lap: dict[int, int] = {}
        self._live_gap_samples: dict[str, deque[tuple[float, int, int]]] = {
            "ahead": deque(maxlen=40),
            "behind": deque(maxlen=40),
        }
        self._live_last_gap_sample_at: float = 0.0
        self._live_player_fuel_start_by_lap: dict[int, float] = {}
        self._live_player_fuel_burns: deque[float] = deque(maxlen=8)
        self._live_current_lap_trace: list[tuple[float, int]] = []
        self._live_current_lap_trace_num: Optional[int] = None
        self._live_current_lap_had_pit: bool = False
        self._live_best_lap_trace: list[tuple[float, int]] = []
        self._live_best_lap_ms: Optional[int] = None
        self._live_last_lap_trace: list[tuple[float, int]] = []
        self._live_track_pb_trace: list[tuple[float, int]] = []
        self._live_track_pb_ms: Optional[int] = None
        self._live_track_ref_loaded_id: Optional[int] = None
        self._live_track_outline_points: list[tuple[float, float, float]] = []
        self._live_trace_ring: list[tuple[float, float, float]] = []
        self._live_best_sectors_player: dict[int, int] = {}
        self._live_best_sectors_overall: dict[int, int] = {}
        self._live_player_stints_mem: list[dict] = []

        self.frames_saved = 0
        self.car_states_saved = 0
        self.last_saved_frame_id = 0
        self.last_saved_overall_frame_id = 0
        self.packets_received = 0
        self.detected_packet_format = None
        self.packet_counts: dict[int, int] = {}
        self.packet_parsed_counts: dict[int, int] = {}
        self.packet_last_seen: dict[int, float] = {}
        self.packet_last_sizes: dict[int, int] = {}
        self.packet_timestamps: deque[float] = deque(maxlen=600)
        self.last_packet_at: Optional[float] = None
        self.parse_errors = 0
        self.last_error: Optional[str] = None
        self.db_errors = 0
        self.last_db_error: Optional[str] = None
        self._idle_finalized_session_id: Optional[int] = None

        self.live_state = {
            "session": {
                "session_db_id": None,
                "track_id": None,
                "track_db_id": None,
                "track_name": None,
                "session_type": None,
                "session_category": "practice",
                "session_uid": None,
                "weather": None,
                "track_temp_c": None,
                "air_temp_c": None,
                "total_laps": None,
                "track_length_m": None,
                "sector_1_end_m": None,
                "sector_2_end_m": None,
                "session_time_left_s": None,
                "session_duration_s": None,
            },
            "driver": {
                "name": None,
                "team": None,
                "car_index": None,
                "position": None,
            },
            "car": {
                "speed_kph": 0.0,
                "gear": 0,
                "engine_rpm": 0,
                "rev_lights_percent": 0,
                "throttle": 0.0,
                "brake": 0.0,
                "steer": 0.0,
                "drs": False,
                "drs_allowed": False,
                "drs_activation_distance_m": None,
                "active_aero_mode": None,
                "active_aero_available": False,
                "overtake_active": False,
                "overtake_available": False,
                "is_2026_regulations": False,
                "front_brake_bias": None,
                "ers_store_pct": None,
                "ers_deploy_mode": None,
                "ers_deploy_mode_label": None,
                "ers_deployed_kj": None,
                "ers_harvested_mguk_kj": None,
                "ers_harvested_mguh_kj": None,
                "ers_harvested_total_kj": None,
                "ers_harvest_limit_kj": None,
                "ers_deploy_limit_kj": None,
                "fuel_remaining_kg": None,
                "fuel_capacity_kg": None,
                "fuel_remaining_laps": None,
                "fuel_mix": None,
                "fuel_mix_label": None,
                "fuel_burn_kg_per_lap": None,
                "fuel_laps_in_tank": None,
            },
            "lap": {
                "current_lap_num": None,
                "lap_time_ms": 0,
                "last_lap_time_ms": 0,
                "sector_1_ms": 0,
                "sector_2_ms": 0,
                "current_sector": 0,
                "distance_m": 0.0,
                "is_valid": True,
                "top_speed_kph": 0.0,
                "pit_status": 0,
                "num_pit_stops": 0,
                "best_lap_ms": None,
                "best_sector_1_ms": None,
                "best_sector_2_ms": None,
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
                "compound": None,
                "actual_compound": None,
                "age_laps": 0,
                "wear": {"fl": 0.0, "fr": 0.0, "rl": 0.0, "rr": 0.0},
                "surface_temp_c": {"fl": 0, "fr": 0, "rl": 0, "rr": 0},
                "inner_temp_c": {"fl": 0, "fr": 0, "rl": 0, "rr": 0},
                "pressure_psi": {"fl": 0.0, "fr": 0.0, "rl": 0.0, "rr": 0.0},
            },
            "setup": None,
            "race": {
                "safety_car_status": 0,
                "safety_car_type": "none",
                "safety_car_label": "Green Flag",
                "safety_car_delta_s": 0.0,
                "yellow_flag_zones": 0,
                "rain_percentage": 0.0,
                "pit_speed_limit_kph": 80,
                "pit_window_ideal_lap": 0,
                "pit_window_latest_lap": 0,
                "game_pit_rejoin_position": 0,
                "player_penalties_s": 0,
                "pit_stop_should_serve_pen": False,
                "num_safety_car_periods": 0,
                "num_vsc_periods": 0,
                "num_red_flag_periods": 0,
            },
            "position_xyz": {"x": 0.0, "y": 0.0, "z": 0.0},
            "frame_id": 0,
        }

    def reset_session_caches(self):
        self.current_session_uid = None
        self._header_session_uid = None
        self.current_session_db_id = None
        self.current_season_db_id = None
        self.current_track_id = None
        self.current_track_db_id = None
        self.current_active_lap_id = None
        self.current_setup_id = None
        self._session_temps_saved = False
        self._current_raw_capture_path = None
        self.player_state["driver_status"] = None
        self.player_state["result_status"] = 2
        self.player_state["game_paused"] = False
        self.participant_ids.clear()
        self.driver_ids.clear()
        self.active_laps.clear()
        self.latest_tyre_compounds.clear()
        self.latest_actual_compounds.clear()
        self.latest_tyre_ages.clear()
        self.lap_sample_indices.clear()
        self.car_state_sample_indices.clear()
        self.lap_top_speeds.clear()
        self.lap_frame_counts.clear()
        self.lap_fuel_starts.clear()
        self.completed_lap_ids.clear()
        self.frame_buffer.clear()
        self._pending_frames.clear()
        self._pending_car_states.clear()
        self._last_car_state_game_ms.clear()
        self._last_lap_synced_state.clear()
        self._last_status_signature = None
        self._last_setup_hash = None
        self._last_condition_signature = None
        self._last_session_extra_sig = None
        self._live_active_aero_zones = {"full": [], "partial": []}
        self.player_state["engine_power_mguk_kw"] = None
        self.player_state["engine_power_ice_kw"] = None
        self.player_state["ers_deploy_mode"] = None
        self._last_condition_game_ms = -999999
        self._condition_sample_idx = 0
        self._history_signatures.clear()
        self._lap_positions_signature = None
        self._car_pit_state.clear()
        self._car_lap_meta.clear()
        self._live_participants.clear()
        self._live_grid.clear()
        self._live_player_car_index = None
        self._recent_flashback_frames.clear()
        self._live_car_positions.clear()
        self._live_marshal_zones = []
        self._live_weather_forecast = []
        self._live_forecast_accuracy = "Perfect"
        self._live_session_type_code = None
        self._live_car_lap_history.clear()
        self._live_car_last_seen_lap.clear()
        self._live_gap_samples["ahead"].clear()
        self._live_gap_samples["behind"].clear()
        self._live_last_gap_sample_at = 0.0
        self._live_player_fuel_start_by_lap.clear()
        self._live_player_fuel_burns.clear()
        self._live_current_lap_trace.clear()
        self._live_current_lap_trace_num = None
        self._live_current_lap_had_pit = False
        self._live_best_lap_trace.clear()
        self._live_best_lap_ms = None
        self._live_last_lap_trace.clear()
        self._live_track_pb_trace.clear()
        self._live_track_pb_ms = None
        self._live_track_ref_loaded_id = None
        self._live_track_outline_points = []
        self._live_trace_ring.clear()
        self._live_best_sectors_player.clear()
        self._live_best_sectors_overall.clear()
        self._live_player_stints_mem = []
        self.last_saved_frame_id = 0
        self.last_saved_overall_frame_id = 0
        with self._state_lock:
            self.live_state["race"] = {
                "safety_car_status": 0,
                "safety_car_type": "none",
                "safety_car_label": "Green Flag",
                "safety_car_delta_s": 0.0,
                "yellow_flag_zones": 0,
                "rain_percentage": 0.0,
                "pit_speed_limit_kph": 80,
                "pit_window_ideal_lap": 0,
                "pit_window_latest_lap": 0,
                "game_pit_rejoin_position": 0,
                "player_penalties_s": 0,
                "pit_stop_should_serve_pen": False,
                "num_safety_car_periods": 0,
                "num_vsc_periods": 0,
                "num_red_flag_periods": 0,
            }
            self.live_state["lap"].update({
                "best_lap_ms": None,
                "best_sector_1_ms": None,
                "best_sector_2_ms": None,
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
            })
            self.live_state["car"].update({
                "fuel_burn_kg_per_lap": None,
                "fuel_laps_in_tank": None,
            })

    def _maybe_load_track_references(self, game_track_id: int, track_db_id: Optional[int] = None) -> None:
        """Lazily load read-only track outline & all-time player PB trace from SQLite once per track."""
        if self._live_track_ref_loaded_id == game_track_id:
            return
        self._live_track_ref_loaded_id = game_track_id
        db = None
        try:
            db = self._get_db()
            track = (
                db.query(Track).filter_by(id=track_db_id).first()
                if track_db_id is not None
                else db.query(Track).filter_by(game_track_id=game_track_id).first()
            )
            if not track:
                return
            self.current_track_db_id = track.id

            # 1. Best valid player lap on this track with frames (for live PB delta + clean outline)
            pb_lap = (
                db.query(Lap)
                .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
                .join(Session, SessionParticipant.session_id == Session.id)
                .filter(
                    Session.track_id == track.id,
                    SessionParticipant.is_player == True,  # noqa: E712
                    Lap.is_valid == True,  # noqa: E712
                    Lap.lap_status == "completed",
                    Lap.lap_time_ms.isnot(None),
                    Lap.lap_time_ms > 10000,
                    Lap.frame_count >= 50,
                )
                .order_by(Lap.lap_time_ms.asc())
                .first()
            )

            outline_lap = pb_lap
            if outline_lap is None:
                outline_lap = (
                    db.query(Lap)
                    .join(SessionParticipant, Lap.session_participant_id == SessionParticipant.id)
                    .join(Session, SessionParticipant.session_id == Session.id)
                    .filter(Session.track_id == track.id, Lap.frame_count >= 50)
                    .order_by(Lap.frame_count.desc(), Lap.id.desc())
                    .first()
                )

            pb_trace: list[tuple[float, int]] = []
            pb_lap_ms: Optional[int] = None
            outline_pts: list[tuple[float, float, float]] = []

            if pb_lap is not None:
                pb_lap_ms = int(pb_lap.lap_time_ms)
                frames = (
                    db.query(
                        TelemetryFrame.distance_m,
                        TelemetryFrame.lap_time_ms,
                        TelemetryFrame.world_x_m,
                        TelemetryFrame.world_z_m,
                    )
                    .filter(TelemetryFrame.lap_id == pb_lap.id)
                    .order_by(TelemetryFrame.sample_index.asc())
                    .all()
                )
                last_d = -999.0
                for d_m, t_ms, wx, wz in frames:
                    if d_m is None or d_m < 0:
                        continue
                    df = float(d_m)
                    if df > last_d + 20.0:
                        if t_ms is not None and int(t_ms) >= 0:
                            pb_trace.append((round(df, 1), int(t_ms)))
                        if wx is not None and wz is not None and (wx != 0.0 or wz != 0.0):
                            outline_pts.append((round(df, 1), round(float(wx), 1), round(float(wz), 1)))
                        last_d = df

            if not outline_pts and outline_lap is not None and outline_lap is not pb_lap:
                frames = (
                    db.query(
                        TelemetryFrame.distance_m,
                        TelemetryFrame.world_x_m,
                        TelemetryFrame.world_z_m,
                    )
                    .filter(TelemetryFrame.lap_id == outline_lap.id)
                    .order_by(TelemetryFrame.sample_index.asc())
                    .all()
                )
                last_d = -999.0
                for d_m, wx, wz in frames:
                    if d_m is None or d_m < 0 or wx is None or wz is None:
                        continue
                    df = float(d_m)
                    if df > last_d + 20.0 and (wx != 0.0 or wz != 0.0):
                        outline_pts.append((round(df, 1), round(float(wx), 1), round(float(wz), 1)))
                        last_d = df

            outline_pts.sort(key=lambda item: item[0])
            with self._state_lock:
                self.live_state["session"]["track_db_id"] = track.id
                if pb_trace and pb_lap_ms:
                    self._live_track_pb_trace = pb_trace
                    self._live_track_pb_ms = pb_lap_ms
                    self.live_state["lap"]["track_pb_lap_ms"] = pb_lap_ms
                if outline_pts:
                    self._live_track_outline_points = outline_pts
        except Exception:
            pass
        finally:
            if db is not None:
                db.close()

    def get_live_track_trace(self) -> list[dict]:
        """Return live-traced or cached outline points as [{x, z, d}] for the active circuit."""
        with self._state_lock:
            src = self._live_track_outline_points if len(self._live_track_outline_points) >= 10 else self._live_trace_ring
            return [{"d": d, "x": x, "z": z} for d, x, z in src]

    def _record_car_lap_in_memory(
        self,
        car_idx: int,
        lap_num: int,
        lap_time_ms: int,
        s1_ms: int = 0,
        s2_ms: int = 0,
        s3_ms: int = 0,
        valid: bool = True,
        is_player: bool = False,
    ) -> None:
        """Record a completed lap in RAM for rival closing-rate & sector best calculations. Must hold _state_lock."""
        if lap_num <= 0 or lap_time_ms <= 0:
            return
        hist = self._live_car_lap_history.setdefault(car_idx, {})
        existing = hist.get(lap_num)
        hist[lap_num] = {
            "lap_num": lap_num,
            "lap_time_ms": lap_time_ms,
            "s1_ms": s1_ms if s1_ms > 0 else (existing["s1_ms"] if existing else 0),
            "s2_ms": s2_ms if s2_ms > 0 else (existing["s2_ms"] if existing else 0),
            "s3_ms": s3_ms if s3_ms > 0 else (existing["s3_ms"] if existing else 0),
            "valid": valid,
        }
        # Keep only the 12 most recent laps per car to bound RAM
        if len(hist) > 12:
            oldest = min(hist.keys())
            hist.pop(oldest, None)

        if valid:
            for s_idx, s_val in ((1, s1_ms), (2, s2_ms), (3, s3_ms)):
                if s_val > 0:
                    cur_ov = self._live_best_sectors_overall.get(s_idx)
                    if cur_ov is None or s_val < cur_ov:
                        self._live_best_sectors_overall[s_idx] = s_val
                    if is_player:
                        cur_pb = self._live_best_sectors_player.get(s_idx)
                        if cur_pb is None or s_val < cur_pb:
                            self._live_best_sectors_player[s_idx] = s_val
            if is_player:
                if self._live_best_lap_ms is None or lap_time_ms < self._live_best_lap_ms:
                    self._live_best_lap_ms = lap_time_ms
                    self.live_state["lap"]["best_lap_ms"] = lap_time_ms

    def _recent_lap_times_for_car(self, car_idx: int, limit: int = 3) -> list[int]:
        """Return up to `limit` most recent completed lap times (ms) for car_idx. Must hold _state_lock."""
        hist = self._live_car_lap_history.get(car_idx)
        if not hist:
            return []
        ordered = [hist[k]["lap_time_ms"] for k in sorted(hist.keys()) if hist[k]["lap_time_ms"] > 0]
        return ordered[-limit:]

    @staticmethod
    def _clean_pace_avg_ms(lap_times_ms: list[int]) -> Optional[float]:
        """Average recent lap times while discarding obvious pit/SC outliers (>12% slower than fastest)."""
        valid = [t for t in lap_times_ms if t > 10000]
        if not valid:
            return None
        fastest = min(valid)
        clean = [t for t in valid if t <= fastest * 1.12]
        return sum(clean) / len(clean) if clean else float(fastest)

    def _compute_battle_rival(
        self,
        row: Optional[dict],
        gap_ms: Optional[int],
        player_avg_ms: Optional[float],
        direction: str,
        ref_lap_ms: float,
    ) -> Optional[dict]:
        """Build battle & closing-rate intelligence for the car directly ahead or behind. Must hold _state_lock."""
        if row is None:
            return None
        cidx = row["car_index"]
        recent_laps = self._recent_lap_times_for_car(cidx, limit=3)
        if not recent_laps and row["last_lap_time_ms"] > 0:
            recent_laps = [row["last_lap_time_ms"]]
        rival_avg_ms = self._clean_pace_avg_ms(recent_laps)

        pace_delta_s_per_lap: Optional[float] = None
        closing_rate_s_per_lap: Optional[float] = None
        # For 'ahead': positive closing_rate means PLAYER is faster & catching them.
        # For 'behind': positive closing_rate means RIVAL is faster & catching player.
        if player_avg_ms is not None and rival_avg_ms is not None:
            pace_delta_s_per_lap = round((player_avg_ms - rival_avg_ms) / 1000.0, 2)
            raw_closing_ms = (rival_avg_ms - player_avg_ms) if direction == "ahead" else (player_avg_ms - rival_avg_ms)
            closing_rate_s_per_lap = round(raw_closing_ms / 1000.0, 2)
        else:
            # Fallback to instantaneous gap trend over rolling ~10s window for the same rival
            samples = [s for s in self._live_gap_samples[direction] if s[1] == cidx]
            if len(samples) >= 3:
                dt = samples[-1][0] - samples[0][0]
                if dt >= 4.0:
                    d_gap_ms = samples[0][2] - samples[-1][2]  # positive => gap shrinking!
                    lap_s = max(45.0, ref_lap_ms / 1000.0)
                    rate = (d_gap_ms / 1000.0) * (lap_s / dt)
                    # Clamp noisy live-trend fallback to realistic F1 delta bounds
                    closing_rate_s_per_lap = round(max(-5.0, min(5.0, rate)), 2)

        est_laps_to_drs: Optional[float] = None
        est_laps_to_catch: Optional[float] = None
        in_drs_range = gap_ms is not None and 0 < gap_ms <= 1000
        if gap_ms is not None and gap_ms > 0 and closing_rate_s_per_lap is not None and closing_rate_s_per_lap > 0.05:
            gap_s = gap_ms / 1000.0
            est_laps_to_catch = round(min(99.0, gap_s / closing_rate_s_per_lap), 1)
            if gap_s > 1.0:
                est_laps_to_drs = round(min(99.0, (gap_s - 1.0) / closing_rate_s_per_lap), 1)
            else:
                est_laps_to_drs = 0.0

        # Undercut threat: rival behind within 3.5s, or just pitted onto fresh rubber (age <= 2)
        undercut_threat = False
        if direction == "behind" and gap_ms is not None and 0 < gap_ms <= 3500:
            rival_age = row.get("age_laps")
            if row.get("pit_status", 0) > 0 or (rival_age is not None and rival_age <= 2 and row.get("num_pit_stops", 0) > 0):
                undercut_threat = True
            elif closing_rate_s_per_lap is not None and closing_rate_s_per_lap >= 0.35 and gap_ms <= 2500:
                undercut_threat = True

        return {
            "car_index": cidx,
            "position": row["position"],
            "driver_name": row["driver_name"],
            "team_name": row["team_name"],
            "team_short": row["team_short"],
            "team_color": row["team_color"],
            "compound": row["compound"],
            "age_laps": row["age_laps"],
            "pit_status": row["pit_status"],
            "num_pit_stops": row["num_pit_stops"],
            "gap_ms": gap_ms,
            "last_lap_ms": row["last_lap_time_ms"] if row["last_lap_time_ms"] > 0 else (recent_laps[-1] if recent_laps else None),
            "recent_laps_ms": recent_laps,
            "avg_pace_ms": int(round(rival_avg_ms)) if rival_avg_ms is not None else None,
            "pace_delta_s_per_lap": pace_delta_s_per_lap,
            "closing_rate_s_per_lap": closing_rate_s_per_lap,
            "est_laps_to_drs": est_laps_to_drs,
            "est_laps_to_catch": est_laps_to_catch,
            "in_drs_range": in_drs_range,
            "undercut_threat": undercut_threat,
        }

    def get_live_snapshot(self):
        now = time.time()
        with self._state_lock:
            cutoff = now - 1.0
            while self.packet_timestamps and self.packet_timestamps[0] < cutoff:
                self.packet_timestamps.popleft()
            pps = len(self.packet_timestamps)
            last_age_ms = (
                int((now - self.last_packet_at) * 1000)
                if self.last_packet_at is not None
                else None
            )
            is_receiving = last_age_ms is not None and last_age_ms < 3000

            packets_by_type = []
            for pid, name in PACKET_NAMES.items():
                received = self.packet_counts.get(pid, 0)
                parsed = self.packet_parsed_counts.get(pid, 0)
                seen_at = self.packet_last_seen.get(pid)
                active = seen_at is not None and (now - seen_at) < 5.0
                packets_by_type.append({
                    "id": pid,
                    "name": name,
                    "received": received,
                    "parsed": parsed,
                    "last_bytes": self.packet_last_sizes.get(pid),
                    "handled": pid in HANDLED_PACKET_IDS,
                    "active": active,
                })

            session_snap = dict(self.live_state["session"])
            session_snap["session_db_id"] = self.current_session_db_id
            session_snap["track_db_id"] = self.current_track_db_id or session_snap.get("track_db_id")

            # Build live race gaps, timing tower, and safety car / pit window state (100% in-memory)
            race_snap = dict(self.live_state["race"])
            player_idx = (
                self._live_player_car_index
                if self._live_player_car_index is not None
                else self.live_state["driver"].get("car_index")
            )
            grid_rows = sorted(
                (g for g in self._live_grid.values() if g["position"] > 0),
                key=lambda g: (g["position"], g["car_index"]),
            )
            standings: list[dict] = []
            player_standing_idx: Optional[int] = None
            for g in grid_rows:
                cidx = g["car_index"]
                part = self._live_participants.get(cidx)
                is_player = player_idx is not None and cidx == player_idx
                driver_name = (
                    (part["driver_name"] if part else None)
                    or (self.live_state["driver"].get("name") if is_player else None)
                    or f"Car #{cidx + 1}"
                )
                team_name = (
                    (part["team_name"] if part else None)
                    or (self.live_state["driver"].get("team") if is_player else None)
                )
                is_retired = g["result_status"] in (4, 5, 6, 7)
                if is_player:
                    player_standing_idx = len(standings)
                standings.append({
                    "car_index": cidx,
                    "position": g["position"],
                    "driver_name": driver_name,
                    "team_name": team_name,
                    "team_short": part["team_short"] if part else None,
                    "team_color": part["team_color"] if part else "#94a3b8",
                    "race_number": part["race_number"] if part else None,
                    "is_player": is_player,
                    "lap_num": g["lap_num"],
                    "gap_ahead_ms": g["gap_ahead_ms"],
                    "gap_leader_ms": g["gap_leader_ms"],
                    "pit_status": g["pit_status"],
                    "num_pit_stops": g["num_pit_stops"],
                    "last_lap_time_ms": g["last_lap_time_ms"],
                    "penalties_s": g["penalties_s"],
                    "compound": self.latest_tyre_compounds.get(cidx),
                    "age_laps": self.latest_tyre_ages.get(cidx),
                    "result_status": g["result_status"],
                    "is_retired": is_retired,
                })

            player_row = standings[player_standing_idx] if player_standing_idx is not None else None
            car_ahead = (
                standings[player_standing_idx - 1]
                if (player_standing_idx is not None and player_standing_idx > 0)
                else None
            )
            car_behind = None
            if player_standing_idx is not None and player_standing_idx + 1 < len(standings):
                nxt = standings[player_standing_idx + 1]
                if not nxt["is_retired"]:
                    car_behind = nxt

            gap_ahead_ms = (
                player_row["gap_ahead_ms"]
                if (player_row is not None and player_row["position"] > 1)
                else None
            )
            gap_leader_ms = player_row["gap_leader_ms"] if player_row is not None else None
            gap_behind_ms: Optional[int] = None
            if car_behind is not None:
                if car_behind["gap_ahead_ms"] > 0:
                    gap_behind_ms = car_behind["gap_ahead_ms"]
                elif (
                    player_row is not None
                    and car_behind["gap_leader_ms"] > player_row["gap_leader_ms"]
                ):
                    gap_behind_ms = car_behind["gap_leader_ms"] - player_row["gap_leader_ms"]
                else:
                    gap_behind_ms = 0

            def _compact_neighbor(row: Optional[dict]) -> Optional[dict]:
                if not row:
                    return None
                return {
                    "car_index": row["car_index"],
                    "position": row["position"],
                    "driver_name": row["driver_name"],
                    "team_name": row["team_name"],
                    "team_color": row["team_color"],
                    "compound": row["compound"],
                    "age_laps": row["age_laps"],
                    "pit_status": row["pit_status"],
                    "num_pit_stops": row["num_pit_stops"],
                }

            default_pit_loss_s = TRACK_PIT_LOSS_SECONDS.get(self.current_track_name, 21.5)
            race_snap.update({
                "default_pit_loss_s": default_pit_loss_s,
                "player_position": (
                    player_row["position"]
                    if player_row is not None
                    else self.live_state["driver"].get("position")
                ),
                "grid_size": len(standings),
                "active_cars": sum(1 for s in standings if not s["is_retired"]),
                "gap_ahead_ms": gap_ahead_ms,
                "gap_behind_ms": gap_behind_ms,
                "gap_leader_ms": gap_leader_ms,
                "car_ahead": _compact_neighbor(car_ahead),
                "car_behind": _compact_neighbor(car_behind),
                "standings": standings,
            })

            # --- Weather Forecast & Crossover Intelligence ---
            current_rain_pct = float(race_snap.get("rain_percentage") or 0.0)
            forecast_copy = list(self._live_weather_forecast)
            weather_snap = {
                "current": session_snap.get("weather"),
                "track_temp_c": session_snap.get("track_temp_c"),
                "air_temp_c": session_snap.get("air_temp_c"),
                "rain_percentage": round(current_rain_pct, 1),
                "forecast_accuracy": self._live_forecast_accuracy,
                "forecast": forecast_copy,
                "crossover_alert": _compute_weather_crossover(current_rain_pct, forecast_copy),
            }

            # --- Battle & Pace Intelligence ---
            player_recent = self._recent_lap_times_for_car(player_idx, limit=5) if player_idx is not None else []
            if not player_recent and self.live_state["lap"].get("last_lap_time_ms", 0) > 0:
                player_recent = [int(self.live_state["lap"]["last_lap_time_ms"])]
            player_avg_3_ms = self._clean_pace_avg_ms(player_recent[-3:])
            track_len_m = float(session_snap.get("track_length_m") or 0.0)
            ref_lap_ms = (
                player_avg_3_ms
                or float(self._live_best_lap_ms or 0)
                or float(self._live_track_pb_ms or 0)
                or (track_len_m / 58.0 * 1000.0 if track_len_m > 0 else 85000.0)
            )
            battle_snap = {
                "player_recent_laps_ms": player_recent,
                "player_avg_3_ms": int(round(player_avg_3_ms)) if player_avg_3_ms is not None else None,
                "ahead": self._compute_battle_rival(car_ahead, gap_ahead_ms, player_avg_3_ms, "ahead", ref_lap_ms),
                "behind": self._compute_battle_rival(car_behind, gap_behind_ms, player_avg_3_ms, "behind", ref_lap_ms),
            }

            # --- Live 2D Track Map (All 22/24 Cars + Pit-Exit Ghost + Marshal Zones) ---
            map_cars: list[dict] = []
            for row in standings:
                cidx = row["car_index"]
                pos_data = self._live_car_positions.get(cidx)
                grid_raw = self._live_grid.get(cidx)
                if not pos_data and not grid_raw:
                    continue
                lap_dist = float(grid_raw.get("lap_distance_m", 0.0)) if grid_raw else 0.0
                lap_prog = (
                    round((lap_dist % track_len_m) / track_len_m, 4)
                    if track_len_m > 0 and lap_dist >= 0
                    else None
                )
                map_cars.append({
                    "car_index": cidx,
                    "position": row["position"],
                    "driver_name": row["driver_name"],
                    "team_short": row["team_short"],
                    "team_color": row["team_color"],
                    "is_player": row["is_player"],
                    "pit_status": row["pit_status"],
                    "is_retired": row["is_retired"],
                    "x": pos_data["x"] if pos_data else None,
                    "z": pos_data["z"] if pos_data else None,
                    "yaw": pos_data["yaw"] if pos_data else None,
                    "lap_distance_m": round(lap_dist, 1),
                    "lap_progress": lap_prog,
                })

            pit_exit_ghost = None
            player_dist_m = float(self.live_state["lap"].get("distance_m") or 0.0)
            if track_len_m > 0 and ref_lap_ms > 10000 and (player_dist_m > 0 or map_cars):
                sc_status = int(race_snap.get("safety_car_status") or 0)
                sc_discount = 0.42 if sc_status == 1 else (0.35 if sc_status == 2 else 0.0)
                pen_add = (
                    float(race_snap.get("player_penalties_s") or 0)
                    if race_snap.get("pit_stop_should_serve_pen")
                    else 0.0
                )
                eff_pit_loss_s = round(default_pit_loss_s * (1.0 - sc_discount) + pen_add, 1)
                loss_dist_m = (eff_pit_loss_s / (ref_lap_ms / 1000.0)) * track_len_m
                ghost_dist_m = (player_dist_m - loss_dist_m) % track_len_m
                outline_src = (
                    self._live_track_outline_points
                    if len(self._live_track_outline_points) >= 10
                    else self._live_trace_ring
                )
                ghost_xz = _interpolate_outline_xz(outline_src, ghost_dist_m, track_len_m)
                pit_exit_ghost = {
                    "lap_distance_m": round(ghost_dist_m, 1),
                    "lap_progress": round(ghost_dist_m / track_len_m, 4),
                    "x": ghost_xz[0] if ghost_xz else None,
                    "z": ghost_xz[1] if ghost_xz else None,
                    "effective_pit_loss_s": eff_pit_loss_s,
                    "ref_lap_ms": int(round(ref_lap_ms)),
                }

            track_map_snap = {
                "track_id": session_snap.get("track_id"),
                "track_db_id": session_snap.get("track_db_id"),
                "track_name": session_snap.get("track_name"),
                "track_length_m": track_len_m if track_len_m > 0 else None,
                "sector_1_end_m": session_snap.get("sector_1_end_m"),
                "sector_2_end_m": session_snap.get("sector_2_end_m"),
                "marshal_zones": list(self._live_marshal_zones),
                "cars": map_cars,
                "pit_exit_ghost": pit_exit_ghost,
            }

            return {
                "source": "ps5" if is_receiving else "idle",
                "timestamp_ms": int(now * 1000),
                "session": session_snap,
                "driver": dict(self.live_state["driver"]),
                "car": dict(self.live_state["car"]),
                "lap": dict(self.live_state["lap"]),
                "tyres": {
                    "compound": self.live_state["tyres"]["compound"],
                    "actual_compound": self.live_state["tyres"]["actual_compound"],
                    "age_laps": self.live_state["tyres"]["age_laps"],
                    "wear": dict(self.live_state["tyres"]["wear"]),
                    "surface_temp_c": dict(self.live_state["tyres"]["surface_temp_c"]),
                    "inner_temp_c": dict(self.live_state["tyres"]["inner_temp_c"]),
                    "pressure_psi": dict(self.live_state["tyres"]["pressure_psi"]),
                },
                "setup": dict(self.live_state["setup"]) if self.live_state["setup"] else None,
                "race": race_snap,
                "weather": weather_snap,
                "battle": battle_snap,
                "track_map": track_map_snap,
                "position_xyz": dict(self.live_state["position_xyz"]),
                "frame_id": self.live_state["frame_id"],
                "ingestion": {
                    "listener_running": self.running,
                    "udp_host": self.host,
                    "udp_port": self.port,
                    "allowed_sender_ip": self.allowed_sender_ip,
                    "raw_capture_enabled": bool(self.raw_writer.enabled),
                    "bind_error": self.bind_error,
                    "last_sender_ip": self.last_sender_ip,
                    "filtered_packets": self.filtered_packets,
                    "packet_format": self.detected_packet_format,
                    "packets_total": self.packets_received,
                    "packets_per_sec": pps,
                    "frames_saved": self.frames_saved,
                    "car_states_saved": self.car_states_saved,
                    "frames_buffered": len(self._pending_frames),
                    "raw_capture_path": _capture_basename(self._current_raw_capture_path),
                    "parse_errors": self.parse_errors,
                    "last_error": self.last_error,
                    "db_errors": self.db_errors,
                    "last_db_error": self.last_db_error,
                    "last_packet_age_ms": last_age_ms,
                    "packets_by_type": packets_by_type,
                },
            }

    def _open_bound_socket(self, host: str, port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                # 4 MB receive buffer prevents silent UDP drops during SQLite WAL commits at 60 Hz
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            except OSError:
                pass
            sock.bind((host, port))
            sock.settimeout(0.5)
            return sock
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _start_unlocked(self) -> bool:
        if self.running and self.thread and self.thread.is_alive():
            return True
        self._stop_unlocked(quiet=True)
        try:
            sock = self._open_bound_socket(self.host, self.port)
        except OSError as exc:
            msg = format_udp_bind_error(self.host, self.port, exc)
            with self._state_lock:
                self.bind_error = msg
            self.running = False
            self.sock = None
            print(f"❌ Socket bind error on {self.host}:{self.port}: {exc}")
            return False

        self.sock = sock
        with self._state_lock:
            self.bind_error = None
        self.running = True
        self.thread = threading.Thread(target=self._listen_loop, args=(sock,), daemon=True)
        self.thread.start()
        print(f"🏎️ Direct F1 Telemetry Listener active on {self.host}:{self.port}")
        return True

    def _stop_unlocked(self, quiet: bool = False) -> None:
        was_running = self.running or (self.sock is not None) or (self.thread is not None and self.thread.is_alive())
        self.running = False
        sock = self.sock
        self.sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        thread = self.thread
        self.thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._flush_pending_batches(force=True)
        self.raw_writer.close()
        if was_running and not quiet:
            print("🛑 F1 Telemetry Listener stopped")

    def start(self) -> bool:
        with self._lifecycle_lock:
            return self._start_unlocked()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_unlocked()

    def should_accept_sender(self, sender_ip: Optional[str]) -> bool:
        """Record latest sender IP and enforce optional allowed_sender_ip filter."""
        with self._state_lock:
            if sender_ip:
                self.last_sender_ip = sender_ip
            allowed = self.allowed_sender_ip
            if allowed and sender_ip and sender_ip != allowed:
                self.filtered_packets += 1
                return False
            return True

    def reconfigure(
        self,
        *,
        host: str,
        port: int,
        allowed_sender_ip: Optional[str] = None,
        raw_capture_enabled: Optional[bool] = None,
        start_if_stopped: bool = False,
        validate_bind_when_stopped: bool = True,
    ) -> tuple[bool, Optional[str]]:
        """Update UDP settings atomically, rolling back socket state if a new bind fails."""
        norm_host = normalize_ipv4(host) or "0.0.0.0"
        norm_port = int(port)
        if not (1 <= norm_port <= 65535):
            return False, "UDP port must be between 1 and 65535."
        norm_sender = normalize_ipv4(allowed_sender_ip, allow_empty=True)

        with self._lifecycle_lock:
            prev_host = self.host
            prev_port = self.port
            prev_sender = self.allowed_sender_ip
            prev_raw = bool(self.raw_writer.enabled)
            was_running = bool(self.running and self.thread and self.thread.is_alive())
            next_raw = prev_raw if (raw_capture_enabled is None or self.memory_only) else bool(raw_capture_enabled)
            socket_changed = (norm_host != prev_host) or (norm_port != prev_port)

            if was_running and socket_changed:
                self._stop_unlocked(quiet=True)
                self.host = norm_host
                self.port = norm_port
                if not self._start_unlocked():
                    err = self.bind_error or f"Could not bind UDP socket on {norm_host}:{norm_port}."
                    self.host = prev_host
                    self.port = prev_port
                    self._start_unlocked()
                    with self._state_lock:
                        self.bind_error = None if self.running else self.bind_error
                    return False, err
            elif not was_running and start_if_stopped:
                self.host = norm_host
                self.port = norm_port
                if not self._start_unlocked():
                    err = self.bind_error or f"Could not bind UDP socket on {norm_host}:{norm_port}."
                    self.host = prev_host
                    self.port = prev_port
                    return False, err
            else:
                if not was_running and socket_changed and validate_bind_when_stopped:
                    err = test_udp_bind(norm_host, norm_port)
                    if err:
                        return False, err
                self.host = norm_host
                self.port = norm_port

            with self._state_lock:
                self.allowed_sender_ip = norm_sender
                if norm_sender != prev_sender:
                    self.filtered_packets = 0
                if not self.memory_only:
                    self.raw_writer.enabled = next_raw
                if was_running or start_if_stopped:
                    self.bind_error = None

            if not self.memory_only and not next_raw:
                self.raw_writer.close()

            return True, None

    def _get_db(self) -> DBSession:
        return SessionLocal()

    def _get_next_sample_index(self, lap_id: int) -> int:
        if lap_id not in self.lap_sample_indices:
            db = self._get_db()
            try:
                max_idx = (
                    db.query(func.max(TelemetryFrame.sample_index))
                    .filter(TelemetryFrame.lap_id == lap_id)
                    .scalar()
                )
                self.lap_sample_indices[lap_id] = (max_idx + 1) if max_idx is not None else 0
            finally:
                db.close()
        idx = self.lap_sample_indices[lap_id]
        self.lap_sample_indices[lap_id] = idx + 1
        return idx

    def _get_next_car_state_index(self, lap_id: int) -> int:
        if lap_id not in self.car_state_sample_indices:
            db = self._get_db()
            try:
                max_idx = (
                    db.query(func.max(CarStateSample.sample_index))
                    .filter(CarStateSample.lap_id == lap_id)
                    .scalar()
                )
                self.car_state_sample_indices[lap_id] = (max_idx + 1) if max_idx is not None else 0
            finally:
                db.close()
        idx = self.car_state_sample_indices[lap_id]
        self.car_state_sample_indices[lap_id] = idx + 1
        return idx

    def _flush_pending_frames(self, force: bool = False):
        self._flush_pending_batches(force=force)

    def _flush_pending_batches(self, force: bool = False):
        if self.memory_only:
            self._pending_frames.clear()
            self._pending_car_states.clear()
            return
        if not self._pending_frames and not self._pending_car_states:
            return
        now_mono = time.monotonic()
        if (
            not force
            and len(self._pending_frames) < 25
            and len(self._pending_car_states) < 10
            and (now_mono - self._last_flush_at) < 0.5
        ):
            return

        frame_batch = self._pending_frames
        state_batch = self._pending_car_states
        self._pending_frames = []
        self._pending_car_states = []
        self._last_flush_at = now_mono

        db = self._get_db()
        try:
            if frame_batch:
                db.bulk_insert_mappings(TelemetryFrame, frame_batch)
                # Update denormalized frame_count and top_speed_kph on laps in one go per lap
                counts_by_lap: dict[int, int] = {}
                max_spd_by_lap: dict[int, float] = {}
                for row in frame_batch:
                    lid = row["lap_id"]
                    counts_by_lap[lid] = counts_by_lap.get(lid, 0) + 1
                    spd = row.get("speed_kph") or 0.0
                    if spd <= 420.0 and spd > max_spd_by_lap.get(lid, 0.0):
                        max_spd_by_lap[lid] = spd
                for lid, inc in counts_by_lap.items():
                    lap_obj = db.query(Lap).filter_by(id=lid).first()
                    if lap_obj:
                        lap_obj.frame_count = (lap_obj.frame_count or 0) + inc
                        top_s = max_spd_by_lap.get(lid, 0.0)
                        if top_s > 0 and (lap_obj.top_speed_kph is None or top_s > lap_obj.top_speed_kph):
                            lap_obj.top_speed_kph = top_s
                self.frames_saved += len(frame_batch)

            if state_batch:
                db.bulk_insert_mappings(CarStateSample, state_batch)
                # Keep lap-level end wear/fuel/ERS summaries fresh
                latest_by_lap: dict[int, dict] = {}
                for row in state_batch:
                    latest_by_lap[row["lap_id"]] = row
                for lid, last_state in latest_by_lap.items():
                    lap_obj = db.query(Lap).filter_by(id=lid).first()
                    if lap_obj and lap_obj.lap_status != "completed":
                        if lap_obj.fuel_start_kg is None and last_state.get("fuel_remaining_kg") is not None:
                            lap_obj.fuel_start_kg = last_state["fuel_remaining_kg"]
                        if last_state.get("fuel_remaining_kg") is not None:
                            lap_obj.fuel_end_kg = last_state["fuel_remaining_kg"]
                        if last_state.get("ers_deployed_kj") is not None:
                            lap_obj.ers_deployed_kj = last_state["ers_deployed_kj"]
                        wears = [
                            last_state.get("tyre_wear_fl_pct"),
                            last_state.get("tyre_wear_fr_pct"),
                            last_state.get("tyre_wear_rl_pct"),
                            last_state.get("tyre_wear_rr_pct"),
                        ]
                        max_w = round(max(w or 0.0 for w in wears), 2)
                        if any(w is not None for w in wears) and (max_w > 0.0 or lap_obj.max_tyre_wear_pct is None):
                            lap_obj.tyre_wear_fl_end_pct = wears[0]
                            lap_obj.tyre_wear_fr_end_pct = wears[1]
                            lap_obj.tyre_wear_rl_end_pct = wears[2]
                            lap_obj.tyre_wear_rr_end_pct = wears[3]
                            lap_obj.max_tyre_wear_pct = max_w
                self.car_states_saved += len(state_batch)

            db.commit()
        except Exception as e:
            db.rollback()
            # Graceful recovery on sample_index collision (e.g. after server restart)
            try:
                if frame_batch:
                    re_seeded = set()
                    for row in frame_batch:
                        lid = row["lap_id"]
                        if lid not in re_seeded:
                            max_idx = (
                                db.query(func.max(TelemetryFrame.sample_index))
                                .filter(TelemetryFrame.lap_id == lid)
                                .scalar()
                            )
                            self.lap_sample_indices[lid] = (max_idx + 1) if max_idx is not None else 0
                            re_seeded.add(lid)
                        row["sample_index"] = self.lap_sample_indices[lid]
                        self.lap_sample_indices[lid] += 1
                    db.bulk_insert_mappings(TelemetryFrame, frame_batch)
                    for lid in re_seeded:
                        lap_obj = db.query(Lap).filter_by(id=lid).first()
                        if lap_obj:
                            lap_obj.frame_count = (
                                db.query(func.count(TelemetryFrame.id))
                                .filter(TelemetryFrame.lap_id == lid)
                                .scalar()
                                or 0
                            )
                if state_batch:
                    re_seeded_s = set()
                    for row in state_batch:
                        lid = row["lap_id"]
                        if lid not in re_seeded_s:
                            max_idx = (
                                db.query(func.max(CarStateSample.sample_index))
                                .filter(CarStateSample.lap_id == lid)
                                .scalar()
                            )
                            self.car_state_sample_indices[lid] = (max_idx + 1) if max_idx is not None else 0
                            re_seeded_s.add(lid)
                        row["sample_index"] = self.car_state_sample_indices[lid]
                        self.car_state_sample_indices[lid] += 1
                    db.bulk_insert_mappings(CarStateSample, state_batch)
                db.commit()
                self.frames_saved += len(frame_batch)
                self.car_states_saved += len(state_batch)
            except Exception as e2:
                db.rollback()
                self._record_db_error("Batch DB insert", e2)
                print(f"❌ Batch DB insert error: {e2} (initial: {e})")
        finally:
            db.close()

    def _record_db_error(self, context: str, exc: Exception) -> None:
        with self._state_lock:
            self.db_errors += 1
            self.last_db_error = f"{context}: {exc}"

    def finalize_session(self, session_db_id: Optional[int], status: str = "ended", close_capture: bool = True) -> None:
        """Seal raw capture trailer and mark an active session ended when idle or switching sessions."""
        if close_capture:
            self.raw_writer.close()
        if self.memory_only or not session_db_id:
            return
        db = self._get_db()
        try:
            sess = db.query(Session).filter_by(id=session_db_id).first()
            if sess and sess.capture_status == "active":
                sess.capture_status = status
                if sess.ended_at is None:
                    sess.ended_at = datetime.now(timezone.utc)
                db.commit()
        except Exception as e:
            db.rollback()
            self._record_db_error("Finalize session", e)
        finally:
            db.close()

    def finalize_stale_sessions(self) -> int:
        """Mark any sessions left in 'active' state from a prior process run as 'ended'."""
        db = self._get_db()
        try:
            stale = db.query(Session).filter_by(capture_status="active").all()
            now_utc = datetime.now(timezone.utc)
            for sess in stale:
                sess.capture_status = "ended"
                if sess.ended_at is None:
                    sess.ended_at = now_utc
            if stale:
                db.commit()
            return len(stale)
        except Exception as e:
            db.rollback()
            self._record_db_error("Finalize stale sessions", e)
            return 0
        finally:
            db.close()

    def _listen_loop(self, sock: Optional[socket.socket] = None):
        active_sock = sock or self.sock
        if active_sock is None:
            try:
                active_sock = self._open_bound_socket(self.host, self.port)
                self.sock = active_sock
            except OSError as e:
                with self._state_lock:
                    self.bind_error = format_udp_bind_error(self.host, self.port, e)
                print(f"❌ Socket bind error on {self.host}:{self.port}: {e}")
                self.running = False
                return

        while self.running:
            try:
                data, addr = active_sock.recvfrom(2048)
            except socket.timeout:
                self._flush_pending_batches(force=True)
                if (
                    self.current_session_db_id
                    and self.last_packet_at is not None
                    and (time.time() - self.last_packet_at) >= 60.0
                    and self._idle_finalized_session_id != self.current_session_db_id
                ):
                    self.finalize_session(self.current_session_db_id, status="ended", close_capture=True)
                    self._idle_finalized_session_id = self.current_session_db_id
                continue
            except Exception:
                if not self.running:
                    break
                continue

            sender_ip = addr[0] if addr else None
            if not self.should_accept_sender(sender_ip):
                continue

            self.process_raw_packet(data, now=time.time(), record_raw=True)

        self._flush_pending_batches(force=True)
        self.finalize_session(self.current_session_db_id, status="ended", close_capture=True)

    def process_raw_packet(self, data: bytes, now: Optional[float] = None, record_raw: bool = True) -> bool:
        """Process a single raw UDP datagram. Shared by live UDP socket and offline re-ingestion."""
        if len(data) < ctypes.sizeof(F125PacketHeader):
            return False

        ts = time.time() if now is None else float(now)
        try:
            raw_header = F125PacketHeader.from_buffer_copy(data[: ctypes.sizeof(F125PacketHeader)])
            raw_pid = int(raw_header.packet_id)
            raw_fmt = int(raw_header.packet_format)
            raw_uid = str(int(raw_header.session_uid))

            if record_raw and not self.memory_only and raw_uid != "0":
                cap_path = self.raw_writer.write_packet(raw_uid, data, timestamp_sec=ts)
                if cap_path:
                    self._current_raw_capture_path = cap_path
            if (
                not self.memory_only
                and self._idle_finalized_session_id is not None
                and self.current_session_db_id == self._idle_finalized_session_id
                and raw_uid == self.current_session_uid
            ):
                # Resumed same session after an idle pause
                db_resume = self._get_db()
                try:
                    s_res = db_resume.query(Session).filter_by(id=self.current_session_db_id).first()
                    if s_res and s_res.capture_status == "ended":
                        s_res.capture_status = "active"
                        s_res.ended_at = None
                        db_resume.commit()
                except Exception:
                    db_resume.rollback()
                finally:
                    db_resume.close()
                self._idle_finalized_session_id = None

            with self._state_lock:
                self.packets_received += 1
                self.detected_packet_format = raw_fmt
                self.packet_counts[raw_pid] = self.packet_counts.get(raw_pid, 0) + 1
                self.packet_last_seen[raw_pid] = ts
                self.packet_last_sizes[raw_pid] = len(data)
                self.packet_timestamps.append(ts)
                self.last_packet_at = ts

            packet = safe_resolve(data)
            if not packet:
                return False

            header = packet.header
            session_uid = str(int(header.session_uid))
            player_idx = int(header.player_car_index)
            frame_id = int(header.frame_identifier)
            overall_frame_id = int(header.overall_frame_identifier)
            session_time_ms = max(0, int(round(float(header.session_time) * 1000.0)))
            packet_id = int(header.packet_id)

            self.player_state["session_time_ms"] = session_time_ms
            if session_uid != "0":
                self._header_session_uid = session_uid

            with self._state_lock:
                self.packet_parsed_counts[packet_id] = self.packet_parsed_counts.get(packet_id, 0) + 1
                self.live_state["frame_id"] = frame_id
                self.live_state["driver"]["car_index"] = player_idx

            if packet_id == 1:
                self._handle_session_packet(packet, session_uid, session_time_ms)
            elif packet_id == 4:
                self._handle_participants_packet(packet, player_idx)
            elif packet_id == 5:
                self._handle_car_setup_packet(packet, player_idx, session_time_ms)
            elif packet_id == 2:
                self._handle_lap_packet(packet, player_idx, frame_id, session_time_ms)
            elif packet_id == 0:
                self._handle_motion_packet(packet, player_idx, frame_id)
            elif packet_id == 6:
                self._handle_telemetry_packet(packet, player_idx, frame_id)
            elif packet_id == 7:
                self._handle_status_packet(packet, player_idx, frame_id)
            elif packet_id == 10:
                self._handle_damage_packet(packet, player_idx, frame_id)
            elif packet_id == 8:
                self._handle_final_classification_packet(packet)
            elif packet_id == 3:
                self._handle_event_packet(packet, session_time_ms)
            elif packet_id == 11:
                self._handle_session_history_packet(packet)
            elif packet_id == 15:
                self._handle_lap_positions_packet(packet)
            elif packet_id == 16:
                self._handle_telemetry2_packet(packet, player_idx)

            self._check_and_commit_frame(frame_id, overall_frame_id, session_time_ms)
            return True
        except Exception as err:
            with self._state_lock:
                self.parse_errors += 1
                self.last_error = str(err)
            print(f"⚠️ Packet processing error: {err}")
            return False

    # --- Packet Handlers ---

    def _handle_session_packet(self, packet, session_uid: str, session_time_ms: int = 0):
        weather_code = int(packet.weather)
        track_temp = float(packet.track_temperature)
        air_temp = float(packet.air_temperature)
        session_type_val = int(packet.session_type)
        track_id_val = int(packet.track_id)
        total_laps = int(packet.total_laps)
        track_length = float(packet.track_length)
        formula_val = int(getattr(packet, "formula", 0))
        network_game = bool(getattr(packet, "network_game", 0))
        self.player_state["game_paused"] = bool(getattr(packet, "game_paused", 0))
        safety_car_status = int(getattr(packet, "safety_car_status", 0))
        ai_difficulty = int(getattr(packet, "ai_difficulty", 0) or 0) or None
        equal_car_perf = bool(getattr(packet, "equal_car_performance", 0))
        session_length = int(getattr(packet, "session_length", 0) or 0)
        game_mode_code = int(getattr(packet, "game_mode", 0) or 0)
        rule_set_code = int(getattr(packet, "rule_set", 0) or 0)
        season_link_id = int(getattr(packet, "season_link_identifier", 0) or 0)
        weekend_link_id = int(getattr(packet, "weekend_link_identifier", 0) or 0)
        session_link_id = int(getattr(packet, "session_link_identifier", 0) or 0)
        s2_start_m = float(getattr(packet, "sector2_lap_distance_start", 0.0) or 0.0)
        s3_start_m = float(getattr(packet, "sector3_lap_distance_start", 0.0) or 0.0)
        session_time_left = int(getattr(packet, "session_time_left", 0) or 0)
        session_duration = int(getattr(packet, "session_duration", 0) or 0)
        forecast_acc_code = int(getattr(packet, "forecast_accuracy", 0) or 0)
        pkt_fmt = int(packet.header.packet_format)
        pkt_ver = int(packet.header.packet_version)
        game_year_str = f"F1 {pkt_fmt % 100}" if pkt_fmt >= 2020 else f"F1 {int(packet.header.game_year)}"

        self.current_track_name = TRACKS_2026.get(track_id_val, f"Track #{track_id_val}")
        session_type_str = str(SESSIONS_2026.get(session_type_val, f"Session #{session_type_val}"))
        session_category = classify_session_category(session_type_str)
        weather_str = WEATHER_NAMES.get(weather_code, f"Weather {weather_code}")
        game_mode_str = GAME_MODES.get(game_mode_code, f"Mode #{game_mode_code}")
        rule_set_str = RULE_SETS.get(rule_set_code, f"Ruleset #{rule_set_code}")

        # Parse full 64-step weather forecast (prioritizing samples for the active session_type)
        rain_pct = 0.0
        forecast_samples: list[dict] = []
        num_fc = int(getattr(packet, "num_weather_forecast_samples", 0) or 0)
        if num_fc > 0 and hasattr(packet, "weather_forecast_samples"):
            fc_limit = min(num_fc, len(packet.weather_forecast_samples))
            raw_fcs = []
            for fc_i in range(fc_limit):
                s = packet.weather_forecast_samples[fc_i]
                s_type = int(getattr(s, "session_type", 0))
                w_code = int(getattr(s, "weather", 0))
                raw_fcs.append({
                    "session_type_code": s_type,
                    "time_offset_min": int(getattr(s, "time_offset", 0)),
                    "weather_code": w_code,
                    "weather": WEATHER_NAMES.get(w_code, f"Weather {w_code}"),
                    "rain_percentage": int(getattr(s, "rain_percentage", 0)),
                    "track_temp_c": int(getattr(s, "track_temperature", 0)),
                    "track_temp_change": TEMP_CHANGE_LABELS.get(int(getattr(s, "track_temperature_change", 2)), "steady"),
                    "air_temp_c": int(getattr(s, "air_temperature", 0)),
                    "air_temp_change": TEMP_CHANGE_LABELS.get(int(getattr(s, "air_temperature_change", 2)), "steady"),
                })
            matching = [r for r in raw_fcs if r["session_type_code"] == session_type_val]
            chosen = matching if matching else raw_fcs
            seen_offsets: set[int] = set()
            for r in sorted(chosen, key=lambda x: x["time_offset_min"]):
                off = r["time_offset_min"]
                if off in seen_offsets:
                    continue
                seen_offsets.add(off)
                forecast_samples.append({
                    "time_offset_min": off,
                    "weather": r["weather"],
                    "weather_code": r["weather_code"],
                    "rain_percentage": r["rain_percentage"],
                    "track_temp_c": r["track_temp_c"],
                    "track_temp_change": r["track_temp_change"],
                    "air_temp_c": r["air_temp_c"],
                    "air_temp_change": r["air_temp_change"],
                })
            if forecast_samples:
                rain_pct = float(forecast_samples[0]["rain_percentage"])

        pit_speed_limit = int(getattr(packet, "pit_speed_limit", 80) or 80)
        pit_ideal_lap = int(getattr(packet, "pit_stop_window_ideal_lap", 0) or 0)
        pit_latest_lap = int(getattr(packet, "pit_stop_window_latest_lap", 0) or 0)
        game_pit_rejoin = int(getattr(packet, "pit_stop_rejoin_position", 0) or 0)
        aero_zones_full_out: list[dict] = []
        aero_zones_partial_out: list[dict] = []
        nf_aero = int(getattr(packet, "num_active_aero_zones_full", 0) or 0)
        if nf_aero > 0 and hasattr(packet, "active_aero_zones_full"):
            for zi in range(min(nf_aero, len(packet.active_aero_zones_full))):
                z = packet.active_aero_zones_full[zi]
                sf = max(0.0, min(1.0, float(getattr(z, "zone_start", 0.0))))
                ef = max(0.0, min(1.0, float(getattr(z, "zone_end", 0.0))))
                aero_zones_full_out.append({
                    "start_frac": round(sf, 4),
                    "end_frac": round(ef, 4),
                    "start_m": round(sf * track_length, 1) if track_length > 0 else None,
                    "end_m": round(ef * track_length, 1) if track_length > 0 else None,
                })
        np_aero = int(getattr(packet, "num_active_aero_zones_partial", 0) or 0)
        if np_aero > 0 and hasattr(packet, "active_aero_zones_partial"):
            for zi in range(min(np_aero, len(packet.active_aero_zones_partial))):
                z = packet.active_aero_zones_partial[zi]
                sf = max(0.0, min(1.0, float(getattr(z, "zone_start", 0.0))))
                ef = max(0.0, min(1.0, float(getattr(z, "zone_end", 0.0))))
                aero_zones_partial_out.append({
                    "start_frac": round(sf, 4),
                    "end_frac": round(ef, 4),
                    "start_m": round(sf * track_length, 1) if track_length > 0 else None,
                    "end_m": round(ef * track_length, 1) if track_length > 0 else None,
                })
        has_aero_zones = bool(aero_zones_full_out or aero_zones_partial_out)
        aero_zones_payload = {"full": aero_zones_full_out, "partial": aero_zones_partial_out}
        num_sc_periods = int(getattr(packet, "num_safety_car_periods", 0) or 0)
        num_vsc_periods = int(getattr(packet, "num_virtual_safety_car_periods", 0) or 0)
        num_rf_periods = int(getattr(packet, "num_red_flag_periods", 0) or 0)
        yellow_zones = 0
        marshal_zones_out: list[dict] = []
        num_mz = int(getattr(packet, "num_marshal_zones", 0) or 0)
        if num_mz > 0 and hasattr(packet, "marshal_zones"):
            mz_limit = min(num_mz, len(packet.marshal_zones))
            raw_mz = []
            for mz_i in range(mz_limit):
                z_flag = int(getattr(packet.marshal_zones[mz_i], "zone_flag", 0))
                z_start = max(0.0, min(1.0, float(getattr(packet.marshal_zones[mz_i], "zone_start", 0.0))))
                if z_flag == 3:
                    yellow_zones += 1
                raw_mz.append((z_start, z_flag))
            for mz_i, (z_start, z_flag) in enumerate(raw_mz):
                z_end = raw_mz[mz_i + 1][0] if mz_i + 1 < len(raw_mz) else 1.0
                marshal_zones_out.append({
                    "start_frac": round(z_start, 4),
                    "end_frac": round(max(z_start, z_end), 4),
                    "flag_code": z_flag,
                    "flag": MARSHAL_FLAG_LABELS.get(z_flag, "none"),
                })

        with self._state_lock:
            self._live_session_type_code = session_type_val
            self._live_weather_forecast = forecast_samples
            self._live_forecast_accuracy = FORECAST_ACCURACY_LABELS.get(forecast_acc_code, "Perfect")
            self._live_marshal_zones = marshal_zones_out
            if has_aero_zones:
                self._live_active_aero_zones = aero_zones_payload
            self.live_state["session"].update({
                "track_id": track_id_val,
                "track_name": self.current_track_name,
                "session_type": session_type_str,
                "session_category": session_category,
                "session_uid": session_uid,
                "weather": weather_str,
                "track_temp_c": track_temp if track_temp > 0 else self.live_state["session"]["track_temp_c"],
                "air_temp_c": air_temp if air_temp > 0 else self.live_state["session"]["air_temp_c"],
                "total_laps": total_laps,
                "track_length_m": track_length,
                "sector_1_end_m": round(s2_start_m, 1) if s2_start_m > 0 else self.live_state["session"].get("sector_1_end_m"),
                "sector_2_end_m": round(s3_start_m, 1) if s3_start_m > 0 else self.live_state["session"].get("sector_2_end_m"),
                "session_time_left_s": session_time_left if session_duration > 0 else None,
                "session_duration_s": session_duration if session_duration > 0 else None,
                "active_aero_zones": self._live_active_aero_zones if (self._live_active_aero_zones["full"] or self._live_active_aero_zones["partial"]) else None,
            })
            self.live_state["race"].update({
                "safety_car_status": safety_car_status,
                "safety_car_type": SAFETY_CAR_TYPES.get(safety_car_status, "none"),
                "safety_car_label": SAFETY_CAR_LABELS.get(safety_car_status, "Green Flag"),
                "yellow_flag_zones": yellow_zones,
                "rain_percentage": round(rain_pct, 1),
                "pit_speed_limit_kph": pit_speed_limit,
                "pit_window_ideal_lap": pit_ideal_lap,
                "pit_window_latest_lap": pit_latest_lap,
                "game_pit_rejoin_position": game_pit_rejoin,
                "num_safety_car_periods": num_sc_periods,
                "num_vsc_periods": num_vsc_periods,
                "num_red_flag_periods": num_rf_periods,
            })

        is_new_session = (
            session_uid != self.current_session_uid
            or track_id_val != self.current_track_id
        )

        if is_new_session:
            self._flush_pending_batches(force=True)
            prev_raw_path = self._current_raw_capture_path
            prev_paused = self.player_state["game_paused"]
            # Only wipe per-session caches when switching from a *different* session UID or track
            switching_away = (
                (self.current_session_uid is not None and self.current_session_uid != session_uid)
                or (self.current_track_id is not None and self.current_track_id != track_id_val)
            )
            if switching_away:
                prev_session_db_id = self.current_session_db_id
                self.finalize_session(prev_session_db_id, status="ended", close_capture=False)
                self.reset_session_caches()
            self._idle_finalized_session_id = None
            self.current_session_uid = session_uid
            self._header_session_uid = session_uid
            self.current_track_id = track_id_val
            self._current_raw_capture_path = prev_raw_path
            self.player_state["game_paused"] = prev_paused

            if self.memory_only:
                self._maybe_load_track_references(track_id_val)
                return

            db = self._get_db()
            try:
                # 1. Resolve or create Track
                track = db.query(Track).filter_by(game_track_id=track_id_val).first()
                if not track:
                    base_slug = re.sub(r"[^a-z0-9]+", "_", self.current_track_name.lower()).strip("_")
                    slug = base_slug or f"track_{track_id_val}"
                    if db.query(Track).filter_by(slug=slug).first():
                        slug = f"{slug}_{track_id_val}"
                    track = Track(
                        game_track_id=track_id_val,
                        slug=slug,
                        name=self.current_track_name,
                        layout_name="Grand Prix",
                        length_m=track_length if track_length > 0 else None,
                        sector_1_end_m=s2_start_m if s2_start_m > 0 else None,
                        sector_2_end_m=s3_start_m if s3_start_m > 0 else None,
                    )
                    db.add(track)
                    db.flush()
                else:
                    if track_length > 0 and not track.length_m:
                        track.length_m = track_length
                    if s2_start_m > 0 and not track.sector_1_end_m:
                        track.sector_1_end_m = s2_start_m
                    if s3_start_m > 0 and not track.sector_2_end_m:
                        track.sector_2_end_m = s3_start_m

                # 2. Auto-group Season & Race Weekend (Event) via F1 UDP link IDs
                is_standalone = (session_type_val == 18 or game_mode_code == 5 or weekend_link_id == 0)
                season_obj = None
                event_obj = None

                if not is_standalone:
                    if season_link_id > 0:
                        season_obj = db.query(Season).filter_by(game_season_link_id=season_link_id).first()
                        if not season_obj:
                            gp_scoring = db.query(ScoringSystem).filter_by(is_sprint=False).first()
                            sp_scoring = db.query(ScoringSystem).filter_by(is_sprint=True).first()
                            existing_count = db.query(Season).count()
                            season_obj = Season(
                                game_season_link_id=season_link_id,
                                name=f"{game_mode_str} ({game_year_str})",
                                season_number=existing_count + 1,
                                game_year=game_year_str,
                                game_mode=game_mode_str,
                                scoring_system_id=gp_scoring.id if gp_scoring else None,
                                sprint_scoring_system_id=sp_scoring.id if sp_scoring else None,
                                status="active",
                            )
                            db.add(season_obj)
                            db.flush()

                    event_obj = db.query(Event).filter_by(game_weekend_link_id=weekend_link_id).first()
                    if not event_obj:
                        round_num = None
                        if season_obj:
                            max_round = (
                                db.query(func.max(Event.round_number))
                                .filter(Event.season_id == season_obj.id)
                                .scalar()
                            )
                            round_num = (max_round + 1) if max_round is not None else 1
                        event_obj = Event(
                            season_id=season_obj.id if season_obj else None,
                            track_id=track.id,
                            game_weekend_link_id=weekend_link_id,
                            name=f"{self.current_track_name} Weekend",
                            round_number=round_num,
                            status="active",
                        )
                        db.add(event_obj)
                        db.flush()
                    elif season_obj and event_obj.season_id is None:
                        event_obj.season_id = season_obj.id

                # 3. Resolve or create Session (never overwriting user curation fields)
                db_session = db.query(Session).filter_by(session_uid=session_uid).first()
                if not db_session:
                    db_session = Session(
                        event_id=event_obj.id if event_obj else None,
                        track_id=track.id,
                        session_uid=session_uid,
                        game_session_link_id=session_link_id or None,
                        session_type=session_type_str,
                        session_type_code=session_type_val,
                        game_mode=game_mode_str,
                        game_mode_code=game_mode_code,
                        rule_set=rule_set_str,
                        rule_set_code=rule_set_code,
                        weather_start=weather_str,
                        track_temp_start_c=track_temp if track_temp > 0 else None,
                        air_temp_start_c=air_temp if air_temp > 0 else None,
                        total_laps=total_laps if total_laps > 0 else None,
                        track_length_m=track_length if track_length > 0 else None,
                        formula_type=formula_val,
                        ai_difficulty=ai_difficulty,
                        equal_car_performance=equal_car_perf,
                        session_length=session_length,
                        network_game=network_game,
                        game_year=game_year_str,
                        packet_format=pkt_fmt,
                        packet_version=pkt_ver,
                        capture_status="active",
                        raw_capture_path=_capture_basename(self._current_raw_capture_path),
                        pit_stop_window_ideal_lap=pit_ideal_lap if pit_ideal_lap > 0 else None,
                        pit_stop_window_latest_lap=pit_latest_lap if pit_latest_lap > 0 else None,
                        active_aero_zones_json=json.dumps(aero_zones_payload) if has_aero_zones else None,
                    )
                    db.add(db_session)
                    db.flush()
                else:
                    if event_obj and db_session.event_id is None:
                        db_session.event_id = event_obj.id
                    db_session.track_id = track.id
                    db_session.session_type = session_type_str
                    db_session.session_type_code = session_type_val
                    db_session.game_mode = game_mode_str
                    db_session.game_mode_code = game_mode_code
                    db_session.rule_set = rule_set_str
                    db_session.rule_set_code = rule_set_code
                    db_session.game_year = game_year_str
                    db_session.packet_format = pkt_fmt
                    db_session.packet_version = pkt_ver
                    db_session.ai_difficulty = ai_difficulty or db_session.ai_difficulty
                    db_session.equal_car_performance = equal_car_perf
                    db_session.network_game = network_game
                    if track_temp > 0 and not db_session.track_temp_start_c:
                        db_session.track_temp_start_c = track_temp
                    if air_temp > 0 and not db_session.air_temp_start_c:
                        db_session.air_temp_start_c = air_temp
                    if total_laps > 0:
                        db_session.total_laps = total_laps
                    if track_length > 0:
                        db_session.track_length_m = track_length
                    if self._current_raw_capture_path and not db_session.raw_capture_path:
                        db_session.raw_capture_path = _capture_basename(self._current_raw_capture_path)
                    if db_session.capture_status == "ended":
                        db_session.capture_status = "active"
                        db_session.ended_at = None

                db.commit()
                self.current_session_db_id = db_session.id
                self.current_season_db_id = season_obj.id if season_obj else None
                self.current_track_db_id = track.id
                max_cond_idx = (
                    db.query(func.max(SessionCondition.sample_index))
                    .filter(SessionCondition.session_id == db_session.id)
                    .scalar()
                )
                self._condition_sample_idx = (max_cond_idx + 1) if max_cond_idx is not None else 0
                print(
                    f"🏁 Session Active: {self.current_track_name} ({session_type_str} / {game_mode_str}) "
                    f"[UID: {session_uid}]"
                )
            except Exception as e:
                print(f"❌ Session DB insert error: {e}")
                db.rollback()
            finally:
                db.close()

            self._maybe_load_track_references(track_id_val, self.current_track_db_id)

        if self.memory_only:
            return

        # Backfill starting temps if initial packet had 0s
        if self.current_session_db_id and not self._session_temps_saved and (track_temp > 0 or air_temp > 0):
            db = self._get_db()
            try:
                db_session = db.query(Session).filter_by(id=self.current_session_db_id).first()
                if db_session:
                    changed = False
                    if not db_session.track_temp_start_c and track_temp > 0:
                        db_session.track_temp_start_c = track_temp
                        changed = True
                    if not db_session.air_temp_start_c and air_temp > 0:
                        db_session.air_temp_start_c = air_temp
                        changed = True
                    if changed:
                        db.commit()
                    if db_session.track_temp_start_c and db_session.air_temp_start_c:
                        self._session_temps_saved = True
            except Exception:
                db.rollback()
            finally:
                db.close()

        # Persist non-zero pit stop window & F1 26 Active Aero zones once populated mid-session
        if self.current_session_db_id and (pit_ideal_lap > 0 or pit_latest_lap > 0 or has_aero_zones):
            aero_json_str = json.dumps(aero_zones_payload) if has_aero_zones else None
            extra_sig = (pit_ideal_lap, pit_latest_lap, aero_json_str)
            if extra_sig != self._last_session_extra_sig:
                db = self._get_db()
                try:
                    db_session = db.query(Session).filter_by(id=self.current_session_db_id).first()
                    if db_session:
                        changed = False
                        if pit_ideal_lap > 0 and db_session.pit_stop_window_ideal_lap != pit_ideal_lap:
                            db_session.pit_stop_window_ideal_lap = pit_ideal_lap
                            changed = True
                        if pit_latest_lap > 0 and db_session.pit_stop_window_latest_lap != pit_latest_lap:
                            db_session.pit_stop_window_latest_lap = pit_latest_lap
                            changed = True
                        if aero_json_str and not db_session.active_aero_zones_json:
                            db_session.active_aero_zones_json = aero_json_str
                            changed = True
                        if changed:
                            db.commit()
                    self._last_session_extra_sig = extra_sig
                except Exception:
                    db.rollback()
                finally:
                    db.close()

        # Log evolving weather/track temp/SC conditions in session_conditions (on change or >= 30s game time)
        if self.current_session_db_id:
            cond_sig = (weather_code, round(air_temp), round(track_temp), round(rain_pct), safety_car_status)
            if cond_sig != self._last_condition_signature or (session_time_ms - self._last_condition_game_ms) >= 30000:
                db = self._get_db()
                try:
                    db.add(
                        SessionCondition(
                            session_id=self.current_session_db_id,
                            sample_index=self._condition_sample_idx,
                            session_time_ms=session_time_ms,
                            weather_code=weather_code,
                            weather_name=weather_str,
                            air_temp_c=air_temp,
                            track_temp_c=track_temp,
                            rain_percentage=rain_pct,
                            safety_car_status=safety_car_status,
                        )
                    )
                    db.commit()
                    self._condition_sample_idx += 1
                    self._last_condition_signature = cond_sig
                    self._last_condition_game_ms = session_time_ms
                except Exception:
                    db.rollback()
                finally:
                    db.close()

    def _is_idle_or_paused(self, speed_kph: float = 0.0, lap_time_ms: int = 0) -> bool:
        """Skip persisting telemetry while paused, stationary in garage, or on a post-race cooldown lap."""
        if self.player_state.get("game_paused"):
            return True
        result_status = self.player_state.get("result_status")
        if result_status is not None and result_status >= 3:
            return True
        driver_status = self.player_state.get("driver_status")
        if driver_status == 0 and speed_kph < 1.0 and lap_time_ms == 0:
            return True
        return False

    def _get_active_session_id(self, db: DBSession) -> int:
        if self.current_session_db_id:
            existing = db.query(Session).filter_by(id=self.current_session_db_id).first()
            if existing:
                return existing.id

        known_uid = self.current_session_uid or self._header_session_uid
        if known_uid and known_uid != "0":
            existing = db.query(Session).filter_by(session_uid=known_uid).first()
            if existing:
                self.current_session_db_id = existing.id
                return existing.id

        fallback_uid = (known_uid if (known_uid and known_uid != "0") else f"PS5_LIVE_{int(time.time())}")
        new_sess = Session(
            session_uid=fallback_uid,
            session_type="Unknown",
            capture_status="active",
            raw_capture_path=_capture_basename(self._current_raw_capture_path),
        )
        db.add(new_sess)
        db.commit()
        db.refresh(new_sess)
        self.current_session_db_id = new_sess.id
        return new_sess.id

    def _ensure_participant(self, db: DBSession, sess_id: int, car_idx: int, is_player: bool = False) -> int:
        sp_id = self.participant_ids.get(car_idx)
        if sp_id:
            if db.query(SessionParticipant.id).filter_by(id=sp_id).first():
                return sp_id
            del self.participant_ids[car_idx]

        sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=car_idx).first()
        if not sp:
            driver = None
            if is_player:
                driver = db.query(Driver).filter_by(normalized_name="ps5 player", is_ai=False).first()
                if not driver:
                    driver = Driver(
                        display_name="PS5 Player",
                        normalized_name="ps5 player",
                        platform="PS5",
                        is_ai=False,
                    )
                    db.add(driver)
                    db.flush()
            sp = SessionParticipant(
                session_id=sess_id,
                driver_id=driver.id if driver else None,
                car_index=car_idx,
                driver_name_raw="PS5 Player" if is_player else f"Car #{car_idx + 1}",
                is_player=is_player,
                is_ai=not is_player,
            )
            db.add(sp)
            db.commit()
            db.refresh(sp)

        self.participant_ids[car_idx] = sp.id
        if sp.driver_id:
            self.driver_ids[car_idx] = sp.driver_id
        return sp.id

    def _ensure_active_lap(self, player_idx: int, frame_id: int = 0) -> Optional[int]:
        if player_idx in self.active_laps:
            lap_id = self.active_laps[player_idx]
            db = self._get_db()
            try:
                if db.query(Lap.id).filter_by(id=lap_id).first():
                    return lap_id
            finally:
                db.close()
            del self.active_laps[player_idx]

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            sp_id = self._ensure_participant(db, sess_id, player_idx, is_player=True)
            db_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=1).first()
            if not db_lap:
                db_lap = Lap(
                    session_participant_id=sp_id,
                    car_setup_id=self.current_setup_id,
                    lap_num=1,
                    lap_status="active",
                    lap_time_ms=0,
                    tyre_compound=self.latest_tyre_compounds.get(player_idx),
                    tyre_actual_compound=self.latest_actual_compounds.get(player_idx),
                    tyre_age_laps=self.latest_tyre_ages.get(player_idx, 0),
                    is_valid=True,
                    start_frame_id=frame_id,
                    started_session_time_ms=self.player_state.get("session_time_ms"),
                )
                db.add(db_lap)
                db.commit()
                db.refresh(db_lap)
            self.active_laps[player_idx] = db_lap.id
            self.current_active_lap_id = db_lap.id
            return db_lap.id
        except Exception as e:
            print(f"❌ Error in _ensure_active_lap: {e}")
            db.rollback()
            return None
        finally:
            db.close()

    def _handle_participants_packet(self, packet, player_idx: int):
        num_cars = min(int(packet.num_active_cars), len(packet.participants))
        parsed_rows: list[dict] = []

        for idx in range(num_cars):
            part = packet.participants[idx]
            is_player = idx == player_idx
            driver_id_val = int(part.driver_id)
            team_id_val = int(part.team_id)
            ai_flag = int(part.ai_controlled)
            show_online_names = bool(int(getattr(part, "show_online_names", 1)))
            telemetry_restricted = int(getattr(part, "your_telemetry", 1)) == 0
            my_team = bool(int(getattr(part, "my_team", 0)))
            platform_code = int(getattr(part, "platform", 255))
            network_id_str = str(int(part.network_id)) if int(part.network_id) not in (0, 255, 65535) else None

            if ai_flag == 1:
                is_ai = True
            elif is_player:
                is_ai = False
            elif driver_id_val in (255, 65535):
                is_ai = False
            else:
                is_ai = True

            name_bytes = bytes(part.name)
            raw_name = name_bytes.split(b"\x00")[0].decode("utf-8", errors="ignore").strip()
            cleaned_name = re.sub(r"[^\w\s\-\.\']", "", raw_name).strip()

            upper_name = cleaned_name.upper()
            is_official_id = driver_id_val not in (255, 65535) and driver_id_val in DRIVERS_MAP
            if upper_name in DRIVER_SURNAME_MAP:
                name_str = DRIVER_SURNAME_MAP[upper_name]
            elif is_official_id and (is_ai or not cleaned_name):
                name_str = DRIVERS_MAP[driver_id_val]
            elif cleaned_name and len(cleaned_name) >= 2 and not cleaned_name.lower().startswith(("car", "driver")):
                name_str = cleaned_name.title() if cleaned_name.isupper() else cleaned_name
            elif is_player:
                name_str = cleaned_name if cleaned_name else "PS5 Player"
            elif not is_ai:
                name_str = cleaned_name if cleaned_name else f"Player #{idx + 1}"
            else:
                name_str = f"AI Driver #{idx + 1}"

            platform_str = PLATFORMS_MAP.get(platform_code)
            if not platform_str or platform_str == "Unknown":
                platform_str = "PS5" if is_player else ("AI" if is_ai else None)

            team_name, short_name, color_hex = TEAMS_MAP.get(
                team_id_val, (f"Team #{team_id_val}", "CUS", "#CCCCCC")
            )
            race_number = int(part.race_number)

            parsed_rows.append({
                "idx": idx,
                "is_player": is_player,
                "is_ai": is_ai,
                "driver_id_val": driver_id_val,
                "team_id_val": team_id_val,
                "show_online_names": show_online_names,
                "telemetry_restricted": telemetry_restricted,
                "my_team": my_team,
                "platform_str": platform_str,
                "network_id_str": network_id_str,
                "raw_name": raw_name,
                "name_str": name_str,
                "team_name": team_name,
                "short_name": short_name,
                "color_hex": color_hex,
                "race_number": race_number,
            })

            with self._state_lock:
                self._live_participants[idx] = {
                    "driver_name": name_str,
                    "team_name": team_name,
                    "team_short": short_name,
                    "team_color": color_hex,
                    "race_number": race_number,
                    "is_ai": is_ai,
                    "is_player": is_player,
                }
                if is_player:
                    self._live_player_car_index = idx
                    self.live_state["driver"]["name"] = name_str
                    self.live_state["driver"]["team"] = team_name
                    self.live_state["driver"]["car_index"] = idx

        if self.memory_only:
            return

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)

            for r in parsed_rows:
                idx = r["idx"]
                is_player = r["is_player"]
                is_ai = r["is_ai"]
                driver_id_val = r["driver_id_val"]
                team_id_val = r["team_id_val"]
                show_online_names = r["show_online_names"]
                telemetry_restricted = r["telemetry_restricted"]
                my_team = r["my_team"]
                platform_str = r["platform_str"]
                network_id_str = r["network_id_str"]
                raw_name = r["raw_name"]
                name_str = r["name_str"]
                team_name = r["team_name"]
                short_name = r["short_name"]
                color_hex = r["color_hex"]
                race_number = r["race_number"]

                team = db.query(Team).filter_by(game_team_id=team_id_val).first()
                if not team:
                    team = Team(
                        game_team_id=team_id_val,
                        name=team_name,
                        short_name=short_name,
                        color_hex=color_hex,
                    )
                    db.add(team)
                    db.flush()

                # Driver identity resolution with anonymous-online protection
                is_anon_online = (not is_player and not is_ai and not show_online_names)
                driver = None
                if not is_anon_online:
                    norm_name = name_str.lower()
                    official_gid = driver_id_val if (is_ai and driver_id_val not in (255, 65535)) else None
                    if official_gid is not None:
                        driver = db.query(Driver).filter_by(game_driver_id=official_gid).first()
                    if not driver:
                        driver = (
                            db.query(Driver)
                            .filter_by(normalized_name=norm_name, is_anonymous_online=False)
                            .first()
                        )
                        if driver and official_gid is not None and driver.game_driver_id is None:
                            driver.game_driver_id = official_gid
                    if not driver:
                        driver = Driver(
                            game_driver_id=official_gid,
                            display_name=name_str,
                            normalized_name=norm_name,
                            platform=platform_str,
                            is_ai=is_ai,
                            is_anonymous_online=False,
                        )
                        db.add(driver)
                        db.flush()

                sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=idx).first()
                if not sp:
                    sp = SessionParticipant(
                        session_id=sess_id,
                        driver_id=driver.id if driver else None,
                        car_index=idx,
                        team_id=team.id,
                        team_name_raw=team_name,
                        driver_name_raw=raw_name or name_str,
                        driver_id_raw=driver_id_val,
                        race_number=race_number,
                        is_player=is_player,
                        is_ai=is_ai,
                        my_team=my_team,
                        platform=platform_str,
                        network_id=network_id_str,
                        show_online_names=show_online_names,
                        telemetry_restricted=telemetry_restricted,
                    )
                    db.add(sp)
                    db.flush()
                else:
                    sp.driver_id = driver.id if driver else sp.driver_id
                    sp.team_id = team.id
                    sp.team_name_raw = team_name
                    sp.driver_name_raw = raw_name or name_str
                    sp.driver_id_raw = driver_id_val
                    sp.race_number = race_number
                    sp.is_player = is_player
                    sp.is_ai = is_ai
                    sp.my_team = my_team
                    sp.platform = platform_str
                    sp.network_id = network_id_str
                    sp.show_online_names = show_online_names
                    sp.telemetry_restricted = telemetry_restricted

                # Auto-register SeasonEntry if session belongs to a Season
                if self.current_season_db_id and driver is not None:
                    entry = (
                        db.query(SeasonEntry)
                        .filter_by(season_id=self.current_season_db_id, driver_id=driver.id)
                        .first()
                    )
                    if not entry:
                        db.add(
                            SeasonEntry(
                                season_id=self.current_season_db_id,
                                driver_id=driver.id,
                                team_id=team.id,
                                car_number=race_number,
                                entry_status="active",
                            )
                        )
                    else:
                        entry.team_id = team.id
                        entry.car_number = race_number

                self.participant_ids[idx] = sp.id
                if driver is not None:
                    self.driver_ids[idx] = driver.id

            db.commit()
        except Exception as e:
            print(f"❌ Participant DB insert error: {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_car_setup_packet(self, packet, player_idx: int, session_time_ms: int):
        if player_idx >= len(packet.car_setups):
            return
        s = packet.car_setups[player_idx]
        fw = int(s.front_wing)
        rw = int(s.rear_wing)
        on_diff = int(s.on_throttle)
        off_diff = int(s.off_throttle)
        f_camber = round(float(s.front_camber), 2)
        r_camber = round(float(s.rear_camber), 2)
        f_toe = round(float(s.front_toe), 2)
        r_toe = round(float(s.rear_toe), 2)
        f_susp = int(s.front_suspension)
        r_susp = int(s.rear_suspension)
        f_arb = int(s.front_anti_roll_bar)
        r_arb = int(s.rear_anti_roll_bar)
        f_rh = int(s.front_suspension_height)
        r_rh = int(s.rear_suspension_height)
        brk_press = int(s.brake_pressure)
        brk_bias = int(s.brake_bias)
        eng_brk = int(s.engine_braking)
        rl_psi = round(float(s.rear_left_tyre_pressure), 2)
        rr_psi = round(float(s.rear_right_tyre_pressure), 2)
        fl_psi = round(float(s.front_left_tyre_pressure), 2)
        fr_psi = round(float(s.front_right_tyre_pressure), 2)
        ballast = int(s.ballast)
        fuel_load = round(float(s.fuel_load), 2)

        if fw == 0 and rw == 0 and brk_press == 0 and fl_psi == 0.0:
            return

        setup_dict = {
            "front_wing": fw,
            "rear_wing": rw,
            "on_throttle_diff": on_diff,
            "off_throttle_diff": off_diff,
            "front_camber": f_camber,
            "rear_camber": r_camber,
            "front_toe": f_toe,
            "rear_toe": r_toe,
            "front_suspension": f_susp,
            "rear_suspension": r_susp,
            "front_anti_roll_bar": f_arb,
            "rear_anti_roll_bar": r_arb,
            "front_ride_height": f_rh,
            "rear_ride_height": r_rh,
            "brake_pressure": brk_press,
            "front_brake_bias": brk_bias,
            "engine_braking": eng_brk,
            "front_left_tyre_pressure": fl_psi,
            "front_right_tyre_pressure": fr_psi,
            "rear_left_tyre_pressure": rl_psi,
            "rear_right_tyre_pressure": rr_psi,
            "ballast": ballast,
            "fuel_load": fuel_load,
        }

        with self._state_lock:
            self.live_state["setup"] = setup_dict

        if self.memory_only:
            return

        s_hash = compute_setup_hash(setup_dict)
        if s_hash == self._last_setup_hash and self.current_setup_id is not None:
            return

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            sp_id = self._ensure_participant(db, sess_id, player_idx, is_player=True)

            latest_db = (
                db.query(CarSetup)
                .filter_by(session_participant_id=sp_id)
                .order_by(CarSetup.id.desc())
                .first()
            )
            if latest_db and latest_db.setup_hash == s_hash:
                self._last_setup_hash = s_hash
                self.current_setup_id = latest_db.id
                return

            db_setup = CarSetup(
                session_participant_id=sp_id,
                captured_session_time_ms=session_time_ms,
                setup_hash=s_hash,
                **setup_dict,
            )
            db.add(db_setup)
            db.flush()
            self._last_setup_hash = s_hash
            self.current_setup_id = db_setup.id

            # Link active player lap if it doesn't have a setup yet
            active_lap_id = self.active_laps.get(player_idx)
            if active_lap_id:
                active_lap = db.query(Lap).filter_by(id=active_lap_id).first()
                if active_lap and active_lap.car_setup_id is None:
                    active_lap.car_setup_id = db_setup.id

            db.commit()
            print(
                f"🔧 Captured Car Setup | Wings {fw}/{rw} | Diff {on_diff}/{off_diff}% | "
                f"EngBrk {eng_brk}% | Bias {brk_bias}% | Fuel {fuel_load}kg"
            )
        except Exception as e:
            print(f"❌ Car Setup DB insert error: {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_lap_packet(self, packet, player_idx: int, frame_id: int, session_time_ms: int = 0):
        num_slots = len(packet.lap_data)
        if player_idx >= num_slots:
            return

        # 1. Track pit stops, positions & gaps for ALL active cars
        pit_updates: list[dict] = []
        grid_snapshot: dict[int, dict] = {}
        for idx in range(num_slots):
            ld = packet.lap_data[idx]
            car_lap_num = int(ld.current_lap_num)
            if car_lap_num == 0 and int(ld.car_position) == 0:
                continue
            car_pos = int(ld.car_position)
            pit_status = int(ld.pit_status)  # 0=none, 1=pitting, 2=in pit area
            pit_lane_ms = int(ld.pit_lane_time_in_lane_in_ms)
            pit_stop_ms = int(ld.pit_stop_timer_in_ms)
            gap_ahead_ms = int(ld.delta_to_car_in_front_ms_part + ld.delta_to_car_in_front_minutes_part * 60000)
            gap_leader_ms = int(ld.delta_to_race_leader_ms_part + ld.delta_to_race_leader_minutes_part * 60000)

            self._car_lap_meta[idx] = {
                "lap_num": car_lap_num,
                "position": car_pos,
                "gap_ahead_ms": gap_ahead_ms,
                "gap_leader_ms": gap_leader_ms,
            }
            grid_snapshot[idx] = {
                "car_index": idx,
                "position": car_pos,
                "lap_num": car_lap_num,
                "lap_distance_m": round(float(ld.lap_distance), 1),
                "gap_ahead_ms": gap_ahead_ms,
                "gap_leader_ms": gap_leader_ms,
                "pit_status": pit_status,
                "num_pit_stops": int(ld.num_pit_stops),
                "last_lap_time_ms": int(ld.last_lap_time_in_ms),
                "penalties_s": int(ld.penalties),
                "result_status": int(ld.result_status),
            }

            pstate = self._car_pit_state.get(idx)
            if pstate is None:
                pstate = {
                    "in_pit": pit_status > 0,
                    "entry_lap": car_lap_num if pit_status > 0 else None,
                    "entry_ms": session_time_ms if pit_status > 0 else None,
                    "max_lane_ms": pit_lane_ms,
                    "max_stop_ms": pit_stop_ms,
                }
                self._car_pit_state[idx] = pstate
            else:
                if pit_status > 0 and not pstate["in_pit"]:
                    pstate["in_pit"] = True
                    pstate["entry_lap"] = max(1, car_lap_num)
                    pstate["entry_ms"] = session_time_ms
                    pstate["max_lane_ms"] = pit_lane_ms
                    pstate["max_stop_ms"] = pit_stop_ms
                elif pit_status > 0 and pstate["in_pit"]:
                    if pit_lane_ms > pstate["max_lane_ms"]:
                        pstate["max_lane_ms"] = pit_lane_ms
                    if pit_stop_ms > pstate["max_stop_ms"]:
                        pstate["max_stop_ms"] = pit_stop_ms
                elif pit_status == 0 and pstate["in_pit"]:
                    pstate["in_pit"] = False
                    if pstate["entry_lap"] and (pstate["max_lane_ms"] > 0 or pstate["max_stop_ms"] > 0 or session_time_ms > (pstate["entry_ms"] or 0)):
                        pit_updates.append({
                            "car_idx": idx,
                            "in_lap": pstate["entry_lap"],
                            "out_lap": max(1, car_lap_num),
                            "entry_ms": pstate["entry_ms"],
                            "exit_ms": session_time_ms,
                            "lane_ms": pstate["max_lane_ms"] or (
                                (session_time_ms - pstate["entry_ms"]) if pstate["entry_ms"] is not None else None
                            ),
                            "stop_ms": pstate["max_stop_ms"] or None,
                        })
                    pstate["entry_lap"] = None
                    pstate["entry_ms"] = None
                    pstate["max_lane_ms"] = 0
                    pstate["max_stop_ms"] = 0

        if pit_updates and self.current_session_db_id and not self.memory_only:
            db = self._get_db()
            try:
                sess_id = self._get_active_session_id(db)
                for pu in pit_updates:
                    sp_id = self.participant_ids.get(pu["car_idx"])
                    if not sp_id:
                        sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=pu["car_idx"]).first()
                        if sp:
                            sp_id = sp.id
                            self.participant_ids[pu["car_idx"]] = sp_id
                    if not sp_id:
                        continue

                    ps = db.query(PitStop).filter_by(session_participant_id=sp_id, lap_num=pu["in_lap"]).first()
                    if not ps:
                        ps = PitStop(session_participant_id=sp_id, lap_num=pu["in_lap"])
                        db.add(ps)
                    ps.pit_entry_session_time_ms = pu["entry_ms"]
                    ps.pit_exit_session_time_ms = pu["exit_ms"]
                    ps.stationary_time_ms = pu["stop_ms"]
                    ps.total_pit_lane_time_ms = pu["lane_ms"]

                    in_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=pu["in_lap"]).first()
                    if in_lap:
                        in_lap.is_pit_in_lap = True
                    out_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=pu["out_lap"]).first()
                    if out_lap:
                        out_lap.is_pit_out_lap = True
                db.commit()
            except Exception as e:
                print(f"❌ PitStop DB error: {e}")
                db.rollback()
            finally:
                db.close()

        # 2. Detailed player lap tracking
        lap_info = packet.lap_data[player_idx]
        curr_lap_ms = int(lap_info.current_lap_time_in_ms)
        last_lap_ms = int(lap_info.last_lap_time_in_ms)
        s1_total = int(lap_info.sector1_time_ms_part + lap_info.sector1_time_minutes_part * 60000)
        s2_total = int(lap_info.sector2_time_ms_part + lap_info.sector2_time_minutes_part * 60000)
        lap_dist = float(lap_info.lap_distance)
        lap_num = max(1, int(lap_info.current_lap_num))
        is_invalid = bool(lap_info.current_lap_invalid)
        car_pos = int(lap_info.car_position)
        sector_idx = int(lap_info.sector) + 1
        gap_ahead_ms = int(lap_info.delta_to_car_in_front_ms_part + lap_info.delta_to_car_in_front_minutes_part * 60000)
        gap_leader_ms = int(lap_info.delta_to_race_leader_ms_part + lap_info.delta_to_race_leader_minutes_part * 60000)
        pit_status = int(lap_info.pit_status)
        driver_status = int(lap_info.driver_status)
        result_status = int(lap_info.result_status)
        sc_delta_s = round(float(lap_info.safety_car_delta), 2)
        player_penalties_s = int(lap_info.penalties)
        should_serve_pen = bool(lap_info.pit_stop_should_serve_pen)
        self.player_state["driver_status"] = driver_status
        self.player_state["result_status"] = result_status

        lap_changed = False
        now_mono = time.monotonic()
        with self._state_lock:
            self._live_player_car_index = player_idx
            self._live_grid = grid_snapshot

            # Track completed laps across ALL cars in memory for rival closing-rate calculations
            for c_idx, g_row in grid_snapshot.items():
                c_lap = g_row["lap_num"]
                prev_c_lap = self._live_car_last_seen_lap.get(c_idx)
                if prev_c_lap is not None and c_lap > prev_c_lap and g_row["last_lap_time_ms"] > 0:
                    self._record_car_lap_in_memory(
                        c_idx,
                        prev_c_lap,
                        g_row["last_lap_time_ms"],
                        valid=True,
                        is_player=(c_idx == player_idx),
                    )
                if c_lap > 0:
                    self._live_car_last_seen_lap[c_idx] = c_lap

            prev_lap_num = self.live_state["lap"]["current_lap_num"]
            prev_s1_ms = int(self.live_state["lap"].get("sector_1_ms") or 0)
            prev_s2_ms = int(self.live_state["lap"].get("sector_2_ms") or 0)
            prev_valid = bool(self.live_state["lap"].get("is_valid", True))
            if prev_lap_num is not None and lap_num != prev_lap_num:
                self.live_state["lap"]["top_speed_kph"] = 0.0
                lap_changed = True
                if last_lap_ms > 0 and lap_num > prev_lap_num:
                    s3_prev = (
                        last_lap_ms - (prev_s1_ms + prev_s2_ms)
                        if (prev_s1_ms > 0 and prev_s2_ms > 0 and last_lap_ms > prev_s1_ms + prev_s2_ms)
                        else 0
                    )
                    self._record_car_lap_in_memory(
                        player_idx,
                        prev_lap_num,
                        last_lap_ms,
                        s1_ms=prev_s1_ms,
                        s2_ms=prev_s2_ms,
                        s3_ms=s3_prev,
                        valid=prev_valid,
                        is_player=True,
                    )
                    # Promote finished distance-time trace for live PB / last-lap delta
                    if len(self._live_current_lap_trace) >= 15 and not self._live_current_lap_had_pit:
                        finished_trace = list(self._live_current_lap_trace)
                        self._live_last_lap_trace = finished_trace
                        if prev_valid and (
                            self._live_best_lap_ms is None
                            or last_lap_ms <= self._live_best_lap_ms
                            or not self._live_best_lap_trace
                        ):
                            self._live_best_lap_trace = finished_trace
                            self._live_best_lap_ms = last_lap_ms
                            self.live_state["lap"]["best_lap_ms"] = last_lap_ms

                # Live fuel burn calculation (kg / lap) across consecutive player laps
                cur_fuel_kg = self.live_state["car"].get("fuel_remaining_kg")
                if cur_fuel_kg is not None and cur_fuel_kg > 0:
                    prev_start_fuel = self._live_player_fuel_start_by_lap.get(prev_lap_num)
                    if prev_start_fuel is not None and lap_num == prev_lap_num + 1:
                        burned = prev_start_fuel - float(cur_fuel_kg)
                        if 0.15 <= burned <= 5.0:
                            self._live_player_fuel_burns.append(burned)
                            avg_burn = round(sum(self._live_player_fuel_burns) / len(self._live_player_fuel_burns), 2)
                            self.live_state["car"]["fuel_burn_kg_per_lap"] = avg_burn
                            self.live_state["car"]["fuel_laps_in_tank"] = round(float(cur_fuel_kg) / avg_burn, 2)
                    self._live_player_fuel_start_by_lap[lap_num] = float(cur_fuel_kg)

                self._live_current_lap_trace = []
                self._live_current_lap_trace_num = lap_num
                self._live_current_lap_had_pit = pit_status > 0
            else:
                if self._live_current_lap_trace_num is None:
                    self._live_current_lap_trace_num = lap_num
                if pit_status > 0:
                    self._live_current_lap_had_pit = True
                cur_fuel_kg = self.live_state["car"].get("fuel_remaining_kg")
                if cur_fuel_kg is not None and cur_fuel_kg > 0 and lap_num not in self._live_player_fuel_start_by_lap:
                    self._live_player_fuel_start_by_lap[lap_num] = float(cur_fuel_kg)

            # Record live distance-time point every ~25m on flying laps
            if lap_dist >= 0.0 and curr_lap_ms > 0 and pit_status == 0:
                if not self._live_current_lap_trace or lap_dist >= self._live_current_lap_trace[-1][0] + 25.0:
                    self._live_current_lap_trace.append((round(lap_dist, 1), curr_lap_ms))

            # Sector color statuses (purple = overall best, green = personal best, yellow = slower)
            s1_status: Optional[str] = None
            if s1_total > 0:
                ov1 = self._live_best_sectors_overall.get(1)
                pb1 = self._live_best_sectors_player.get(1)
                if not is_invalid:
                    if ov1 is None or s1_total <= ov1:
                        self._live_best_sectors_overall[1] = s1_total
                        s1_status = "purple"
                    elif pb1 is None or s1_total <= pb1:
                        s1_status = "green"
                    else:
                        s1_status = "yellow"
                    if pb1 is None or s1_total < pb1:
                        self._live_best_sectors_player[1] = s1_total
                else:
                    s1_status = "yellow"

            s2_status: Optional[str] = None
            if s2_total > 0:
                ov2 = self._live_best_sectors_overall.get(2)
                pb2 = self._live_best_sectors_player.get(2)
                if not is_invalid:
                    if ov2 is None or s2_total <= ov2:
                        self._live_best_sectors_overall[2] = s2_total
                        s2_status = "purple"
                    elif pb2 is None or s2_total <= pb2:
                        s2_status = "green"
                    else:
                        s2_status = "yellow"
                    if pb2 is None or s2_total < pb2:
                        self._live_best_sectors_player[2] = s2_total
                else:
                    s2_status = "yellow"

            # Distance-interpolated live deltas vs Session Best, Last Lap, and All-Time Track PB
            delta_session_best_ms: Optional[int] = None
            delta_last_lap_ms: Optional[int] = None
            delta_track_pb_ms: Optional[int] = None
            if lap_dist > 50.0 and curr_lap_ms > 0 and pit_status == 0:
                ref_sb = _interpolate_trace_time(self._live_best_lap_trace, lap_dist)
                if ref_sb is not None:
                    delta_session_best_ms = curr_lap_ms - ref_sb
                ref_ll = _interpolate_trace_time(self._live_last_lap_trace, lap_dist)
                if ref_ll is not None:
                    delta_last_lap_ms = curr_lap_ms - ref_ll
                ref_pb = _interpolate_trace_time(self._live_track_pb_trace, lap_dist)
                if ref_pb is not None:
                    delta_track_pb_ms = curr_lap_ms - ref_pb

            # Sample live gap to immediate rivals (~1 Hz) for fallback closing-rate math
            if (now_mono - self._live_last_gap_sample_at) >= 1.0 and car_pos > 0:
                self._live_last_gap_sample_at = now_mono
                ordered = sorted((g for g in grid_snapshot.values() if g["position"] > 0), key=lambda g: g["position"])
                p_list_idx = next((i for i, g in enumerate(ordered) if g["car_index"] == player_idx), None)
                if p_list_idx is not None:
                    if p_list_idx > 0 and gap_ahead_ms > 0:
                        ahead_cidx = ordered[p_list_idx - 1]["car_index"]
                        self._live_gap_samples["ahead"].append((now_mono, ahead_cidx, gap_ahead_ms))
                    if p_list_idx + 1 < len(ordered):
                        behind_g = ordered[p_list_idx + 1]
                        b_gap = behind_g["gap_ahead_ms"]
                        if b_gap <= 0 and behind_g["gap_leader_ms"] > gap_leader_ms:
                            b_gap = behind_g["gap_leader_ms"] - gap_leader_ms
                        if b_gap > 0:
                            self._live_gap_samples["behind"].append((now_mono, behind_g["car_index"], b_gap))

            self.live_state["driver"]["car_index"] = player_idx
            self.live_state["driver"]["position"] = car_pos
            self.live_state["lap"].update({
                "current_lap_num": lap_num,
                "lap_time_ms": curr_lap_ms,
                "last_lap_time_ms": last_lap_ms,
                "sector_1_ms": s1_total,
                "sector_2_ms": s2_total,
                "current_sector": sector_idx,
                "distance_m": round(lap_dist, 1),
                "is_valid": not is_invalid,
                "pit_status": pit_status,
                "num_pit_stops": int(lap_info.num_pit_stops),
                "best_lap_ms": self._live_best_lap_ms,
                "best_sector_1_ms": self._live_best_sectors_player.get(1),
                "best_sector_2_ms": self._live_best_sectors_player.get(2),
                "best_sector_3_ms": self._live_best_sectors_player.get(3),
                "overall_best_s1_ms": self._live_best_sectors_overall.get(1),
                "overall_best_s2_ms": self._live_best_sectors_overall.get(2),
                "overall_best_s3_ms": self._live_best_sectors_overall.get(3),
                "sector_1_status": s1_status,
                "sector_2_status": s2_status,
                "delta_session_best_ms": delta_session_best_ms,
                "delta_last_lap_ms": delta_last_lap_ms,
                "delta_track_pb_ms": delta_track_pb_ms,
                "track_pb_lap_ms": self._live_track_pb_ms,
            })
            self.live_state["race"].update({
                "safety_car_delta_s": sc_delta_s,
                "player_penalties_s": player_penalties_s,
                "pit_stop_should_serve_pen": should_serve_pen,
            })

        if self.memory_only:
            self.player_state["lap_time_ms"] = curr_lap_ms
            self.player_state["distance_m"] = lap_dist
            return

        if lap_changed:
            self._flush_pending_batches(force=True)
        active_lap_id = self.active_laps.get(player_idx)
        # Do not create a placeholder Lap #1 while sitting stationary in the garage or paused
        if active_lap_id is None and self._is_idle_or_paused(
            speed_kph=float(self.live_state["car"].get("speed_kph") or 0.0),
            lap_time_ms=curr_lap_ms,
        ):
            self.player_state["lap_time_ms"] = curr_lap_ms
            self.player_state["distance_m"] = lap_dist
            return

        prev_synced = self._last_lap_synced_state.get(active_lap_id)
        needs_db_sync = (
            active_lap_id is None
            or lap_changed
            or prev_synced != (lap_num, s1_total > 0, s2_total > 0, is_invalid)
            or (now_mono - self._last_lap_db_sync) >= 0.5
        )

        if needs_db_sync:
            db = self._get_db()
            try:
                sess_id = self._get_active_session_id(db)
                sp_id = self._ensure_participant(db, sess_id, player_idx, is_player=True)

                db_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=lap_num).first()
                if not db_lap:
                    db_lap = Lap(
                        session_participant_id=sp_id,
                        car_setup_id=self.current_setup_id,
                        lap_num=lap_num,
                        lap_status="active",
                        lap_time_ms=curr_lap_ms,
                        sector_1_ms=s1_total if s1_total > 0 else None,
                        sector_2_ms=s2_total if s2_total > 0 else None,
                        tyre_compound=self.latest_tyre_compounds.get(player_idx),
                        tyre_actual_compound=self.latest_actual_compounds.get(player_idx),
                        tyre_age_laps=self.latest_tyre_ages.get(player_idx, 0),
                        is_valid=not is_invalid,
                        start_position=car_pos if car_pos > 0 else None,
                        end_position=car_pos if car_pos > 0 else None,
                        gap_to_leader_ms=gap_leader_ms,
                        gap_to_ahead_ms=gap_ahead_ms,
                        is_pit_in_lap=(pit_status > 0),
                        started_session_time_ms=session_time_ms,
                        start_frame_id=frame_id,
                        fuel_start_kg=self.player_state.get("fuel_remaining_kg"),
                    )
                    db.add(db_lap)
                    db.flush()
                    print(f"⏱️ Lap #{lap_num} started for player (participant ID {sp_id})")
                elif db_lap.lap_status != "completed":
                    db_lap.lap_time_ms = curr_lap_ms
                    if s1_total > 0:
                        db_lap.sector_1_ms = s1_total
                    if s2_total > 0:
                        db_lap.sector_2_ms = s2_total
                    if is_invalid:
                        db_lap.is_valid = False
                    if car_pos > 0:
                        if db_lap.start_position is None:
                            db_lap.start_position = car_pos
                        db_lap.end_position = car_pos
                    db_lap.gap_to_leader_ms = gap_leader_ms
                    db_lap.gap_to_ahead_ms = gap_ahead_ms
                    if pit_status > 0:
                        db_lap.is_pit_in_lap = True
                    if self.current_setup_id and db_lap.car_setup_id is None:
                        db_lap.car_setup_id = self.current_setup_id
                else:
                    self.completed_lap_ids.add(db_lap.id)

                # Finalize previous lap on crossing finish line
                if last_lap_ms > 0 and lap_num > 1:
                    prev_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=lap_num - 1).first()
                    if prev_lap and prev_lap.lap_status != "completed":
                        prev_lap.lap_time_ms = last_lap_ms
                        prev_lap.lap_status = "completed"
                        prev_lap.end_frame_id = frame_id
                        prev_lap.ended_session_time_ms = session_time_ms
                        if prev_lap.sector_1_ms and prev_lap.sector_2_ms and not prev_lap.sector_3_ms:
                            s3_ms = last_lap_ms - (prev_lap.sector_1_ms + prev_lap.sector_2_ms)
                            if s3_ms > 0:
                                prev_lap.sector_3_ms = s3_ms
                        if self.player_state.get("fuel_remaining_kg") is not None:
                            prev_lap.fuel_end_kg = self.player_state["fuel_remaining_kg"]
                        if self.player_state.get("ers_deployed_kj") is not None:
                            prev_lap.ers_deployed_kj = self.player_state["ers_deployed_kj"]
                        prev_lap.tyre_wear_fl_end_pct = round(self.player_state["tw_fl"], 2)
                        prev_lap.tyre_wear_fr_end_pct = round(self.player_state["tw_fr"], 2)
                        prev_lap.tyre_wear_rl_end_pct = round(self.player_state["tw_rl"], 2)
                        prev_lap.tyre_wear_rr_end_pct = round(self.player_state["tw_rr"], 2)
                        prev_lap.max_tyre_wear_pct = round(
                            max(
                                self.player_state["tw_fl"],
                                self.player_state["tw_fr"],
                                self.player_state["tw_rl"],
                                self.player_state["tw_rr"],
                            ),
                            2,
                        )
                        self.completed_lap_ids.add(prev_lap.id)
                        print(f"🏁 Lap #{lap_num - 1} completed! Time: {last_lap_ms}ms")

                db.commit()
                active_lap_id = db_lap.id
                self.active_laps[player_idx] = active_lap_id
                self.current_active_lap_id = active_lap_id
                self._last_lap_db_sync = now_mono
                self._last_lap_synced_state[active_lap_id] = (lap_num, s1_total > 0, s2_total > 0, is_invalid)
            except Exception as e:
                print(f"❌ Lap DB insert error: {e}")
                db.rollback()
            finally:
                db.close()

        self.player_state["lap_time_ms"] = curr_lap_ms
        self.player_state["distance_m"] = lap_dist

        if frame_id not in self.frame_buffer:
            self.frame_buffer[frame_id] = {}
        self.frame_buffer[frame_id].update({
            "lap_id": active_lap_id,
            "lap_time_ms": curr_lap_ms,
            "distance_m": lap_dist,
        })

    def _handle_motion_packet(self, packet, player_idx: int, frame_id: int):
        num_slots = len(packet.car_motion_data)
        if player_idx >= num_slots:
            return
        cm = packet.car_motion_data[player_idx]
        x = float(cm.world_position_x)
        y = float(cm.world_position_y)
        z = float(cm.world_position_z)
        is_2026 = int(packet.header.packet_format) >= 2026
        g_lat = round(float(cm.g_force_lateral) / 1000.0, 3) if is_2026 else round(float(cm.g_force_lateral), 3)
        g_lon = round(float(cm.g_force_longitudinal) / 1000.0, 3) if is_2026 else round(float(cm.g_force_longitudinal), 3)

        # Capture 2D world coordinates for ALL active cars for the Live 2D Track Map
        car_positions: dict[int, dict] = {}
        for idx in range(num_slots):
            c_m = packet.car_motion_data[idx]
            cx = float(c_m.world_position_x)
            cz = float(c_m.world_position_z)
            if cx == 0.0 and cz == 0.0:
                continue
            car_positions[idx] = {
                "x": round(cx, 1),
                "z": round(cz, 1),
                "yaw": round(float(c_m.yaw), 2),
            }

        self.player_state["world_x_m"] = x
        self.player_state["world_y_m"] = y
        self.player_state["world_z_m"] = z
        self.player_state["g_force_lat"] = g_lat
        self.player_state["g_force_lon"] = g_lon

        with self._state_lock:
            self.live_state["position_xyz"] = {"x": round(x, 2), "y": round(y, 2), "z": round(z, 2)}
            self._live_car_positions = car_positions
            # Collect live circuit outline ring when no historical SQLite outline exists yet
            if len(self._live_track_outline_points) < 10 and (x != 0.0 or z != 0.0):
                p_dist = float(self.live_state["lap"].get("distance_m") or 0.0)
                if p_dist >= 0.0 and len(self._live_trace_ring) < 600:
                    if not self._live_trace_ring or p_dist > self._live_trace_ring[-1][0] + 20.0:
                        self._live_trace_ring.append((round(p_dist, 1), round(x, 1), round(z, 1)))

        if self.memory_only:
            return

        if frame_id not in self.frame_buffer:
            self.frame_buffer[frame_id] = {}
        self.frame_buffer[frame_id].update({
            "world_x_m": x,
            "world_y_m": y,
            "world_z_m": z,
            "g_force_lat": g_lat,
            "g_force_lon": g_lon,
        })

    def _handle_telemetry_packet(self, packet, player_idx: int, frame_id: int):
        if player_idx >= len(packet.car_telemetry_data):
            return
        ct = packet.car_telemetry_data[player_idx]
        speed = max(0.0, round(float(ct.speed), 1))
        throttle = max(0.0, min(1.0, float(ct.throttle)))
        brake = max(0.0, min(1.0, float(ct.brake)))
        steer = max(-1.0, min(1.0, float(ct.steer)))
        gear = max(-1, min(8, int(ct.gear)))
        engine_rpm = int(ct.engine_rpm)
        rev_lights_pct = int(ct.rev_lights_percent)
        drs_active = bool(ct.drs)

        # F1 wheel order: [0=RL, 1=RR, 2=FL, 3=FR]
        stemp = [int(t) for t in ct.tyres_surface_temperature]
        itemp = [int(t) for t in ct.tyres_inner_temperature]
        btemp = [int(t) for t in ct.brakes_temperature]
        psi = [round(float(p), 2) for p in ct.tyres_pressure]

        self.player_state["drs_active"] = drs_active
        self.player_state["stemp_rl"], self.player_state["stemp_rr"], self.player_state["stemp_fl"], self.player_state["stemp_fr"] = stemp
        self.player_state["itemp_rl"], self.player_state["itemp_rr"], self.player_state["itemp_fl"], self.player_state["itemp_fr"] = itemp
        self.player_state["btemp_rl"], self.player_state["btemp_rr"], self.player_state["btemp_fl"], self.player_state["btemp_fr"] = btemp
        self.player_state["psi_rl"], self.player_state["psi_rr"], self.player_state["psi_fl"], self.player_state["psi_fr"] = psi

        with self._state_lock:
            self.live_state["car"].update({
                "speed_kph": speed,
                "gear": gear,
                "engine_rpm": engine_rpm,
                "rev_lights_percent": rev_lights_pct,
                "throttle": round(throttle, 3),
                "brake": round(brake, 3),
                "steer": round(steer, 3),
                "drs": drs_active,
            })
            if speed > (self.live_state["lap"]["top_speed_kph"] or 0.0):
                self.live_state["lap"]["top_speed_kph"] = speed
            self.live_state["tyres"]["surface_temp_c"] = {
                "rl": stemp[0], "rr": stemp[1], "fl": stemp[2], "fr": stemp[3]
            }
            self.live_state["tyres"]["inner_temp_c"] = {
                "rl": itemp[0], "rr": itemp[1], "fl": itemp[2], "fr": itemp[3]
            }
            self.live_state["tyres"]["pressure_psi"] = {
                "rl": psi[0], "rr": psi[1], "fl": psi[2], "fr": psi[3]
            }

        if self.memory_only:
            return

        if self._is_idle_or_paused(speed_kph=speed, lap_time_ms=self.player_state["lap_time_ms"]):
            return

        lap_id = self.active_laps.get(player_idx) or self.current_active_lap_id
        if not lap_id:
            lap_id = self._ensure_active_lap(player_idx, frame_id)

        if frame_id not in self.frame_buffer:
            self.frame_buffer[frame_id] = {}
        self.frame_buffer[frame_id].update({
            "lap_id": lap_id,
            "speed_kph": speed,
            "engine_rpm": engine_rpm,
            "gear": gear,
            "throttle": throttle,
            "brake": brake,
            "steer": steer,
            "drs_active": drs_active,
        })

    def _handle_telemetry2_packet(self, packet, player_idx: int):
        if player_idx >= len(packet.car_telemetry2_data):
            return
        t2 = packet.car_telemetry2_data[player_idx]
        aero_mode_int = int(t2.active_aero_mode)
        aero_mode_str = "Straight" if aero_mode_int == 1 else "Corner"
        overtake = bool(t2.overtake_active)
        aero_avail = bool(t2.active_aero_available)
        overtake_avail = bool(t2.overtake_available)
        is_2026_regs = int(t2.is_2026_regulations) == 1

        self.player_state["active_aero_mode"] = aero_mode_int
        self.player_state["overtake_active"] = overtake

        with self._state_lock:
            self.live_state["car"]["active_aero_mode"] = aero_mode_str
            self.live_state["car"]["active_aero_available"] = aero_avail
            self.live_state["car"]["overtake_active"] = overtake
            self.live_state["car"]["overtake_available"] = overtake_avail
            self.live_state["car"]["is_2026_regulations"] = is_2026_regs
            if is_2026_regs:
                self.live_state["car"]["drs"] = bool(aero_mode_int == 1)
                self.live_state["car"]["drs_allowed"] = aero_avail

    def _handle_status_packet(self, packet, player_idx: int, frame_id: int):
        num_slots = len(packet.car_status_data)
        if player_idx >= num_slots:
            return

        # Cache latest tyres across all cars
        for idx in range(num_slots):
            cs = packet.car_status_data[idx]
            vc, ac = int(cs.visual_tyre_compound), int(cs.actual_tyre_compound)
            if vc > 0 or ac > 0:
                v_name, a_name = _resolve_compounds(vc, ac)
                self.latest_tyre_compounds[idx] = v_name
                self.latest_actual_compounds[idx] = a_name
                self.latest_tyre_ages[idx] = int(cs.tyre_age_laps)

        car_status = packet.car_status_data[player_idx]
        compound_name, actual_compound_name = _resolve_compounds(
            int(car_status.visual_tyre_compound), int(car_status.actual_tyre_compound)
        )
        tyre_age = int(car_status.tyre_age_laps)

        fuel_kg = round(float(car_status.fuel_in_tank), 2)
        fuel_cap_kg = round(float(car_status.fuel_capacity), 2)
        fuel_laps = round(float(car_status.fuel_remaining_laps), 2)
        fuel_mix = int(car_status.fuel_mix)
        front_brake_bias = int(car_status.front_brake_bias)
        drs_act_dist = int(car_status.drs_activation_distance)
        ers_store_pct = round(max(0.0, min(100.0, (float(car_status.ers_store_energy) / 4000000.0) * 100.0)), 1)
        ers_deployed_kj = round(float(car_status.ers_deployed_this_lap) / 1000.0, 2)
        ers_harvested_kj = round(float(car_status.ers_harvested_this_lap_mguk) / 1000.0, 2)
        ers_harvested_mguh_kj = round(float(car_status.ers_harvested_this_lap_mguh) / 1000.0, 2)
        ers_harvested_total_kj = round(ers_harvested_kj + ers_harvested_mguh_kj, 2)
        ers_deploy_mode = int(car_status.ers_deploy_mode)
        raw_mguk = getattr(car_status, "engine_power_mguk", None)
        raw_ice = getattr(car_status, "engine_power_ice", None)
        mguk_kw = round(float(raw_mguk) / 1000.0, 2) if (raw_mguk is not None and math.isfinite(float(raw_mguk))) else None
        ice_kw = round(float(raw_ice) / 1000.0, 2) if (raw_ice is not None and math.isfinite(float(raw_ice))) else None
        raw_harvest_limit = getattr(car_status, "ers_harvest_limit_per_lap", None)
        ers_harvest_limit_kj = (
            round(float(raw_harvest_limit) / 1000.0, 1)
            if (raw_harvest_limit is not None and float(raw_harvest_limit) > 0.0)
            else 2000.0
        )
        ers_deploy_limit_kj = max(4000.0, ers_harvest_limit_kj)

        self.player_state["fuel_remaining_kg"] = fuel_kg
        self.player_state["fuel_remaining_laps"] = fuel_laps
        self.player_state["fuel_mix"] = fuel_mix
        self.player_state["ers_store_pct"] = ers_store_pct
        self.player_state["ers_deployed_kj"] = ers_deployed_kj
        self.player_state["ers_harvested_mguk_kj"] = ers_harvested_kj
        self.player_state["ers_deploy_mode"] = ers_deploy_mode
        self.player_state["engine_power_mguk_kw"] = mguk_kw
        self.player_state["engine_power_ice_kw"] = ice_kw

        with self._state_lock:
            self.live_state["tyres"]["compound"] = compound_name
            self.live_state["tyres"]["actual_compound"] = actual_compound_name
            self.live_state["tyres"]["age_laps"] = tyre_age
            burn_rate = self.live_state["car"].get("fuel_burn_kg_per_lap")
            laps_in_tank = (
                round(fuel_kg / float(burn_rate), 2)
                if (burn_rate and float(burn_rate) > 0.0 and fuel_kg > 0.0)
                else None
            )
            self.live_state["car"].update({
                "drs_allowed": bool(car_status.drs_allowed),
                "drs_activation_distance_m": drs_act_dist if drs_act_dist > 0 else None,
                "front_brake_bias": front_brake_bias if front_brake_bias > 0 else None,
                "fuel_remaining_kg": fuel_kg,
                "fuel_capacity_kg": fuel_cap_kg if fuel_cap_kg > 0 else None,
                "fuel_remaining_laps": fuel_laps,
                "fuel_mix": fuel_mix,
                "fuel_mix_label": FUEL_MIX_LABELS.get(fuel_mix, f"Mix {fuel_mix}"),
                "fuel_laps_in_tank": laps_in_tank,
                "ers_store_pct": ers_store_pct,
                "ers_deploy_mode": ers_deploy_mode,
                "ers_deploy_mode_label": ERS_DEPLOY_MODE_LABELS.get(ers_deploy_mode, f"Mode {ers_deploy_mode}"),
                "ers_deployed_kj": ers_deployed_kj,
                "ers_harvested_mguk_kj": ers_harvested_kj,
                "ers_harvested_mguh_kj": ers_harvested_mguh_kj,
                "ers_harvested_total_kj": ers_harvested_total_kj,
                "ers_harvest_limit_kj": ers_harvest_limit_kj,
                "ers_deploy_limit_kj": ers_deploy_limit_kj,
                "engine_power_mguk_kw": mguk_kw,
                "engine_power_ice_kw": ice_kw,
            })

        if self.memory_only:
            return

        if self._is_idle_or_paused(
            speed_kph=float(self.live_state["car"].get("speed_kph") or 0.0),
            lap_time_ms=self.player_state["lap_time_ms"],
        ):
            return

        lap_id = self.active_laps.get(player_idx) or self.current_active_lap_id
        if not lap_id:
            lap_id = self._ensure_active_lap(player_idx, frame_id)

        status_sig = (lap_id, compound_name, actual_compound_name, tyre_age)
        if lap_id and status_sig != self._last_status_signature:
            db = self._get_db()
            try:
                db_lap = db.query(Lap).filter_by(id=lap_id).first()
                if db_lap:
                    if db_lap.lap_status != "completed":
                        db_lap.tyre_compound = compound_name
                        db_lap.tyre_actual_compound = actual_compound_name
                        db_lap.tyre_age_laps = tyre_age

                    sp = db.query(SessionParticipant).filter_by(id=db_lap.session_participant_id).first()
                    if sp and not sp.starting_tyre_compound:
                        sp.starting_tyre_compound = compound_name

                    # Maintain live player stint (later reconciled authoritatively by Packet 11 & Packet 8)
                    sp_id = db_lap.session_participant_id
                    current_wear = round(
                        max(
                            self.player_state["tw_fl"],
                            self.player_state["tw_fr"],
                            self.player_state["tw_rl"],
                            self.player_state["tw_rr"],
                        ),
                        1,
                    )
                    latest_stint = (
                        db.query(TyreStint)
                        .filter_by(session_participant_id=sp_id)
                        .order_by(TyreStint.stint_number.desc())
                        .first()
                    )
                    started_new = (
                        latest_stint is None
                        or latest_stint.visual_compound != compound_name
                        or (
                            latest_stint.end_lap is not None
                            and db_lap.lap_num > latest_stint.end_lap
                            and tyre_age == 0
                        )
                    )
                    if started_new:
                        next_num = (latest_stint.stint_number + 1) if latest_stint else 1
                        db.add(
                            TyreStint(
                                session_participant_id=sp_id,
                                stint_number=next_num,
                                compound=actual_compound_name,
                                visual_compound=compound_name,
                                start_lap=db_lap.lap_num,
                                end_lap=db_lap.lap_num,
                                starting_wear_pct=current_wear,
                                ending_wear_pct=current_wear,
                                is_new_tyre=(tyre_age == 0),
                            )
                        )
                    else:
                        if latest_stint.end_lap is None or db_lap.lap_num >= latest_stint.end_lap:
                            latest_stint.end_lap = db_lap.lap_num
                            latest_stint.ending_wear_pct = current_wear
                    db.commit()
                self._last_status_signature = status_sig
            except Exception as e:
                print(f"❌ Status/TyreStint DB error: {e}")
                db.rollback()
            finally:
                db.close()

    def _handle_damage_packet(self, packet, player_idx: int, frame_id: int):
        if player_idx >= len(packet.car_damage_data):
            return
        cd = packet.car_damage_data[player_idx]
        wear_rl = max(0.0, min(100.0, float(cd.tyres_wear[0])))
        wear_rr = max(0.0, min(100.0, float(cd.tyres_wear[1])))
        wear_fl = max(0.0, min(100.0, float(cd.tyres_wear[2])))
        wear_fr = max(0.0, min(100.0, float(cd.tyres_wear[3])))

        self.player_state["tw_rl"] = wear_rl
        self.player_state["tw_rr"] = wear_rr
        self.player_state["tw_fl"] = wear_fl
        self.player_state["tw_fr"] = wear_fr
        self.player_state["fl_wing_dmg"] = int(cd.front_left_wing_damage)
        self.player_state["fr_wing_dmg"] = int(cd.front_right_wing_damage)
        self.player_state["rear_wing_dmg"] = int(cd.rear_wing_damage)
        self.player_state["floor_dmg"] = int(cd.floor_damage)
        self.player_state["diffuser_dmg"] = int(cd.diffuser_damage)
        self.player_state["sidepod_dmg"] = int(cd.sidepod_damage)

        with self._state_lock:
            self.live_state["tyres"]["wear"] = {
                "rl": round(wear_rl, 1),
                "rr": round(wear_rr, 1),
                "fl": round(wear_fl, 1),
                "fr": round(wear_fr, 1),
            }

    def _handle_event_packet(self, packet, session_time_ms: int):
        code = bytes(packet.event_string_code).decode("ascii", errors="ignore").strip("\x00")
        if not code or code == "BUTN":
            return  # Ignore noisy controller button-press events

        details = packet.event_details
        if code == "FLBK":
            rewind_frame = int(details.flashback.flashback_frame_identifier)
            rewind_time_ms = int(round(float(details.flashback.flashback_session_time) * 1000.0))
            self._handle_flashback(rewind_frame, rewind_time_ms, log_event=True)
            return

        if self.memory_only or not self.current_session_db_id:
            return

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            part_id = None
            other_part_id = None
            lap_num = None
            event_name = code
            payload: dict = {}

            def _sp_for(car_idx: int) -> Optional[int]:
                if car_idx in (255,):
                    return None
                return self.participant_ids.get(car_idx)

            if code == "FTLP":
                event_name = "FASTEST_LAP"
                vidx = int(details.fastest_lap.vehicle_idx)
                part_id = _sp_for(vidx)
                payload = {"vehicle_idx": vidx, "lap_time_s": round(float(details.fastest_lap.lap_time), 3)}
            elif code == "RTMT":
                event_name = "RETIREMENT"
                vidx = int(details.retirement.vehicle_idx)
                reason_code = int(details.retirement.reason)
                part_id = _sp_for(vidx)
                payload = {
                    "vehicle_idx": vidx,
                    "reason": RETIREMENT_REASON_MAP.get(reason_code, f"reason_{reason_code}"),
                }
            elif code == "RCWN":
                event_name = "RACE_WINNER"
                vidx = int(details.race_winner.vehicle_idx)
                part_id = _sp_for(vidx)
                payload = {"vehicle_idx": vidx}
            elif code == "PENA":
                event_name = "PENALTY"
                p = details.penalty
                vidx = int(p.vehicle_idx)
                oidx = int(p.other_vehicle_idx)
                part_id = _sp_for(vidx)
                other_part_id = _sp_for(oidx)
                lap_num = int(p.lap_num) or None
                pen_type = PENALTY_TYPES.get(int(p.penalty_type), f"penalty_{int(p.penalty_type)}")
                inf_type = INFRINGEMENT_TYPES.get(int(p.infringement_type), f"infringement_{int(p.infringement_type)}")
                time_val = int(p.time)
                time_sec = float(time_val) if time_val != 255 else None
                places = int(p.places_gained) if int(p.places_gained) != 255 else None
                payload = {
                    "vehicle_idx": vidx,
                    "penalty_type": pen_type,
                    "infringement_type": inf_type,
                    "time_seconds": time_sec,
                    "places_gained": places,
                }
                if part_id is not None:
                    db.add(
                        Penalty(
                            session_participant_id=part_id,
                            lap_num=lap_num,
                            session_time_ms=session_time_ms,
                            penalty_type=pen_type,
                            infringement_type=inf_type,
                            time_seconds=time_sec,
                            position_penalty=places,
                            served=False,
                        )
                    )
            elif code == "SCAR":
                sc_type = SAFETY_CAR_TYPES.get(int(details.safety_car.safety_car_type), "unknown")
                sc_evt = SAFETY_CAR_EVENT_TYPES.get(int(details.safety_car.event_type), "unknown")
                event_name = f"SC_{sc_type.upper()}_{sc_evt.upper()}"
                payload = {"safety_car_type": sc_type, "event_type": sc_evt}
            elif code == "RDFL":
                event_name = "RED_FLAG"
            elif code == "OVTK":
                event_name = "OVERTAKE"
                v1 = int(details.overtake.overtaking_vehicle_idx)
                v2 = int(details.overtake.being_overtaken_vehicle_idx)
                part_id = _sp_for(v1)
                other_part_id = _sp_for(v2)
                payload = {"overtaking_idx": v1, "overtaken_idx": v2}
            elif code == "COLL":
                event_name = "COLLISION"
                v1 = int(details.collision.vehicle1_idx)
                v2 = int(details.collision.vehicle2_idx)
                part_id = _sp_for(v1)
                other_part_id = _sp_for(v2)
                payload = {"vehicle1_idx": v1, "vehicle2_idx": v2, "severity": int(details.collision.severity)}
            elif code == "SPTP":
                event_name = "SPEED_TRAP"
                vidx = int(details.speed_trap.vehicle_idx)
                part_id = _sp_for(vidx)
                payload = {
                    "vehicle_idx": vidx,
                    "speed_kph": round(float(details.speed_trap.speed), 1),
                    "is_overall_fastest": bool(details.speed_trap.is_overall_fastest_in_session),
                }
            elif code == "DTSV":
                event_name = "DRIVE_THROUGH_SERVED"
                part_id = _sp_for(int(details.drive_through_penalty_served.vehicle_idx))
            elif code == "SGSV":
                event_name = "STOP_GO_SERVED"
                part_id = _sp_for(int(details.stop_go_penalty_served.vehicle_idx))
                payload = {"stop_time_s": round(float(details.stop_go_penalty_served.stop_time), 2)}
            elif code == "SEND":
                event_name = "SESSION_END"
                db_sess = db.query(Session).filter_by(id=sess_id).first()
                if db_sess:
                    db_sess.capture_status = "completed"
                    db_sess.ended_at = datetime.now(timezone.utc)
            elif code == "SSTA":
                event_name = "SESSION_START"
            elif code == "CHQF":
                event_name = "CHEQUERED_FLAG"
            elif code == "DRSE":
                event_name = "DRS_ENABLED"
            elif code == "DRSD":
                event_name = "DRS_DISABLED"

            if lap_num is None:
                p_idx = self.live_state["driver"].get("car_index")
                if p_idx is not None and p_idx in self._car_lap_meta:
                    lap_num = self._car_lap_meta[p_idx].get("lap_num")

            db.add(
                RaceEvent(
                    session_id=sess_id,
                    session_time_ms=session_time_ms,
                    lap_num=lap_num,
                    event_code=event_name,
                    participant_id=part_id,
                    other_participant_id=other_part_id,
                    payload_json=json.dumps(payload) if payload else None,
                )
            )
            db.commit()
        except Exception as e:
            print(f"❌ RaceEvent DB error ({code}): {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_flashback(self, rewind_frame_id: int, rewind_session_time_ms: int, log_event: bool = True):
        """Truncate superseded telemetry_frames & car_state_samples on flashback, incrementing flashback_count."""
        if rewind_frame_id in self._recent_flashback_frames:
            return
        self._recent_flashback_frames.append(rewind_frame_id)

        lap_id = self.current_active_lap_id
        # Strip rewound frames from in-memory pending batches first
        if lap_id is not None:
            self._pending_frames = [
                r for r in self._pending_frames
                if not (r["lap_id"] == lap_id and (r.get("frame_id") or 0) >= rewind_frame_id)
            ]
            self._pending_car_states = [
                r for r in self._pending_car_states
                if not (r["lap_id"] == lap_id and (r.get("frame_id") or 0) >= rewind_frame_id)
            ]
        self._flush_pending_batches(force=True)
        self.frame_buffer = {fid: d for fid, d in self.frame_buffer.items() if fid < rewind_frame_id}
        self.last_saved_frame_id = max(0, rewind_frame_id - 1)

        if self.memory_only or (lap_id is None and not self.current_session_db_id):
            return

        db = self._get_db()
        try:
            if lap_id is not None:
                deleted_frames = (
                    db.query(TelemetryFrame)
                    .filter(TelemetryFrame.lap_id == lap_id, TelemetryFrame.frame_id >= rewind_frame_id)
                    .delete(synchronize_session=False)
                )
                db.query(CarStateSample).filter(
                    CarStateSample.lap_id == lap_id, CarStateSample.frame_id >= rewind_frame_id
                ).delete(synchronize_session=False)

                # Re-seed sample indices & denormalized frame_count
                max_tf = (
                    db.query(func.max(TelemetryFrame.sample_index))
                    .filter(TelemetryFrame.lap_id == lap_id)
                    .scalar()
                )
                self.lap_sample_indices[lap_id] = (max_tf + 1) if max_tf is not None else 0

                max_cs = (
                    db.query(func.max(CarStateSample.sample_index))
                    .filter(CarStateSample.lap_id == lap_id)
                    .scalar()
                )
                self.car_state_sample_indices[lap_id] = (max_cs + 1) if max_cs is not None else 0
                self._last_car_state_game_ms.pop(lap_id, None)

                lap_obj = db.query(Lap).filter_by(id=lap_id).first()
                if lap_obj:
                    lap_obj.flashback_count = (lap_obj.flashback_count or 0) + 1
                    lap_obj.frame_count = (
                        db.query(func.count(TelemetryFrame.id))
                        .filter(TelemetryFrame.lap_id == lap_id)
                        .scalar()
                        or 0
                    )
                print(
                    f"⏪ Flashback detected -> truncated {deleted_frames} rewound frames from Lap ID {lap_id} "
                    f"(frame >= {rewind_frame_id})"
                )

            if log_event and self.current_session_db_id:
                player_idx = self.live_state["driver"].get("car_index")
                part_id = self.participant_ids.get(player_idx) if player_idx is not None else None
                db.add(
                    RaceEvent(
                        session_id=self.current_session_db_id,
                        session_time_ms=rewind_session_time_ms,
                        lap_num=self.live_state["lap"].get("current_lap_num"),
                        event_code="FLASHBACK",
                        participant_id=part_id,
                        payload_json=json.dumps({"rewind_frame_id": rewind_frame_id}),
                    )
                )

            db.commit()
        except Exception as e:
            print(f"❌ Flashback truncation error: {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_session_history_packet(self, packet):
        """Authoritative full-grid upsert of completed laps and tyre stints (Packet 11)."""
        car_idx = int(packet.car_idx)
        num_laps = min(int(packet.num_laps), len(packet.lap_history_data))
        num_stints = min(int(packet.num_tyre_stints), len(packet.tyre_stints_history_data))
        if num_laps == 0 and num_stints == 0:
            return

        # Fast signature check so repeated identical cyclic packets do zero work
        lap_sig = tuple(
            (
                int(packet.lap_history_data[i].lap_time_in_ms),
                int(packet.lap_history_data[i].sector1_time_ms_part),
                int(packet.lap_history_data[i].sector2_time_ms_part),
                int(packet.lap_history_data[i].sector3_time_ms_part),
                int(packet.lap_history_data[i].lap_valid_bit_flags),
            )
            for i in range(num_laps)
        )
        stint_sig = tuple(
            (
                int(packet.tyre_stints_history_data[i].end_lap),
                int(packet.tyre_stints_history_data[i].tyre_actual_compound),
                int(packet.tyre_stints_history_data[i].tyre_visual_compound),
            )
            for i in range(num_stints)
        )
        sig = (num_laps, num_stints, lap_sig, stint_sig)
        if self._history_signatures.get(car_idx) == sig:
            return

        # Always populate live in-memory lap & sector history (works for BOTH live PS5 & memory-only Capture Replay)
        with self._state_lock:
            p_idx = (
                self._live_player_car_index
                if self._live_player_car_index is not None
                else self.live_state["driver"].get("car_index")
            )
            is_player = p_idx is not None and car_idx == p_idx
            for i in range(num_laps):
                lh = packet.lap_history_data[i]
                l_ms = int(lh.lap_time_in_ms)
                s1_ms = int(lh.sector1_time_ms_part + lh.sector1_time_minutes_part * 60000)
                s2_ms = int(lh.sector2_time_ms_part + lh.sector2_time_minutes_part * 60000)
                s3_ms = int(lh.sector3_time_ms_part + lh.sector3_time_minutes_part * 60000)
                flags = int(lh.lap_valid_bit_flags)
                lap_valid = bool(flags & 0x01)
                if l_ms > 0:
                    self._record_car_lap_in_memory(
                        car_idx,
                        i + 1,
                        l_ms,
                        s1_ms=s1_ms,
                        s2_ms=s2_ms,
                        s3_ms=s3_ms,
                        valid=lap_valid,
                        is_player=is_player,
                    )
            if is_player:
                mem_stints: list[dict] = []
                prev_end = 0
                for s_idx in range(num_stints):
                    st = packet.tyre_stints_history_data[s_idx]
                    end_lap_raw = int(st.end_lap)
                    visual, actual = _resolve_compounds(int(st.tyre_visual_compound), int(st.tyre_actual_compound))
                    start_lap = prev_end + 1
                    end_lap = max(num_laps, start_lap) if end_lap_raw == 255 else max(start_lap, end_lap_raw + 1)
                    mem_stints.append({
                        "stint_number": s_idx + 1,
                        "visual_compound": visual,
                        "actual_compound": actual,
                        "start_lap": start_lap,
                        "end_lap": end_lap,
                        "is_new_tyre": s_idx == 0,
                    })
                    prev_end = end_lap
                self._live_player_stints_mem = mem_stints

        if self.memory_only:
            self._history_signatures[car_idx] = sig
            return

        if not self.current_session_db_id:
            return

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            sp_id = self.participant_ids.get(car_idx)
            if not sp_id:
                sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=car_idx).first()
                if not sp:
                    return  # Wait for Participants packet before creating ghost slots
                sp_id = sp.id
                self.participant_ids[car_idx] = sp_id

            # 1. Reconcile TyreStints for this car
            stint_ranges: list[tuple[int, int, str, str, int]] = []  # (start_lap, end_lap, visual, actual, stint_id)
            prev_end = 0
            for s_idx in range(num_stints):
                st = packet.tyre_stints_history_data[s_idx]
                end_lap_raw = int(st.end_lap)
                visual, actual = _resolve_compounds(int(st.tyre_visual_compound), int(st.tyre_actual_compound))
                start_lap = prev_end + 1
                # In EA spec, end_lap == 255 means the current ongoing stint
                end_lap = max(num_laps, start_lap) if end_lap_raw == 255 else max(start_lap, end_lap_raw + 1)
                if end_lap_raw != 255:
                    # F1 spec: end_lap is 0-indexed lap on which the stint finished (or 1-based depending on patch);
                    # clamp to num_laps when completed to keep stint ranges sane
                    end_lap = min(max(start_lap, end_lap_raw + 1), max(num_laps, end_lap_raw + 1))

                stint_num = s_idx + 1
                db_stint = (
                    db.query(TyreStint)
                    .filter_by(session_participant_id=sp_id, stint_number=stint_num)
                    .first()
                )
                if not db_stint:
                    db_stint = TyreStint(
                        session_participant_id=sp_id,
                        stint_number=stint_num,
                        compound=actual,
                        visual_compound=visual,
                        start_lap=start_lap,
                        end_lap=end_lap,
                        is_new_tyre=(s_idx == 0),
                    )
                    db.add(db_stint)
                    db.flush()
                else:
                    db_stint.compound = actual
                    db_stint.visual_compound = visual
                    db_stint.start_lap = start_lap
                    db_stint.end_lap = end_lap

                stint_ranges.append((start_lap, end_lap, visual, actual, db_stint.id))
                prev_end = end_lap

            # Link PitStops to before/after stints if possible
            if len(stint_ranges) >= 2:
                for idx_s in range(len(stint_ranges) - 1):
                    _, s_end, _, _, before_id = stint_ranges[idx_s]
                    _, _, _, _, after_id = stint_ranges[idx_s + 1]
                    pit = (
                        db.query(PitStop)
                        .filter_by(session_participant_id=sp_id, lap_num=s_end)
                        .first()
                    )
                    if pit:
                        pit.tyre_stint_before_id = before_id
                        pit.tyre_stint_after_id = after_id

            # 2. Upsert Laps 1..num_laps from authoritative Session History
            for i in range(num_laps):
                lh = packet.lap_history_data[i]
                lap_num = i + 1
                lap_ms = int(lh.lap_time_in_ms)
                s1_ms = int(lh.sector1_time_ms_part + lh.sector1_time_minutes_part * 60000)
                s2_ms = int(lh.sector2_time_ms_part + lh.sector2_time_minutes_part * 60000)
                s3_ms = int(lh.sector3_time_ms_part + lh.sector3_time_minutes_part * 60000)
                flags = int(lh.lap_valid_bit_flags)
                lap_valid = bool(flags & 0x01)
                s1_valid = bool(flags & 0x02)
                s2_valid = bool(flags & 0x04)
                s3_valid = bool(flags & 0x08)

                if lap_ms == 0 and s1_ms == 0 and s2_ms == 0:
                    continue

                # Determine tyre compound from reconciled stint ranges
                matched_visual = None
                matched_actual = None
                for st_s, st_e, st_vis, st_act, _ in stint_ranges:
                    if st_s <= lap_num <= st_e:
                        matched_visual, matched_actual = st_vis, st_act
                        break

                db_lap = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=lap_num).first()
                if not db_lap:
                    db_lap = Lap(
                        session_participant_id=sp_id,
                        lap_num=lap_num,
                        lap_status="completed" if lap_ms > 0 else "active",
                        lap_time_ms=lap_ms if lap_ms > 0 else None,
                        sector_1_ms=s1_ms if s1_ms > 0 else None,
                        sector_2_ms=s2_ms if s2_ms > 0 else None,
                        sector_3_ms=s3_ms if s3_ms > 0 else None,
                        is_valid=lap_valid if lap_ms > 0 else True,
                        sector_1_valid=s1_valid if s1_ms > 0 else True,
                        sector_2_valid=s2_valid if s2_ms > 0 else True,
                        sector_3_valid=s3_valid if s3_ms > 0 else True,
                        tyre_compound=matched_visual,
                        tyre_actual_compound=matched_actual,
                    )
                    db.add(db_lap)
                else:
                    if lap_ms > 0:
                        db_lap.lap_time_ms = lap_ms
                        db_lap.lap_status = "completed"
                        db_lap.is_valid = lap_valid
                    if s1_ms > 0:
                        db_lap.sector_1_ms = s1_ms
                        db_lap.sector_1_valid = s1_valid
                    if s2_ms > 0:
                        db_lap.sector_2_ms = s2_ms
                        db_lap.sector_2_valid = s2_valid
                    if s3_ms > 0:
                        db_lap.sector_3_ms = s3_ms
                        db_lap.sector_3_valid = s3_valid
                    if matched_visual and not db_lap.tyre_compound:
                        db_lap.tyre_compound = matched_visual
                    if matched_actual and not db_lap.tyre_actual_compound:
                        db_lap.tyre_actual_compound = matched_actual

            db.commit()
            self._history_signatures[car_idx] = sig
        except Exception as e:
            print(f"❌ SessionHistory DB error (car {car_idx}): {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_lap_positions_packet(self, packet):
        """Backfill lap-by-lap race positions across all 22/24 cars (Packet 15)."""
        if self.memory_only or not self.current_session_db_id:
            return
        num_laps = min(int(packet.num_laps), 50)
        lap_start = int(packet.lap_start)
        if num_laps == 0:
            return

        is_2026 = int(packet.header.packet_format) >= 2026
        stride = 24 if is_2026 else 22
        raw_arr = bytes(packet.position_for_vehicle_idx[: num_laps * stride])
        sig = (lap_start, num_laps, stride, raw_arr)
        if self._lap_positions_signature == sig:
            return

        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            for lap_offset in range(num_laps):
                lap_num = lap_start + lap_offset + 1
                base = lap_offset * stride
                for car_idx in range(stride):
                    pos = int(packet.position_for_vehicle_idx[base + car_idx])
                    if pos == 0:
                        continue
                    sp_id = self.participant_ids.get(car_idx)
                    if not sp_id:
                        sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=car_idx).first()
                        if not sp:
                            continue
                        sp_id = sp.id
                        self.participant_ids[car_idx] = sp_id

                    lap_row = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=lap_num).first()
                    if lap_row:
                        lap_row.start_position = pos
                    if lap_num > 1:
                        prev_row = db.query(Lap).filter_by(session_participant_id=sp_id, lap_num=lap_num - 1).first()
                        if prev_row and prev_row.end_position is None:
                            prev_row.end_position = pos
            db.commit()
            self._lap_positions_signature = sig
        except Exception as e:
            print(f"❌ LapPositions DB error: {e}")
            db.rollback()
        finally:
            db.close()

    def _handle_final_classification_packet(self, packet):
        if self.memory_only:
            return
        db = self._get_db()
        try:
            sess_id = self._get_active_session_id(db)
            num_cars = min(int(packet.num_cars), len(packet.classification_data))

            best_lap_overall = None
            best_lap_sp_id = None
            saved_results: list[SessionResult] = []

            for idx in range(num_cars):
                cd = packet.classification_data[idx]
                sp_id = self.participant_ids.get(idx)
                if not sp_id:
                    sp = db.query(SessionParticipant).filter_by(session_id=sess_id, car_index=idx).first()
                    if sp:
                        sp_id = sp.id
                        self.participant_ids[idx] = sp_id
                if not sp_id:
                    continue

                result = db.query(SessionResult).filter_by(session_participant_id=sp_id).first()
                if not result:
                    result = SessionResult(session_participant_id=sp_id)
                    db.add(result)

                best_ms = int(cd.best_lap_time_in_ms) or None
                pos = int(cd.position) or None
                result.grid_position = int(cd.grid_position) or None
                result.finish_position = pos
                result.classification_position = pos
                result.laps_completed = int(cd.num_laps)
                result.num_pit_stops = int(cd.num_pit_stops)
                result.num_penalties = int(cd.num_penalties)
                result.total_time_ms = int(round(float(cd.total_race_time) * 1000.0))
                result.best_lap_time_ms = best_ms
                result.points_awarded = float(cd.points)
                result.penalty_time_ms = int(cd.penalties_time) * 1000
                result.result_status = RESULT_STATUS_MAP.get(int(cd.result_status), "finished")
                result.result_reason = RETIREMENT_REASON_MAP.get(int(cd.result_reason))
                result.is_fastest_lap = False
                saved_results.append(result)

                if best_ms and best_ms > 0 and (best_lap_overall is None or best_ms < best_lap_overall):
                    best_lap_overall = best_ms
                    best_lap_sp_id = sp_id

                # Reconcile final tyre stints from classification packet too
                num_stints = min(int(cd.num_tyre_stints), 8)
                prev_end = 0
                for s_idx in range(num_stints):
                    visual, actual = _resolve_compounds(
                        int(cd.tyre_stints_visual[s_idx]), int(cd.tyre_stints_actual[s_idx])
                    )
                    end_raw = int(cd.tyre_stints_end_laps[s_idx])
                    start_lap = prev_end + 1
                    end_lap = max(start_lap, int(cd.num_laps)) if end_raw == 255 else max(start_lap, end_raw + 1)
                    stint_num = s_idx + 1
                    stint = (
                        db.query(TyreStint)
                        .filter_by(session_participant_id=sp_id, stint_number=stint_num)
                        .first()
                    )
                    if not stint:
                        db.add(
                            TyreStint(
                                session_participant_id=sp_id,
                                stint_number=stint_num,
                                compound=actual,
                                visual_compound=visual,
                                start_lap=start_lap,
                                end_lap=end_lap,
                                is_new_tyre=(s_idx == 0),
                            )
                        )
                    else:
                        stint.compound = actual
                        stint.visual_compound = visual
                        stint.start_lap = start_lap
                        stint.end_lap = end_lap
                    prev_end = end_lap

            if best_lap_sp_id is not None:
                for r in saved_results:
                    if r.session_participant_id == best_lap_sp_id:
                        r.is_fastest_lap = True

            db_sess = db.query(Session).filter_by(id=sess_id).first()
            if db_sess:
                db_sess.capture_status = "completed"
                db_sess.ended_at = datetime.now(timezone.utc)

            db.commit()
        except Exception as e:
            print(f"❌ Classification DB insert error: {e}")
            db.rollback()
        finally:
            db.close()

    def _check_and_commit_frame(self, frame_id: int, overall_frame_id: int = 0, session_time_ms: int = 0):
        if self.memory_only:
            return
        if frame_id not in self.frame_buffer:
            return

        data = self.frame_buffer[frame_id]
        if "speed_kph" not in data:
            return

        cand_speed = float(data.get("speed_kph", 0.0))
        cand_lap_ms = int(data.get("lap_time_ms") if data.get("lap_time_ms") is not None else self.player_state["lap_time_ms"])
        if self._is_idle_or_paused(speed_kph=cand_speed, lap_time_ms=cand_lap_ms):
            self.frame_buffer.pop(frame_id, None)
            return

        # Exact implicit flashback detection: overall_frame_id strictly advances while frame_id rewinds
        if (
            self.last_saved_frame_id > 0
            and overall_frame_id > self.last_saved_overall_frame_id
            and frame_id <= self.last_saved_frame_id
        ):
            self._handle_flashback(frame_id, session_time_ms, log_event=True)

        player_idx = self.live_state["driver"].get("car_index")
        if player_idx is None:
            player_idx = 0
        lap_id = data.get("lap_id") or self._ensure_active_lap(player_idx, frame_id)
        data["lap_id"] = lap_id

        if frame_id > self.last_saved_frame_id or self.last_saved_frame_id == 0:
            self.last_saved_frame_id = frame_id
            if overall_frame_id > 0:
                self.last_saved_overall_frame_id = overall_frame_id

            if lap_id is not None:
                sample_idx = self._get_next_sample_index(lap_id)
                lap_time_ms = int(data.get("lap_time_ms") if data.get("lap_time_ms") is not None else self.player_state["lap_time_ms"])
                game_session_ms = session_time_ms if session_time_ms > 0 else self.player_state["session_time_ms"]
                distance_m = float(data.get("distance_m") if data.get("distance_m") is not None else self.player_state["distance_m"])
                world_x = float(data.get("world_x_m") if data.get("world_x_m") is not None else self.player_state["world_x_m"])
                world_y = float(data.get("world_y_m") if data.get("world_y_m") is not None else self.player_state["world_y_m"])
                world_z = float(data.get("world_z_m") if data.get("world_z_m") is not None else self.player_state["world_z_m"])
                g_lat = data.get("g_force_lat") if data.get("g_force_lat") is not None else self.player_state["g_force_lat"]
                g_lon = data.get("g_force_lon") if data.get("g_force_lon") is not None else self.player_state["g_force_lon"]
                drs_active = bool(data.get("drs_active") if data.get("drs_active") is not None else self.player_state["drs_active"])

                # 1. Queue narrow 20 Hz driving trace frame
                self._pending_frames.append({
                    "lap_id": lap_id,
                    "sample_index": sample_idx,
                    "frame_id": frame_id,
                    "session_time_ms": game_session_ms,
                    "lap_time_ms": lap_time_ms,
                    "distance_m": distance_m,
                    "speed_kph": float(data.get("speed_kph", 0.0)),
                    "engine_rpm": data.get("engine_rpm"),
                    "gear": int(data.get("gear", 0)),
                    "throttle": float(data.get("throttle", 0.0)),
                    "brake": float(data.get("brake", 0.0)),
                    "steer": float(data.get("steer", 0.0)),
                    "g_force_lat": g_lat,
                    "g_force_lon": g_lon,
                    "world_x_m": world_x,
                    "world_y_m": world_y,
                    "world_z_m": world_z,
                    "drs_active": drs_active,
                    "active_aero_mode": self.player_state.get("active_aero_mode"),
                    "overtake_active": bool(self.player_state.get("overtake_active", False)),
                    "ers_deploy_mode": self.player_state.get("ers_deploy_mode"),
                    "engine_power_mguk_kw": self.player_state.get("engine_power_mguk_kw"),
                    "engine_power_ice_kw": self.player_state.get("engine_power_ice_kw"),
                })

                # 2. Queue ~1 Hz car_state_samples (throttled by game time so live == offline re-ingest!)
                clock_ms = game_session_ms if game_session_ms > 0 else lap_time_ms
                last_cs_ms = self._last_car_state_game_ms.get(lap_id)
                if last_cs_ms is None or abs(clock_ms - last_cs_ms) >= 1000:
                    cs_idx = self._get_next_car_state_index(lap_id)
                    self._last_car_state_game_ms[lap_id] = clock_ms
                    ps = self.player_state
                    self._pending_car_states.append({
                        "lap_id": lap_id,
                        "sample_index": cs_idx,
                        "frame_id": frame_id,
                        "session_time_ms": game_session_ms,
                        "lap_time_ms": lap_time_ms,
                        "distance_m": distance_m,
                        "tyre_wear_fl_pct": round(ps["tw_fl"], 2),
                        "tyre_wear_fr_pct": round(ps["tw_fr"], 2),
                        "tyre_wear_rl_pct": round(ps["tw_rl"], 2),
                        "tyre_wear_rr_pct": round(ps["tw_rr"], 2),
                        "tyre_surface_temp_fl_c": ps["stemp_fl"],
                        "tyre_surface_temp_fr_c": ps["stemp_fr"],
                        "tyre_surface_temp_rl_c": ps["stemp_rl"],
                        "tyre_surface_temp_rr_c": ps["stemp_rr"],
                        "tyre_inner_temp_fl_c": ps["itemp_fl"],
                        "tyre_inner_temp_fr_c": ps["itemp_fr"],
                        "tyre_inner_temp_rl_c": ps["itemp_rl"],
                        "tyre_inner_temp_rr_c": ps["itemp_rr"],
                        "brake_temp_fl_c": ps["btemp_fl"],
                        "brake_temp_fr_c": ps["btemp_fr"],
                        "brake_temp_rl_c": ps["btemp_rl"],
                        "brake_temp_rr_c": ps["btemp_rr"],
                        "tyre_pressure_fl_psi": ps["psi_fl"],
                        "tyre_pressure_fr_psi": ps["psi_fr"],
                        "tyre_pressure_rl_psi": ps["psi_rl"],
                        "tyre_pressure_rr_psi": ps["psi_rr"],
                        "ers_store_pct": ps["ers_store_pct"],
                        "ers_deployed_kj": ps["ers_deployed_kj"],
                        "ers_harvested_mguk_kj": ps["ers_harvested_mguk_kj"],
                        "ers_deploy_mode": ps["ers_deploy_mode"],
                        "fuel_remaining_kg": ps["fuel_remaining_kg"],
                        "fuel_remaining_laps": ps["fuel_remaining_laps"],
                        "fuel_mix": ps["fuel_mix"],
                        "front_left_wing_damage": ps["fl_wing_dmg"],
                        "front_right_wing_damage": ps["fr_wing_dmg"],
                        "rear_wing_damage": ps["rear_wing_dmg"],
                        "floor_damage": ps["floor_dmg"],
                        "diffuser_damage": ps["diffuser_dmg"],
                        "sidepod_damage": ps["sidepod_dmg"],
                    })

                self._flush_pending_batches(force=False)

        self.frame_buffer.pop(frame_id, None)

        if len(self.frame_buffer) > 500:
            oldest = min(self.frame_buffer.keys())
            del self.frame_buffer[oldest]


listener = DirectTelemetryListener()

if __name__ == "__main__":
    print("🎧 Direct PS5 Telemetry Listener starting...")
    listener.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n🛑 Stopping listener...")
        listener.stop()
