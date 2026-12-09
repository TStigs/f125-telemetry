import { useCallback, useEffect, useRef, useState } from 'react';
import { API_BASE } from '../types';

export interface PacketTypeMetric {
  id: number;
  name: string;
  received: number;
  parsed: number;
  last_bytes?: number | null;
  handled: boolean;
  active: boolean;
}

export interface CornerFloatMap {
  fl: number;
  fr: number;
  rl: number;
  rr: number;
}

export interface LiveNeighborCar {
  car_index: number;
  position: number;
  driver_name: string;
  team_name: string | null;
  team_color: string;
  compound: string | null;
  age_laps: number | null;
  pit_status: number;
  num_pit_stops: number;
}

export interface LiveStandingRow {
  car_index: number;
  position: number;
  driver_name: string;
  team_name: string | null;
  team_short: string | null;
  team_color: string;
  race_number: number | null;
  is_player: boolean;
  lap_num: number;
  gap_ahead_ms: number;
  gap_leader_ms: number;
  pit_status: number;
  num_pit_stops: number;
  last_lap_time_ms: number;
  penalties_s: number;
  compound: string | null;
  age_laps: number | null;
  result_status: number;
  is_retired: boolean;
}

export interface LiveRaceState {
  safety_car_status: number;
  safety_car_type: 'none' | 'full_sc' | 'vsc' | 'formation_lap' | string;
  safety_car_label: string;
  safety_car_delta_s: number;
  yellow_flag_zones: number;
  rain_percentage: number;
  pit_speed_limit_kph: number;
  default_pit_loss_s: number;
  pit_window_ideal_lap: number;
  pit_window_latest_lap: number;
  game_pit_rejoin_position: number;
  player_penalties_s: number;
  pit_stop_should_serve_pen: boolean;
  num_safety_car_periods: number;
  num_vsc_periods: number;
  num_red_flag_periods: number;
  player_position: number | null;
  grid_size: number;
  active_cars: number;
  gap_ahead_ms: number | null;
  gap_behind_ms: number | null;
  gap_leader_ms: number | null;
  car_ahead: LiveNeighborCar | null;
  car_behind: LiveNeighborCar | null;
  standings: LiveStandingRow[];
}

export interface LiveWeatherForecastSample {
  time_offset_min: number;
  weather: string;
  weather_code: number;
  rain_percentage: number;
  track_temp_c: number;
  track_temp_change: 'up' | 'down' | 'steady' | string;
  air_temp_c: number;
  air_temp_change: 'up' | 'down' | 'steady' | string;
}

export interface LiveWeatherCrossover {
  direction: 'wetting' | 'drying';
  target_tyre: 'Dry' | 'Intermediate' | 'Wet' | string;
  in_minutes: number;
  rain_percentage: number;
}

export interface LiveWeatherState {
  current: string | null;
  track_temp_c: number | null;
  air_temp_c: number | null;
  rain_percentage: number;
  forecast_accuracy: string;
  forecast: LiveWeatherForecastSample[];
  crossover_alert: LiveWeatherCrossover | null;
}

export interface LiveBattleRival {
  car_index: number;
  position: number;
  driver_name: string;
  team_name: string | null;
  team_short: string | null;
  team_color: string;
  compound: string | null;
  age_laps: number | null;
  pit_status: number;
  num_pit_stops: number;
  gap_ms: number | null;
  last_lap_ms: number | null;
  recent_laps_ms: number[];
  avg_pace_ms: number | null;
  pace_delta_s_per_lap: number | null;
  closing_rate_s_per_lap: number | null;
  est_laps_to_drs: number | null;
  est_laps_to_catch: number | null;
  in_drs_range: boolean;
  undercut_threat: boolean;
}

export interface LiveBattleState {
  player_recent_laps_ms: number[];
  player_avg_3_ms: number | null;
  ahead: LiveBattleRival | null;
  behind: LiveBattleRival | null;
}

