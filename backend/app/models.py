from datetime import datetime, timezone
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from .database import Base


def utc_now():
    return datetime.now(timezone.utc)


class League(Base):
    __tablename__ = "leagues"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, index=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    seasons = relationship("Season", back_populates="league")


class ScoringSystem(Base):
    __tablename__ = "scoring_systems"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    fastest_lap_points = Column(Float, default=0.0, nullable=False)
    fastest_lap_min_position = Column(Integer, default=10, nullable=False)
    pole_position_points = Column(Float, default=0.0, nullable=False)
    is_sprint = Column(Boolean, default=False, nullable=False)

    positions = relationship(
        "ScoringPosition",
        back_populates="scoring_system",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ScoringPosition(Base):
    __tablename__ = "scoring_positions"

    id = Column(Integer, primary_key=True)
    scoring_system_id = Column(
        Integer, ForeignKey("scoring_systems.id", ondelete="CASCADE"), nullable=False
    )
    position = Column(Integer, nullable=False)
    points = Column(Float, nullable=False)

    __table_args__ = (
        UniqueConstraint("scoring_system_id", "position", name="uq_scoring_system_position"),
        CheckConstraint("position >= 1", name="ck_scoring_position_positive"),
    )

    scoring_system = relationship("ScoringSystem", back_populates="positions")


class Season(Base):
    __tablename__ = "seasons"

    id = Column(Integer, primary_key=True)
    league_id = Column(Integer, ForeignKey("leagues.id", ondelete="SET NULL"), nullable=True, index=True)
    scoring_system_id = Column(
        Integer, ForeignKey("scoring_systems.id", ondelete="SET NULL"), nullable=True
    )
    sprint_scoring_system_id = Column(
        Integer, ForeignKey("scoring_systems.id", ondelete="SET NULL"), nullable=True
    )
    game_season_link_id = Column(BigInteger, nullable=True, index=True)
    name = Column(String(160), nullable=False, index=True)
    custom_name = Column(String(160), nullable=True)
    season_number = Column(Integer, nullable=True)
    game_year = Column(String(16), nullable=True)
    game_mode = Column(String(64), nullable=True)
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    status = Column(String(32), default="active", nullable=False)
    notes = Column(Text, nullable=True)
    is_archived = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    league = relationship("League", back_populates="seasons")
    scoring_system = relationship("ScoringSystem", foreign_keys=[scoring_system_id])
    sprint_scoring_system = relationship("ScoringSystem", foreign_keys=[sprint_scoring_system_id])
    events = relationship("Event", back_populates="season")
    entries = relationship(
        "SeasonEntry", back_populates="season", cascade="all, delete-orphan", passive_deletes=True
    )


class Track(Base):
    __tablename__ = "tracks"

    id = Column(Integer, primary_key=True)
    game_track_id = Column(Integer, unique=True, nullable=True)
    slug = Column(String(80), unique=True, nullable=False)
    name = Column(String(160), nullable=False, index=True)
    country = Column(String(80), nullable=True)
    layout_name = Column(String(80), nullable=True)
    length_m = Column(Float, nullable=True)
    sector_1_end_m = Column(Float, nullable=True)
    sector_2_end_m = Column(Float, nullable=True)
    map_version = Column(String(32), nullable=True)

    events = relationship("Event", back_populates="track")
    sessions = relationship("Session", back_populates="track")


class Team(Base):
    __tablename__ = "teams"

    id = Column(Integer, primary_key=True)
    game_team_id = Column(Integer, unique=True, nullable=True)
    name = Column(String(120), nullable=False, index=True)
    short_name = Column(String(16), nullable=True)
    color_hex = Column(String(16), nullable=True)

    session_participants = relationship("SessionParticipant", back_populates="team")
    season_entries = relationship("SeasonEntry", back_populates="team")


class Driver(Base):
    __tablename__ = "drivers"

    id = Column(Integer, primary_key=True)
    game_driver_id = Column(Integer, nullable=True, index=True)
    display_name = Column(String(120), nullable=False, index=True)
    normalized_name = Column(String(120), nullable=False, index=True)
    platform = Column(String(32), nullable=True)
    platform_user_id = Column(String(120), nullable=True)
    is_ai = Column(Boolean, default=False, nullable=False)
    is_anonymous_online = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("platform", "platform_user_id", name="uq_driver_platform_uid"),
    )

    session_participants = relationship("SessionParticipant", back_populates="driver")
    season_entries = relationship("SeasonEntry", back_populates="driver")


