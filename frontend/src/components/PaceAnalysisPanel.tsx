import { useEffect, useId, useMemo, useState } from 'react';
import { API_BASE, formatLapTime } from '../types';
import './RaceAnalysisPanels.css';

interface PaceLapPoint {
  lap_num: number;
  raw_ms: number;
  fuel_corr_ms: number;
  fuel_mid_kg: number;
  compound: string;
  position: number | null;
  gap_to_ahead_ms: number | null;
  tag: 'clean_air' | 'dirty_air' | 'pit_in_out' | 'lap_1' | 'sc_outlier';
}

interface PaceDriverRow {
  participant_id: number;
  driver_name: string;
  team_name: string;
  team_color: string;
  is_player: boolean;
  grid_position: number | null;
  finish_position: number | null;
  pace_rank: number | null;
  num_pit_stops: number;
  est_pit_loss_s: number;
  clean_lap_count: number;
  dirty_lap_count: number;
  clean_raw_median_ms: number | null;
  clean_fuel_corr_median_ms: number | null;
  dirty_fuel_corr_median_ms: number | null;
  overall_fuel_corr_median_ms: number | null;
  dirty_air_penalty_ms: number | null;
  delta_to_fastest_ms: number | null;
  laps: PaceLapPoint[];
}

interface PaceAnalysisPayload {
  session_id: number;
  track_name: string;
  session_type: string | null;
  is_race: boolean;
  available: boolean;
  total_laps: number;
  fuel_effect_s_per_kg: number;
  est_fuel_burn_kg_per_lap: number;
  dirty_air_threshold_ms: number;
  default_selected_ids: number[];
  player_summary: {
    driver_name: string;
    finish_position: number | null;
    pace_rank: number | null;
    ranked_cars: number;
    clean_fuel_corr_median_ms: number | null;
    dirty_fuel_corr_median_ms: number | null;
    dirty_air_penalty_ms: number | null;
    clean_lap_count: number;
    dirty_lap_count: number;
    delta_to_fastest_ms: number | null;
    est_pit_loss_s: number;
  } | null;
  drivers: PaceDriverRow[];
}

