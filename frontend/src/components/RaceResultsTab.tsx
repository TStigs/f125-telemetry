import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { API_BASE, formatLapTime, type SessionPerformanceMetrics } from '../types';
import { useVisibilityInterval } from '../hooks/useVisibilityInterval';
import { RaceReportCard } from './RaceReportCard';
import './RaceResultsTab.css';

interface ClassificationRow {
  id: number;
  session_participant_id: number;
  car_index: number | null;
  race_number: number | null;
  driver_name: string;
  team_name: string | null;
  team_color: string;
  is_player: boolean;
  grid_position: number | null;
  finish_position: number | null;
  classification_position: number | null;
  positions_gained: number | null;
  laps_completed: number | null;
  num_pit_stops: number | null;
  num_penalties: number | null;
  total_time_ms: number | null;
  gap_to_winner_ms: number | null;
  laps_down: number;
  best_lap_time_ms: number | null;
  points_awarded: number | null;
  penalty_time_ms: number | null;
  result_status: string | null;
  result_reason: string | null;
  is_fastest_lap: boolean;
}

interface DriverPositionTrace {
  session_participant_id: number;
  car_index: number;
  race_number: number | null;
  driver_name: string;
  team_name: string;
  team_color: string;
  is_player: boolean;
  grid_position: number | null;
  finish_position: number | null;
  result_status: string | null;
  positions: { lap: number; position: number }[];
}

interface SessionPositionsPayload {
  session_id: number;
  total_laps: number;
  grid_size: number;
  drivers: DriverPositionTrace[];
}

interface RaceEventItem {
  id: number;
  session_time_ms: number | null;
  lap_num: number | null;
  event_code: string;
  participant_id: number | null;
  driver_name: string | null;
  race_number: number | null;
  is_player: boolean;
  other_participant_id: number | null;
  other_driver_name: string | null;
  other_is_player: boolean;
  payload: Record<string, unknown> | null;
}

interface PenaltyItem {
  id: number;
  session_participant_id: number;
  driver_name: string;
  race_number: number | null;
  is_player: boolean;
  lap_num: number | null;
  session_time_ms: number | null;
  penalty_type: string | null;
  infringement_type: string | null;
  time_seconds: number | null;
  position_penalty: number | null;
  served: boolean | null;
  notes: string | null;
}

interface ConditionSample {
  sample_index: number;
  session_time_ms: number | null;
  weather_code: number | null;
  weather_name: string | null;
  air_temp_c: number | null;
  track_temp_c: number | null;
  rain_percentage: number | null;
  safety_car_status: number | null;
}

interface SessionEventsPayload {
  session_id: number;
  race_events: RaceEventItem[];
  penalties: PenaltyItem[];
  conditions: ConditionSample[];
}

interface RaceResultsTabProps {
  sessionId: number;
}

type PositionScope = 'all' | 'top10' | 'near';
type FeedFilter = 'key' | 'penalties' | 'player' | 'all';

const KEY_EVENT_CODES = new Set([
  'FASTEST_LAP',
  'RETIREMENT',
  'FLASHBACK',
  'CHEQUERED_FLAG',
  'RACE_WINNER',
  'SC_FULL_DEPLOYED',
  'SC_VIRTUAL_DEPLOYED',
  'SC_FULL_RETURNING',
  'SC_VIRTUAL_ENDING',
  'SC_NONE_RESUME_RACE',
  'RED_FLAG',
]);

function formatDurationMs(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(3).padStart(6, '0');
  return mins > 0 ? `${mins}:${secs}` : `${secs}s`;
}

function formatGap(row: ClassificationRow): string {
  const status = (row.result_status || '').toLowerCase();
  if (status && status !== 'finished' && status !== 'active') {
    return status.toUpperCase();
  }
  if (row.finish_position === 1) {
    return formatDurationMs(row.total_time_ms);
  }
  if (row.laps_down > 0) {
    return `+${row.laps_down} ${row.laps_down === 1 ? 'Lap' : 'Laps'}`;
  }
  if (row.gap_to_winner_ms !== null && row.gap_to_winner_ms > 0) {
    return `+${(row.gap_to_winner_ms / 1000).toFixed(3)}s`;
  }
  return formatDurationMs(row.total_time_ms);
}

