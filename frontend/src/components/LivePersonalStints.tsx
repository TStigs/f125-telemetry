import { useMemo, useState } from 'react';
import { formatLapTime, getTyreBadgeClass } from '../types';
import type { CornerFloatMap, LiveSnapshot } from '../hooks/useLiveTelemetry';
import { usePitWallStints } from '../hooks/usePitWallStints';
import './LivePersonalStints.css';

interface LivePersonalStintsProps {
  live: LiveSnapshot | null;
}

const WEAR_TARGETS = [60, 70, 80] as const;
const CORNERS: readonly { key: keyof CornerFloatMap; label: string }[] = [
  { key: 'fl', label: 'FL' },
  { key: 'fr', label: 'FR' },
  { key: 'rl', label: 'RL' },
  { key: 'rr', label: 'RR' },
];

function wearStatusClass(wear: number, target: number): string {
  if (wear >= target) return 'critical';
  if (wear >= target * 0.72) return 'warn';
  return 'ok';
}

function pitStatusLabel(code?: number): { text: string; cls: string } {
  if (code === 1) return { text: 'PITTING', cls: 'pitting' };
  if (code === 2) return { text: 'IN PIT LANE', cls: 'in-pit' };
  return { text: 'ON TRACK', cls: 'on-track' };
}

