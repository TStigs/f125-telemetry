function resolveDefaultApiBase(): string {
  if (typeof window === 'undefined') return 'http://127.0.0.1:8000';
  const port = window.location.port;
  // Separate Vite dev/preview servers proxy to local backend :8000; single-container builds use same-origin
  if (port === '5173' || port === '4173') {
    return `${window.location.protocol}//${window.location.hostname}:8000`;
  }
  return '';
}

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? resolveDefaultApiBase();

export interface TelemetryCounts {
  leagues: number;
  seasons: number;
  events?: number;
  sessions: number;
  drivers: number;
  tracks: number;
  teams: number;
  participants: number;
  laps: number;
  telemetry_frames: number;
  car_state_samples?: number;
  car_setups?: number;
  tyre_stints?: number;
  pit_stops?: number;
  penalties?: number;
  race_events?: number;
  session_results?: number;
}

export interface StatusData {
  status: string;
  listener_active: boolean;
  udp_host?: string;
  udp_port?: number;
  current_track: string;
  demo_mode?: boolean;
  demo_broadcast_filename?: string | null;
  demo_featured_session_id?: number | null;
  counts: TelemetryCounts;
}

export interface ListenerSettingsDefaults {
  udp_host: string;
  udp_port: number;
  allowed_sender_ip: string | null;
  display_host_ip: string | null;
  raw_capture_enabled: boolean;
}

export interface ListenerSettingsData {
  udp_host: string;
  udp_port: number;
  allowed_sender_ip: string | null;
  display_host_ip: string | null;
  raw_capture_enabled: boolean;
  source: 'database' | 'default';
  updated_at: string | null;
  demo_mode: boolean;
  listener_running: boolean;
  listener_disabled_by_env: boolean;
  active_udp_host: string;
  active_udp_port: number;
  bind_error: string | null;
  detected_lan_ip: string | null;
  local_ips: string[];
  recommended_game_ip: string | null;
  docker_subnet_warning?: boolean;
  last_sender_ip: string | null;
  packets_total: number;
  packets_per_sec: number;
  filtered_packets: number;
  packet_format: number | null;
  defaults: ListenerSettingsDefaults;
}

export interface SessionData {
  id: number;
  session_uid: string;
  session_type: string;
  game_mode?: string | null;
  game_year?: number | null;
  packet_format?: number | null;
  ai_difficulty?: number | null;
  event_id?: number | null;
  season_id?: number | null;
  event_name: string;
  track_id?: number | null;
  track_name: string;
  custom_name?: string | null;
  notes?: string | null;
  is_archived?: boolean;
  capture_status?: string | null;
  is_live_now?: boolean;
  raw_capture_path?: string | null;
  weather: string;
  track_temp: number | null;
  air_temp: number | null;
  lap_count: number;
  total_grid_laps?: number;
  best_lap_ms: number | null;
  started_at?: string | null;
  ended_at?: string | null;
}

export interface ParticipantData {
  id: number;
  car_index: number;
  driver_name: string;
  team: string;
  is_player: boolean;
  is_ai: boolean;
  race_number: number | null;
}

export interface LapData {
  id: number;
  session_participant_id?: number;
  is_player?: boolean;
  lap_num: number;
  lap_status?: string;
  driver_name: string;
  lap_time_ms: number | null;
  sector_1_ms: number | null;
  sector_2_ms: number | null;
  sector_3_ms: number | null;
  tyre_compound: string;
  tyre_actual_compound?: string | null;
  is_valid: boolean;
  is_pit_in_lap?: boolean;
  is_pit_out_lap?: boolean;
  is_fastest: boolean;
  top_speed: number;
  max_wear: number;
  frame_count: number;
  is_bookmarked?: boolean;
  notes?: string | null;
}

export interface ReplayableLap {
  lap_id: number;
  session_id: number | null;
  track_name: string;
  session_type: string;
  lap_num: number;
  lap_time_ms: number | null;
  lap_status: string | null;
  is_valid: boolean;
  tyre_compound: string | null;
  driver_name: string;
  frame_count: number;
}

