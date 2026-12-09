# F1 Telemetry & League Hub Database Schema

This document details the relational database schema for the **F1 Telemetry & League Hub** application (SQLite database `f1_telemetry_v2.db`). The schema handles high-frequency (20Hz) UDP telemetry frames, lap summaries, session metadata, participant scoping, race strategy (stints, pit stops, penalties), changing weather conditions, and multi-season league management.

---

## 📐 Entity Relationship & Hierarchy

```mermaid
erDiagram
    LEAGUES ||--o{ SEASONS : "contains"
    SEASONS ||--o{ EVENTS : "schedules"
    SEASONS ||--o{ SEASON_ENTRIES : "registers"
    DRIVERS ||--o{ SEASON_ENTRIES : "enters"

    TRACKS ||--o{ EVENTS : "hosts"
    EVENTS ||--o{ SESSIONS : "contains"
    TRACKS ||--o{ SESSIONS : "recorded at"

    SESSIONS ||--o{ SESSION_PARTICIPANTS : "includes"
    DRIVERS ||--o{ SESSION_PARTICIPANTS : "participates as"
    TEAMS ||--o{ SESSION_PARTICIPANTS : "represents"

    SESSION_PARTICIPANTS ||--o{ LAPS : "completes"
    LAPS ||--o{ TELEMETRY_FRAMES : "contains"

    SESSION_PARTICIPANTS ||--o{ TYRE_STINTS : "uses"
    SESSION_PARTICIPANTS ||--o{ PIT_STOPS : "makes"
    SESSION_PARTICIPANTS ||--o| SESSION_RESULTS : "receives"
    SESSION_PARTICIPANTS ||--o{ PENALTIES : "receives"
    SESSION_PARTICIPANTS ||--o{ CAR_SETUPS : "uses"

    SESSIONS ||--o{ SESSION_CONDITIONS : "observes"
```

---

## 🗂️ Detailed Table Specifications

### 1. `leagues`
Top-level competitive leagues or game modes (e.g. *Solo Career*, *Sunday League*).

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique league ID |
| `name` | String | Indexed | Name of the league |
| `description` | String | Nullable | Description or rules |
| `created_at` | DateTime | Default Current Timestamp | Creation timestamp |

### 2. `seasons`
Individual seasons within a league.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique season ID |
| `league_id` | Integer | Foreign Key (`leagues.id`) | Parent league |
| `name` | String | Indexed | Season title (e.g. `"Season 1"`) |
| `season_number` | Integer | Nullable | Ordinal season number |
| `game_year` | String | Nullable | Game version (e.g. `"F1 25"`) |
| `scoring_system_id` | Integer | Foreign Key (`scoring_systems.id`), Nullable | Points system used |
| `start_date` | Date | Nullable | Season start date |
| `end_date` | Date | Nullable | Season end date |
| `status` | String | Nullable | Status (`'active'`, `'completed'`, `'upcoming'`) |

### 3. `events`
Grand Prix race events hosted within a season.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique event ID |
| `season_id` | Integer | Foreign Key (`seasons.id`) | Parent season |
| `track_id` | Integer | Foreign Key (`tracks.id`), Nullable | Track hosting event |
| `name` | String | Indexed | Event title (e.g. `"Belgian Grand Prix"`) |
| `round_number` | Integer | Nullable | Round index in season |
| `scheduled_date` | DateTime | Nullable | Scheduled event date |
| `status` | String | Nullable | Status (`'scheduled'`, `'completed'`) |

### 4. `tracks`
Normalized track metadata and layout definitions.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique track ID |
| `game_track_id` | Integer | Unique, Indexed | F1 UDP track enum ID |
| `slug` | String | Unique, Indexed | String slug (e.g. `'spa'`, `'monaco'`) |
| `name` | String | Indexed | Full track name (e.g. `"Circuit de Spa-Francorchamps"`) |
| `country` | String | Nullable | Country name |
| `layout_name` | String | Nullable | Layout classification (e.g. `"Grand Prix"`, `"Short"`) |
| `length_m` | Float | Nullable | Track length in meters |
| `sector_1_end_m` | Float | Nullable | Sector 1 split distance mark |
| `sector_2_end_m` | Float | Nullable | Sector 2 split distance mark |
| `map_version` | String | Nullable | Track map version identifier |

### 5. `teams`
Normalized Formula 1 and custom constructor teams.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique team ID |
| `game_team_id` | Integer | Unique, Nullable | Game UDP team ID |
| `name` | String | Indexed | Official team name (e.g. `"Red Bull Racing"`) |
| `short_name` | String | Nullable | Abbreviated name (e.g. `"RBR"`) |
| `color_hex` | String | Nullable | Primary team color hex code (e.g. `"#3671C6"`) |