export interface LiveMarshalZone {
  start_frac: number;
  end_frac: number;
  flag_code: number;
  flag: 'unknown' | 'none' | 'green' | 'blue' | 'yellow' | string;
}

export interface LiveTrackMapCar {
  car_index: number;
  position: number;
  driver_name: string;
  team_short: string | null;
  team_color: string;
  is_player: boolean;
  pit_status: number;
  is_retired: boolean;
  x: number | null;
  z: number | null;
  yaw: number | null;
  lap_distance_m: number;
  lap_progress: number | null;
}

export interface LivePitExitGhost {
  lap_distance_m: number;
  lap_progress: number;
  x: number | null;
  z: number | null;
  effective_pit_loss_s: number;
  ref_lap_ms: number;
}

export interface LiveTrackMapState {
  track_id: number | null;
  track_db_id: number | null;
  track_name: string | null;
  track_length_m: number | null;
  sector_1_end_m: number | null;
  sector_2_end_m: number | null;
  marshal_zones: LiveMarshalZone[];
  cars: LiveTrackMapCar[];
  pit_exit_ghost: LivePitExitGhost | null;
}

export interface LiveSnapshot {
  source: 'ps5' | 'replay' | 'idle';
  timestamp_ms: number;
  session: {
    session_db_id?: number | null;
    track_id?: number | null;
    track_db_id?: number | null;
    track_name: string | null;
    session_type: string | null;
    session_category?: 'race' | 'quali' | 'practice' | 'time_trial' | string;
    session_uid: string | null;
    weather: string | null;
    track_temp_c: number | null;
    air_temp_c: number | null;
    total_laps: number | null;
    track_length_m: number | null;
    sector_1_end_m?: number | null;
    sector_2_end_m?: number | null;
    session_time_left_s?: number | null;
    session_duration_s?: number | null;
  };
  driver: {
    name: string | null;
    team: string | null;
    car_index: number | null;
    position: number | null;
  };
  car: {
    speed_kph: number;
    gear: number;
    engine_rpm: number;
    rev_lights_percent: number;
    throttle: number;
    brake: number;
    steer: number;
    drs: boolean;
    drs_allowed: boolean;
    drs_activation_distance_m?: number | null;
    active_aero_mode?: string | null;
    active_aero_available?: boolean;
    overtake_active?: boolean;
    overtake_available?: boolean;
    is_2026_regulations?: boolean;
    front_brake_bias?: number | null;
    ers_store_pct: number | null;
    ers_deploy_mode?: number | null;
    ers_deploy_mode_label?: string | null;
    ers_deployed_kj?: number | null;
    ers_harvested_mguk_kj?: number | null;
    ers_harvested_mguh_kj?: number | null;
    ers_harvested_total_kj?: number | null;
    ers_harvest_limit_kj?: number | null;
    ers_deploy_limit_kj?: number | null;
    fuel_remaining_kg: number | null;
    fuel_capacity_kg?: number | null;
    fuel_remaining_laps?: number | null;
    fuel_mix?: number | null;
    fuel_mix_label?: string | null;
    fuel_burn_kg_per_lap?: number | null;
    fuel_laps_in_tank?: number | null;
  };
  lap: {
    current_lap_num: number | null;
    lap_time_ms: number;
    last_lap_time_ms: number;
    sector_1_ms: number;
    sector_2_ms: number;
    current_sector: number;
    distance_m: number;
    is_valid: boolean;
    top_speed_kph: number;
    pit_status?: number;
    num_pit_stops?: number;
    best_lap_ms?: number | null;
    best_sector_1_ms?: number | null;
    best_sector_2_ms?: number | null;
    best_sector_3_ms?: number | null;
    overall_best_s1_ms?: number | null;
    overall_best_s2_ms?: number | null;
    overall_best_s3_ms?: number | null;
    sector_1_status?: 'purple' | 'green' | 'yellow' | null;
    sector_2_status?: 'purple' | 'green' | 'yellow' | null;
    delta_session_best_ms?: number | null;
    delta_last_lap_ms?: number | null;
    delta_track_pb_ms?: number | null;
    track_pb_lap_ms?: number | null;
  };
  tyres: {
    compound: string | null;
    actual_compound?: string | null;
    age_laps: number;
    wear: CornerFloatMap;
    surface_temp_c: CornerFloatMap;
    inner_temp_c?: CornerFloatMap;
    pressure_psi?: CornerFloatMap;
  };
  setup?: {
    front_wing: number;
    rear_wing: number;
    on_throttle_diff: number;
    off_throttle_diff: number;
    front_brake_bias: number;
    brake_pressure: number;
    front_left_tyre_pressure: number;
    front_right_tyre_pressure: number;
    rear_left_tyre_pressure: number;
    rear_right_tyre_pressure: number;
  } | null;
  race?: LiveRaceState | null;
  weather?: LiveWeatherState | null;
  battle?: LiveBattleState | null;
  track_map?: LiveTrackMapState | null;
  position_xyz: { x: number; y: number; z: number };
  frame_id: number;
  ingestion: {
    listener_running: boolean;
    udp_host?: string;
    udp_port: number;
    allowed_sender_ip?: string | null;
    raw_capture_enabled?: boolean;
    bind_error?: string | null;
    last_sender_ip?: string | null;
    filtered_packets?: number;
    packet_format?: number | null;
    packets_total: number;
    packets_per_sec: number;
    parse_errors: number;
    last_error: string | null;
    db_errors?: number;
    last_db_error?: string | null;
    last_packet_age_ms: number | null;
    packets_by_type: PacketTypeMetric[];
  };
  replay?: {
    active: boolean;
    mode?: 'lap' | 'capture' | null;
    paused?: boolean;
    filename?: string | null;
    lap_id: number | null;
    lap_num?: number | null;
    driver_name?: string | null;
    track_name?: string | null;
    progress_pct?: number;
    speed?: number;
    packets_processed?: number;
  };
}

