# F1 Telemetry & League Hub: Scalable Database Schema

## Recommended Design Principle

Build the database around three distinct concerns:

```text
Competition structure
League → Season → Event → Session

Session observations
Session → Participant → Lap → Telemetry samples

Analysis context
Track, setup, stint, results, penalties, conditions
```

The central relationship should be:

```text
sessions
  └── session_participants
        ├── laps
        │     └── telemetry_frames
        ├── tyre_stints
        ├── pit_stops
        └── session_results
```

This is stronger than connecting laps independently to both `sessions` and `drivers`.

---

# 1. Core Schema Changes

## A. Make `session_participants` the Parent of Laps

Current design:

```text
laps
- session_id
- driver_id
```

Recommended:

```text
laps
- session_participant_id
```

The participant row already identifies:

- the session;
- the driver;
- the car index;
- the team;
- whether the participant is the player.

This prevents a lap from being assigned to a driver who was not actually in the session.

Recommended constraint:

```sql
UNIQUE (session_participant_id, lap_num)
```

---

## B. Add a Proper `tracks` Table

Track identity should not be stored only as text on `events`.

```text
tracks
-------
id
game_track_id
slug
name
country
layout_name
length_m
sector_1_end_m
sector_2_end_m
map_version
```

Both events and sessions can reference it:

```text
events.track_id
sessions.track_id
```

This distinction is useful:

- `events.track_id` is the scheduled track;
- `sessions.track_id` is the track actually detected from telemetry.

The track table will support:

- lap filtering;
- personal bests;
- track maps;
- distance normalization;
- sector analysis;
- future leaderboards.

---

## C. Expand `sessions`

A session needs enough metadata to make laps comparable.

Recommended fields:

```text
sessions
--------
id
event_id
track_id
session_uid
session_type
session_type_code
started_at
ended_at
game_year
packet_format
packet_version
weather_start
air_temp_start_c
track_temp_start_c
total_laps
track_length_m
formula_type
network_game
capture_status
created_at
```

Important fields include:

### `game_year`

Examples:

```text
F1 25
F1 26
```

Telemetry packet formats and game physics can differ between editions.

### `capture_status`

Suggested values:

```text
active
completed
interrupted
imported
corrupted
```

This helps distinguish a complete race from a session where telemetry stopped halfway through.

### `started_at`

Store one absolute timestamp for the session. Individual frames can then use integer session-relative times instead of repeating ISO timestamps.

---

# 2. Drivers and Identities

## Current Concern

This is risky:

```text
drivers.name UNIQUE
```

Display names are not reliable identifiers.

Two users may have the same name, and one user may change their display name.

## Recommended Structure

```text
drivers
-------
id
display_name
normalized_name
platform
platform_user_id
is_ai
created_at
updated_at
```

Only apply strong uniqueness where a stable platform identifier exists:

```sql
UNIQUE (platform, platform_user_id)
```

For AI drivers or unidentified players, duplicates may need to be allowed.

## Remove Global Team and Player Fields

These should generally not live on `drivers`:

```text
drivers.team
drivers.is_player
```

They are session-specific.

Keep them on:

```text
session_participants.team_id
session_participants.is_player
```

A driver may change teams between sessions or seasons.

---

# 3. Session Participants

Recommended structure:

```text
session_participants
--------------------
id
session_id
driver_id
car_index
team_id
team_name_raw
race_number
is_player
is_ai
platform
network_id
telemetry_restricted
created_at
```

Recommended constraints:

```sql
UNIQUE (session_id, car_index)
```

Optionally:

```sql
UNIQUE (session_id, driver_id)
```

The second constraint should only be used if reconnects and participant substitutions cannot produce duplicate driver records within one session.

`team_name_raw` can preserve the exact label received from the game, while `team_id` points to a normalized team record.

---

# 4. Lap Summaries

Recommended structure:

```text
laps
----
id
session_participant_id
lap_num
lap_status
lap_time_ms
sector_1_ms
sector_2_ms
sector_3_ms
tyre_compound
tyre_age_laps
is_valid
invalid_reason
started_session_time_ms
ended_session_time_ms
start_frame_id
end_frame_id
top_speed_kph
created_at
```