class SeasonEntry(Base):
    __tablename__ = "season_entries"

    id = Column(Integer, primary_key=True)
    season_id = Column(Integer, ForeignKey("seasons.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id = Column(Integer, ForeignKey("drivers.id", ondelete="CASCADE"), nullable=False, index=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    car_number = Column(Integer, nullable=True)
    entry_status = Column(String(32), default="active", nullable=False)

    __table_args__ = (
        UniqueConstraint("season_id", "driver_id", name="uq_season_driver_entry"),
    )

    season = relationship("Season", back_populates="entries")
    driver = relationship("Driver", back_populates="season_entries")
    team = relationship("Team", back_populates="season_entries")


class Event(Base):
    __tablename__ = "events"

    id = Column(Integer, primary_key=True)
    season_id = Column(Integer, ForeignKey("seasons.id", ondelete="SET NULL"), nullable=True)
    track_id = Column(Integer, ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True, index=True)
    game_weekend_link_id = Column(BigInteger, nullable=True, index=True)
    name = Column(String(160), nullable=False)
    custom_name = Column(String(160), nullable=True)
    round_number = Column(Integer, nullable=True)
    scheduled_date = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), default="active", nullable=False)
    notes = Column(Text, nullable=True)
    is_archived = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_events_season_round", "season_id", "round_number"),
    )

    season = relationship("Season", back_populates="events")
    track = relationship("Track", back_populates="events")
    sessions = relationship("Session", back_populates="event")


class Session(Base):
    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True, index=True)
    track_id = Column(Integer, ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True)
    session_uid = Column(String(64), unique=True, nullable=False)
    game_session_link_id = Column(BigInteger, nullable=True, index=True)
    session_type = Column(String(64), nullable=True)
    session_type_code = Column(Integer, nullable=True)
    game_mode = Column(String(64), nullable=True)
    game_mode_code = Column(Integer, nullable=True)
    rule_set = Column(String(64), nullable=True)
    rule_set_code = Column(Integer, nullable=True)
    started_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    game_year = Column(String(16), nullable=True)
    packet_format = Column(Integer, nullable=True)
    packet_version = Column(Integer, nullable=True)
    weather_start = Column(String(32), nullable=True)
    air_temp_start_c = Column(Float, nullable=True)
    track_temp_start_c = Column(Float, nullable=True)
    total_laps = Column(Integer, nullable=True)
    track_length_m = Column(Float, nullable=True)
    formula_type = Column(Integer, nullable=True)
    ai_difficulty = Column(Integer, nullable=True)
    equal_car_performance = Column(Boolean, default=False, nullable=False)
    session_length = Column(Integer, nullable=True)
    network_game = Column(Boolean, default=False, nullable=False)
    capture_status = Column(String(32), default="active", nullable=False)
    raw_capture_path = Column(String(512), nullable=True)
    pit_stop_window_ideal_lap = Column(Integer, nullable=True)
    pit_stop_window_latest_lap = Column(Integer, nullable=True)
    active_aero_zones_json = Column(Text, nullable=True)
    custom_name = Column(String(160), nullable=True)
    notes = Column(Text, nullable=True)
    is_archived = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_sessions_track_type_year", "track_id", "session_type", "game_year"),
    )

    event = relationship("Event", back_populates="sessions")
    track = relationship("Track", back_populates="sessions")
    participants = relationship(
        "SessionParticipant", back_populates="session", cascade="all, delete-orphan", passive_deletes=True
    )
    conditions = relationship(
        "SessionCondition", back_populates="session", cascade="all, delete-orphan", passive_deletes=True
    )
    race_events = relationship(
        "RaceEvent", back_populates="session", cascade="all, delete-orphan", passive_deletes=True
    )


