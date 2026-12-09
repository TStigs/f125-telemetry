import { useMemo, useState } from 'react';
import './TyreStrategyTimeline.css';

export interface RaceStintRow {
  stint_id: number;
  stint_number: number;
  actual_compound: string | null;
  visual_compound: string | null;
  start_lap: number | null;
  end_lap: number | null;
  stint_laps: number | null;
  starting_wear_pct: number | null;
  ending_wear_pct: number | null;
  is_new_tyre: boolean | number;
  session_participant_id: number;
  car_index: number;
  is_player: boolean | number;
  is_ai: boolean | number;
  driver_name: string;
  team_name: string;
  team_color_hex: string | null;
  finish_position: number | null;
  grid_position: number | null;
  result_status: string | null;
  session_id: number;
  session_type: string | null;
  total_laps: number | null;
  track_name: string | null;
}

export interface PitStopRow {
  id: number;
  session_participant_id: number;
  driver_name: string;
  lap_num: number;
  pit_entry_session_time_ms: number | null;
  pit_exit_session_time_ms: number | null;
  stationary_time_ms: number | null;
  total_pit_lane_time_ms: number | null;
  tyre_stint_before_id: number | null;
  tyre_stint_after_id: number | null;
}

export interface SessionStintsPayload {
  session_id: number;
  session_type: string | null;
  total_laps: number;
  stints: RaceStintRow[];
  pit_stops: PitStopRow[];
}

export interface StrategyLapRef {
  id: number;
  session_participant_id?: number;
  is_player?: boolean;
  lap_num: number;
  lap_status?: string;
  lap_time_ms: number | null;
  tyre_compound: string;
  tyre_actual_compound?: string | null;
  is_valid: boolean;
  is_pit_in_lap?: boolean;
  is_pit_out_lap?: boolean;
  max_wear: number;
}

interface TyreStrategyTimelineProps {
  data: SessionStintsPayload | null;
  laps: StrategyLapRef[];
}

type CompoundKey = 'soft' | 'medium' | 'hard' | 'inter' | 'wet' | 'unknown';
type FilterMode = 'all' | 'active' | 'player';

interface DriverTimelineGroup {
  participantId: number;
  carIndex: number;
  driverName: string;
  teamName: string;
  teamColor: string;
  isPlayer: boolean;
  isAi: boolean;
  finishPosition: number | null;
  resultStatus: string | null;
  stints: RaceStintRow[];
  pits: PitStopRow[];
  maxLap: number;
}

function getCompoundKey(visual?: string | null, actual?: string | null): CompoundKey {
  const v = (visual || actual || '').toLowerCase();
  if (v.includes('inter')) return 'inter';
  if (v.includes('wet')) return 'wet';
  if (v.includes('soft') || v === 'c5' || v === 'c6') return 'soft';
  if (v.includes('medium') || v === 'c4' || v === 'c3') return 'medium';
  if (v.includes('hard') || v.includes('dry') || v === 'c2' || v === 'c1' || v === 'c0') return 'hard';
  return 'unknown';
}

function getCompoundCode(key: CompoundKey): string {
  switch (key) {
    case 'soft':
      return 'S';
    case 'medium':
      return 'M';
    case 'hard':
      return 'H';
    case 'inter':
      return 'I';
    case 'wet':
      return 'W';
    default:
      return '?';
  }
}

function formatLapMs(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(3);
  return mins > 0 ? `${mins}:${secs.padStart(6, '0')}` : `${secs}s`;
}

function formatLapAxisMs(ms: number): string {
  if (!ms || ms <= 0) return '—';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(1);
  return mins > 0 ? `${mins}:${secs.padStart(4, '0')}` : `${secs}s`;
}

function formatSeconds(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  return `${(ms / 1000).toFixed(2)}s`;
}

function isRealPitStop(pit: PitStopRow, stintCount: number, isPractice: boolean): boolean {
  if (pit.stationary_time_ms && pit.stationary_time_ms > 0) return true;
  if (stintCount > 1) return true;
  // In Practice/Quali, Lap 1 pit exits are garage roll-outs rather than race pit stops
  if (isPractice && pit.lap_num <= 1) return false;
  return pit.lap_num > 1;
}

