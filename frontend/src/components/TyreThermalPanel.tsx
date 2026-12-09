import { useEffect, useId, useMemo, useState } from 'react';
import { API_BASE } from '../types';
import './RaceAnalysisPanels.css';

type CornerKey = 'fl' | 'fr' | 'rl' | 'rr';

interface CornerThermalStat {
  surf_avg_c: number | null;
  surf_max_c: number | null;
  inner_avg_c: number | null;
  inner_max_c: number | null;
  peak_surf_inner_delta_c: number | null;
  avg_psi: number | null;
  ending_wear_pct: number;
  wear_per_lap_pct: number;
  zones_pct: {
    cold: number;
    optimal: number;
    hot: number;
    overheating: number;
  };
}

interface StintThermalRow {
  stint_number: number;
  compound: string;
  start_lap: number;
  end_lap: number;
  laps_count: number;
  window_c: { opt_low: number; opt_high: number; overheat: number };
  limiting_corner: string;
  front_rear_bias_pct: number;
  left_right_bias_pct: number;
  takeaway: string;
  corners: Record<CornerKey, CornerThermalStat>;
}

interface LapThermalPoint {
  lap_num: number;
  stint_number: number;
  compound: string;
  is_pit: boolean;
  corners: Record<
    CornerKey,
    {
      surf_avg_c: number | null;
      surf_max_c: number | null;
      inner_avg_c: number | null;
      inner_max_c: number | null;
      wear_end_pct: number | null;
    }
  >;
}

interface TyreThermalPayload {
  session_id: number;
  track_name: string;
  session_type: string | null;
  available: boolean;
  reason?: string;
  stints: StintThermalRow[];
  laps: LapThermalPoint[];
  stress_map: {
    bounds: { min_x: number; max_x: number; min_z: number; max_z: number } | null;
    points: { d: number; x: number; z: number; stress: number; g_lat: number; speed_kph: number }[];
  };
}

const CORNERS: { key: CornerKey; label: string }[] = [
  { key: 'fl', label: 'FL' },
  { key: 'fr', label: 'FR' },
  { key: 'rl', label: 'RL' },
  { key: 'rr', label: 'RR' },
];

function tempColor(t: number | null, win: { opt_low: number; opt_high: number; overheat: number }): string {
  if (t === null) return '#475569';
  if (t < win.opt_low) return '#38bdf8';
  if (t <= win.opt_high) return '#00ff87';
  if (t < win.overheat) return '#fbbf24';
  return '#ff3b30';
}

function stressColor(s: number): string {
  if (s >= 0.78) return '#ff3b30';
  if (s >= 0.52) return '#fbbf24';
  if (s >= 0.28) return '#38bdf8';
  return '#334155';
}