class SessionParticipant(Base):
    __tablename__ = "session_participants"

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    driver_id = Column(Integer, ForeignKey("drivers.id", ondelete="SET NULL"), nullable=True, index=True)
    car_index = Column(Integer, nullable=False)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    team_name_raw = Column(String(120), nullable=True)
    driver_name_raw = Column(String(120), nullable=True)
    driver_id_raw = Column(Integer, nullable=True)
    race_number = Column(Integer, nullable=True)
    is_player = Column(Boolean, default=False, nullable=False)
    is_ai = Column(Boolean, default=False, nullable=False)
    my_team = Column(Boolean, default=False, nullable=False)
    platform = Column(String(32), nullable=True)
    network_id = Column(String(64), nullable=True)
    show_online_names = Column(Boolean, default=True, nullable=False)
    telemetry_restricted = Column(Boolean, default=False, nullable=False)
    starting_tyre_compound = Column(String(32), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("session_id", "car_index", name="uq_session_car_index"),
        Index("ix_participants_session_player", "session_id", "is_player"),
    )

    session = relationship("Session", back_populates="participants")
    driver = relationship("Driver", back_populates="session_participants")
    team = relationship("Team", back_populates="session_participants")
    laps = relationship(
        "Lap", back_populates="participant", cascade="all, delete-orphan", passive_deletes=True
    )
    result = relationship(
        "SessionResult",
        back_populates="participant",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    stints = relationship(
        "TyreStint", back_populates="participant", cascade="all, delete-orphan", passive_deletes=True
    )
    pit_stops = relationship(
        "PitStop", back_populates="participant", cascade="all, delete-orphan", passive_deletes=True
    )
    penalties = relationship(
        "Penalty", back_populates="participant", cascade="all, delete-orphan", passive_deletes=True
    )
    setups = relationship(
        "CarSetup", back_populates="participant", cascade="all, delete-orphan", passive_deletes=True
    )


class CarSetup(Base):
    __tablename__ = "car_setups"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    captured_session_time_ms = Column(Integer, nullable=True)
    setup_hash = Column(String(64), nullable=True, index=True)
    name = Column(String(120), nullable=True)
    notes = Column(Text, nullable=True)
    front_wing = Column(Integer, nullable=True)
    rear_wing = Column(Integer, nullable=True)
    on_throttle_diff = Column(Integer, nullable=True)
    off_throttle_diff = Column(Integer, nullable=True)
    front_camber = Column(Float, nullable=True)
    rear_camber = Column(Float, nullable=True)
    front_toe = Column(Float, nullable=True)
    rear_toe = Column(Float, nullable=True)
    front_suspension = Column(Integer, nullable=True)
    rear_suspension = Column(Integer, nullable=True)
    front_anti_roll_bar = Column(Integer, nullable=True)
    rear_anti_roll_bar = Column(Integer, nullable=True)
    front_ride_height = Column(Integer, nullable=True)
    rear_ride_height = Column(Integer, nullable=True)
    brake_pressure = Column(Integer, nullable=True)
    front_brake_bias = Column(Integer, nullable=True)
    engine_braking = Column(Integer, nullable=True)
    front_left_tyre_pressure = Column(Float, nullable=True)
    front_right_tyre_pressure = Column(Float, nullable=True)
    rear_left_tyre_pressure = Column(Float, nullable=True)
    rear_right_tyre_pressure = Column(Float, nullable=True)
    ballast = Column(Integer, nullable=True)
    fuel_load = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    participant = relationship("SessionParticipant", back_populates="setups")
    laps = relationship("Lap", back_populates="car_setup")


class Lap(Base):
    __tablename__ = "laps"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), nullable=False
    )
    car_setup_id = Column(Integer, ForeignKey("car_setups.id", ondelete="SET NULL"), nullable=True)
    lap_num = Column(Integer, nullable=False)
    lap_status = Column(String(32), default="active", nullable=False)
    lap_time_ms = Column(Integer, nullable=True)
    sector_1_ms = Column(Integer, nullable=True)
    sector_2_ms = Column(Integer, nullable=True)
    sector_3_ms = Column(Integer, nullable=True)
    is_valid = Column(Boolean, default=True, nullable=False)
    sector_1_valid = Column(Boolean, default=True, nullable=False)
    sector_2_valid = Column(Boolean, default=True, nullable=False)
    sector_3_valid = Column(Boolean, default=True, nullable=False)
    invalid_reason = Column(String(64), nullable=True)
    tyre_compound = Column(String(32), nullable=True)
    tyre_actual_compound = Column(String(32), nullable=True)
    tyre_age_laps = Column(Integer, nullable=True)
    start_position = Column(Integer, nullable=True)
    end_position = Column(Integer, nullable=True)
    gap_to_leader_ms = Column(Integer, nullable=True)
    gap_to_ahead_ms = Column(Integer, nullable=True)
    is_pit_in_lap = Column(Boolean, default=False, nullable=False)
    is_pit_out_lap = Column(Boolean, default=False, nullable=False)
    flashback_count = Column(Integer, default=0, nullable=False)
    started_session_time_ms = Column(Integer, nullable=True)
    ended_session_time_ms = Column(Integer, nullable=True)
    start_frame_id = Column(Integer, nullable=True)
    end_frame_id = Column(Integer, nullable=True)
    top_speed_kph = Column(Float, nullable=True)
    fuel_start_kg = Column(Float, nullable=True)
    fuel_end_kg = Column(Float, nullable=True)
    ers_deployed_kj = Column(Float, nullable=True)
    tyre_wear_fl_end_pct = Column(Float, nullable=True)
    tyre_wear_fr_end_pct = Column(Float, nullable=True)
    tyre_wear_rl_end_pct = Column(Float, nullable=True)
    tyre_wear_rr_end_pct = Column(Float, nullable=True)
    max_tyre_wear_pct = Column(Float, nullable=True)
    frame_count = Column(Integer, default=0, nullable=False)
    is_bookmarked = Column(Boolean, default=False, nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("session_participant_id", "lap_num", name="uq_participant_lap_num"),
        Index(
            "ix_laps_participant_valid_time",
            "session_participant_id",
            "is_valid",
            "lap_status",
            "lap_time_ms",
        ),
        CheckConstraint("lap_num >= 1", name="ck_laps_lap_num_positive"),
        CheckConstraint("flashback_count >= 0", name="ck_laps_flashback_nonneg"),
    )

    participant = relationship("SessionParticipant", back_populates="laps")
    car_setup = relationship("CarSetup", back_populates="laps")
    telemetry_frames = relationship(
        "TelemetryFrame", back_populates="lap", cascade="all, delete-orphan", passive_deletes=True
    )
    car_state_samples = relationship(
        "CarStateSample", back_populates="lap", cascade="all, delete-orphan", passive_deletes=True
    )