export function LivePersonalStints({ live }: LivePersonalStintsProps) {
  const { pitwall, loading } = usePitWallStints(live);
  const [wearTarget, setWearTarget] = useState<number>(70);
  const [selectedStintNum, setSelectedStintNum] = useState<number | null>(null);

  const stints = useMemo(() => pitwall?.stints ?? [], [pitwall?.stints]);
  const currentStint = useMemo(
    () => stints.find((s) => s.is_current) ?? stints[stints.length - 1] ?? null,
    [stints],
  );

  const activeStint = useMemo(() => {
    if (selectedStintNum !== null) {
      const found = stints.find((s) => s.stint_number === selectedStintNum);
      if (found) return found;
    }
    return currentStint;
  }, [stints, selectedStintNum, currentStint]);

  const isStreamingLive = live?.source === 'ps5' || live?.source === 'replay';
  const inspectingCurrent = Boolean(activeStint && currentStint && activeStint.stint_number === currentStint.stint_number);

  // Blend live 20 Hz SSE corner data when viewing the active stint during PS5 / replay
  const liveCornerWear: CornerFloatMap | null = useMemo(() => {
    if (isStreamingLive && inspectingCurrent && live?.tyres?.wear) {
      const w = live.tyres.wear;
      if (w.fl > 0 || w.fr > 0 || w.rl > 0 || w.rr > 0) {
        return w;
      }
    }
    return activeStint?.latest_corner_wear ?? null;
  }, [isStreamingLive, inspectingCurrent, live, activeStint]);

  const peakWear = useMemo(() => {
    if (liveCornerWear) {
      return Number(
        Math.max(liveCornerWear.fl, liveCornerWear.fr, liveCornerWear.rl, liveCornerWear.rr).toFixed(1),
      );
    }
    return activeStint?.ending_wear_pct ?? 0;
  }, [liveCornerWear, activeStint]);

  const limitingCorner = useMemo(() => {
    if (liveCornerWear) {
      let bestKey: keyof CornerFloatMap = 'fl';
      let bestVal = -1;
      for (const c of CORNERS) {
        if (liveCornerWear[c.key] > bestVal) {
          bestVal = liveCornerWear[c.key];
          bestKey = c.key;
        }
      }
      return bestKey.toUpperCase();
    }
    return activeStint?.limiting_corner ?? null;
  }, [liveCornerWear, activeStint]);

  const activeCompound =
    (isStreamingLive && inspectingCurrent && live?.tyres?.compound) ||
    activeStint?.visual_compound ||
    'Soft';
  const activeActualCompound =
    (isStreamingLive && inspectingCurrent && live?.tyres?.actual_compound) ||
    activeStint?.actual_compound ||
    null;
  const activeCompoundClass = getTyreBadgeClass(activeCompound);

  const currentStintLaps = useMemo(() => {
    if (isStreamingLive && inspectingCurrent && live?.tyres?.age_laps && live.tyres.age_laps > 0) {
      return live.tyres.age_laps;
    }
    return activeStint?.laps_count ?? 0;
  }, [isStreamingLive, inspectingCurrent, live, activeStint]);

  const wearRate = activeStint?.avg_wear_per_lap_pct ?? null;

  const estLapsRemaining = useMemo(() => {
    if (wearRate === null || wearRate <= 0.05) return null;
    if (peakWear >= wearTarget) return 0;
    return Math.floor((wearTarget - peakWear) / wearRate);
  }, [wearRate, peakWear, wearTarget]);

  const totalRaceLaps =
    (isStreamingLive && live?.session?.total_laps) || pitwall?.total_laps || 0;
  const sessionTypeLower = (
    (isStreamingLive && live?.session?.session_type) ||
    pitwall?.session_type ||
    ''
  ).toLowerCase();
  const isRaceSession =
    totalRaceLaps > 1 &&
    !sessionTypeLower.includes('practice') &&
    !sessionTypeLower.includes('qualifying') &&
    !sessionTypeLower.includes('quali') &&
    !sessionTypeLower.includes('time trial') &&
    !sessionTypeLower.includes('shootout');
  const currentLapNum =
    (isStreamingLive && live?.lap?.current_lap_num) || activeStint?.end_lap || 0;

  const pitWindowHint = useMemo(() => {
    if (estLapsRemaining === null) return null;
    if (isRaceSession && currentLapNum > 0) {
      const raceLapsLeft = Math.max(0, totalRaceLaps - currentLapNum);
      if (estLapsRemaining >= raceLapsLeft) {
        return `Covers race (${raceLapsLeft}L left)`;
      }
      const targetPitLap = Math.min(totalRaceLaps, currentLapNum + estLapsRemaining);
      return `Target pit ~Lap ${targetPitLap}`;
    }
    return `To ${wearTarget}% limit`;
  }, [estLapsRemaining, isRaceSession, totalRaceLaps, currentLapNum, wearTarget]);

  const timelineTotalLaps = useMemo(() => {
    const maxEnd = stints.reduce((acc, s) => Math.max(acc, s.end_lap), 1);
    return Math.max(maxEnd, isStreamingLive ? currentLapNum : 1);
  }, [stints, isStreamingLive, currentLapNum]);

  // Append an in-progress live row if driving a lap newer than the last saved row in the current stint
  const displayedLapRows = useMemo(() => {
    const base = activeStint?.laps ?? [];
    if (
      live?.source === 'ps5' &&
      inspectingCurrent &&
      live.lap.current_lap_num &&
      !base.some((l) => l.lap_num === live.lap.current_lap_num)
    ) {
      const prevWear = base.length > 0 ? base[base.length - 1].max_wear_pct : activeStint?.starting_wear_pct ?? 0;
      const w = live.tyres.wear;
      const curMax = Number(Math.max(w.fl, w.fr, w.rl, w.rr).toFixed(1));
      return [
        ...base,
        {
          lap_id: -live.lap.current_lap_num,
          lap_num: live.lap.current_lap_num,
          lap_time_ms: live.lap.lap_time_ms || null,
          lap_status: 'active',
          is_valid: live.lap.is_valid,
          is_pit_in_lap: (live.lap.pit_status ?? 0) > 0,
          is_pit_out_lap: false,
          max_wear_pct: curMax,
          wear_delta_pct: curMax > 0 ? Number(Math.max(0, curMax - prevWear).toFixed(1)) : null,
          wear: w,
          fuel_remaining_kg: live.car.fuel_remaining_kg,
        },
      ];
    }
    return base;
  }, [activeStint, live, inspectingCurrent]);

  const pitBadge = pitStatusLabel(live?.lap?.pit_status);

  return (
    <section className="pitwall-stints-panel" aria-label="Personal Tyre Stints">
      <div className="pitwall-stints-header">
        <div className="pitwall-title-group">
          <h2>Personal Tyre Stints</h2>
          {pitwall?.session_id && (
            <span className={`pitwall-context-pill ${live?.source ?? 'idle'}`}>
              {live?.source === 'ps5'
                ? 'LIVE STINT'
                : live?.source === 'replay'
                  ? 'REPLAY STINT'
                  : 'LATEST SESSION'}
            </span>
          )}
          {pitwall?.track_name && (
            <span className="pitwall-session-meta">
              {pitwall.track_name}
              {pitwall.session_type ? ` · ${pitwall.session_type}` : ''}
              {pitwall.driver_name ? ` · ${pitwall.driver_name}` : ''}
            </span>
          )}
        </div>

        <div className="pitwall-controls">
          {live?.source === 'ps5' && (
            <span className={`pit-status-pill ${pitBadge.cls}`}>{pitBadge.text}</span>
          )}

          <div className="wear-target-group" role="group" aria-label="Wear threshold target">
            <span className="wear-target-label">Limit</span>
            {WEAR_TARGETS.map((pct) => (
              <button
                key={pct}
                type="button"
                className={`wear-target-btn ${wearTarget === pct ? 'active' : ''}`}
                onClick={() => setWearTarget(pct)}
              >
                {pct}%
              </button>
            ))}
          </div>
        </div>
      </div>

      {loading ? (
        <div className="pitwall-empty">Loading personal stint data...</div>
      ) : !activeStint ? (
        <div className="pitwall-empty">
          No personal tyre stints recorded yet. Complete a lap on PS5 or start a replay to populate
          your pit wall stint tracker.
        </div>
      ) : (
        <>
          {/* 4 High-Signal Stint KPIs */}
          <div className="pitwall-kpi-grid">
            <div className="pitwall-kpi-card">
              <span className="kpi-label">
                Stint #{activeStint.stint_number}
                {activeStint.is_current ? ' · Active' : ''}
              </span>
              <div className="kpi-compound-row">
                <span className={`tyre-badge ${activeCompoundClass}`}>
                  {activeCompound}
                  {activeActualCompound ? ` (${activeActualCompound})` : ''}
                </span>
                <strong className="kpi-sub-strong">{currentStintLaps}L</strong>
              </div>
              <span className="kpi-footnote">
                {activeStint.is_new_tyre ? 'Fresh set' : 'Scrubbed set'}
                {activeStint.best_lap_ms ? ` · Best ${formatLapTime(activeStint.best_lap_ms)}` : ''}
              </span>
            </div>

            <div className={`pitwall-kpi-card ${wearStatusClass(peakWear, wearTarget)}`}>
              <span className="kpi-label">Max Tyre Wear</span>
              <strong className="kpi-big-val">{peakWear.toFixed(1)}%</strong>
              <span className="kpi-footnote">
                {limitingCorner ? `${limitingCorner} limiting` : 'End-of-lap peak'}
              </span>
            </div>

            <div className="pitwall-kpi-card">
              <span className="kpi-label">Wear Rate</span>
              <strong className="kpi-big-val">
                {wearRate !== null && wearRate > 0 ? `${wearRate.toFixed(2)}%` : '—'}
                {wearRate !== null && wearRate > 0 && <small> / lap</small>}
              </strong>
              <span className="kpi-footnote">
                {limitingCorner &&
                activeStint.corner_wear_rate[
                  limitingCorner.toLowerCase() as keyof CornerFloatMap
                ]
                  ? `${limitingCorner}: ${activeStint.corner_wear_rate[limitingCorner.toLowerCase() as keyof CornerFloatMap]?.toFixed(2)}% / lap`
                  : 'Needs ≥ 2 laps'}
              </span>
            </div>

            <div className="pitwall-kpi-card">
              <span className="kpi-label">Est. Tyre Life Left</span>
              <strong className="kpi-big-val">
                {estLapsRemaining !== null ? `~${estLapsRemaining}` : '—'}
                {estLapsRemaining !== null && <small> laps</small>}
              </strong>
              <span className="kpi-footnote">
                {pitWindowHint ?? `Target limit: ${wearTarget}%`}
              </span>
            </div>
          </div>

          {/* 4-Corner Tyre Wear Meters (FL / FR / RL / RR) */}
          {liveCornerWear && (
            <div className="corner-wear-grid" aria-label="Four-corner tyre wear">
              {CORNERS.map(({ key, label }) => {
                const wearVal = liveCornerWear[key];
                const rateVal = activeStint.corner_wear_rate[key];
                const surfTemp =
                  isStreamingLive && inspectingCurrent ? live?.tyres?.surface_temp_c?.[key] ?? 0 : 0;
                const innerTemp =
                  isStreamingLive && inspectingCurrent ? live?.tyres?.inner_temp_c?.[key] ?? 0 : 0;
                const psi =
                  isStreamingLive && inspectingCurrent ? live?.tyres?.pressure_psi?.[key] ?? 0 : 0;
                const isLimiting = limitingCorner === label && wearVal > 0;
                const statusCls = wearStatusClass(wearVal, wearTarget);

                return (
                  <div
                    key={key}
                    className={`corner-wear-card ${isLimiting ? 'is-limiting' : ''}`}
                  >
                    <div className="corner-wear-top">
                      <span className="corner-name">
                        {label}
                        {isLimiting && <span className="limiting-tag">LIMITING</span>}
                      </span>
                      <strong className={`corner-pct ${statusCls}`}>{wearVal.toFixed(1)}%</strong>
                    </div>

                    <div
                      className="corner-bar-track"
                      role="progressbar"
                      aria-label={`${label} tyre wear`}
                      aria-valuenow={wearVal}
                      aria-valuemin={0}
                      aria-valuemax={100}
                    >
                      <div
                        className={`corner-bar-fill ${statusCls}`}
                        style={{ width: `${Math.min(100, Math.max(0, wearVal))}%` }}
                      />
                      <div
                        className="corner-target-mark"
                        style={{ left: `${wearTarget}%` }}
                        title={`Wear target ${wearTarget}%`}
                      />
                    </div>

                    <div className="corner-meta-row">
                      <span>
                        {rateVal !== null && rateVal > 0 ? `+${rateVal.toFixed(2)}%/L` : '—'}
                      </span>
                      {surfTemp > 0 && (
                        <span>
                          {surfTemp}°C{innerTemp > 0 ? ` / ${innerTemp}°` : ''}
                        </span>
                      )}
                      {psi > 0 && <span>{psi.toFixed(1)} psi</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* Personal Stint Sequence Bar */}
          <div className="personal-stint-timeline">
            <div className="timeline-sub-header">
              <span className="timeline-sub-label">STINT TIMELINE</span>
              <span className="timeline-sub-meta">
                {stints.length} {stints.length === 1 ? 'stint' : 'stints'}
                {pitwall && pitwall.pit_stops.length > 0
                  ? ` · ${pitwall.pit_stops.length} pit ${pitwall.pit_stops.length === 1 ? 'stop' : 'stops'}`
                  : ''}
              </span>
            </div>

            <div className="personal-stint-track">
              {stints.map((st) => {
                const widthPct = Math.max(
                  14,
                  ((st.end_lap - st.start_lap + 1) / Math.max(1, timelineTotalLaps)) * 100,
                );
                const compCls = getTyreBadgeClass(st.visual_compound);
                const isSelected = activeStint.stint_number === st.stint_number;
                return (
                  <button
                    key={st.stint_number}
                    type="button"
                    className={`stint-segment ${compCls} ${isSelected ? 'selected' : ''}`}
                    style={{ flexGrow: widthPct }}
                    onClick={() => setSelectedStintNum(st.stint_number)}
                  >
                    <span className="seg-compound">
                      S{st.stint_number} · {st.visual_compound}
                    </span>
                    <span className="seg-range">
                      L{st.start_lap}–{st.end_lap} ({st.starting_wear_pct.toFixed(0)}% →{' '}
                      {st.ending_wear_pct.toFixed(1)}%)
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Selected Stint Lap-by-Lap Table */}
          {displayedLapRows.length > 0 && (
            <div className="stint-laps-section">
              <div className="table-wrapper">
                <table className="f1-table pitwall-laps-table">
                  <thead>
                    <tr>
                      <th>LAP</th>
                      <th>LAP TIME</th>
                      <th>MAX WEAR</th>
                      <th>WEAR Δ</th>
                      <th>FL</th>
                      <th>FR</th>
                      <th>RL</th>
                      <th>RR</th>
                      <th>STATUS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayedLapRows.map((row) => (
                      <tr
                        key={row.lap_id}
                        className={row.lap_status === 'active' ? 'row-live-lap' : ''}
                      >
                        <td className="cell-lap-num">
                          L{row.lap_num}
                          {row.is_pit_in_lap && <span className="lap-pit-tag">IN</span>}
                          {row.is_pit_out_lap && <span className="lap-pit-tag">OUT</span>}
                        </td>
                        <td className="cell-time">
                          <span
                            className={`time-badge ${
                              activeStint.best_lap_ms && row.lap_time_ms === activeStint.best_lap_ms
                                ? 'purple'
                                : ''
                            }`}
                          >
                            {formatLapTime(row.lap_time_ms)}
                          </span>
                        </td>
                        <td className="cell-wear-strong">
                          {row.max_wear_pct > 0 ? `${row.max_wear_pct.toFixed(1)}%` : '—'}
                        </td>
                        <td className="cell-wear-delta">
                          {row.wear_delta_pct !== null ? `+${row.wear_delta_pct.toFixed(1)}%` : '—'}
                        </td>
                        <td className="cell-corner">
                          {row.wear ? `${row.wear.fl.toFixed(1)}%` : '—'}
                        </td>
                        <td className="cell-corner">
                          {row.wear ? `${row.wear.fr.toFixed(1)}%` : '—'}
                        </td>
                        <td className="cell-corner">
                          {row.wear ? `${row.wear.rl.toFixed(1)}%` : '—'}
                        </td>
                        <td className="cell-corner">
                          {row.wear ? `${row.wear.rr.toFixed(1)}%` : '—'}
                        </td>
                        <td>
                          {row.lap_status === 'active' ? (
                            <span className="badge-active">LIVE</span>
                          ) : row.is_valid ? (
                            <span className="badge-valid">VALID</span>
                          ) : (
                            <span className="badge-invalid">INVALID</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