export interface ReplayableCapture {
  filename: string;
  size_bytes: number;
  size_mb: number;
  modified_at: string;
  session_id: number | null;
  session_uid: string | null;
  track_name: string | null;
  session_type: string | null;
  total_laps: number | null;
  player_laps: number;
  is_active: boolean;
}

export interface TrackOutlinePoint {
  d: number;
  x: number;
  z: number;
}

export interface TrackOutlineData {
  track_id: number | null;
  game_track_id: number | null;
  track_name: string | null;
  length_m: number | null;
  sector_1_end_m: number | null;
  sector_2_end_m: number | null;
  source: 'db' | 'live_trace' | 'empty';
  point_count: number;
  bounds: {
    min_x: number;
    max_x: number;
    min_z: number;
    max_z: number;
  } | null;
  points: TrackOutlinePoint[];
}

export type PitWallWidgetType =
  | 'speed-hud'
  | 'pedals-trace'
  | 'lap-sectors'
  | 'tyre-corners'
  | 'stint-strategy'
  | 'lap-time-wear'
  | 'timing-tower'
  | 'pit-exit'
  | 'track-map'
  | 'weather-forecast'
  | 'battle-pace'
  | 'fuel-ers'
  | 'strategy-advisor'
  | 'car-setup'
  | 'udp-diagnostics';

export interface PitWallWidgetPlacement {
  id: string;
  type: PitWallWidgetType;
  x: number;
  y: number;
  w: number;
  h: number;
  config: Record<string, unknown>;
}

export interface PitWallLayoutData {
  id: number;
  slug: string;
  name: string;
  description: string | null;
  fit_mode: 'fit' | 'scroll';
  auto_switch_rule: 'race' | 'quali' | 'practice' | 'time_trial' | null;
  grid_cols: number;
  grid_rows: number;
  sort_order: number;
  is_builtin: boolean;
  widgets: PitWallWidgetPlacement[];
  created_at: string | null;
  updated_at: string | null;
}

export interface CarSetupData {
  id: number;
  driver_name: string;
  captured_session_time_ms: number | null;
  front_wing: number | null;
  rear_wing: number | null;
  on_throttle_diff: number | null;
  off_throttle_diff: number | null;
  front_camber: number | null;
  rear_camber: number | null;
  front_toe: number | null;
  rear_toe: number | null;
  front_suspension: number | null;
  rear_suspension: number | null;
  front_anti_roll_bar: number | null;
  rear_anti_roll_bar: number | null;
  front_ride_height: number | null;
  rear_ride_height: number | null;
  brake_pressure: number | null;
  front_brake_bias: number | null;
  front_left_tyre_pressure: number | null;
  front_right_tyre_pressure: number | null;
  rear_left_tyre_pressure: number | null;
  rear_right_tyre_pressure: number | null;
}

export interface SeasonEventSummary {
  id: number;
  name: string;
  round_number: number | null;
  track_name: string | null;
  status: string | null;
}

export interface SeasonStandingRow {
  driver_id: number;
  driver_name: string;
  is_player: boolean | number;
  latest_team_name: string | null;
  races_entered: number;
  total_points: number;
  wins: number;
  podiums: number;
  poles: number;
  fastest_laps: number;
  dnfs: number;
}

export interface SeasonData {
  id: number;
  name: string;
  raw_name: string;
  custom_name: string | null;
  game_year: number | null;
  game_mode: string | null;
  season_number: number | null;
  status: string | null;
  notes: string | null;
  is_archived: boolean;
  event_count: number;
  events: SeasonEventSummary[];
  standings: SeasonStandingRow[];
}

export interface TrackCornerWearRate {
  fl: number | null;
  fr: number | null;
  rl: number | null;
  rr: number | null;
}