export function PaceAnalysisPanel({ sessionId }: { sessionId: number }) {
  const chartId = useId();
  const [data, setData] = useState<PaceAnalysisPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [fuelCorrected, setFuelCorrected] = useState(true);
  const [hideOutliers, setHideOutliers] = useState(true);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sessionId}/pace-analysis`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload: PaceAnalysisPayload = await res.json();
        if (!cancelled) {
          setData(payload);
          setSelectedIds(payload.default_selected_ids ?? []);
          setError(null);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Failed to load pace analysis');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const toggleDriver = (pid: number) => {
    setSelectedIds((prev) =>
      prev.includes(pid) ? prev.filter((id) => id !== pid) : [...prev.slice(-7), pid],
    );
  };

  const chart = useMemo(() => {
    if (!data?.drivers?.length) return null;
    const chosen = data.drivers.filter((d) => selectedIds.includes(d.participant_id));
    if (!chosen.length) return null;

    const getVal = (lp: PaceLapPoint) => (fuelCorrected ? lp.fuel_corr_ms : lp.raw_ms);
    const keepLap = (lp: PaceLapPoint) =>
      !hideOutliers || (lp.tag === 'clean_air' || lp.tag === 'dirty_air');

    const visibleVals: number[] = [];
    let maxLap = 1;
    for (const d of chosen) {
      for (const lp of d.laps) {
        if (lp.lap_num > maxLap) maxLap = lp.lap_num;
        if (keepLap(lp)) visibleVals.push(getVal(lp));
      }
    }
    if (!visibleVals.length) return null;

    const minMs = Math.min(...visibleVals) - 400;
    const maxMs = Math.max(...visibleVals) + 400;
    const spanMs = Math.max(500, maxMs - minMs);

    const W = 780;
    const H = 270;
    const padL = 62;
    const padR = 20;
    const padT = 18;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const xOf = (lap: number) => padL + ((lap - 1) / Math.max(1, maxLap - 1)) * plotW;
    const yOf = (ms: number) => padT + ((ms - minMs) / spanMs) * plotH;

    const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => Math.round(minMs + t * spanMs));
    return { W, H, padL, padR, padT, padB, maxLap, chosen, xOf, yOf, ticks, getVal, keepLap };
  }, [data, selectedIds, fuelCorrected, hideOutliers]);

  if (loading) return <div className="ran-empty">Normalizing lap times for fuel burn and dirty air…</div>;
  if (error) return <div className="ran-empty error">Failed to load pace analysis: {error}</div>;
  if (!data || !data.available) return <div className="ran-empty">No completed laps available for pace analysis.</div>;

  const ps = data.player_summary;

  return (
    <div className="ran-root">
      <div className="ran-toolbar">
        <div className="ran-seg-group" role="group" aria-label="Fuel correction toggle">
          <button
            type="button"
            className={`ran-seg-btn ${fuelCorrected ? 'active' : ''}`}
            onClick={() => setFuelCorrected(true)}
          >
            Fuel-Corrected ({(data.fuel_effect_s_per_kg * 1000).toFixed(0)} ms/kg)
          </button>
          <button
            type="button"
            className={`ran-seg-btn ${!fuelCorrected ? 'active' : ''}`}
            onClick={() => setFuelCorrected(false)}
          >
            Raw Lap Times
          </button>
        </div>
        <label className="ran-check-inline">
          <input
            type="checkbox"
            checked={hideOutliers}
            onChange={(e) => setHideOutliers(e.target.checked)}
          />
          <span>Hide Lap 1, Pit &amp; SC Outliers</span>
        </label>
        <span className="ran-muted">
          Dirty air = &lt;{(data.dirty_air_threshold_ms / 1000).toFixed(1)}s behind · Est. burn{' '}
          {data.est_fuel_burn_kg_per_lap.toFixed(2)} kg/L
        </span>
      </div>

      {ps && (
        <div className="ran-kpi-grid">
          <div className="ran-kpi accent-blue">
            <span className="ran-kpi-lbl">TRUE PACE RANK</span>
            <strong className="ran-kpi-val mono">
              P{ps.pace_rank ?? '—'} <span className="ran-unit">/ {ps.ranked_cars}</span>
            </strong>
            <span className="ran-kpi-sub">
              Finished P{ps.finish_position ?? '—'} ·{' '}
              {ps.delta_to_fastest_ms !== null
                ? ps.delta_to_fastest_ms === 0
                  ? 'Fastest median in field'
                  : `+${(ps.delta_to_fastest_ms / 1000).toFixed(3)}s/L vs fastest`
                : '—'}
            </span>
          </div>

          <div className="ran-kpi accent-green">
            <span className="ran-kpi-lbl">CLEAN AIR MEDIAN</span>
            <strong className="ran-kpi-val mono">
              {ps.clean_fuel_corr_median_ms ? formatLapTime(ps.clean_fuel_corr_median_ms) : '—'}
            </strong>
            <span className="ran-kpi-sub">{ps.clean_lap_count} clean-air flying laps (zero-fuel eq.)</span>
          </div>

          <div className="ran-kpi accent-warn">
            <span className="ran-kpi-lbl">DIRTY AIR PENALTY</span>
            <strong className="ran-kpi-val mono">
              {ps.dirty_air_penalty_ms !== null
                ? `${ps.dirty_air_penalty_ms >= 0 ? '+' : '−'}${(Math.abs(ps.dirty_air_penalty_ms) / 1000).toFixed(3)}s/L`
                : '—'}
            </strong>
            <span className="ran-kpi-sub">
              {ps.dirty_lap_count} laps spent &lt;1.5s behind a rival
            </span>
          </div>

          <div className="ran-kpi">
            <span className="ran-kpi-lbl">PIT LOSS EXPOSURE</span>
            <strong className="ran-kpi-val mono">{ps.est_pit_loss_s.toFixed(1)}s</strong>
            <span className="ran-kpi-sub">Estimated stationary + lane loss across stops</span>
          </div>
        </div>
      )}

      {/* Driver selector pills */}
      <div className="ran-driver-pills" role="group" aria-label="Select drivers to plot">
        {data.drivers.map((d) => {
          const on = selectedIds.includes(d.participant_id);
          return (
            <button
              key={d.participant_id}
              type="button"
              className={`ran-driver-pill ${on ? 'active' : ''} ${d.is_player ? 'player' : ''}`}
              style={{ '--drv-c': d.is_player ? '#00ff87' : d.team_color } as React.CSSProperties}
              onClick={() => toggleDriver(d.participant_id)}
            >
              <i style={{ background: d.is_player ? '#00ff87' : d.team_color }} />
              P{d.finish_position ?? '?'} {d.driver_name}
            </button>
          );
        })}
      </div>

      {/* SVG Pace Chart */}
      <section className="ran-panel">
        <div className="ran-panel-head">
          <h3 id={chartId}>
            {fuelCorrected ? 'Fuel-Corrected' : 'Raw'} Flying Lap Pace (lower = faster · hollow ring = dirty air)
          </h3>
        </div>
        {chart ? (
          <svg className="ran-chart-svg" viewBox={`0 0 ${chart.W} ${chart.H}`} role="img" aria-labelledby={chartId}>
            {chart.ticks.map((ms) => (
              <g key={ms}>
                <line
                  x1={chart.padL}
                  x2={chart.W - chart.padR}
                  y1={chart.yOf(ms)}
                  y2={chart.yOf(ms)}
                  stroke="rgba(255,255,255,0.08)"
                  strokeDasharray="4 4"
                />
                <text x={chart.padL - 8} y={chart.yOf(ms) + 4} textAnchor="end" className="ran-axis-txt">
                  {formatLapTime(ms)}
                </text>
              </g>
            ))}

            {chart.chosen.map((drv) => {
              const color = drv.is_player ? '#00ff87' : drv.team_color;
              const pts = drv.laps.filter(chart.keepLap);
              if (!pts.length) return null;
              // Split lines across hidden pit/SC gaps
              const segments: string[] = [];
              let cur = '';
              let prevLap: number | null = null;
              for (const lp of pts) {
                const x = chart.xOf(lp.lap_num).toFixed(1);
                const y = chart.yOf(chart.getVal(lp)).toFixed(1);
                if (prevLap === null || lp.lap_num > prevLap + 1) {
                  if (cur) segments.push(cur);
                  cur = `M${x},${y}`;
                } else {
                  cur += ` L${x},${y}`;
                }
                prevLap = lp.lap_num;
              }
              if (cur) segments.push(cur);

              return (
                <g key={drv.participant_id}>
                  {segments.map((dPath, si) => (
                    <path
                      key={si}
                      d={dPath}
                      fill="none"
                      stroke={color}
                      strokeWidth={drv.is_player ? 2.8 : 1.7}
                      opacity={drv.is_player ? 1 : 0.78}
                    />
                  ))}
                  {pts.map((lp) => {
                    const isDirty = lp.tag === 'dirty_air';
                    return (
                      <circle
                        key={lp.lap_num}
                        cx={chart.xOf(lp.lap_num)}
                        cy={chart.yOf(chart.getVal(lp))}
                        r={drv.is_player ? 4.2 : 3}
                        fill={isDirty ? '#0a0a0f' : color}
                        stroke={color}
                        strokeWidth={isDirty ? 2 : 1}
                      >
                        <title>
                          {`${drv.driver_name} L${lp.lap_num} (${lp.compound}): ${formatLapTime(chart.getVal(lp))} · ${lp.tag.replace('_', ' ')}`}
                        </title>
                      </circle>
                    );
                  })}
                </g>
              );
            })}

            {Array.from({ length: chart.maxLap }, (_, i) => i + 1)
              .filter((ln) => ln === 1 || ln === chart.maxLap || ln % Math.max(1, Math.ceil(chart.maxLap / 10)) === 0)
              .map((ln) => (
                <text
                  key={ln}
                  x={chart.xOf(ln)}
                  y={chart.H - 8}
                  textAnchor="middle"
                  className="ran-axis-txt"
                >
                  L{ln}
                </text>
              ))}
          </svg>
        ) : (
          <div className="ran-muted">Select at least one driver above to plot lap pace.</div>
        )}
      </section>

      {/* Field Pace Table */}
      <section className="ran-panel">
        <div className="ran-panel-head">
          <h3>Full Field True Pace Ranking</h3>
        </div>
        <div className="ran-table-wrap">
          <table className="ran-table">
            <thead>
              <tr>
                <th>Pace</th>
                <th>Fin</th>
                <th>Driver</th>
                <th>Clean Air (0-fuel)</th>
                <th>Dirty Air Δ</th>
                <th>Laps (C / D)</th>
                <th>Δ Fastest</th>
                <th>Stops</th>
              </tr>
            </thead>
            <tbody>
              {data.drivers
                .slice()
                .sort((a, b) => (a.pace_rank ?? 99) - (b.pace_rank ?? 99))
                .map((d) => (
                  <tr
                    key={d.participant_id}
                    className={d.is_player ? 'player-row' : ''}
                    onClick={() => toggleDriver(d.participant_id)}
                  >
                    <td className="mono">#{d.pace_rank ?? '—'}</td>
                    <td className="mono">P{d.finish_position ?? '—'}</td>
                    <td>
                      <span className="ran-drv-cell">
                        <i style={{ background: d.is_player ? '#00ff87' : d.team_color }} />
                        <strong>{d.driver_name}</strong>
                      </span>
                    </td>
                    <td className="mono">
                      {d.clean_fuel_corr_median_ms ? formatLapTime(d.clean_fuel_corr_median_ms) : '—'}
                    </td>
                    <td className="mono">
                      {d.dirty_air_penalty_ms !== null
                        ? `${d.dirty_air_penalty_ms >= 0 ? '+' : '−'}${(Math.abs(d.dirty_air_penalty_ms) / 1000).toFixed(2)}s`
                        : '—'}
                    </td>
                    <td className="mono">
                      {d.clean_lap_count} / {d.dirty_lap_count}
                    </td>
                    <td className="mono">
                      {d.delta_to_fastest_ms === 0
                        ? 'FASTEST'
                        : d.delta_to_fastest_ms !== null
                          ? `+${(d.delta_to_fastest_ms / 1000).toFixed(3)}s`
                          : '—'}
                    </td>
                    <td className="mono">{d.num_pit_stops}</td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