### 6. `drivers`
Global registry of unique human and AI drivers.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique driver ID |
| `display_name` | String | Indexed | Primary display name |
| `normalized_name` | String | Indexed | Search-normalized lowercase name |
| `platform` | String | Nullable | Platform (`'PS5'`, `'PC'`, `'Xbox'`) |
| `platform_user_id` | String | Nullable | Platform UID |
| `is_ai` | Boolean | Default `False` | Flag indicating AI bot driver |
| `created_at` | DateTime | Default Current Timestamp | Record creation timestamp |
| `updated_at` | DateTime | Default Current Timestamp | Record update timestamp |

### 7. `season_entries`
Season registration entries linking drivers to teams for a season.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Entry ID |
| `season_id` | Integer | Foreign Key (`seasons.id`) | Target season |
| `driver_id` | Integer | Foreign Key (`drivers.id`) | Target driver |
| `team_id` | Integer | Foreign Key (`teams.id`), Nullable | Assigned team |
| `car_number` | Integer | Nullable | Driver race number |
| `entry_status` | String | Nullable | Status (`'active'`, `'reserve'`, `'withdrawn'`) |

### 8. `sessions`
Individual telemetry sessions captured from F1 game UDP data.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique internal session ID |
| `event_id` | Integer | Foreign Key (`events.id`), Nullable | Parent event reference |
| `track_id` | Integer | Foreign Key (`tracks.id`), Nullable | Detected track reference |
| `session_uid` | String | Unique, Indexed | 64-bit uint session UID string |
| `session_type` | String | Nullable | Session type (`'Race'`, `'Qualifying'`, `'Time Trial'`) |
| `session_type_code` | Integer | Nullable | Raw UDP session type code |
| `started_at` | DateTime | Nullable | Session start timestamp |
| `ended_at` | DateTime | Nullable | Session end timestamp |
| `game_year` | String | Nullable | F1 game year |
| `packet_format` | Integer | Nullable | Packet format year (e.g. `2025`) |
| `packet_version` | Integer | Nullable | Packet version |
| `weather_start` | String | Nullable | Starting weather |
| `air_temp_start_c` | Float | Nullable | Ambient temperature in °C |
| `track_temp_start_c` | Float | Nullable | Track surface temperature in °C |
| `total_laps` | Integer | Nullable | Total session lap count |
| `track_length_m` | Float | Nullable | Track length in meters |
| `formula_type` | Integer | Nullable | Formula classification |
| `network_game` | Boolean | Default `False` | Online multiplayer flag |
| `capture_status` | String | Default `'completed'` | Status (`'active'`, `'completed'`, `'interrupted'`) |
| `created_at` | DateTime | Default Current Timestamp | Session record creation time |

### 9. `session_participants`
Scoped participation records mapping drivers and cars to a specific telemetry session.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Participant entry ID |
| `session_id` | Integer | Foreign Key (`sessions.id`) | Target session |
| `driver_id` | Integer | Foreign Key (`drivers.id`), Nullable | Driver reference |
| `car_index` | Integer | Indexed | Lobby car slot (`0`..`21`) |
| `team_id` | Integer | Foreign Key (`teams.id`), Nullable | Team reference |
| `team_name_raw` | String | Nullable | Raw team name string from UDP |
| `race_number` | Integer | Nullable | Car race number |
| `is_player` | Boolean | Default `False` | Flag indicating player car |
| `is_ai` | Boolean | Default `False` | Flag indicating AI car |
| `platform` | String | Nullable | Participant platform |
| `network_id` | String | Nullable | Network ID |
| `telemetry_restricted` | Boolean | Default `False` | Public/restricted telemetry flag |
| `created_at` | DateTime | Default Current Timestamp | Record creation time |