export interface TrackSessionTrendRow {
  session_id: number;
  label: string;
  custom_name: string | null;
  session_type: string;
  category: string;
  is_race: boolean;
  started_at: string | null;
  weather: string;
  track_temp_c: number | null;
  ai_difficulty: number | null;
  game_year: string | number | null;
  is_live_now: boolean;
  is_archived: boolean;
  lap_count: number;
  completed_laps: number;
  best_lap_ms: number | null;
  avg_lap_ms: number | null;
  best_s1_ms: number | null;
  best_s2_ms: number | null;
  best_s3_ms: number | null;
  top_speed_kph: number | null;
  finish_position: number | null;
  grid_position: number | null;
  positions_gained: number | null;
  points_awarded: number | null;
  num_pit_stops: number | null;
  result_status: string | null;
  avg_wear_per_lap_pct: number | null;
  max_tyre_wear_pct: number | null;
  compounds_used: string[];
  avg_fuel_burn_kg_per_lap: number | null;
  overall_rating?: number | null;
  consistency_score?: number | null;
  consistency_cv_pct?: number | null;
  pace_score?: number | null;
  pace_rank?: number | null;
  pace_gap_to_winner_pct?: number | null;
  clean_score?: number | null;
  is_clean_race?: boolean | null;
  optimal_score?: number | null;
  lap_1_gain?: number | null;
  overtakes_made?: number;
  overtakes_suffered?: number;
  stint_deg_ms_per_lap?: number | null;
}

export interface TrackSummaryData {
  id: number;
  slug: string;
  name: string;
  country: string | null;
  length_m: number | null;
  default_pit_loss_s: number;
  session_count: number;
  race_count: number;
  quali_count: number;
  practice_count: number;
  total_laps: number;
  completed_valid_laps: number;
  best_lap_ms: number | null;
  best_lap_session_id: number | null;
  best_lap_session_type: string | null;
  best_lap_compound: string | null;
  theoretical_best_ms: number | null;
  best_sector_1_ms: number | null;
  best_sector_2_ms: number | null;
  best_sector_3_ms: number | null;
  avg_lap_ms: number | null;
  consistency_std_ms: number | null;
  pace_trend_delta_ms: number | null;
  top_speed_kph: number | null;
  avg_finish_position: number | null;
  best_finish_position: number | null;
  avg_grid_position: number | null;
  avg_positions_gained: number | null;
  wins: number;
  podiums: number;
  total_points: number;
  avg_wear_per_lap_pct: number | null;
  avg_wear_by_compound: Record<string, number>;
  avg_corner_wear_per_lap: TrackCornerWearRate;
  limiting_corner: string | null;
  avg_fuel_burn_kg_per_lap: number | null;
  avg_ers_deployed_kj: number | null;
  avg_overall_rating?: number | null;
  avg_consistency_score?: number | null;
  avg_consistency_cv_pct?: number | null;
  avg_pace_score?: number | null;
  avg_pace_gap_to_winner_pct?: number | null;
  avg_clean_score?: number | null;
  avg_optimal_score?: number | null;
  clean_race_rate_pct?: number | null;
  avg_lap_1_gain?: number | null;
  avg_net_overtakes?: number | null;
  avg_stint_deg_ms_per_lap?: number | null;
  last_session_at: string | null;
  last_session_id: number | null;
  last_session_type: string | null;
  has_live_session: boolean;
  sessions: TrackSessionTrendRow[];
}

export interface TrackCompoundBreakdown {
  compound: string;
  stints_count: number;
  laps_count: number;
  best_lap_ms: number | null;
  avg_lap_ms: number | null;
  avg_wear_per_lap_pct: number | null;
  corner_wear_rate: TrackCornerWearRate;
  limiting_corner: string | null;
  max_stint_laps: number;
  estimated_laps_to_70_pct: number | null;
}

export interface TrackTopLap {
  rank: number;
  lap_id: number;
  session_id: number;
  session_label: string;
  session_type: string;
  started_at: string | null;
  lap_num: number;
  lap_time_ms: number;
  delta_to_best_ms: number;
  sector_1_ms: number | null;
  sector_2_ms: number | null;
  sector_3_ms: number | null;
  tyre_compound: string | null;
  top_speed_kph: number | null;
  weather: string;
}

export interface TrackAnalyticsData {
  track: {
    id: number;
    slug: string;
    name: string;
    country: string | null;
    length_m: number | null;
    sector_1_end_m: number | null;
    sector_2_end_m: number | null;
    default_pit_loss_s: number;
  };
  categories_available: string[];
  summary: Omit<
    TrackSummaryData,
    'id' | 'slug' | 'name' | 'country' | 'length_m' | 'default_pit_loss_s' | 'sessions'
  >;
  compound_breakdown: TrackCompoundBreakdown[];
  session_trends: TrackSessionTrendRow[];
  top_laps: TrackTopLap[];
}

