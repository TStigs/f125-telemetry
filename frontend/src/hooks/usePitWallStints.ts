import { useCallback, useEffect, useRef, useState } from 'react';
import { API_BASE } from '../types';
import type { CornerFloatMap, LiveSnapshot } from './useLiveTelemetry';
import { useVisibilityInterval } from './useVisibilityInterval';

export interface PitWallStintLap {
  lap_id: number;
  lap_num: number;
  lap_time_ms: number | null;
  lap_status: string | null;
  is_valid: boolean;
  is_pit_in_lap: boolean;
  is_pit_out_lap: boolean;
  max_wear_pct: number;
  wear_delta_pct: number | null;
  wear: CornerFloatMap | null;
  fuel_remaining_kg: number | null;
}

export interface PitWallStint {
  stint_id: number;
  stint_number: number;
  visual_compound: string;
  actual_compound: string | null;
  start_lap: number;
  end_lap: number;
  laps_count: number;
  starting_wear_pct: number;
  ending_wear_pct: number;
  avg_wear_per_lap_pct: number | null;
  latest_corner_wear: CornerFloatMap | null;
  corner_wear_rate: {
    fl: number | null;
    fr: number | null;
    rl: number | null;
    rr: number | null;
  };
  limiting_corner: string | null;
  best_lap_ms: number | null;
  avg_lap_ms: number | null;
  is_new_tyre: boolean;
  is_current: boolean;
  laps: PitWallStintLap[];
}

export interface PitWallPitStop {
  id: number;
  lap_num: number;
  stationary_time_ms: number | null;
  total_pit_lane_time_ms: number | null;
}

export interface PitWallPayload {
  context_mode: 'ps5' | 'replay' | 'latest' | 'selected';
  session_id: number | null;
  track_name: string | null;
  session_type: string | null;
  total_laps: number;
  max_observed_lap?: number;
  driver_name: string | null;
  team_name: string | null;
  stints: PitWallStint[];
  pit_stops: PitWallPitStop[];
}

interface UsePitWallStintsOptions {
  enabled?: boolean;
  pollMs?: number;
}

export function usePitWallStints(
  live: LiveSnapshot | null,
  options: UsePitWallStintsOptions = {},
) {
  const { enabled = true, pollMs = 2500 } = options;
  const [pitwall, setPitwall] = useState<PitWallPayload | null>(null);
  const [loading, setLoading] = useState<boolean>(enabled);

  const activeSessionDbId = live?.session?.session_db_id ?? null;
  const currentLapNum = live?.lap?.current_lap_num ?? null;
  const abortRef = useRef<AbortController | null>(null);
  const lastLapRef = useRef<number | null>(currentLapNum);

  const loadPitWall = useCallback(
    async (isInitial: boolean) => {
      if (!enabled) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        const query = activeSessionDbId ? `?session_id=${activeSessionDbId}` : '';
        const res = await fetch(`${API_BASE}/api/live/pitwall${query}`, {
          signal: controller.signal,
        });
        if (res.ok && !controller.signal.aborted) {
          const data: PitWallPayload = await res.json();
          setPitwall(data);
        }
      } catch (err) {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to load pit wall stints', err);
      } finally {
        if (!controller.signal.aborted && isInitial) setLoading(false);
      }
    },
    [activeSessionDbId, enabled],
  );

  useEffect(() => {
    if (!enabled) {
      abortRef.current?.abort();
      setLoading(false);
      return;
    }
    void loadPitWall(true);
    return () => {
      abortRef.current?.abort();
    };
  }, [enabled, loadPitWall]);

  // Refresh immediately when the player crosses the line onto a new lap
  useEffect(() => {
    if (!enabled) return;
    if (currentLapNum !== null && lastLapRef.current !== null && currentLapNum !== lastLapRef.current) {
      void loadPitWall(false);
    }
    lastLapRef.current = currentLapNum;
  }, [currentLapNum, enabled, loadPitWall]);

  useVisibilityInterval(() => {
    if (enabled) {
      void loadPitWall(false);
    }
  }, pollMs);

  return { pitwall, loading };
}