function humanizeSlug(raw?: string | null): string {
  if (!raw) return '—';
  return raw
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function formatEventLabel(ev: RaceEventItem): { badge: string; badgeCls: string; detail: string } {
  const code = ev.event_code;
  const driverLabel = ev.driver_name
    ? `${ev.driver_name}${ev.race_number ? ` #${ev.race_number}` : ''}`
    : null;
  const otherLabel = ev.other_driver_name || null;

  if (code === 'FASTEST_LAP') {
    const lapSec = typeof ev.payload?.lap_time_s === 'number' ? ev.payload.lap_time_s : null;
    return {
      badge: 'FASTEST LAP',
      badgeCls: 'purple',
      detail: `${driverLabel ?? 'Driver'}${lapSec ? ` set ${formatLapTime(Math.round(lapSec * 1000))}` : ' set fastest lap'}`,
    };
  }
  if (code === 'RETIREMENT') {
    const reason = typeof ev.payload?.reason === 'string' ? humanizeSlug(ev.payload.reason) : null;
    return {
      badge: 'RETIREMENT',
      badgeCls: 'red',
      detail: `${driverLabel ?? 'Driver'} retired${reason ? ` (${reason})` : ''}`,
    };
  }
  if (code.startsWith('SC_')) {
    return {
      badge: 'SAFETY CAR',
      badgeCls: 'amber',
      detail: humanizeSlug(code.replace(/^SC_/, '')),
    };
  }
  if (code === 'FLASHBACK') {
    return {
      badge: 'FLASHBACK',
      badgeCls: 'blue',
      detail: `${driverLabel ?? 'Player'} rewound session`,
    };
  }
  if (code === 'PENALTY') {
    const pType = typeof ev.payload?.penalty_type === 'string' ? humanizeSlug(ev.payload.penalty_type) : 'Penalty';
    const infr = typeof ev.payload?.infringement_type === 'string' ? humanizeSlug(ev.payload.infringement_type) : null;
    const tSec = typeof ev.payload?.time_s === 'number' && ev.payload.time_s > 0 && ev.payload.time_s < 255
      ? `+${ev.payload.time_s}s `
      : '';
    return {
      badge: 'PENALTY',
      badgeCls: 'amber',
      detail: `${driverLabel ?? 'Driver'} — ${tSec}${pType}${infr ? ` (${infr})` : ''}`,
    };
  }
  if (code === 'COLLISION') {
    return {
      badge: 'COLLISION',
      badgeCls: 'red',
      detail: `${driverLabel ?? 'Driver'}${otherLabel ? ` ↔ ${otherLabel}` : ''}`,
    };
  }
  if (code === 'OVERTAKE') {
    return {
      badge: 'OVERTAKE',
      badgeCls: 'green',
      detail: `${driverLabel ?? 'Driver'} passed ${otherLabel ?? 'car'}`,
    };
  }
  if (code === 'SPEED_TRAP') {
    const spd = typeof ev.payload?.speed_kph === 'number' ? `${ev.payload.speed_kph.toFixed(1)} km/h` : '';
    return {
      badge: 'SPEED TRAP',
      badgeCls: 'blue',
      detail: `${driverLabel ?? 'Driver'} ${spd}`.trim(),
    };
  }
  if (code === 'CHEQUERED_FLAG' || code === 'RACE_WINNER') {
    return {
      badge: code === 'RACE_WINNER' ? 'WINNER' : 'CHEQUERED',
      badgeCls: 'green',
      detail: code === 'RACE_WINNER' && driverLabel ? `${driverLabel} wins the race` : 'Chequered flag waved',
    };
  }
  return {
    badge: humanizeSlug(code),
    badgeCls: 'muted',
    detail: driverLabel ? `${driverLabel}` : humanizeSlug(code),
  };
}

export function RaceResultsTab({ sessionId }: RaceResultsTabProps) {
  const [results, setResults] = useState<ClassificationRow[]>([]);
  const [positions, setPositions] = useState<SessionPositionsPayload | null>(null);
  const [eventsData, setEventsData] = useState<SessionEventsPayload | null>(null);
  const [metrics, setMetrics] = useState<SessionPerformanceMetrics | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [selectedDriverId, setSelectedDriverId] = useState<number | null>(null);
  const [posScope, setPosScope] = useState<PositionScope>('all');
  const [feedFilter, setFeedFilter] = useState<FeedFilter>('key');
  const [feedLimit, setFeedLimit] = useState<number>(60);

  const abortRef = useRef<AbortController | null>(null);

  const fetchAll = useCallback(
    async (isInitial: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      if (isInitial) setLoading(true);
      try {
        const [resRes, posRes, evRes, metRes] = await Promise.all([
          fetch(`${API_BASE}/api/sessions/${sessionId}/results`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/positions`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/events`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/metrics`, { signal: controller.signal }),
        ]);
        if (controller.signal.aborted) return;

        if (resRes.ok) setResults(await resRes.json());
        if (posRes.ok) setPositions(await posRes.json());
        if (evRes.ok) setEventsData(await evRes.json());
        if (metRes.ok) setMetrics(await metRes.json());
      } catch (err) {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to fetch race results/events', err);
      } finally {
        if (!controller.signal.aborted && isInitial) setLoading(false);
      }
    },
    [sessionId],
  );

  useEffect(() => {
    setSelectedDriverId(null);
    setFeedLimit(60);
    fetchAll(true);
    return () => abortRef.current?.abort();
  }, [fetchAll]);

  useVisibilityInterval(() => {
    fetchAll(false);
  }, 5000);

  const playerResult = useMemo(() => results.find((r) => r.is_player) ?? null, [results]);

  // Position chart drivers filtered by scope
  const visibleDrivers = useMemo(() => {
    const all = positions?.drivers ?? [];
    if (all.length === 0) return [];
    const playerTrace = all.find((d) => d.is_player);

    if (posScope === 'top10') {
      return all.filter(
        (d) =>
          d.is_player ||
          d.session_participant_id === selectedDriverId ||
          (d.finish_position !== null && d.finish_position <= 10),
      );
    }
    if (posScope === 'near' && playerTrace && playerTrace.finish_position !== null) {
      const targetPos = playerTrace.finish_position;
      return all.filter(
        (d) =>
          d.is_player ||
          d.session_participant_id === selectedDriverId ||
          (d.finish_position !== null && Math.abs(d.finish_position - targetPos) <= 4),
      );
    }
    return all;
  }, [positions, posScope, selectedDriverId]);

  const rawEvents = useMemo(() => eventsData?.race_events ?? [], [eventsData?.race_events]);
  const rawPenalties = eventsData?.penalties ?? [];
  const conditions = useMemo(() => eventsData?.conditions ?? [], [eventsData?.conditions]);

  const filteredEvents = useMemo(() => {
    if (feedFilter === 'key') {
      return rawEvents.filter((ev) => {
        if (KEY_EVENT_CODES.has(ev.event_code)) return true;
        if (ev.event_code === 'PENALTY') {
          const tSec = typeof ev.payload?.time_s === 'number' ? ev.payload.time_s : 0;
          const pType = typeof ev.payload?.penalty_type === 'string' ? ev.payload.penalty_type : '';
          return tSec > 0 || pType !== 'warning' || ev.is_player;
        }
        return false;
      });
    }
    if (feedFilter === 'player') {
      return rawEvents.filter((ev) => ev.is_player || ev.other_is_player);
    }
    return rawEvents;
  }, [rawEvents, feedFilter]);

  // Condition summary
  const conditionSummary = useMemo(() => {
    if (conditions.length === 0) return null;
    const weathers = Array.from(new Set(conditions.map((c) => c.weather_name).filter(Boolean)));
    const trackTemps = conditions.map((c) => c.track_temp_c).filter((v): v is number => v !== null);
    const airTemps = conditions.map((c) => c.air_temp_c).filter((v): v is number => v !== null);
    const maxRain = Math.max(0, ...conditions.map((c) => c.rain_percentage ?? 0));
    const hadFullSc = conditions.some((c) => c.safety_car_status === 1);
    const hadVsc = conditions.some((c) => c.safety_car_status === 2);
    return {
      weatherText: weathers.join(' → ') || 'Clear',
      trackRange:
        trackTemps.length > 0
          ? `${Math.round(trackTemps[0])}°C${Math.round(trackTemps[0]) !== Math.round(trackTemps[trackTemps.length - 1]) ? ` → ${Math.round(trackTemps[trackTemps.length - 1])}°C` : ''}`
          : '—',
      airRange:
        airTemps.length > 0
          ? `${Math.round(airTemps[0])}°C${Math.round(airTemps[0]) !== Math.round(airTemps[airTemps.length - 1]) ? ` → ${Math.round(airTemps[airTemps.length - 1])}°C` : ''}`
          : '—',
      maxRain: Math.round(maxRain),
      scLabel: hadFullSc ? 'Safety Car' : hadVsc ? 'Virtual SC' : 'Green Flag',
    };
  }, [conditions]);

  if (loading) {
    return <div className="rr-empty-card">Loading race results and events...</div>;
  }

  const hasAnyData =
    results.length > 0 ||
    (positions?.drivers.length ?? 0) > 0 ||
    rawEvents.length > 0 ||
    rawPenalties.length > 0 ||
    Boolean(metrics && (metrics.consistency.score !== null || metrics.optimal_execution.score !== null));

  if (!hasAnyData) {
    return (
      <div className="rr-empty-card">
        <h3>No Race Classification or Events Recorded</h3>
        <p>
          Official classification, lap-by-lap position charts, and race control events populate
          automatically during Race, Sprint, and Qualifying sessions.
        </p>
      </div>
    );
  }

  // Position Chart SVG math
  const chartW = 860;
  const gridSize = Math.max(2, positions?.grid_size ?? 20);
  const totalLaps = Math.max(1, positions?.total_laps ?? 1);
  const chartH = Math.max(280, Math.min(460, gridSize * 19 + 54));
  const padL = 44;
  const padR = 124;
  const padT = 22;
  const padB = 28;
  const plotW = chartW - padL - padR;
  const plotH = chartH - padT - padB;

  const xForLap = (lap: number) => padL + (lap / Math.max(1, totalLaps)) * plotW;
  const yForPos = (pos: number) =>
    padT + ((Math.max(1, Math.min(gridSize, pos)) - 1) / Math.max(1, gridSize - 1)) * plotH;

  const lapTicks: number[] = [];
  const lapTickStep = totalLaps <= 12 ? 1 : totalLaps <= 25 ? 2 : 5;
  for (let l = 0; l <= totalLaps; l += lapTickStep) lapTicks.push(l);
  if (lapTicks[lapTicks.length - 1] !== totalLaps) lapTicks.push(totalLaps);

  const posTicks: number[] = [];
  const posStep = gridSize <= 10 ? 1 : 2;
  for (let p = 1; p <= gridSize; p += posStep) posTicks.push(p);
  if (posTicks[posTicks.length - 1] !== gridSize) posTicks.push(gridSize);

  const spotlightId = selectedDriverId;

  return (
    <div className="rr-stack">
      {/* 0. Race Performance Report Card */}
      <RaceReportCard metrics={metrics} />

      {/* Player Result Summary Strip */}
      {playerResult && (
        <section className="rr-kpi-grid" aria-label="Your race summary">
          <div className="rr-kpi-card highlight">
            <span className="rr-kpi-label">Your Finish</span>
            <strong className="rr-kpi-val">
              P{playerResult.finish_position ?? '—'}
            </strong>
            <span className="rr-kpi-sub">
              Grid P{playerResult.grid_position ?? '—'}
              {playerResult.positions_gained !== null && playerResult.positions_gained !== 0
                ? ` (${playerResult.positions_gained > 0 ? '+' : ''}${playerResult.positions_gained})`
                : ''}
            </span>
          </div>

          <div className="rr-kpi-card">
            <span className="rr-kpi-label">Points</span>
            <strong className="rr-kpi-val">{playerResult.points_awarded ?? 0}</strong>
            <span className="rr-kpi-sub">
              {playerResult.laps_completed ?? 0} laps · {playerResult.num_pit_stops ?? 0} pit stops
            </span>
          </div>

          <div className="rr-kpi-card">
            <span className="rr-kpi-label">Best Lap</span>
            <strong className="rr-kpi-val mono">
              {formatLapTime(playerResult.best_lap_time_ms)}
            </strong>
            <span className="rr-kpi-sub">
              {playerResult.is_fastest_lap ? 'Fastest lap of race' : formatGap(playerResult)}
            </span>
          </div>

          <div className="rr-kpi-card">
            <span className="rr-kpi-label">Penalties</span>
            <strong className="rr-kpi-val">
              {playerResult.penalty_time_ms && playerResult.penalty_time_ms > 0
                ? `+${Math.round(playerResult.penalty_time_ms / 1000)}s`
                : 'Clean'}
            </strong>
            <span className="rr-kpi-sub">
              {playerResult.num_penalties ?? 0} logged
            </span>
          </div>
        </section>
      )}

      {/* 1. Full-Grid Position Chart */}
      {positions && positions.drivers.length > 0 && (
        <section className="rr-panel-card">
          <div className="rr-panel-header">
            <div>
              <h2>Lap-by-Lap Position Chart</h2>
            </div>
            <div className="rr-header-controls">
              {spotlightId !== null && (
                <button
                  type="button"
                  className="rr-clear-btn"
                  onClick={() => setSelectedDriverId(null)}
                >
                  Clear Focus
                </button>
              )}
              <div className="scope-toggle" role="group" aria-label="Position chart filter">
                <button
                  type="button"
                  className={`scope-btn ${posScope === 'all' ? 'active' : ''}`}
                  onClick={() => setPosScope('all')}
                >
                  All Grid
                </button>
                <button
                  type="button"
                  className={`scope-btn ${posScope === 'top10' ? 'active' : ''}`}
                  onClick={() => setPosScope('top10')}
                >
                  Top 10 + You
                </button>
                <button
                  type="button"
                  className={`scope-btn ${posScope === 'near' ? 'active' : ''}`}
                  onClick={() => setPosScope('near')}
                >
                  Near You
                </button>
              </div>
            </div>
          </div>

          <div className="rr-pos-chart-wrap">
            <svg
              className="rr-pos-svg"
              viewBox={`0 0 ${chartW} ${chartH}`}
              role="img"
              aria-label="Race position progression by lap"
            >
              {/* Horizontal Position Gridlines */}
              {posTicks.map((pos) => {
                const y = yForPos(pos);
                return (
                  <g key={pos}>
                    <line
                      x1={padL}
                      y1={y}
                      x2={chartW - padR}
                      y2={y}
                      stroke={pos === 1 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.05)'}
                    />
                    <text
                      x={padL - 8}
                      y={y + 3.5}
                      textAnchor="end"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      P{pos}
                    </text>
                  </g>
                );
              })}

              {/* Vertical Lap Gridlines */}
              {lapTicks.map((lap) => {
                const x = xForLap(lap);
                return (
                  <g key={lap}>
                    <line
                      x1={x}
                      y1={padT}
                      x2={x}
                      y2={padT + plotH}
                      stroke={lap === 0 ? 'rgba(255,255,255,0.16)' : 'rgba(255,255,255,0.05)'}
                      strokeDasharray={lap === 0 ? undefined : '3 3'}
                    />
                    <text
                      x={x}
                      y={chartH - 8}
                      textAnchor="middle"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {lap === 0 ? 'Grid' : `L${lap}`}
                    </text>
                  </g>
                );
              })}

              {/* Driver Position Traces (non-player first, then spotlight/player on top) */}
              {[...visibleDrivers]
                .sort((a, b) => {
                  const pa = a.session_participant_id === spotlightId ? 2 : a.is_player ? 1 : 0;
                  const pb = b.session_participant_id === spotlightId ? 2 : b.is_player ? 1 : 0;
                  return pa - pb;
                })
                .map((drv) => {
                  const isFocused = drv.session_participant_id === spotlightId;
                  const isEmphasized = spotlightId !== null ? isFocused : drv.is_player;
                  const dimmed = spotlightId !== null && !isFocused;
                  const strokeColor = drv.is_player ? '#00ff87' : drv.team_color || '#9ca3af';
                  const pts = drv.positions
                    .map((pt) => `${xForLap(pt.lap).toFixed(1)},${yForPos(pt.position).toFixed(1)}`)
                    .join(' ');
                  const lastPt = drv.positions[drv.positions.length - 1];
                  const labelText = drv.is_player
                    ? `P${drv.finish_position ?? lastPt.position} YOU`
                    : `P${drv.finish_position ?? lastPt.position} ${drv.driver_name.slice(0, 12)}`;

                  return (
                    <g
                      key={drv.session_participant_id}
                      className="rr-driver-line"
                      onClick={() =>
                        setSelectedDriverId((prev) =>
                          prev === drv.session_participant_id ? null : drv.session_participant_id,
                        )
                      }
                    >
                      <polyline
                        fill="none"
                        stroke={strokeColor}
                        strokeWidth={isEmphasized ? 3.2 : 1.5}
                        opacity={dimmed ? 0.16 : isEmphasized ? 1 : 0.6}
                        strokeLinejoin="round"
                        strokeLinecap="round"
                        points={pts}
                      />
                      {isEmphasized &&
                        drv.positions.map((pt) => (
                          <circle
                            key={pt.lap}
                            cx={xForLap(pt.lap)}
                            cy={yForPos(pt.position)}
                            r="3.5"
                            fill={strokeColor}
                            stroke="#0a0a0f"
                            strokeWidth="1.5"
                          />
                        ))}
                      {lastPt && (
                        <text
                          x={chartW - padR + 8}
                          y={yForPos(lastPt.position) + 3.5}
                          fill={isEmphasized ? strokeColor : '#9ca3af'}
                          opacity={dimmed ? 0.25 : isEmphasized ? 1 : 0.8}
                          fontSize={isEmphasized ? '10.5' : '9.5'}
                          fontWeight={isEmphasized ? '800' : '500'}
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        >
                          {labelText}
                        </text>
                      )}
                    </g>
                  );
                })}
            </svg>
          </div>
        </section>
      )}

      {/* 2. Official Classification Table */}
      {results.length > 0 && (
        <section className="rr-panel-card">
          <div className="rr-panel-header">
            <h2>Official Race Classification ({results.length})</h2>
          </div>

          <div className="table-wrapper">
            <table className="f1-table">
              <thead>
                <tr>
                  <th>POS</th>
                  <th>+/-</th>
                  <th>DRIVER</th>
                  <th>TEAM</th>
                  <th>LAPS</th>
                  <th>TIME / GAP</th>
                  <th>BEST LAP</th>
                  <th>PITS</th>
                  <th>PENALTY</th>
                  <th>PTS</th>
                </tr>
              </thead>
              <tbody>
                {results.map((row) => {
                  const gained = row.positions_gained;
                  const isFocused = row.session_participant_id === selectedDriverId;
                  return (
                    <tr
                      key={row.id}
                      className={`table-row-clickable ${row.is_player ? 'rr-row-player' : ''} ${isFocused ? 'row-selected' : ''}`}
                      onClick={() =>
                        setSelectedDriverId((prev) =>
                          prev === row.session_participant_id ? null : row.session_participant_id,
                        )
                      }
                    >
                      <td className="cell-lap-num">
                        P{row.finish_position ?? row.classification_position ?? '—'}
                      </td>
                      <td className="rr-delta-cell">
                        {gained === null || gained === 0 ? (
                          <span className="rr-delta flat">—</span>
                        ) : gained > 0 ? (
                          <span className="rr-delta up">▲{gained}</span>
                        ) : (
                          <span className="rr-delta down">▼{Math.abs(gained)}</span>
                        )}
                      </td>
                      <td className="cell-driver">
                        <span
                          className="rr-team-bar"
                          style={{ background: row.team_color || '#9ca3af' }}
                          aria-hidden="true"
                        />
                        <span>{row.driver_name}</span>
                        {row.race_number !== null && (
                          <span className="rr-car-num">#{row.race_number}</span>
                        )}
                        {row.is_player && <span className="player-mini-tag">YOU</span>}
                      </td>
                      <td className="rr-team-cell">{row.team_name || '—'}</td>
                      <td>{row.laps_completed ?? '—'}</td>
                      <td className="rr-mono">{formatGap(row)}</td>
                      <td className="rr-mono">
                        <span className={`time-badge ${row.is_fastest_lap ? 'purple' : ''}`}>
                          {formatLapTime(row.best_lap_time_ms)}
                        </span>
                      </td>
                      <td>{row.num_pit_stops ?? 0}</td>
                      <td className="rr-mono">
                        {row.penalty_time_ms && row.penalty_time_ms > 0 ? (
                          <span className="rr-pen-pill">
                            +{Math.round(row.penalty_time_ms / 1000)}s
                          </span>
                        ) : (
                          '—'
                        )}
                      </td>
                      <td className="rr-pts-cell">
                        {row.points_awarded && row.points_awarded > 0 ? row.points_awarded : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 3. Track Conditions + Race Control & Penalties Feed */}
      <section className="rr-panel-card">
        <div className="rr-panel-header">
          <h2>Race Control &amp; Track Conditions</h2>
          <div className="scope-toggle" role="group" aria-label="Race control event filter">
            <button
              type="button"
              className={`scope-btn ${feedFilter === 'key' ? 'active' : ''}`}
              onClick={() => setFeedFilter('key')}
            >
              Key Events
            </button>
            <button
              type="button"
              className={`scope-btn ${feedFilter === 'penalties' ? 'active' : ''}`}
              onClick={() => setFeedFilter('penalties')}
            >
              Penalties ({rawPenalties.length})
            </button>
            <button
              type="button"
              className={`scope-btn ${feedFilter === 'player' ? 'active' : ''}`}
              onClick={() => setFeedFilter('player')}
            >
              Your Events
            </button>
            <button
              type="button"
              className={`scope-btn ${feedFilter === 'all' ? 'active' : ''}`}
              onClick={() => setFeedFilter('all')}
            >
              All ({rawEvents.length})
            </button>
          </div>
        </div>

        {conditionSummary && (
          <div className="rr-conditions-strip">
            <div>
              <span>Weather</span>
              <strong>{conditionSummary.weatherText}</strong>
            </div>
            <div>
              <span>Track Temp</span>
              <strong>{conditionSummary.trackRange}</strong>
            </div>
            <div>
              <span>Air Temp</span>
              <strong>{conditionSummary.airRange}</strong>
            </div>
            <div>
              <span>Max Rain</span>
              <strong>{conditionSummary.maxRain}%</strong>
            </div>
            <div>
              <span>Race Status</span>
              <strong>{conditionSummary.scLabel}</strong>
            </div>
          </div>
        )}

        {feedFilter === 'penalties' ? (
          rawPenalties.length === 0 ? (
            <p className="empty-inline-msg">No penalties or warnings logged in this session.</p>
          ) : (
            <div className="table-wrapper">
              <table className="f1-table">
                <thead>
                  <tr>
                    <th>LAP</th>
                    <th>DRIVER</th>
                    <th>PENALTY</th>
                    <th>INFRINGEMENT</th>
                    <th>TIME / GRID</th>
                  </tr>
                </thead>
                <tbody>
                  {rawPenalties.slice(0, feedLimit).map((p) => (
                    <tr key={p.id} className={p.is_player ? 'rr-row-player' : ''}>
                      <td className="cell-lap-num">L{p.lap_num ?? '—'}</td>
                      <td className="cell-driver">
                        {p.driver_name}
                        {p.race_number !== null && <span className="rr-car-num">#{p.race_number}</span>}
                        {p.is_player && <span className="player-mini-tag">YOU</span>}
                      </td>
                      <td>
                        <span
                          className={`rr-event-badge ${p.penalty_type === 'warning' ? 'muted' : 'amber'}`}
                        >
                          {humanizeSlug(p.penalty_type)}
                        </span>
                      </td>
                      <td>{humanizeSlug(p.infringement_type)}</td>
                      <td className="rr-mono">
                        {p.time_seconds && p.time_seconds > 0
                          ? `+${p.time_seconds}s`
                          : p.position_penalty && p.position_penalty > 0
                            ? `+${p.position_penalty} grid`
                            : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {rawPenalties.length > feedLimit && (
                <div className="rr-load-more">
                  <button
                    type="button"
                    className="btn-secondary-action"
                    onClick={() => setFeedLimit((n) => n + 80)}
                  >
                    Show More ({rawPenalties.length - feedLimit} remaining)
                  </button>
                </div>
              )}
            </div>
          )
        ) : filteredEvents.length === 0 ? (
          <p className="empty-inline-msg">No events matching this filter.</p>
        ) : (
          <>
            <ul className="rr-event-list">
              {filteredEvents.slice(0, feedLimit).map((ev) => {
                const { badge, badgeCls, detail } = formatEventLabel(ev);
                return (
                  <li
                    key={ev.id}
                    className={`rr-event-row ${ev.is_player || ev.other_is_player ? 'is-player' : ''}`}
                  >
                    <span className="rr-event-lap">
                      {ev.lap_num ? `L${ev.lap_num}` : '—'}
                    </span>
                    <span className={`rr-event-badge ${badgeCls}`}>{badge}</span>
                    <span className="rr-event-detail">
                      {detail}
                      {(ev.is_player || ev.other_is_player) && (
                        <span className="player-mini-tag">YOU</span>
                      )}
                    </span>
                  </li>
                );
              })}
            </ul>
            {filteredEvents.length > feedLimit && (
              <div className="rr-load-more">
                <button
                  type="button"
                  className="btn-secondary-action"
                  onClick={() => setFeedLimit((n) => n + 80)}
                >
                  Show More ({filteredEvents.length - feedLimit} remaining)
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
