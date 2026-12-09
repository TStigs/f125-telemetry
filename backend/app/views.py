"""Read-only analytical SQL views for direct querying in SQLite, Python, R, or PostgreSQL."""

from sqlalchemy import text

VIEW_DEFINITIONS: list[tuple[str, str]] = [
    (
        "v_player_laps",
        """
        CREATE VIEW v_player_laps AS
        SELECT
            l.id AS lap_id,
            l.lap_num,
            l.lap_status,
            l.lap_time_ms,
            l.sector_1_ms,
            l.sector_2_ms,
            l.sector_3_ms,
            l.is_valid,
            l.sector_1_valid,
            l.sector_2_valid,
            l.sector_3_valid,
            l.tyre_compound,
            l.tyre_actual_compound,
            l.tyre_age_laps,
            l.start_position,
            l.end_position,
            l.gap_to_leader_ms,
            l.gap_to_ahead_ms,
            l.is_pit_in_lap,
            l.is_pit_out_lap,
            l.flashback_count,
            l.top_speed_kph,
            l.fuel_start_kg,
            l.fuel_end_kg,
            l.ers_deployed_kj,
            l.tyre_wear_fl_end_pct,
            l.tyre_wear_fr_end_pct,
            l.tyre_wear_rl_end_pct,
            l.tyre_wear_rr_end_pct,
            l.max_tyre_wear_pct,
            l.frame_count,
            l.car_setup_id,
            l.is_bookmarked,
            l.notes AS lap_notes,
            sp.id AS session_participant_id,
            sp.car_index,
            sp.race_number,
            COALESCE(d.display_name, sp.driver_name_raw, 'Player') AS driver_name,
            COALESCE(t.name, sp.team_name_raw) AS team_name,
            s.id AS session_id,
            s.session_uid,
            s.session_type,
            s.game_mode,
            s.game_year,
            s.packet_format,
            s.ai_difficulty,
            s.weather_start,
            s.track_temp_start_c,
            s.air_temp_start_c,
            s.started_at AS session_started_at,
            s.is_archived AS session_archived,
            tr.id AS track_id,
            tr.slug AS track_slug,
            tr.name AS track_name,
            e.id AS event_id,
            COALESCE(e.custom_name, e.name) AS event_name,
            e.round_number,
            sn.id AS season_id,
            COALESCE(sn.custom_name, sn.name) AS season_name
        FROM laps l
        JOIN session_participants sp ON sp.id = l.session_participant_id
        JOIN sessions s ON s.id = sp.session_id
        LEFT JOIN drivers d ON d.id = sp.driver_id
        LEFT JOIN teams t ON t.id = sp.team_id
        LEFT JOIN tracks tr ON tr.id = s.track_id
        LEFT JOIN events e ON e.id = s.event_id
        LEFT JOIN seasons sn ON sn.id = e.season_id
        WHERE sp.is_player = TRUE
        """,
    ),
    (
        "v_race_stints",
        """
        CREATE VIEW v_race_stints AS
        SELECT
            ts.id AS stint_id,
            ts.stint_number,
            ts.compound AS actual_compound,
            ts.visual_compound,
            ts.start_lap,
            ts.end_lap,
            CASE
                WHEN ts.start_lap IS NOT NULL AND ts.end_lap IS NOT NULL AND ts.end_lap >= ts.start_lap
                THEN (ts.end_lap - ts.start_lap + 1)
                ELSE NULL
            END AS stint_laps,
            ts.starting_wear_pct,
            ts.ending_wear_pct,
            ts.is_new_tyre,
            sp.id AS session_participant_id,
            sp.car_index,
            sp.is_player,
            sp.is_ai,
            COALESCE(d.display_name, sp.driver_name_raw, 'Unknown Driver') AS driver_name,
            COALESCE(t.name, sp.team_name_raw, 'Unknown Team') AS team_name,
            t.color_hex AS team_color_hex,
            sr.finish_position,
            sr.grid_position,
            sr.result_status,
            s.id AS session_id,
            s.session_uid,
            s.session_type,
            s.total_laps,
            tr.name AS track_name
        FROM tyre_stints ts
        JOIN session_participants sp ON sp.id = ts.session_participant_id
        JOIN sessions s ON s.id = sp.session_id
        LEFT JOIN drivers d ON d.id = sp.driver_id
        LEFT JOIN teams t ON t.id = sp.team_id
        LEFT JOIN session_results sr ON sr.session_participant_id = sp.id
        LEFT JOIN tracks tr ON tr.id = s.track_id
        """,
    ),
    (
        "v_season_standings",
        """
        CREATE VIEW v_season_standings AS
        SELECT
            sn.id AS season_id,
            COALESCE(sn.custom_name, sn.name) AS season_name,
            sn.game_year,
            sp.driver_id,
            COALESCE(d.display_name, sp.driver_name_raw, 'Unknown Driver') AS driver_name,
            MAX(CASE WHEN sp.is_player = TRUE THEN 1 ELSE 0 END) AS is_player,
            MAX(COALESCE(t.name, sp.team_name_raw)) AS latest_team_name,
            COUNT(sr.id) AS races_entered,
            SUM(COALESCE(sr.points_awarded, 0.0)) AS total_points,
            SUM(CASE WHEN sr.classification_position = 1 AND s.session_type LIKE 'Race%' THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN sr.classification_position <= 3 AND s.session_type LIKE 'Race%' THEN 1 ELSE 0 END) AS podiums,
            SUM(CASE WHEN sr.grid_position = 1 AND s.session_type LIKE 'Race%' THEN 1 ELSE 0 END) AS poles,
            SUM(CASE WHEN sr.is_fastest_lap = TRUE THEN 1 ELSE 0 END) AS fastest_laps,
            SUM(CASE WHEN sr.result_status IN ('dnf', 'retired', 'dsq') THEN 1 ELSE 0 END) AS dnfs
        FROM session_results sr
        JOIN session_participants sp ON sp.id = sr.session_participant_id
        JOIN sessions s ON s.id = sp.session_id
        JOIN events e ON e.id = s.event_id
        JOIN seasons sn ON sn.id = e.season_id
        LEFT JOIN drivers d ON d.id = sp.driver_id
        LEFT JOIN teams t ON t.id = sp.team_id
        WHERE s.is_archived = FALSE
          AND e.is_archived = FALSE
        GROUP BY
            sn.id,
            COALESCE(sn.custom_name, sn.name),
            sn.game_year,
            sp.driver_id,
            COALESCE(d.display_name, sp.driver_name_raw, 'Unknown Driver')
        """,
    ),
]


def create_views(connection) -> None:
    for name, ddl in VIEW_DEFINITIONS:
        connection.execute(text(f"DROP VIEW IF EXISTS {name}"))
        connection.execute(text(ddl))


def drop_views(connection) -> None:
    for name, _ in reversed(VIEW_DEFINITIONS):
        connection.execute(text(f"DROP VIEW IF EXISTS {name}"))