### 10. `laps`
Lap time summaries completed by a session participant.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique lap ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`) | Participant parent reference |
| `lap_num` | Integer | Indexed | Lap sequence index (`1`, `2`, `3`...) |
| `lap_status` | String | Default `'completed'` | Status (`'active'`, `'completed'`, `'invalid'`, `'abandoned'`) |
| `lap_time_ms` | Integer | Nullable | Lap time in milliseconds |
| `sector_1_ms` | Integer | Nullable | Sector 1 split time in milliseconds |
| `sector_2_ms` | Integer | Nullable | Sector 2 split time in milliseconds |
| `sector_3_ms` | Integer | Nullable | Sector 3 split time in milliseconds |
| `tyre_compound` | String | Nullable | Tire compound (`'Soft'`, `'Medium'`, `'Hard'`, `'Inter'`, `'Wet'`) |
| `tyre_age_laps` | Integer | Nullable | Age of tire set in laps |
| `is_valid` | Boolean | Default `True` | Lap validity indicator |
| `invalid_reason` | String | Nullable | Reason for invalidation (e.g. `'track_limits'`) |
| `started_session_time_ms` | Integer | Nullable | Session time at lap start |
| `ended_session_time_ms` | Integer | Nullable | Session time at lap completion |
| `start_frame_id` | Integer | Nullable | Starting UDP frame ID |
| `end_frame_id` | Integer | Nullable | Ending UDP frame ID |
| `top_speed_kph` | Float | Nullable | Maximum speed recorded during lap |
| `created_at` | DateTime | Default Current Timestamp | Record creation time |

### 11. `telemetry_frames`
High-frequency (20Hz downsampled) telemetry samples associated with a specific lap.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Unique telemetry frame ID |
| `lap_id` | Integer | Foreign Key (`laps.id`) | Parent lap reference |
| `sample_index` | Integer | Indexed | Monotonic sample index within lap (`0`, `1`, `2`...) |
| `frame_id` | Integer | Nullable | In-game frame counter |
| `session_time_ms` | Integer | Nullable | Elapsed session time in ms |
| `lap_time_ms` | Integer | Nullable | Elapsed lap time in ms |
| `distance_m` | Float | Nullable | Lap distance along track in meters |
| `speed_kph` | Float | Nullable | Vehicle speed in km/h |
| `gear` | Integer | Nullable | Transmission gear (`-1`..`8`) |
| `throttle` | Float | Nullable | Throttle input (`0.0`..`1.0`) |
| `brake` | Float | Nullable | Brake input (`0.0`..`1.0`) |
| `steer` | Float | Nullable | Steering input (`-1.0`..`1.0`) |
| `world_x_m` | Float | Nullable | World X-axis spatial coordinate in meters |
| `world_y_m` | Float | Nullable | World Y-axis spatial coordinate in meters |
| `world_z_m` | Float | Nullable | World Z-axis spatial coordinate in meters |
| `tyre_wear_rl_pct` | Float | Nullable | Rear-Left tire wear percentage |
| `tyre_wear_rr_pct` | Float | Nullable | Rear-Right tire wear percentage |
| `tyre_wear_fl_pct` | Float | Nullable | Front-Left tire wear percentage |
| `tyre_wear_fr_pct` | Float | Nullable | Front-Right tire wear percentage |
| `ers_store_pct` | Float | Nullable | ERS battery percentage |
| `ers_deployed_kj` | Float | Nullable | ERS deployed energy in kJ |
| `fuel_remaining_kg` | Float | Nullable | Remaining fuel in kg |
| `drs_active` | Boolean | Default `False` | DRS open status |

### 12. `session_results`
Official session classification and standings.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Result ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`), Unique | Target participant |
| `grid_position` | Integer | Nullable | Starting grid position |
| `finish_position` | Integer | Nullable | Finishing position |
| `classification_position` | Integer | Nullable | Official classified position |
| `laps_completed` | Integer | Nullable | Total laps completed |
| `total_time_ms` | Integer | Nullable | Total race time in ms |
| `best_lap_time_ms` | Integer | Nullable | Personal best lap time in ms |
| `points_awarded` | Float | Nullable | Points scored in session |
| `penalty_time_ms` | Integer | Nullable | Total accumulated penalty time in ms |
| `result_status` | String | Nullable | Status (`'finished'`, `'dnf'`, `'dsq'`, `'retired'`) |
| `is_fastest_lap` | Boolean | Default `False` | Flag if participant held overall fastest lap |

### 13. `tyre_stints`
Tire compound usage per participant.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Stint ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`) | Target participant |
| `stint_number` | Integer | Nullable | Stint index (`1`, `2`...) |
| `compound` | String | Nullable | Actual compound (`'Soft'`, `'Medium'`, `'Hard'`, `'Inter'`, `'Wet'`) |
| `visual_compound` | String | Nullable | Visual compound color code |
| `start_lap` | Integer | Nullable | Starting lap number |
| `end_lap` | Integer | Nullable | Ending lap number |
| `starting_wear_pct` | Float | Nullable | Wear percentage at stint start |
| `ending_wear_pct` | Float | Nullable | Wear percentage at stint end |
| `is_new_tyre` | Boolean | Default `True` | Flag indicating new vs used tire set |

### 14. `pit_stops`
Pit stop duration and stint changes.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Pit stop ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`) | Target participant |
| `lap_num` | Integer | Nullable | Lap number on which pit stop occurred |
| `pit_entry_session_time_ms` | Integer | Nullable | Session time at pit entry |
| `pit_exit_session_time_ms` | Integer | Nullable | Session time at pit exit |
| `stationary_time_ms` | Integer | Nullable | Stationary pit stop time in ms |
| `total_pit_lane_time_ms` | Integer | Nullable | Total pit lane transit time in ms |
| `tyre_stint_before_id` | Integer | Foreign Key (`tyre_stints.id`), Nullable | Pre-pit stint |
| `tyre_stint_after_id` | Integer | Foreign Key (`tyre_stints.id`), Nullable | Post-pit stint |