## Use Integer Milliseconds

These should be integers:

```text
lap_time_ms
sector_1_ms
sector_2_ms
sector_3_ms
```

There is little value in storing millisecond-based times as floating point.

## `lap_status`

Suggested values:

```text
active
completed
abandoned
incomplete
invalid
```

This matters because telemetry frames arrive before the final lap time is known.

The ingestion process can:

1. create an active lap;
2. attach telemetry frames;
3. finalize the lap when the finish line is crossed.

## `invalid_reason`

Examples:

```text
track_limits
collision
flashback
pit_entry
incomplete_capture
manual_exclusion
```

A boolean alone does not explain why a lap should be excluded.

---

# 5. Telemetry Frames

Recommended structure:

```text
telemetry_frames
----------------
id
lap_id
sample_index
frame_id
session_time_ms
lap_time_ms
distance_m
speed_kph
gear
throttle
brake
steer
world_x_m
world_y_m
world_z_m
tyre_wear_rl_pct
tyre_wear_rr_pct
tyre_wear_fl_pct
tyre_wear_fr_pct
ers_store_pct
ers_deployed_kj
fuel_remaining_kg
drs_active
```

Not every field is necessary for the first implementation, but the structure should allow additional channels.

## Add `sample_index`

`frame_id` is the game’s frame counter. It may not be safe as the only ordering field because of:

- flashbacks;
- reconnects;
- game restarts;
- duplicate packets;
- counter resets.

Use:

```text
sample_index
```

as a monotonically increasing index within the lap.

Recommended constraint:

```sql
UNIQUE (lap_id, sample_index)
```

Keep `frame_id` for debugging and packet tracing.

## Replace Timestamp Strings

Instead of:

```text
timestamp TEXT
```

prefer:

```text
session_time_ms INTEGER
```

The absolute timestamp can be reconstructed from:

```text
sessions.started_at + telemetry_frames.session_time_ms
```

This saves considerable storage.

## Add Y Coordinate

Even though the first track map may use X and Z, storing Y now supports:

- elevation profiles;
- gradient analysis;
- possible 3D maps;
- more complete spatial reconstruction.

---

# 6. Tables Needed for the Agreed Product

The original schema is missing several tables required by the core feature set.

## A. `session_results`

This stores official classification rather than trying to infer everything from lap rows.

```text
session_results
---------------
id
session_participant_id
grid_position
finish_position
classification_position
laps_completed
total_time_ms
best_lap_time_ms
points_awarded
penalty_time_ms
result_status
is_fastest_lap
```

Possible `result_status` values:

```text
finished
dnf
dns
dsq
retired
not_classified
```

Recommended constraint:

```sql
UNIQUE (session_participant_id)
```

---

## B. `tyre_stints`

```text
tyre_stints
-----------
id
session_participant_id
stint_number
compound
visual_compound
start_lap
end_lap
starting_wear_pct
ending_wear_pct
is_new_tyre
```

This supports:

- stint timelines;
- tyre strategy displays;
- lap time versus tyre age;
- degradation analysis;
- compound comparisons.

Recommended constraint:

```sql
UNIQUE (session_participant_id, stint_number)
```

---

## C. `pit_stops`

```text
pit_stops
---------
id
session_participant_id
lap_num
pit_entry_session_time_ms
pit_exit_session_time_ms
stationary_time_ms
total_pit_lane_time_ms
tyre_stint_before_id
tyre_stint_after_id
```

This enables session history and strategy analysis.

---

## D. `penalties`

```text
penalties
---------
id
session_participant_id
lap_num
penalty_type
infringement_type
time_seconds
position_penalty
served
notes
```

Penalties should remain separate from results because one participant can receive several penalties.

---

## E. `session_conditions`

A single weather value is insufficient for a changing race.

```text
session_conditions
------------------
id
session_id
sample_index
session_time_ms
weather_code
air_temp_c
track_temp_c
rain_percentage
```

This table can be recorded at a much lower frequency than car telemetry, such as once every several seconds or when a value changes.

---

## F. `car_setups`

Even though community setups are a later feature, linking a setup to a session or participant is useful immediately.