class TelemetryFrame(Base):
    """High-frequency (~20 Hz) driving trace for the player car."""

    __tablename__ = "telemetry_frames"

    id = Column(Integer, primary_key=True)
    lap_id = Column(Integer, ForeignKey("laps.id", ondelete="CASCADE"), nullable=False)
    sample_index = Column(Integer, nullable=False)
    frame_id = Column(Integer, nullable=True)
    session_time_ms = Column(Integer, nullable=True)
    lap_time_ms = Column(Integer, nullable=True)
    distance_m = Column(Float, nullable=True)
    speed_kph = Column(Float, nullable=True)
    engine_rpm = Column(Integer, nullable=True)
    gear = Column(Integer, nullable=True)
    throttle = Column(Float, nullable=True)
    brake = Column(Float, nullable=True)
    steer = Column(Float, nullable=True)
    g_force_lat = Column(Float, nullable=True)
    g_force_lon = Column(Float, nullable=True)
    world_x_m = Column(Float, nullable=True)
    world_y_m = Column(Float, nullable=True)
    world_z_m = Column(Float, nullable=True)
    drs_active = Column(Boolean, default=False, nullable=False)
    active_aero_mode = Column(Integer, nullable=True)
    overtake_active = Column(Boolean, default=False, nullable=False)
    ers_deploy_mode = Column(Integer, nullable=True)
    engine_power_mguk_kw = Column(Float, nullable=True)
    engine_power_ice_kw = Column(Float, nullable=True)

    __table_args__ = (
        UniqueConstraint("lap_id", "sample_index", name="uq_tf_lap_sample_index"),
        Index("ix_tf_lap_distance", "lap_id", "distance_m"),
        CheckConstraint("speed_kph IS NULL OR speed_kph >= 0.0", name="ck_tf_speed_nonneg"),
        CheckConstraint(
            "throttle IS NULL OR (throttle >= 0.0 AND throttle <= 1.0)", name="ck_tf_throttle_range"
        ),
        CheckConstraint(
            "brake IS NULL OR (brake >= 0.0 AND brake <= 1.0)", name="ck_tf_brake_range"
        ),
        CheckConstraint(
            "steer IS NULL OR (steer >= -1.0 AND steer <= 1.0)", name="ck_tf_steer_range"
        ),
        CheckConstraint("gear IS NULL OR (gear >= -1 AND gear <= 8)", name="ck_tf_gear_range"),
    )

    lap = relationship("Lap", back_populates="telemetry_frames")