export const TyreStrategyTimeline: React.FC<TyreStrategyTimelineProps> = ({ data, laps }) => {
  const [filter, setFilter] = useState<FilterMode>('all');
  const [selectedStintId, setSelectedStintId] = useState<number | null>(null);
  const [hoveredDegLap, setHoveredDegLap] = useState<number | null>(null);

  const isPractice = useMemo(() => {
    const st = (data?.session_type || '').toLowerCase();
    return st.includes('practice') || st.includes('qualifying') || st.includes('shootout');
  }, [data?.session_type]);

  const { drivers, scaleMaxLap, compoundCounts, realPitCount } = useMemo(() => {
    if (!data || data.stints.length === 0) {
      return {
        drivers: [] as DriverTimelineGroup[],
        scaleMaxLap: 1,
        compoundCounts: {} as Record<CompoundKey, number>,
        realPitCount: 0,
      };
    }

    const pitsByParticipant = new Map<number, PitStopRow[]>();
    for (const pit of data.pit_stops) {
      const list = pitsByParticipant.get(pit.session_participant_id) || [];
      list.push(pit);
      pitsByParticipant.set(pit.session_participant_id, list);
    }

    const groups = new Map<number, DriverTimelineGroup>();
    const counts: Record<CompoundKey, number> = {
      soft: 0,
      medium: 0,
      hard: 0,
      inter: 0,
      wet: 0,
      unknown: 0,
    };
    let maxLapSeen = Math.max(data.total_laps || 1, 1);

    for (const st of data.stints) {
      const pid = st.session_participant_id;
      const cKey = getCompoundKey(st.visual_compound, st.actual_compound);
      counts[cKey] = (counts[cKey] || 0) + 1;

      const endLap = st.end_lap ?? st.start_lap ?? 1;
      if (endLap > maxLapSeen) maxLapSeen = endLap;

      let grp = groups.get(pid);
      if (!grp) {
        grp = {
          participantId: pid,
          carIndex: st.car_index,
          driverName: st.driver_name,
          teamName: st.team_name,
          teamColor: st.team_color_hex || '#94a3b8',
          isPlayer: Boolean(st.is_player),
          isAi: Boolean(st.is_ai),
          finishPosition: st.finish_position,
          resultStatus: st.result_status,
          stints: [],
          pits: [],
          maxLap: endLap,
        };
        groups.set(pid, grp);
      }
      grp.stints.push(st);
      if (endLap > grp.maxLap) grp.maxLap = endLap;
    }

    let totalRealPits = 0;
    for (const grp of groups.values()) {
      grp.stints.sort((a, b) => a.stint_number - b.stint_number);
      const rawPits = pitsByParticipant.get(grp.participantId) || [];
      grp.pits = rawPits.filter((p) => isRealPitStop(p, grp.stints.length, isPractice));
      totalRealPits += grp.pits.length;
    }

    // Also inspect laps to make sure scaleMaxLap covers any active lap
    for (const l of laps) {
      if (l.lap_num > maxLapSeen) maxLapSeen = l.lap_num;
    }

    const sortedDrivers = Array.from(groups.values()).sort((a, b) => {
      const aPos = a.finishPosition ?? 999;
      const bPos = b.finishPosition ?? 999;
      if (aPos !== bPos) return aPos - bPos;
      if (a.isPlayer !== b.isPlayer) return a.isPlayer ? -1 : 1;
      if (a.maxLap !== b.maxLap) return b.maxLap - a.maxLap;
      return a.carIndex - b.carIndex;
    });

    return {
      drivers: sortedDrivers,
      scaleMaxLap: maxLapSeen,
      compoundCounts: counts,
      realPitCount: totalRealPits,
    };
  }, [data, laps, isPractice]);

  const visibleDrivers = useMemo(() => {
    if (filter === 'player') return drivers.filter((d) => d.isPlayer);
    if (filter === 'active') return drivers.filter((d) => d.isPlayer || d.maxLap > 1 || d.stints.length > 1);
    return drivers;
  }, [drivers, filter]);

  // Pick selected stint (defaulting to player's latest stint, or first visible stint)
  const activeSelection = useMemo(() => {
    if (drivers.length === 0) return null;
    if (selectedStintId !== null) {
      for (const d of drivers) {
        const found = d.stints.find((s) => s.stint_id === selectedStintId);
        if (found) return { driver: d, stint: found };
      }
    }
    const player = drivers.find((d) => d.isPlayer) || drivers[0];
    if (!player || player.stints.length === 0) return null;
    return { driver: player, stint: player.stints[player.stints.length - 1] };
  }, [drivers, selectedStintId]);

  // Compute average clean pace & pit info for the currently inspected stint
  const inspectedStats = useMemo(() => {
    if (!activeSelection) return null;
    const { driver, stint } = activeSelection;
    const sStart = stint.start_lap ?? 1;
    const sEnd = stint.end_lap ?? sStart;
    const stintLaps = laps.filter(
      (l) =>
        l.session_participant_id === driver.participantId &&
        l.lap_num >= sStart &&
        l.lap_num <= sEnd &&
        l.lap_time_ms !== null &&
        l.lap_time_ms > 10000
    );
    const cleanLaps = stintLaps.filter((l) => l.is_valid && !l.is_pit_in_lap && !l.is_pit_out_lap);
    const pacePool = cleanLaps.length > 0 ? cleanLaps : stintLaps;
    const avgLapMs =
      pacePool.length > 0
        ? Math.round(pacePool.reduce((acc, l) => acc + (l.lap_time_ms || 0), 0) / pacePool.length)
        : null;
    const bestLapMs =
      pacePool.length > 0 ? Math.min(...pacePool.map((l) => l.lap_time_ms || Infinity)) : null;

    const pitAfter = driver.pits.find(
      (p) => p.tyre_stint_before_id === stint.stint_id || p.lap_num === sEnd
    );

    const lapCount = stint.stint_laps ?? Math.max(1, sEnd - sStart + 1);
    const wearDelta =
      stint.starting_wear_pct !== null && stint.ending_wear_pct !== null
        ? Math.max(0, stint.ending_wear_pct - stint.starting_wear_pct)
        : null;
    const wearPerLap = wearDelta !== null && lapCount > 0 ? wearDelta / lapCount : null;

    return {
      lapCount,
      avgLapMs,
      bestLapMs: bestLapMs && Number.isFinite(bestLapMs) ? bestLapMs : null,
      completedInStint: stintLaps.length,
      wearDelta,
      wearPerLap,
      pitAfter: pitAfter || null,
    };
  }, [activeSelection, laps]);

  // Player tyre wear & lap time progression curve
  const playerDegLaps = useMemo(() => {
    return laps
      .filter(
        (l) =>
          l.is_player &&
          ((l.max_wear !== undefined && l.max_wear > 0) ||
            (l.lap_time_ms !== null && l.lap_time_ms > 10000))
      )
      .sort((a, b) => a.lap_num - b.lap_num);
  }, [laps]);

  const degSummary = useMemo(() => {
    const wearPts = playerDegLaps.filter((l) => l.max_wear > 0);
    if (wearPts.length < 2) return null;
    const first = wearPts[0];
    const last = wearPts[wearPts.length - 1];
    const lapSpan = Math.max(1, last.lap_num - first.lap_num);
    const rate = (last.max_wear - first.max_wear) / lapSpan;
    return {
      startWear: first.max_wear,
      endWear: last.max_wear,
      wearPerLap: rate,
    };
  }, [playerDegLaps]);

  // Lap ruler ticks
  const rulerTicks = useMemo(() => {
    const step = scaleMaxLap <= 10 ? 1 : scaleMaxLap <= 30 ? 5 : 10;
    const ticks: number[] = [1];
    for (let t = step; t < scaleMaxLap; t += step) {
      if (t > 1) ticks.push(t);
    }
    if (scaleMaxLap > 1 && ticks[ticks.length - 1] !== scaleMaxLap) {
      ticks.push(scaleMaxLap);
    }
    return ticks;
  }, [scaleMaxLap]);

  if (!data || drivers.length === 0) {
    return (
      <section className="strategy-section" aria-label="Tyre Strategy and Stint Timeline">
        <div className="strategy-header">
          <div>
            <h3>🛞 Tyre Strategy &amp; Stint Timeline</h3>
            <p className="strategy-subtitle">
              Full-grid compound stints, pit stop windows, and tyre wear progression appear here once Session History packets arrive.
            </p>
          </div>
        </div>
      </section>
    );
  }

  // SVG chart bounds for player tyre degradation (dual Y-axes: Lap Time left, Max Tyre Wear % right)
  const chartW = 800;
  const chartH = 220;
  const padLeft = 86;
  const padRight = 76;
  const padTop = 34;
  const padBottom = 42;
  const plotW = chartW - padLeft - padRight;
  const plotH = chartH - padTop - padBottom;

  const timedPlayerLaps = playerDegLaps.filter((l) => l.lap_time_ms && l.lap_time_ms > 10000);
  const rawMinLapMs = timedPlayerLaps.length > 0 ? Math.min(...timedPlayerLaps.map((l) => l.lap_time_ms!)) : 0;
  const rawMaxLapMs = timedPlayerLaps.length > 0 ? Math.max(...timedPlayerLaps.map((l) => l.lap_time_ms!)) : 0;
  const rawSpanMs = Math.max(rawMaxLapMs - rawMinLapMs, 600);
  const lapPadMs = Math.round(rawSpanMs * 0.18);
  const axisMinLapMs = Math.max(0, rawMinLapMs - lapPadMs);
  const axisMaxLapMs = rawMaxLapMs + lapPadMs;
  const lapMsRange = Math.max(axisMaxLapMs - axisMinLapMs, 500);

  const rawMaxWear = Math.max(...playerDegLaps.map((l) => l.max_wear), 0);
  const axisMaxWear = Math.max(10, Math.ceil((rawMaxWear * 1.15) / 5) * 5);

  const degX = (idx: number) =>
    playerDegLaps.length <= 1
      ? padLeft + plotW / 2
      : padLeft + (idx / (playerDegLaps.length - 1)) * plotW;
  // Both Y-axes ascend upward: higher = more tyre wear (right) and slower lap time (left)
  const wearY = (wear: number) => padTop + plotH - (wear / axisMaxWear) * plotH;
  const paceY = (ms: number) => padTop + plotH - ((ms - axisMinLapMs) / lapMsRange) * plotH;

  const activeDegIdx =
    hoveredDegLap !== null
      ? playerDegLaps.findIndex((l) => l.lap_num === hoveredDegLap)
      : playerDegLaps.length - 1;
  const activeDegPoint = activeDegIdx >= 0 ? playerDegLaps[activeDegIdx] : null;
  const prevDegPoint = activeDegIdx > 0 ? playerDegLaps[activeDegIdx - 1] : null;
  const activeWearDelta =
    activeDegPoint && prevDegPoint && activeDegPoint.max_wear >= prevDegPoint.max_wear
      ? activeDegPoint.max_wear - prevDegPoint.max_wear
      : null;

  return (
    <section className="strategy-section" aria-label="Tyre Strategy and Stint Timeline">
      <div className="strategy-header">
        <div className="strategy-title-block">
          <h3>🛞 Tyre Strategy &amp; Stint Timeline</h3>
          <span className="strategy-meta-pills">
            <span className="strategy-pill">{drivers.length} Cars</span>
            <span className="strategy-pill">{scaleMaxLap} Lap Scale</span>
            {realPitCount > 0 && <span className="strategy-pill accent">{realPitCount} Pit Stops</span>}
          </span>
        </div>

        <div className="strategy-controls">
          <div className="compound-legend" aria-label="Tyre compound legend">
            {(['soft', 'medium', 'hard', 'inter', 'wet'] as CompoundKey[]).map((ck) => {
              const count = compoundCounts[ck] || 0;
              if (count === 0) return null;
              return (
                <span key={ck} className="legend-chip">
                  <span className={`compound-dot compound-${ck}`}>{getCompoundCode(ck)}</span>
                  <span className="legend-label">{ck}</span>
                  <span className="legend-count">{count}</span>
                </span>
              );
            })}
          </div>

          <div className="strategy-filter-group" role="group" aria-label="Filter drivers">
            <button
              type="button"
              className={`filter-pill ${filter === 'all' ? 'active' : ''}`}
              aria-pressed={filter === 'all'}
              onClick={() => setFilter('all')}
            >
              All ({drivers.length})
            </button>
            <button
              type="button"
              className={`filter-pill ${filter === 'active' ? 'active' : ''}`}
              aria-pressed={filter === 'active'}
              onClick={() => setFilter('active')}
            >
              Multi-Lap
            </button>
            <button
              type="button"
              className={`filter-pill ${filter === 'player' ? 'active' : ''}`}
              aria-pressed={filter === 'player'}
              onClick={() => setFilter('player')}
            >
              Player
            </button>
          </div>
        </div>
      </div>

      {/* Interactive Stint Inspector Strip */}
      {activeSelection && inspectedStats && (
        <div className="stint-inspector" aria-live="polite">
          <div className="inspector-driver">
            <span
              className="inspector-team-bar"
              style={{ backgroundColor: activeSelection.driver.teamColor }}
            />
            <div>
              <div className="inspector-name-row">
                <strong>{activeSelection.driver.driverName}</strong>
                {activeSelection.driver.isPlayer && <span className="you-chip">YOU</span>}
                <span className="inspector-team">{activeSelection.driver.teamName}</span>
              </div>
              <div className="inspector-sub">
                Stint #{activeSelection.stint.stint_number} ·{' '}
                {activeSelection.stint.is_new_tyre ? 'New Set' : 'Used Set'}
              </div>
            </div>
          </div>

          <div className="inspector-metrics">
            <div className="inspector-stat">
              <span>Compound</span>
              <strong className="compound-inline">
                <span
                  className={`compound-dot compound-${getCompoundKey(
                    activeSelection.stint.visual_compound,
                    activeSelection.stint.actual_compound
                  )}`}
                >
                  {getCompoundCode(
                    getCompoundKey(
                      activeSelection.stint.visual_compound,
                      activeSelection.stint.actual_compound
                    )
                  )}
                </span>
                {activeSelection.stint.visual_compound || 'Unknown'}
                {activeSelection.stint.actual_compound &&
                activeSelection.stint.actual_compound !== activeSelection.stint.visual_compound
                  ? ` (${activeSelection.stint.actual_compound})`
                  : ''}
              </strong>
            </div>

            <div className="inspector-stat">
              <span>Laps</span>
              <strong>
                L{activeSelection.stint.start_lap ?? 1}–L{activeSelection.stint.end_lap ?? 1} ({inspectedStats.lapCount}L)
              </strong>
            </div>

            <div className="inspector-stat">
              <span>Stint Wear</span>
              <strong>
                {activeSelection.stint.ending_wear_pct !== null
                  ? `${(activeSelection.stint.starting_wear_pct ?? 0).toFixed(1)}% → ${activeSelection.stint.ending_wear_pct.toFixed(1)}%`
                  : 'N/A (AI)'}
                {inspectedStats.wearPerLap !== null && inspectedStats.wearPerLap > 0
                  ? ` (${inspectedStats.wearPerLap.toFixed(1)}%/L)`
                  : ''}
              </strong>
            </div>

            <div className="inspector-stat">
              <span>Avg / Best Pace</span>
              <strong>
                {formatLapMs(inspectedStats.avgLapMs)} / {formatLapMs(inspectedStats.bestLapMs)}
              </strong>
            </div>

            {inspectedStats.pitAfter && (
              <div className="inspector-stat">
                <span>Pit Stop (L{inspectedStats.pitAfter.lap_num})</span>
                <strong>
                  {inspectedStats.pitAfter.stationary_time_ms
                    ? `${formatSeconds(inspectedStats.pitAfter.stationary_time_ms)} stop · `
                    : ''}
                  {formatSeconds(inspectedStats.pitAfter.total_pit_lane_time_ms)} lane
                </strong>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Broadcast Stint Timeline Grid */}
      <div className="timeline-scroll-container">
        <div className="timeline-grid">
          {/* Lap Scale Header */}
          <div className="timeline-row timeline-ruler-row" aria-hidden="true">
            <div className="driver-col ruler-label">DRIVER / TEAM</div>
            <div className="bars-col ruler-track">
              {rulerTicks.map((lapTick) => {
                const leftPct = ((lapTick - 1) / scaleMaxLap) * 100;
                const isLast = lapTick === scaleMaxLap;
                return (
                  <span
                    key={lapTick}
                    className={`ruler-tick ${isLast ? 'tick-end' : ''}`}
                    style={{ left: isLast ? '100%' : `${leftPct}%` }}
                  >
                    L{lapTick}
                  </span>
                );
              })}
            </div>
            <div className="summary-col ruler-label">STINTS</div>
          </div>

          {/* Driver Rows */}
          {visibleDrivers.map((drv, idx) => (
            <div
              key={drv.participantId}
              className={`timeline-row driver-row ${drv.isPlayer ? 'is-player-row' : ''}`}
            >
              <div className="driver-col">
                <span className="pos-badge">
                  {drv.finishPosition ? `P${drv.finishPosition}` : `${idx + 1}`}
                </span>
                <span className="team-stripe" style={{ backgroundColor: drv.teamColor }} />
                <div className="driver-identity">
                  <span className="driver-title">
                    {drv.driverName}
                    {drv.isPlayer && <span className="you-chip-sm">YOU</span>}
                  </span>
                  <span className="driver-team">{drv.teamName}</span>
                </div>
              </div>

              <div className="bars-col stint-track">
                {/* Vertical guide lines */}
                {rulerTicks.slice(1).map((tick) => (
                  <span
                    key={tick}
                    className="track-gridline"
                    style={{ left: `${((tick - 1) / scaleMaxLap) * 100}%` }}
                    aria-hidden="true"
                  />
                ))}

                {drv.stints.map((st) => {
                  const sStart = Math.max(1, st.start_lap ?? 1);
                  const sEnd = Math.max(sStart, st.end_lap ?? sStart);
                  const len = sEnd - sStart + 1;
                  const leftPct = ((sStart - 1) / scaleMaxLap) * 100;
                  const widthPct = Math.max((len / scaleMaxLap) * 100, 4);
                  const cKey = getCompoundKey(st.visual_compound, st.actual_compound);
                  const cCode = getCompoundCode(cKey);
                  const isSelected = activeSelection?.stint.stint_id === st.stint_id;
                  const isUsed = !st.is_new_tyre;

                  return (
                    <button
                      key={st.stint_id}
                      type="button"
                      className={`stint-bar compound-bar-${cKey} ${isSelected ? 'selected' : ''} ${
                        isUsed ? 'used-tyre' : ''
                      }`}
                      style={{
                        left: `${leftPct}%`,
                        width: `calc(${widthPct}% - 2px)`,
                      }}
                      onClick={() => setSelectedStintId(st.stint_id)}
                      onFocus={() => setSelectedStintId(st.stint_id)}
                      aria-pressed={isSelected}
                      aria-label={`${drv.driverName} Stint ${st.stint_number}: ${
                        st.visual_compound || 'Unknown'
                      } ${st.actual_compound || ''}, Laps ${sStart} to ${sEnd} (${len} laps)`}
                    >
                      <span className="stint-bar-code">{cCode}</span>
                      {widthPct >= 11 && (
                        <span className="stint-bar-len">
                          {st.actual_compound && widthPct >= 24 ? `${st.actual_compound} · ` : ''}
                          {len}L
                        </span>
                      )}
                      {st.ending_wear_pct !== null && widthPct >= 34 && (
                        <span className="stint-bar-wear">{st.ending_wear_pct.toFixed(0)}%</span>
                      )}
                    </button>
                  );
                })}

                {/* Pit stop markers */}
                {drv.pits.map((pit) => {
                  const posPct = Math.min(100, (pit.lap_num / scaleMaxLap) * 100);
                  return (
                    <span
                      key={pit.id}
                      className="pit-marker"
                      style={{ left: `${posPct}%` }}
                      title={`Pit Stop Lap ${pit.lap_num}${
                        pit.stationary_time_ms ? ` · ${formatSeconds(pit.stationary_time_ms)} stop` : ''
                      }${pit.total_pit_lane_time_ms ? ` · ${formatSeconds(pit.total_pit_lane_time_ms)} lane` : ''}`}
                    >
                      <span className="pit-marker-tag">P{pit.lap_num}</span>
                    </span>
                  );
                })}
              </div>

              <div className="summary-col">
                <span className="stint-summary-text">
                  {drv.stints
                    .map((s) => getCompoundCode(getCompoundKey(s.visual_compound, s.actual_compound)))
                    .join('→')}
                </span>
                <span className="stint-laps-sub">{drv.maxLap}L</span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Player Tyre Wear & Pace Degradation Curve */}
      {playerDegLaps.length >= 2 && (
        <div className="degradation-panel">
          <div className="degradation-header">
            <h4>📉 Player Lap Time vs. Tyre Wear by Lap</h4>
            <div className="deg-readout">
              {degSummary && (
                <span className="deg-rate-pill">
                  Avg Wear Rate: <strong>{degSummary.wearPerLap.toFixed(2)}% / lap</strong>
                </span>
              )}
              {activeDegPoint && (
                <span className="deg-active-pill">
                  Lap #{activeDegPoint.lap_num} ({activeDegPoint.tyre_compound}
                  {activeDegPoint.tyre_actual_compound ? ` ${activeDegPoint.tyre_actual_compound}` : ''}) ·{' '}
                  <strong className="deg-val-wear">{activeDegPoint.max_wear.toFixed(1)}% wear</strong>
                  {activeWearDelta !== null ? ` (+${activeWearDelta.toFixed(1)}%)` : ''}
                  {activeDegPoint.lap_time_ms && activeDegPoint.lap_time_ms > 10000 ? (
                    <>
                      {' · '}
                      <strong className="deg-val-pace">{formatLapMs(activeDegPoint.lap_time_ms)}</strong>
                      {!activeDegPoint.is_valid ? ' (Invalid)' : ''}
                    </>
                  ) : (
                    ' · In Progress'
                  )}
                </span>
              )}
            </div>
          </div>

          <svg
            className="degradation-svg"
            viewBox={`0 0 ${chartW} ${chartH}`}
            role="img"
            aria-label="Dual-axis chart of player completed lap time (left Y-axis) and max tyre wear percentage (right Y-axis) across lap numbers (X-axis)"
          >
            {/* Axis Titles */}
            <text x={padLeft} y={16} textAnchor="start" fill="#00ff87" fontSize="11" fontWeight="700">
              LAP TIME
            </text>
            <text x={chartW - padRight} y={16} textAnchor="end" fill="#f59e0b" fontSize="11" fontWeight="700">
              MAX TYRE WEAR
            </text>

            {/* Left & Right Y-Axis Lines + Bottom X-Axis Line */}
            <line
              x1={padLeft}
              y1={padTop}
              x2={padLeft}
              y2={padTop + plotH}
              stroke="rgba(0, 255, 135, 0.35)"
              strokeWidth="1.2"
            />
            <line
              x1={chartW - padRight}
              y1={padTop}
              x2={chartW - padRight}
              y2={padTop + plotH}
              stroke="rgba(245, 158, 11, 0.35)"
              strokeWidth="1.2"
            />
            <line
              x1={padLeft}
              y1={padTop + plotH}
              x2={chartW - padRight}
              y2={padTop + plotH}
              stroke="rgba(255, 255, 255, 0.18)"
              strokeWidth="1.2"
            />

            {/* Horizontal grid lines + Left (Lap Time) & Right (Wear %) Y-Axis ticks */}
            {[0, 1 / 3, 2 / 3, 1].map((frac, tickIdx) => {
              const y = padTop + plotH - frac * plotH;
              const wearLbl = Math.round(axisMaxWear * frac);
              const lapTickMs = axisMinLapMs + lapMsRange * frac;
              return (
                <g key={tickIdx}>
                  <line
                    x1={padLeft}
                    y1={y}
                    x2={chartW - padRight}
                    y2={y}
                    stroke="rgba(255,255,255,0.06)"
                    strokeDasharray={tickIdx === 0 ? undefined : '4 4'}
                  />
                  {/* Left Y-axis tick (Lap Time) */}
                  {timedPlayerLaps.length > 0 && (
                    <>
                      <line x1={padLeft - 5} y1={y} x2={padLeft} y2={y} stroke="rgba(0, 255, 135, 0.5)" />
                      <text
                        x={padLeft - 9}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="#00ff87"
                        fontSize="10.5"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {formatLapAxisMs(lapTickMs)}
                      </text>
                    </>
                  )}
                  {/* Right Y-axis tick (Max Tyre Wear %) */}
                  <line
                    x1={chartW - padRight}
                    y1={y}
                    x2={chartW - padRight + 5}
                    y2={y}
                    stroke="rgba(245, 158, 11, 0.5)"
                  />
                  <text
                    x={chartW - padRight + 9}
                    y={y + 3.5}
                    textAnchor="start"
                    fill="#f59e0b"
                    fontSize="10.5"
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                  >
                    {wearLbl}%
                  </text>
                </g>
              );
            })}

            {/* Rotated side axis captions */}
            <text
              x={16}
              y={padTop + plotH / 2}
              textAnchor="middle"
              fill="rgba(0, 255, 135, 0.72)"
              fontSize="10"
              fontWeight="700"
              letterSpacing="0.06em"
              transform={`rotate(-90 16 ${padTop + plotH / 2})`}
            >
              LAP TIME
            </text>
            <text
              x={chartW - 14}
              y={padTop + plotH / 2}
              textAnchor="middle"
              fill="rgba(245, 158, 11, 0.78)"
              fontSize="10"
              fontWeight="700"
              letterSpacing="0.06em"
              transform={`rotate(90 ${chartW - 14} ${padTop + plotH / 2})`}
            >
              MAX TYRE WEAR
            </text>

            {/* Bottom X-axis title */}
            <text
              x={padLeft + plotW / 2}
              y={chartH - 6}
              textAnchor="middle"
              fill="#9ca3af"
              fontSize="10"
              fontWeight="700"
              letterSpacing="0.08em"
            >
              LAP NUMBER
            </text>

            {/* Active / Hovered vertical guide line */}
            {activeDegIdx >= 0 && (
              <line
                x1={degX(activeDegIdx)}
                y1={padTop}
                x2={degX(activeDegIdx)}
                y2={padTop + plotH}
                stroke="rgba(255, 255, 255, 0.16)"
                strokeDasharray="3 3"
              />
            )}

            {/* Tyre wear dashed amber line */}
            <polyline
              fill="none"
              stroke="#f59e0b"
              strokeWidth="2.3"
              strokeDasharray="6 3"
              points={playerDegLaps.map((l, i) => `${degX(i).toFixed(1)},${wearY(l.max_wear).toFixed(1)}`).join(' ')}
            />

            {/* Completed lap time solid green line */}
            {timedPlayerLaps.length >= 2 && (
              <polyline
                fill="none"
                stroke="#00ff87"
                strokeWidth="2.5"
                points={playerDegLaps
                  .map((l, i) =>
                    l.lap_time_ms && l.lap_time_ms > 10000
                      ? `${degX(i).toFixed(1)},${paceY(l.lap_time_ms).toFixed(1)}`
                      : null
                  )
                  .filter(Boolean)
                  .join(' ')}
              />
            )}

            {/* Interactive lap points, hit columns, and X-axis lap labels */}
            {playerDegLaps.map((l, i) => {
              const cx = degX(i);
              const wy = wearY(l.max_wear);
              const hasTime = Boolean(l.lap_time_ms && l.lap_time_ms > 10000);
              const py = hasTime ? paceY(l.lap_time_ms!) : null;
              const isActive = activeDegPoint?.lap_num === l.lap_num;
              const colW = playerDegLaps.length > 1 ? plotW / (playerDegLaps.length - 1) : plotW;
              return (
                <g
                  key={l.id}
                  className="deg-point-group"
                  onMouseEnter={() => setHoveredDegLap(l.lap_num)}
                  onMouseLeave={() => setHoveredDegLap(null)}
                >
                  {/* Generous invisible hit area per lap column */}
                  <rect
                    x={Math.max(padLeft, cx - colW / 2)}
                    y={padTop}
                    width={Math.min(colW, plotW)}
                    height={plotH + 22}
                    fill="transparent"
                  />
                  <circle
                    cx={cx}
                    cy={wy}
                    r={isActive ? 5.5 : 4}
                    fill="#f59e0b"
                    stroke="#0a0a0f"
                    strokeWidth="1.5"
                  />
                  {isActive && (
                    <text
                      x={cx}
                      y={Math.max(padTop + 10, wy - 9)}
                      textAnchor="middle"
                      fill="#f59e0b"
                      fontSize="10"
                      fontWeight="700"
                    >
                      {l.max_wear.toFixed(1)}%
                    </text>
                  )}
                  {py !== null && (
                    <>
                      <circle
                        cx={cx}
                        cy={py}
                        r={isActive ? 6 : 4.5}
                        fill={l.is_valid ? '#00ff87' : '#ff1801'}
                        stroke="#0a0a0f"
                        strokeWidth="1.5"
                      />
                      {isActive && (
                        <text
                          x={cx}
                          y={Math.min(padTop + plotH - 6, py + 15)}
                          textAnchor="middle"
                          fill={l.is_valid ? '#00ff87' : '#ff6b5c'}
                          fontSize="10"
                          fontWeight="700"
                        >
                          {formatLapMs(l.lap_time_ms)}
                        </text>
                      )}
                    </>
                  )}
                  <text
                    x={cx}
                    y={padTop + plotH + 16}
                    textAnchor="middle"
                    fill={isActive ? '#f3f4f6' : '#9ca3af'}
                    fontSize="10.5"
                    fontWeight={isActive ? '700' : '500'}
                  >
                    L{l.lap_num}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>
      )}
    </section>
  );
};