```text
car_setups
----------
id
session_participant_id
captured_session_time_ms
front_wing
rear_wing
on_throttle_diff
off_throttle_diff
front_camber
rear_camber
front_toe
rear_toe
front_suspension
rear_suspension
front_anti_roll_bar
rear_anti_roll_bar
front_ride_height
rear_ride_height
brake_pressure
front_brake_bias
front_left_tyre_pressure
front_right_tyre_pressure
rear_left_tyre_pressure
rear_right_tyre_pressure
```

A setup may change during practice, so attaching it only to a session may be too broad. Linking it to the participant and capture time is more flexible.

---

# 7. League and Season Tables

The hierarchy is good, but it needs enough information to produce standings.

## `leagues`

```text
leagues
-------
id
name
description
created_at
```

## `seasons`

```text
seasons
-------
id
league_id
name
season_number
game_year
scoring_system_id
start_date
end_date
status
```

## `events`

```text
events
------
id
season_id
track_id
name
round_number
scheduled_date
status
```

Recommended constraints:

```sql
UNIQUE (season_id, round_number)
UNIQUE (season_id, name)
```

## `season_entries`

This separates permanent season membership from session participation.

```text
season_entries
--------------
id
season_id
driver_id
team_id
car_number
entry_status
```

Examples:

```text
active
reserve
substitute
withdrawn
```

A driver can participate in a session without being a full-season entrant, so this table should not be replaced by `session_participants`.

---

# 8. Scoring System

Do not hard-code Formula 1 points into application logic.

```text
scoring_systems
---------------
id
name
fastest_lap_points
fastest_lap_min_position
pole_position_points
```

```text
scoring_positions
-----------------
scoring_system_id
position
points
```

Example:

```text
1st  25
2nd  18
3rd  15
...
```

This lets different leagues use custom point systems without schema changes.

Standings can initially be calculated from:

```text
session_results.points_awarded
```

Later, standings can be cached for performance.

---

# 9. Personal Bests and Derived Analytics

Do not initially create a permanent row for every calculated metric.

For example, these can be calculated from laps:

- fastest valid lap;
- best sector;
- theoretical best;
- average race pace;
- lap consistency;
- tyre degradation rate.

A personal-best query might conceptually use:

```sql
SELECT MIN(lap_time_ms)
FROM laps
JOIN session_participants
  ON laps.session_participant_id = session_participants.id
JOIN sessions
  ON session_participants.session_id = sessions.id
WHERE session_participants.driver_id = ?
  AND sessions.track_id = ?
  AND laps.is_valid = 1
  AND laps.lap_status = 'completed';
```

As the application grows, use summary tables or cached views such as:

```text
driver_track_bests
driver_track_statistics
session_participant_statistics
```

These should be treated as derived caches, not authoritative raw data.

---

# 10. Lap Comparison Requirements

The schema should store raw samples, but the comparison engine should resample them.

Two laps rarely have telemetry points at identical distances.

For example:

```text
Lap A samples: 100.2 m, 104.8 m, 109.9 m
Lap B samples: 101.1 m, 106.0 m, 110.7 m
```

The backend can interpolate both onto a common grid:

```text
0 m
5 m
10 m
15 m
...
```

Then calculate:

```text
speed difference
brake difference
throttle difference
steering difference
gear difference
time delta
racing-line separation
```

This processed comparison should usually not be stored permanently unless caching becomes necessary.

An optional future cache table could be:

```text
lap_comparison_cache
--------------------
lap_a_id
lap_b_id
processing_version
result_blob
created_at
```

That avoids recalculating popular comparisons.

---

# 11. Recommended Indexes

Indexes should reflect actual application queries.

## Hierarchy Indexes

```sql
CREATE INDEX idx_seasons_league
ON seasons (league_id);

CREATE INDEX idx_events_season_round
ON events (season_id, round_number);

CREATE INDEX idx_sessions_event
ON sessions (event_id);

CREATE INDEX idx_sessions_track_type
ON sessions (track_id, session_type);
```

## Participant and Lap Indexes

```sql
CREATE INDEX idx_participants_session
ON session_participants (session_id);

CREATE INDEX idx_participants_driver
ON session_participants (driver_id);

CREATE INDEX idx_laps_participant_number
ON laps (session_participant_id, lap_num);

CREATE INDEX idx_laps_valid_time
ON laps (is_valid, lap_time_ms);
```