export interface TraceSample {
  speed: number;
  throttle: number;
  brake: number;
}

export const MAX_TRACE_SAMPLES = 120;

export function useLiveTelemetry() {
  const [live, setLive] = useState<LiveSnapshot | null>(null);
  const [streamState, setStreamState] = useState<'connecting' | 'connected' | 'reconnecting'>(
    'connecting',
  );
  const [trace, setTrace] = useState<TraceSample[]>([]);
  const traceRef = useRef<TraceSample[]>([]);

  const resetTrace = useCallback(() => {
    traceRef.current = [];
    setTrace([]);
  }, []);

  useEffect(() => {
    let es: EventSource | null = null;
    let disposed = false;

    const disconnect = () => {
      if (es) {
        es.close();
        es = null;
      }
    };

    const connect = () => {
      if (disposed || es || document.visibilityState === 'hidden') return;
      const nextEs = new EventSource(`${API_BASE}/api/live/stream`);
      es = nextEs;

      nextEs.onopen = () => {
        if (!disposed) setStreamState('connected');
      };

      nextEs.onmessage = (evt) => {
        if (disposed) return;
        try {
          const snap: LiveSnapshot = JSON.parse(evt.data);
          setLive(snap);
          setStreamState('connected');

          if (snap.source !== 'idle') {
            const next = traceRef.current;
            next.push({
              speed: snap.car.speed_kph,
              throttle: snap.car.throttle,
              brake: snap.car.brake,
            });
            if (next.length > MAX_TRACE_SAMPLES) {
              next.shift();
            }
            setTrace([...next]);
          }
        } catch {
          // Ignore malformed SSE event
        }
      };

      nextEs.onerror = () => {
        if (!disposed) setStreamState('reconnecting');
      };
    };

    const handleVisibility = () => {
      if (document.visibilityState === 'hidden') {
        disconnect();
      } else {
        setStreamState('connecting');
        connect();
      }
    };

    connect();
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      disposed = true;
      document.removeEventListener('visibilitychange', handleVisibility);
      disconnect();
    };
  }, []);

  return { live, streamState, trace, resetTrace };
}