export function TyreThermalPanel({ sessionId }: { sessionId: number }) {
  const chartId = useId();
  const mapId = useId();
  const [data, setData] = useState<TyreThermalPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [stintIdx, setStintIdx] = useState(0);
  const [activeCorner, setActiveCorner] = useState<CornerKey>('fl');

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setStintIdx(0);
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sessionId}/tyre-thermal`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload: TyreThermalPayload = await res.json();
        if (!cancelled) {
          setData(payload);
          if (payload.stints?.[0]?.limiting_corner) {
            setActiveCorner(payload.stints[0].limiting_corner.toLowerCase() as CornerKey);
          }
          setError(null);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Failed to load tyre thermal data');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const activeStint = data?.stints?.[stintIdx] ?? null;

  const tempChart = useMemo(() => {
    if (!activeStint || !data?.laps?.length) return null;
    const pts = data.laps.filter((l) => l.stint_number === activeStint.stint_number);
    if (pts.length < 1) return null;

    const vals: number[] = [activeStint.window_c.opt_low - 6, activeStint.window_c.overheat + 6];
    for (const p of pts) {
      const c = p.corners[activeCorner];
      if (c.surf_max_c !== null) vals.push(c.surf_max_c);
      if (c.surf_avg_c !== null) vals.push(c.surf_avg_c);
      if (c.inner_avg_c !== null) vals.push(c.inner_avg_c);
    }
    const minC = Math.floor(Math.min(...vals) - 2);
    const maxC = Math.ceil(Math.max(...vals) + 2);
    const spanC = Math.max(10, maxC - minC);

    const W = 540;
    const H = 210;
    const padL = 46;
    const padR = 16;
    const padT = 16;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const xOf = (idx: number) => padL + (pts.length <= 1 ? plotW / 2 : (idx / (pts.length - 1)) * plotW);
    const yOf = (c: number) => padT + ((maxC - c) / spanC) * plotH;

    const buildLine = (key: 'surf_max_c' | 'surf_avg_c' | 'inner_avg_c') =>
      pts
        .map((p, i) => {
          const v = p.corners[activeCorner][key];
          return v !== null ? `${i === 0 ? 'M' : 'L'}${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}` : '';
        })
        .filter(Boolean)
        .join(' ');

    return {
      W,
      H,
      padL,
      padR,
      padT,
      padB,
      plotW,
      pts,
      minC,
      maxC,
      xOf,
      yOf,
      surfMaxPath: buildLine('surf_max_c'),
      surfAvgPath: buildLine('surf_avg_c'),
      innerAvgPath: buildLine('inner_avg_c'),
    };
  }, [activeStint, data?.laps, activeCorner]);

  const stressGeom = useMemo(() => {
    const pts = data?.stress_map?.points ?? [];
    const b = data?.stress_map?.bounds;
    if (pts.length < 10 || !b) return null;
    const W = 320;
    const H = 240;
    const pad = 22;
    const sxSpan = Math.max(1, b.max_x - b.min_x);
    const szSpan = Math.max(1, b.max_z - b.min_z);
    const scale = Math.min((W - 2 * pad) / sxSpan, (H - 2 * pad) / szSpan);
    const ox = (W - sxSpan * scale) / 2;
    const oy = (H - szSpan * scale) / 2;
    const proj = (x: number, z: number) => ({
      sx: ox + (x - b.min_x) * scale,
      sy: oy + (z - b.min_z) * scale,
    });
    const segs = [];
    for (let i = 0; i < pts.length; i++) {
      const a = pts[i];
      const next = pts[(i + 1) % pts.length];
      if ((next.x - a.x) ** 2 + (next.z - a.z) ** 2 > 450 * 450) continue;
      const pa = proj(a.x, a.z);
      const pb = proj(next.x, next.z);
      segs.push({ x1: pa.sx, y1: pa.sy, x2: pb.sx, y2: pb.sy, stress: a.stress });
    }
    return { W, H, segs };
  }, [data?.stress_map]);

  if (loading) return <div className="ran-empty">Analyzing 4-corner tyre temperatures and wear balance…</div>;
  if (error) return <div className="ran-empty error">Failed to load tyre thermal data: {error}</div>;
  if (!data || !data.available || !activeStint) {
    return <div className="ran-empty">{data?.reason ?? 'No tyre thermal samples found.'}</div>;
  }

  return (
    <div className="ran-root">
      <div className="ran-toolbar">
        <div className="ran-seg-group" role="group" aria-label="Select tyre stint">
          {data.stints.map((st, idx) => (
            <button
              key={st.stint_number}
              type="button"
              className={`ran-seg-btn ${stintIdx === idx ? 'active' : ''}`}
              onClick={() => {
                setStintIdx(idx);
                setActiveCorner(st.limiting_corner.toLowerCase() as CornerKey);
              }}
            >
              Stint {st.stint_number}: {st.compound} (L{st.start_lap}–L{st.end_lap})
            </button>
          ))}
        </div>
        <span className="ran-muted">
          Optimal window: {activeStint.window_c.opt_low}–{activeStint.window_c.opt_high}°C · Overheat ≥
          {activeStint.window_c.overheat}°C
        </span>
      </div>

      {/* Takeaway Banner */}
      <div className="ran-takeaway">
        <span className="ran-badge blue">LIMITING: {activeStint.limiting_corner}</span>
        <span>{activeStint.takeaway}</span>
      </div>

      <div className="ran-thermal-grid">
        {/* 4-Corner Car Schematic Heatmap */}
        <section className="ran-panel">
          <div className="ran-panel-head">
            <h3>4-Corner Thermal &amp; Wear Schematic</h3>
            <span className="ran-muted">Click a tyre to inspect</span>
          </div>
          <div className="ran-car-grid">
            {CORNERS.map(({ key, label }) => {
              const st = activeStint.corners[key];
              const isLim = activeStint.limiting_corner === label;
              const isSel = activeCorner === key;
              const col = tempColor(st.inner_avg_c ?? st.surf_avg_c, activeStint.window_c);
              return (
                <button
                  key={key}
                  type="button"
                  className={`ran-tyre-card ${isSel ? 'selected' : ''} ${isLim ? 'limiting' : ''}`}
                  style={{ '--t-col': col } as React.CSSProperties}
                  onClick={() => setActiveCorner(key)}
                >
                  <div className="ran-tyre-top">
                    <strong>{label}</strong>
                    {isLim && <span className="ran-mini-tag amber">LIM</span>}
                    <span className="mono">{st.ending_wear_pct.toFixed(1)}%</span>
                  </div>
                  <div className="ran-tyre-temps mono">
                    <span>Carcass: <strong>{st.inner_avg_c?.toFixed(0) ?? '—'}°C</strong></span>
                    <span>Surf peak: <strong>{st.surf_max_c?.toFixed(0) ?? '—'}°C</strong></span>
                    <span>Slide Δ: <strong>+{st.peak_surf_inner_delta_c?.toFixed(0) ?? '—'}°C</strong></span>
                    <span>{st.wear_per_lap_pct.toFixed(1)}%/L{st.avg_psi ? ` · ${st.avg_psi} PSI` : ''}</span>
                  </div>
                  <div className="ran-zone-bar" title={`Cold ${st.zones_pct.cold}% · Optimal ${st.zones_pct.optimal}% · Hot ${st.zones_pct.hot}% · Overheat ${st.zones_pct.overheating}%`}>
                    <span style={{ width: `${st.zones_pct.cold}%`, background: '#38bdf8' }} />
                    <span style={{ width: `${st.zones_pct.optimal}%`, background: '#00ff87' }} />
                    <span style={{ width: `${st.zones_pct.hot}%`, background: '#fbbf24' }} />
                    <span style={{ width: `${st.zones_pct.overheating}%`, background: '#ff3b30' }} />
                  </div>
                </button>
              );
            })}
          </div>

          {/* F/R and L/R Balance Bars */}
          <div className="ran-balance-stack">
            <div className="ran-bal-row">
              <span>Front / Rear Bias</span>
              <strong className="mono">
                {activeStint.front_rear_bias_pct >= 0 ? '+' : ''}
                {activeStint.front_rear_bias_pct.toFixed(1)}% ({activeStint.front_rear_bias_pct > 1.5 ? 'Front-heavy' : activeStint.front_rear_bias_pct < -1.5 ? 'Rear-heavy' : 'Balanced'})
              </strong>
            </div>
            <div className="ran-bal-row">
              <span>Left / Right Bias</span>
              <strong className="mono">
                {activeStint.left_right_bias_pct >= 0 ? '+' : ''}
                {activeStint.left_right_bias_pct.toFixed(1)}% ({activeStint.left_right_bias_pct > 1.5 ? 'Left-heavy' : activeStint.left_right_bias_pct < -1.5 ? 'Right-heavy' : 'Balanced'})
              </strong>
            </div>
          </div>
        </section>

        {/* Surface vs Carcass Temp SVG */}
        <section className="ran-panel">
          <div className="ran-panel-head">
            <h3 id={chartId}>{activeCorner.toUpperCase()} Surface vs. Carcass Temperature (°C)</h3>
            <div className="ran-inline-legend">
              <span style={{ color: '#fbbf24' }}>--- Peak Surf</span>
              <span style={{ color: '#38bdf8' }}>● Avg Surf</span>
              <span style={{ color: '#00ff87' }}>● Carcass</span>
            </div>
          </div>
          {tempChart ? (
            <svg className="ran-chart-svg" viewBox={`0 0 ${tempChart.W} ${tempChart.H}`} role="img" aria-labelledby={chartId}>
              {/* Optimal carcass band */}
              <rect
                x={tempChart.padL}
                y={tempChart.yOf(activeStint.window_c.opt_high)}
                width={tempChart.plotW}
                height={Math.max(2, tempChart.yOf(activeStint.window_c.opt_low) - tempChart.yOf(activeStint.window_c.opt_high))}
                fill="rgba(0, 255, 135, 0.1)"
              />
              {/* Overheat threshold */}
              <line
                x1={tempChart.padL}
                x2={tempChart.W - tempChart.padR}
                y1={tempChart.yOf(activeStint.window_c.overheat)}
                y2={tempChart.yOf(activeStint.window_c.overheat)}
                stroke="rgba(255, 59, 48, 0.6)"
                strokeDasharray="5 4"
              />
              {[tempChart.minC, activeStint.window_c.opt_low, activeStint.window_c.opt_high, activeStint.window_c.overheat].map((tv) => (
                <text key={tv} x={tempChart.padL - 6} y={tempChart.yOf(tv) + 3.5} textAnchor="end" className="ran-axis-txt">
                  {Math.round(tv)}°
                </text>
              ))}
              {tempChart.surfMaxPath && (
                <path d={tempChart.surfMaxPath} fill="none" stroke="#fbbf24" strokeWidth={1.6} strokeDasharray="4 3" />
              )}
              {tempChart.surfAvgPath && (
                <path d={tempChart.surfAvgPath} fill="none" stroke="#38bdf8" strokeWidth={2.2} />
              )}
              {tempChart.innerAvgPath && (
                <path d={tempChart.innerAvgPath} fill="none" stroke="#00ff87" strokeWidth={2.5} />
              )}
              {tempChart.pts.map((p, i) => (
                <text key={p.lap_num} x={tempChart.xOf(i)} y={tempChart.H - 8} textAnchor="middle" className="ran-axis-txt">
                  L{p.lap_num}
                </text>
              ))}
            </svg>
          ) : (
            <div className="ran-muted">No lap thermal series recorded for this stint.</div>
          )}

          {/* Lateral Load / Corner Stress Outline */}
          {stressGeom && (
            <div className="ran-stress-box">
              <div className="ran-panel-head">
                <h4 id={mapId}>2D Corner Lateral-Load Stress Map (|G_lat| × Speed)</h4>
                <span className="ran-muted">Red = peak tyre loading</span>
              </div>
              <svg className="ran-stress-svg" viewBox={`0 0 ${stressGeom.W} ${stressGeom.H}`} role="img" aria-labelledby={mapId}>
                {stressGeom.segs.map((s, i) => (
                  <line
                    key={i}
                    x1={s.x1}
                    y1={s.y1}
                    x2={s.x2}
                    y2={s.y2}
                    stroke={stressColor(s.stress)}
                    strokeWidth={s.stress >= 0.7 ? 6 : 4}
                    strokeLinecap="round"
                  />
                ))}
              </svg>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