A more useful personal-best index may be:

```sql
CREATE INDEX idx_laps_participant_valid_time
ON laps (
    session_participant_id,
    is_valid,
    lap_time_ms
);
```

## Telemetry Indexes

Use only a small number because every telemetry index slows ingestion.

```sql
CREATE INDEX idx_frames_lap_sample
ON telemetry_frames (lap_id, sample_index);

CREATE INDEX idx_frames_lap_distance
ON telemetry_frames (lap_id, distance_m);
```

These support:

- chronological telemetry graphs;
- distance-based lap comparisons.

Do not index every telemetry channel.

---

# 12. Data Integrity Constraints

Useful checks include:

```sql
CHECK (throttle BETWEEN 0.0 AND 1.0)
CHECK (brake BETWEEN 0.0 AND 1.0)
CHECK (steer BETWEEN -1.0 AND 1.0)
CHECK (gear BETWEEN -1 AND 8)
CHECK (speed_kph >= 0)
CHECK (distance_m >= -1000)
CHECK (is_valid IN (0, 1))
CHECK (is_player IN (0, 1))
CHECK (is_ai IN (0, 1))
```

Some telemetry values may temporarily fall outside expected ranges because of game behaviour, pit resets, or malformed packets. Constraints should be strict enough to catch bugs but not so strict that legitimate packets are rejected.

For example, allowing negative lap distance may be necessary before the start line.

---

# 13. SQLite Scalability

SQLite is appropriate for:

- local development;
- a single user;
- PS5 telemetry capture;
- offline analysis;
- an early prototype;
- a small private league.

It can handle millions of telemetry rows when used properly.

## Required Settings

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
```

You may also use:

```sql
PRAGMA synchronous = NORMAL;
```

during high-frequency telemetry ingestion, provided the durability trade-off is acceptable.

## Batch Inserts

Never commit one telemetry frame at a time.

Recommended ingestion flow:

```text
Receive UDP packets
        ↓
Parse and validate
        ↓
Add rows to an in-memory buffer
        ↓
Bulk insert every 100–1,000 frames
        ↓
Commit
```

Another option is to commit:

- every second;
- at lap boundaries;
- when the session ends.

The exact approach should be benchmarked.

---

# 14. Scaling Beyond SQLite

The schema should remain relational so it can later migrate to PostgreSQL without redesigning the whole product.

## Early Local Architecture

```text
F1 game / PS5
      ↓ UDP
Python receiver
      ↓
SQLite
      ↓
Python API
      ↓
Web frontend
```

## Scaled Architecture

```text
F1 game / console
      ↓ UDP
Desktop or mobile receiver
      ↓ HTTPS batches
Backend API
      ↓
PostgreSQL
      ↓
Object storage / analytics workers
      ↓