class CarStateSample(Base):
    """Medium/low-frequency (~1 Hz) tyre, brake, energy, fuel, and damage state for the player car."""

    __tablename__ = "car_state_samples"

    id = Column(Integer, primary_key=True)
    lap_id = Column(Integer, ForeignKey("laps.id", ondelete="CASCADE"), nullable=False)
    sample_index = Column(Integer, nullable=False)
    frame_id = Column(Integer, nullable=True)
    session_time_ms = Column(Integer, nullable=True)
    lap_time_ms = Column(Integer, nullable=True)
    distance_m = Column(Float, nullable=True)
    tyre_wear_fl_pct = Column(Float, nullable=True)
    tyre_wear_fr_pct = Column(Float, nullable=True)
    tyre_wear_rl_pct = Column(Float, nullable=True)
    tyre_wear_rr_pct = Column(Float, nullable=True)
    tyre_surface_temp_fl_c = Column(Integer, nullable=True)
    tyre_surface_temp_fr_c = Column(Integer, nullable=True)
    tyre_surface_temp_rl_c = Column(Integer, nullable=True)
    tyre_surface_temp_rr_c = Column(Integer, nullable=True)
    tyre_inner_temp_fl_c = Column(Integer, nullable=True)
    tyre_inner_temp_fr_c = Column(Integer, nullable=True)
    tyre_inner_temp_rl_c = Column(Integer, nullable=True)
    tyre_inner_temp_rr_c = Column(Integer, nullable=True)
    brake_temp_fl_c = Column(Integer, nullable=True)
    brake_temp_fr_c = Column(Integer, nullable=True)
    brake_temp_rl_c = Column(Integer, nullable=True)
    brake_temp_rr_c = Column(Integer, nullable=True)
    tyre_pressure_fl_psi = Column(Float, nullable=True)
    tyre_pressure_fr_psi = Column(Float, nullable=True)
    tyre_pressure_rl_psi = Column(Float, nullable=True)
    tyre_pressure_rr_psi = Column(Float, nullable=True)
    ers_store_pct = Column(Float, nullable=True)
    ers_deployed_kj = Column(Float, nullable=True)
    ers_harvested_mguk_kj = Column(Float, nullable=True)
    ers_deploy_mode = Column(Integer, nullable=True)
    fuel_remaining_kg = Column(Float, nullable=True)
    fuel_remaining_laps = Column(Float, nullable=True)
    fuel_mix = Column(Integer, nullable=True)
    front_left_wing_damage = Column(Integer, nullable=True)
    front_right_wing_damage = Column(Integer, nullable=True)
    rear_wing_damage = Column(Integer, nullable=True)
    floor_damage = Column(Integer, nullable=True)
    diffuser_damage = Column(Integer, nullable=True)
    sidepod_damage = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("lap_id", "sample_index", name="uq_css_lap_sample_index"),
        Index("ix_css_lap_distance", "lap_id", "distance_m"),
    )

    lap = relationship("Lap", back_populates="car_state_samples")


class SessionResult(Base):
    __tablename__ = "session_results"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    grid_position = Column(Integer, nullable=True)
    finish_position = Column(Integer, nullable=True)
    classification_position = Column(Integer, nullable=True)
    laps_completed = Column(Integer, nullable=True)
    num_pit_stops = Column(Integer, nullable=True)
    num_penalties = Column(Integer, nullable=True)
    total_time_ms = Column(BigInteger, nullable=True)
    best_lap_time_ms = Column(Integer, nullable=True)
    points_awarded = Column(Float, default=0.0, nullable=False)
    penalty_time_ms = Column(Integer, default=0, nullable=False)
    result_status = Column(String(32), default="finished", nullable=False)
    result_reason = Column(String(64), nullable=True)
    is_fastest_lap = Column(Boolean, default=False, nullable=False)

    participant = relationship("SessionParticipant", back_populates="result")


class TyreStint(Base):
    __tablename__ = "tyre_stints"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), nullable=False
    )
    stint_number = Column(Integer, nullable=False)
    compound = Column(String(32), nullable=True)
    visual_compound = Column(String(32), nullable=True)
    start_lap = Column(Integer, nullable=True)
    end_lap = Column(Integer, nullable=True)
    starting_wear_pct = Column(Float, nullable=True)
    ending_wear_pct = Column(Float, nullable=True)
    is_new_tyre = Column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint("session_participant_id", "stint_number", name="uq_participant_stint_num"),
    )

    participant = relationship("SessionParticipant", back_populates="stints")