### 15. `penalties`
In-game penalties and stewards decisions.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Penalty ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`) | Target participant |
| `lap_num` | Integer | Nullable | Lap number penalty occurred |
| `penalty_type` | String | Nullable | Penalty classification (e.g. `'time_penalty'`) |
| `infringement_type` | String | Nullable | Infringement (e.g. `'corner_cutting'`, `'speeding_in_pitlane'`) |
| `time_seconds` | Float | Nullable | Time penalty duration in seconds |
| `position_penalty` | Integer | Nullable | Grid or position penalty |
| `served` | Boolean | Default `False` | Penalty served flag |
| `notes` | String | Nullable | Additional notes |

### 16. `session_conditions`
Low-frequency environmental and track surface samples recorded throughout a session.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Condition sample ID |
| `session_id` | Integer | Foreign Key (`sessions.id`) | Target session |
| `sample_index` | Integer | Nullable | Sample index |
| `session_time_ms` | Integer | Nullable | Session time in ms |
| `weather_code` | Integer | Nullable | UDP weather code |
| `air_temp_c` | Float | Nullable | Air temperature in °C |
| `track_temp_c` | Float | Nullable | Track surface temperature in °C |
| `rain_percentage` | Float | Nullable | Rain percentage (`0`..`100`) |

### 17. `car_setups`
Captured vehicle setup configurations per participant.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Setup ID |
| `session_participant_id` | Integer | Foreign Key (`session_participants.id`) | Target participant |
| `captured_session_time_ms` | Integer | Nullable | Capture timestamp in session ms |
| `front_wing` | Integer | Nullable | Front wing aero setting |
| `rear_wing` | Integer | Nullable | Rear wing aero setting |
| `on_throttle_diff` | Integer | Nullable | On-throttle differential % |
| `off_throttle_diff` | Integer | Nullable | Off-throttle differential % |
| `front_camber` | Float | Nullable | Front camber angle |
| `rear_camber` | Float | Nullable | Rear camber angle |
| `front_toe` | Float | Nullable | Front toe angle |
| `rear_toe` | Float | Nullable | Rear toe angle |
| `front_suspension` | Integer | Nullable | Front suspension stiffness |
| `rear_suspension` | Integer | Nullable | Rear suspension stiffness |
| `front_anti_roll_bar` | Integer | Nullable | Front anti-roll bar stiffness |
| `rear_anti_roll_bar` | Integer | Nullable | Rear anti-roll bar stiffness |
| `front_ride_height` | Integer | Nullable | Front ride height |
| `rear_ride_height` | Integer | Nullable | Rear ride height |
| `brake_pressure` | Integer | Nullable | Brake pressure percentage |
| `front_brake_bias` | Integer | Nullable | Front brake bias percentage |
| `front_left_tyre_pressure` | Float | Nullable | FL tire pressure (PSI) |
| `front_right_tyre_pressure` | Float | Nullable | FR tire pressure (PSI) |
| `rear_left_tyre_pressure` | Float | Nullable | RL tire pressure (PSI) |
| `rear_right_tyre_pressure` | Float | Nullable | RR tire pressure (PSI) |

### 18. `scoring_systems`
Championship scoring system configurations.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Scoring system ID |
| `name` | String | Indexed | System name (e.g. `"F1 2025 Standard"`) |
| `fastest_lap_points` | Float | Default `0.0` | Points awarded for fastest lap |
| `fastest_lap_min_position` | Integer | Default `10` | Minimum finish position eligible for FL point |
| `pole_position_points` | Float | Default `0.0` | Points awarded for pole position |

### 19. `scoring_positions`
Position-by-position point allocations per scoring system.

| Column Name | Data Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `id` | Integer | Primary Key, Indexed | Scoring position entry ID |
| `scoring_system_id` | Integer | Foreign Key (`scoring_systems.id`) | Parent scoring system |
| `position` | Integer | Nullable | Finishing position (`1`, `2`, `3`...) |
| `points` | Float | Nullable | Points allocated |