Web application
```

The entities can remain mostly identical.

## What Changes at Scale

At larger scale:

- SQLite becomes PostgreSQL;
- telemetry uploads occur in batches;
- users and permissions are added;
- files or compressed telemetry blocks may move to object storage;
- background workers calculate summaries;
- Redis may cache comparisons and leaderboards;
- telemetry tables may be partitioned by date, session, or game year.

The logical schema does not need to change dramatically if identifiers and relationships are designed correctly now.

---

# 15. Row-Based Versus Compressed Telemetry

For the first version, one row per telemetry sample is the best approach because it is:

- easy to inspect;
- easy to query;
- easy to debug;
- compatible with SQL;
- straightforward for charts.

At very large scale, millions of rows per race across thousands of users become expensive.

A future hybrid could store:

```text
lap summaries and metadata → PostgreSQL
raw telemetry arrays → compressed Parquet or binary objects
frequently used comparison data → cached database tables
```

For example, one compressed telemetry object per lap could contain arrays for:

```text
distance
speed
throttle
brake
gear
steer
coordinates
```

However, this should not be introduced before the row-based design becomes a measurable bottleneck.

---

# 16. Multi-User Readiness

Even if user accounts are not part of version one, ownership should be considered.

Eventually:

```text
users
-----
id
email
display_name
created_at
```

Then leagues and drivers may reference users:

```text
leagues.owner_user_id
drivers.user_id
```

Telemetry sessions may also track ownership:

```text
sessions.captured_by_user_id
```

This matters because a driver identity and an application account are not necessarily the same concept.

For example:

- one user may have several career drivers;
- one driver may appear in another user's recorded session;
- an AI driver has no user account;
- a league administrator may manage sessions they did not drive in.

Do not merge `users` and `drivers` into one table.

---

# 17. Recommended Version-One Table Set

A practical first complete schema would contain:

```text
leagues
seasons
events
tracks
teams
drivers
season_entries
sessions
session_participants
laps
telemetry_frames
tyre_stints
pit_stops
session_results
penalties
session_conditions
car_setups
scoring_systems
scoring_positions
```

Not all tables need fully developed user interfaces immediately, but having these boundaries prevents overloaded tables later.

---

# 18. Suggested Implementation Phases

## Phase 1: Capture and Personal Lap History

Build:

```text
tracks
sessions
drivers
session_participants
laps
telemetry_frames
```

Deliver:

- automatic UDP capture;
- session list;
- lap list;
- personal bests;
- basic telemetry graphs.

## Phase 2: Lap Analysis

Add or complete:

```text
car_setups
session_conditions
additional telemetry channels
```

Deliver:

- two-lap comparison;
- time delta;
- track maps;
- speed and braking heat maps;
- sector and theoretical-best analysis.

## Phase 3: Race and Strategy History

Add:

```text
tyre_stints
pit_stops
session_results
penalties
```

Deliver:

- race classification;
- strategy timeline;
- tyre degradation;
- participant session histories.

## Phase 4: League Management

Add:

```text
leagues
seasons
events
season_entries
scoring_systems
scoring_positions
```

Deliver:

- calendars;
- results;
- driver standings;
- constructor standings;
- custom scoring.

## Phase 5: Hosted Multi-User Platform

Add:

```text
users
league_memberships
permissions
shared_laps
privacy_settings
upload_batches
```

Deliver:

- cloud synchronization;
- public or private lap sharing;
- community leaderboards;
- multi-user leagues.

---

# Final Recommended Relationship Model

```mermaid
erDiagram
    USERS ||--o{ LEAGUES : owns
    LEAGUES ||--o{ SEASONS : contains
    SEASONS ||--o{ EVENTS : schedules
    SEASONS ||--o{ SEASON_ENTRIES : registers
    DRIVERS ||--o{ SEASON_ENTRIES : enters

    TRACKS ||--o{ EVENTS : hosts
    EVENTS ||--o{ SESSIONS : contains
    TRACKS ||--o{ SESSIONS : recorded_at

    SESSIONS ||--o{ SESSION_PARTICIPANTS : includes
    DRIVERS ||--o{ SESSION_PARTICIPANTS : participates_as
    TEAMS ||--o{ SESSION_PARTICIPANTS : represents

    SESSION_PARTICIPANTS ||--o{ LAPS : completes
    LAPS ||--o{ TELEMETRY_FRAMES : contains

    SESSION_PARTICIPANTS ||--o{ TYRE_STINTS : uses
    SESSION_PARTICIPANTS ||--o{ PIT_STOPS : makes
    SESSION_PARTICIPANTS ||--o| SESSION_RESULTS : receives
    SESSION_PARTICIPANTS ||--o{ PENALTIES : receives
    SESSION_PARTICIPANTS ||--o{ CAR_SETUPS : uses

    SESSIONS ||--o{ SESSION_CONDITIONS : observes
```

---

# Bottom Line

The existing schema has the correct basic hierarchy, but it should be revised before substantial development begins.

The most important changes are:

1. Make laps belong to `session_participants`.
2. Add normalized tracks and teams.
3. Expand session metadata.
4. Add `sample_index` and integer-relative timing to telemetry.
5. Add results, tyre stints, pit stops, penalties, and changing conditions.
6. Keep raw data authoritative and calculate analytics from it.
7. Preserve clean relational boundaries so SQLite can later migrate to PostgreSQL.

With those changes, the schema can support the agreed personal telemetry product now and grow into a hosted F1Laps-style platform later without a complete redesign.