export interface SessionStintTyreMetric {
  stint_number: number;
  compound: string;
  laps_count: number;
  flying_laps: number;
  pace_slope_ms_per_lap: number | null;
  wear_per_lap_pct: number | null;
  ending_wear_pct: number | null;
  limiting_corner: string | null;
  track_baseline_wear_pct: number | null;
  baseline_sessions: number;
  wear_delta_vs_track_pct: number | null;
}

export interface SessionPerformanceMetrics {
  session_id: number;
  session_type: string | null;
  is_race: boolean;
  overall_rating: {
    score: number | null;
    is_full_rating: boolean;
    pillars_used: string[];
    weights: Record<string, number>;
    formula: string;
  };
  consistency: {
    score: number | null;
    std_dev_ms: number | null;
    cv_pct: number | null;
    median_lap_ms: number | null;
    clean_laps_count: number;
    stints_evaluated: number;
    low_sample: boolean;
    formula: string;
  };
  pace_vs_field: {
    score: number | null;
    pace_rank: number | null;
    ranked_cars: number;
    player_median_ms: number | null;
    benchmark_median_ms: number | null;
    benchmark_label: string | null;
    gap_to_winner_ms: number | null;
    gap_to_winner_pct: number | null;
    gap_to_field_median_pct: number | null;
    finish_vs_pace_rank: number | null;
    formula: string;
  };
  clean_driving: {
    score: number | null;
    penalty_seconds: number;
    collision_warnings: number;
    other_warnings: number;
    total_warnings: number;
    invalid_laps: number;
    peak_damage_pct: number;
    flashbacks: number;
    is_clean_race: boolean;
    formula: string;
  };
  optimal_execution: {
    score: number | null;
    best_lap_ms: number | null;
    theoretical_best_ms: number | null;
    gap_ms: number | null;
    gap_pct: number | null;
    efficiency_pct: number | null;
    best_s1_ms: number | null;
    best_s2_ms: number | null;
    best_s3_ms: number | null;
    formula: string;
  };
  tyre_management: {
    avg_pace_slope_ms_per_lap: number | null;
    avg_wear_per_lap_pct: number | null;
    limiting_corner: string | null;
    wear_delta_vs_track_pct: number | null;
    stints: SessionStintTyreMetric[];
  };
  racecraft: {
    grid_position: number | null;
    lap_1_end_position: number | null;
    lap_1_gain: number | null;
    finish_position: number | null;
    net_positions_gained: number | null;
    overtakes_made: number;
    overtakes_suffered: number;
    net_overtakes: number;
    finish_vs_pace_rank: number | null;
  };
}

export function getScoreTierClass(score: number | null | undefined): string {
  if (score === null || score === undefined) return 'muted';
  if (score >= 85) return 'elite';
  if (score >= 70) return 'strong';
  if (score >= 55) return 'mid';
  return 'low';
}

export function getTyreBadgeClass(compound?: string | null): string {
  if (!compound) return 'soft';
  const c = compound.toLowerCase();
  if (c.includes('soft') || c === 'c5' || c === 'c4' || c === 'c6') return 'soft';
  if (c.includes('medium') || c === 'c3') return 'medium';
  if (c.includes('hard') || c.includes('dry') || c === 'c2' || c === 'c1' || c === 'c0') return 'hard';
  if (c.includes('inter') || c.includes('intermediate')) return 'inter';
  if (c.includes('wet')) return 'wet';
  return 'soft';
}

export function formatLapTime(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  const totalSeconds = ms / 1000;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = (totalSeconds % 60).toFixed(3);
  return minutes > 0 ? `${minutes}:${seconds.padStart(6, '0')}` : seconds;
}

export function formatSectorTime(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  return `${(ms / 1000).toFixed(3)}s`;
}

export function formatSessionDate(iso?: string | null): string {
  if (!iso) return '';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return '';
  return dt.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}