class PitStop(Base):
    __tablename__ = "pit_stops"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lap_num = Column(Integer, nullable=False)
    pit_entry_session_time_ms = Column(Integer, nullable=True)
    pit_exit_session_time_ms = Column(Integer, nullable=True)
    stationary_time_ms = Column(Integer, nullable=True)
    total_pit_lane_time_ms = Column(Integer, nullable=True)
    tyre_stint_before_id = Column(Integer, ForeignKey("tyre_stints.id", ondelete="SET NULL"), nullable=True)
    tyre_stint_after_id = Column(Integer, ForeignKey("tyre_stints.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (
        UniqueConstraint("session_participant_id", "lap_num", name="uq_participant_pit_lap"),
    )

    participant = relationship("SessionParticipant", back_populates="pit_stops")


class Penalty(Base):
    __tablename__ = "penalties"

    id = Column(Integer, primary_key=True)
    session_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lap_num = Column(Integer, nullable=True)
    session_time_ms = Column(Integer, nullable=True)
    penalty_type = Column(String(64), nullable=True)
    infringement_type = Column(String(96), nullable=True)
    time_seconds = Column(Float, nullable=True)
    position_penalty = Column(Integer, nullable=True)
    served = Column(Boolean, default=False, nullable=False)
    notes = Column(Text, nullable=True)

    participant = relationship("SessionParticipant", back_populates="penalties")


class SessionCondition(Base):
    __tablename__ = "session_conditions"

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    sample_index = Column(Integer, nullable=False)
    session_time_ms = Column(Integer, nullable=True)
    weather_code = Column(Integer, nullable=True)
    weather_name = Column(String(32), nullable=True)
    air_temp_c = Column(Float, nullable=True)
    track_temp_c = Column(Float, nullable=True)
    rain_percentage = Column(Float, nullable=True)
    safety_car_status = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("session_id", "sample_index", name="uq_session_condition_sample"),
    )

    session = relationship("Session", back_populates="conditions")


class RaceEvent(Base):
    """Structured session events from F1 UDP Packet 3 (SC, VSC, Red Flags, Overtakes, Penalties, Flashbacks, etc.)."""

    __tablename__ = "race_events"

    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    session_time_ms = Column(Integer, nullable=True)
    lap_num = Column(Integer, nullable=True)
    event_code = Column(String(32), nullable=False)
    participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="SET NULL"), nullable=True
    )
    other_participant_id = Column(
        Integer, ForeignKey("session_participants.id", ondelete="SET NULL"), nullable=True
    )
    payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_race_events_session_time", "session_id", "session_time_ms"),
        Index("ix_race_events_session_code", "session_id", "event_code"),
    )

    session = relationship("Session", back_populates="race_events")
    participant = relationship("SessionParticipant", foreign_keys=[participant_id])
    other_participant = relationship("SessionParticipant", foreign_keys=[other_participant_id])


class PitWallLayout(Base):
    """Saved customizable Live Pit Wall page layout (freeform widget grid, fit mode, auto-switch rules)."""

    __tablename__ = "pit_wall_layouts"

    id = Column(Integer, primary_key=True)
    slug = Column(String(80), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    fit_mode = Column(String(24), default="fit", nullable=False)  # "fit" (zero-scroll) | "scroll"
    auto_switch_rule = Column(String(32), nullable=True)  # None | "race" | "quali" | "practice" | "time_trial"
    grid_cols = Column(Integer, default=12, nullable=False)
    grid_rows = Column(Integer, default=8, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False, index=True)
    is_builtin = Column(Boolean, default=False, nullable=False)
    layout_json = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint("fit_mode IN ('fit', 'scroll')", name="ck_pitwall_fit_mode"),
        CheckConstraint("grid_cols >= 4 AND grid_cols <= 24", name="ck_pitwall_grid_cols"),
        CheckConstraint("grid_rows >= 2 AND grid_rows <= 32", name="ck_pitwall_grid_rows"),
    )


class ListenerSettings(Base):
    """Singleton persisted UDP telemetry listener configuration (overrides env defaults when saved)."""

    __tablename__ = "listener_settings"

    id = Column(Integer, primary_key=True, default=1)
    udp_host = Column(String(64), default="0.0.0.0", nullable=False)
    udp_port = Column(Integer, default=20777, nullable=False)
    allowed_sender_ip = Column(String(64), nullable=True)
    display_host_ip = Column(String(64), nullable=True)
    raw_capture_enabled = Column(Boolean, default=False, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_listener_settings_singleton"),
        CheckConstraint("udp_port >= 1 AND udp_port <= 65535", name="ck_listener_settings_udp_port"),
    )
