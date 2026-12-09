import { useEffect, useId, useMemo, useState } from 'react';
import { API_BASE, type LapData } from '../types';
import './RaceAnalysisPanels.css';

interface BoostZone {
  zone_id: string;
  rank: number;
  priority: 'PRIMARY' | 'SECONDARY' | 'SAVE';
  label: string;
  sector: string;
  start_m: number;
  end_m: number;
  length_m: number;
  effective_carry_m: number;
  deploy_start_m: number;
  deploy_end_m: number;
  recommended_end_m: number;
  deploy_duration_s: number;
  recommended_seconds: number;
  recommended_kj: number;
  est_time_gain_ms: number;
  entry_speed_kph: number;
  peak_speed_kph: number;
  exit_brake_drop_kph: number;
  has_active_aero: boolean;
  active_aero_overlap_pct: number;
  is_primary_overtake_zone: boolean;
  clipping_length_m: number;
  avg_mguk_kw: number | null;
  actual_boost_usage_pct: number;
  physics_ms_per_100kj: number;
  peak_ms_per_100kj: number;
  attack_score: number;
  empirical_delta_ms: number | null;
  empirical_speed_gain_kph: number | null;
  empirical_boosted_laps: number;
  empirical_base_laps: number;
  reasons: string[];
}

interface HarvestZone {
  zone_id: string;
  sector: string;
  start_m: number;
  end_m: number;
  entry_speed_kph: number;
  min_speed_kph: number;
  speed_drop_kph: number;
  peak_decel_g: number;
  est_harvest_kj: number;
}

interface TrackMapPt {
  d: number;
  x: number;
  z: number;
  tag: 'primary_boost' | 'secondary_boost' | 'active_aero' | 'harvest' | 'clipping' | 'neutral';
  zone_id: string | null;
  sens: number;
  speed_kph: number;
  boost_pct: number;
  mguk_kw: number | null;
  in_aero: boolean;
  wasted: boolean;
}

interface WastedHotspot {
  start_m: number;
  end_m: number;
  sector: string;
  cause: string;
  hits: number;
  x: number | null;
  z: number | null;
}

interface BoostAnalysisPayload {
  session_id: number;
  track_name: string;
  session_type: string | null;
  track_length_m: number;
  is_2026_regulations: boolean;
  mode_3_label: string;
  available: boolean;
  reason?: string;
  mode: 'lap_time' | 'attack';
  budget: 'neutral' | 'push';
  laps_analyzed: number;
  signal_resolution: '20hz_native' | '1hz_fallback';
  has_mguk_power: boolean;
  has_declared_aero_zones: boolean;
  summary: {
    budget_kj: number;
    allocated_kj: number;
    est_lap_gain_ms: number;
    avg_harvest_kj: number;
    avg_deploy_kj: number;
    top_zone_id: string | null;
    top_zone_label: string | null;
    top_zone_ms_per_100kj: number | null;
    total_boost_zones: number;
    total_harvest_zones: number;
    total_clipping_m: number;
    race_overtakes_count: number;
    avg_overtake_mode_pct: number;
  };
  wasted_boost: {
    laps_audited: number;
    total_boost_sec_per_lap: number;
    wasted_sec_per_lap: number;
    wasted_kj_per_lap: number;
    wasted_pct_of_boost: number;
    breakdown_sec_per_lap: {
      braking_or_lift: number;
      traction_limited: number;
      pre_braking_late: number;
    };
    hotspots: WastedHotspot[];
  };
  zones: BoostZone[];
  harvest_zones: HarvestZone[];
  track_map: {
    bounds: { min_x: number; max_x: number; min_z: number; max_z: number } | null;
    points: TrackMapPt[];
  };
  formula_notes: string[];
}

const TAG_COLOR: Record<TrackMapPt['tag'], string> = {
  primary_boost: '#c084fc',
  secondary_boost: '#38bdf8',
  active_aero: '#00ff87',
  clipping: '#f59e0b',
  harvest: '#ef4444',
  neutral: '#475569',
};

export function BoostOptimizerPanel({
  sessionId,
  laps,
}: {
  sessionId: number;
  laps: LapData[];
}) {
  const mapTitleId = useId();
  const [mode, setMode] = useState<'lap_time' | 'attack'>('lap_time');
  const [budget, setBudget] = useState<'neutral' | 'push'>('neutral');
  const [auditLapId, setAuditLapId] = useState<string>('all');
  const [hoveredZoneId, setHoveredZoneId] = useState<string | null>(null);
  const [data, setData] = useState<BoostAnalysisPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const playerLaps = useMemo(
    () => laps.filter((l) => l.is_player !== false && l.frame_count > 40).sort((a, b) => a.lap_num - b.lap_num),
    [laps],
  );

  useEffect(() => {
    setAuditLapId('all');
    setHoveredZoneId(null);
  }, [sessionId]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const params = new URLSearchParams({ mode, budget });
    if (auditLapId !== 'all') params.set('lap_id', auditLapId);

    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sessionId}/boost-analysis?${params}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload: BoostAnalysisPayload = await res.json();
        if (!cancelled) {
          setData(payload);
          setError(null);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Failed to load boost analysis');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [sessionId, mode, budget, auditLapId]);

  const mapGeom = useMemo(() => {
    const pts = data?.track_map?.points ?? [];
    const bounds = data?.track_map?.bounds;
    if (pts.length < 10 || !bounds) return null;

    const W = 440;
    const H = 340;
    const pad = 34;
    const spanX = Math.max(1, bounds.max_x - bounds.min_x);
    const spanZ = Math.max(1, bounds.max_z - bounds.min_z);
    const scale = Math.min((W - 2 * pad) / spanX, (H - 2 * pad) / spanZ);
    const offX = (W - spanX * scale) / 2;
    const offY = (H - spanZ * scale) / 2;
    const proj = (x: number, z: number) => ({
      sx: offX + (x - bounds.min_x) * scale,
      sy: offY + (z - bounds.min_z) * scale,
    });

    const segments: {
      x1: number;
      y1: number;
      x2: number;
      y2: number;
      tag: TrackMapPt['tag'];
      zone_id: string | null;
      wasted: boolean;
    }[] = [];

    for (let i = 0; i < pts.length; i++) {
      const a = pts[i];
      const b = pts[(i + 1) % pts.length];
      // Avoid bogus diagonal chord on partial track laps
      const distSq = (b.x - a.x) ** 2 + (b.z - a.z) ** 2;
      if (distSq > 450 * 450) continue;
      const pa = proj(a.x, a.z);
      const pb = proj(b.x, b.z);
      segments.push({
        x1: pa.sx,
        y1: pa.sy,
        x2: pb.sx,
        y2: pb.sy,
        tag: a.tag,
        zone_id: a.zone_id,
        wasted: a.wasted,
      });
    }

    // Rank badge anchor per zone (midpoint of zone points)
    const zoneAnchors: { zone_id: string; rank: number; priority: BoostZone['priority']; sx: number; sy: number }[] = [];
    for (const z of data?.zones ?? []) {
      const zPts = pts.filter((p) => p.zone_id === z.zone_id);
      if (zPts.length === 0) continue;
      const mid = zPts[Math.floor(zPts.length / 2)];
      const pm = proj(mid.x, mid.z);
      zoneAnchors.push({ zone_id: z.zone_id, rank: z.rank, priority: z.priority, sx: pm.sx, sy: pm.sy });
    }

    const startPt = proj(pts[0].x, pts[0].z);
    return { W, H, segments, zoneAnchors, startPt, proj };
  }, [data]);

  if (loading && !data) {
    return <div className="ran-empty">Segmenting straights and computing MGU-K boost sensitivity…</div>;
  }
  if (error) {
    return <div className="ran-empty error">Failed to load Boost Optimizer: {error}</div>;
  }
  if (!data || !data.available) {
    return <div className="ran-empty">{data?.reason ?? 'No boost telemetry available for this session.'}</div>;
  }

  const lbl = data.mode_3_label;
  const topZone = data.zones[0] ?? null;

  return (
    <div className="ran-root">
      {/* Controls Toolbar */}
      <div className="ran-toolbar">
        <div className="ran-seg-group" role="group" aria-label="Optimization objective">
          <button
            type="button"
            className={`ran-seg-btn ${mode === 'lap_time' ? 'active' : ''}`}
            onClick={() => setMode('lap_time')}
          >
            Pure Lap Time
          </button>
          <button
            type="button"
            className={`ran-seg-btn ${mode === 'attack' ? 'active' : ''}`}
            onClick={() => setMode('attack')}
          >
            Attack / Defend
          </button>
        </div>

        <div className="ran-seg-group" role="group" aria-label="Battery budget">
          <button
            type="button"
            className={`ran-seg-btn ${budget === 'neutral' ? 'active' : ''}`}
            onClick={() => setBudget('neutral')}
          >
            Energy-Neutral Race Lap
          </button>
          <button
            type="button"
            className={`ran-seg-btn ${budget === 'push' ? 'active' : ''}`}
            onClick={() => setBudget('push')}
          >
            Push / Overtake Lap
          </button>
        </div>

        <label className="ran-select-wrap">
          <span>Wasted-{lbl} Audit:</span>
          <select value={auditLapId} onChange={(e) => setAuditLapId(e.target.value)}>
            <option value="all">All Clean Laps ({data.laps_analyzed})</option>
            {playerLaps.map((l) => (
              <option key={l.id} value={String(l.id)}>
                Lap {l.lap_num}
              </option>
            ))}
          </select>
        </label>

        <span
          className={`ran-badge ${data.signal_resolution === '20hz_native' ? 'purple' : 'amber'}`}
          title="Telemetry sample rate for manual Boost (mode 3)"
        >
          {data.signal_resolution === '20hz_native' ? '20 Hz NATIVE' : '1 Hz FALLBACK'}
        </span>
      </div>

      {/* KPI Summary Strip */}
      <div className="ran-kpi-grid">
        <div className="ran-kpi accent-purple">
          <span className="ran-kpi-lbl">BEST {lbl.toUpperCase()} ZONE</span>
          <strong className="ran-kpi-val">{topZone ? topZone.label : '—'}</strong>
          <span className="ran-kpi-sub">
            {topZone
              ? `${topZone.physics_ms_per_100kj.toFixed(1)} ms / 100 kJ · deploy ${topZone.deploy_start_m}–${topZone.recommended_end_m}m (${topZone.recommended_seconds}s)`
              : 'No full-throttle zone detected'}
          </span>
        </div>

        <div className="ran-kpi accent-green">
          <span className="ran-kpi-lbl">EST. OPTIMAL LAP GAIN</span>
          <strong className="ran-kpi-val mono good">
            −{(data.summary.est_lap_gain_ms / 1000).toFixed(2)}s
          </strong>
          <span className="ran-kpi-sub">
            Allocating {(data.summary.allocated_kj / 1000).toFixed(2)} MJ of{' '}
            {(data.summary.budget_kj / 1000).toFixed(2)} MJ {budget === 'neutral' ? 'neutral' : 'push'} budget
          </span>
        </div>

        <div className="ran-kpi accent-blue">
          <span className="ran-kpi-lbl">AVG HARVEST / DEPLOY</span>
          <strong className="ran-kpi-val mono">
            {(data.summary.avg_harvest_kj / 1000).toFixed(2)} / {(data.summary.avg_deploy_kj / 1000).toFixed(2)} MJ
          </strong>
          <span className="ran-kpi-sub">
            {data.has_mguk_power
              ? `${data.summary.total_clipping_m}m MGU-K clipping · `
              : ''}
            {data.is_2026_regulations
              ? `Overtake Mode active ${data.summary.avg_overtake_mode_pct}% of lap`
              : `${data.summary.total_harvest_zones} harvest zones`}
          </span>
        </div>

        <div
          className={`ran-kpi ${
            data.wasted_boost.wasted_pct_of_boost >= 20 ? 'accent-warn' : ''
          }`}
        >
          <span className="ran-kpi-lbl">WASTED {lbl.toUpperCase()} / LAP</span>
          <strong
            className={`ran-kpi-val mono ${
              data.wasted_boost.wasted_pct_of_boost >= 20 ? 'warn' : ''
            }`}
          >
            {data.wasted_boost.wasted_sec_per_lap.toFixed(2)}s ({data.wasted_boost.wasted_pct_of_boost.toFixed(0)}%)
          </strong>
          <span className="ran-kpi-sub">
            ~{data.wasted_boost.wasted_kj_per_lap.toFixed(0)} kJ/L spent lifting, braking, or &lt;120m pre-brake
          </span>
        </div>
      </div>

      {/* Main Split: 2D Track Map + Ranked Zones Table */}
      <div className="ran-split-grid">
        <section className="ran-panel">
          <div className="ran-panel-head">
            <h3 id={mapTitleId}>2D {lbl} Deployment &amp; Harvest Map</h3>
            <span className="ran-muted">{data.track_name} · {Math.round(data.track_length_m)}m</span>
          </div>
          {mapGeom ? (
            <svg
              className="ran-map-svg"
              viewBox={`0 0 ${mapGeom.W} ${mapGeom.H}`}
              role="img"
              aria-labelledby={mapTitleId}
            >
              {/* Soft base shadow outline */}
              {mapGeom.segments.map((s, i) => (
                <line
                  key={`bg-${i}`}
                  x1={s.x1}
                  y1={s.y1}
                  x2={s.x2}
                  y2={s.y2}
                  stroke="#0f172a"
                  strokeWidth={11}
                  strokeLinecap="round"
                />
              ))}
              {/* Colored telemetry overlay segments */}
              {mapGeom.segments.map((s, i) => {
                const isHover = hoveredZoneId !== null && s.zone_id === hoveredZoneId;
                const dimmed = hoveredZoneId !== null && s.zone_id !== hoveredZoneId;
                return (
                  <line
                    key={i}
                    x1={s.x1}
                    y1={s.y1}
                    x2={s.x2}
                    y2={s.y2}
                    stroke={TAG_COLOR[s.tag]}
                    strokeWidth={isHover ? 9 : s.tag === 'primary_boost' ? 6.8 : s.tag === 'secondary_boost' ? 5.6 : 4.2}
                    strokeLinecap="round"
                    opacity={dimmed ? 0.28 : 1}
                    style={{ cursor: s.zone_id ? 'pointer' : 'default' }}
                    onMouseEnter={() => s.zone_id && setHoveredZoneId(s.zone_id)}
                    onMouseLeave={() => setHoveredZoneId(null)}
                  />
                );
              })}
              {/* Wasted boost hotspots */}
              {data.wasted_boost.hotspots.map((hs, i) => {
                if (hs.x === null || hs.z === null) return null;
                const p = mapGeom.proj(hs.x, hs.z);
                return (
                  <g key={`waste-${i}`}>
                    <circle cx={p.sx} cy={p.sy} r={7} fill="rgba(251, 191, 36, 0.28)" stroke="#facc15" strokeWidth={1.6} />
                    <title>{`Wasted ${lbl}: ${hs.sector} ${hs.start_m}–${hs.end_m}m (${hs.cause})`}</title>
                  </g>
                );
              })}
              {/* Start/Finish marker */}
              <circle cx={mapGeom.startPt.sx} cy={mapGeom.startPt.sy} r={5} fill="#ffffff" stroke="#0a0a0f" strokeWidth={2} />
              {/* Ranked zone number badges */}
              {mapGeom.zoneAnchors.map((za) => {
                const isHover = hoveredZoneId === za.zone_id;
                const fill =
                  za.priority === 'PRIMARY'
                    ? '#9333ea'
                    : za.priority === 'SECONDARY'
                      ? '#0284c7'
                      : '#334155';
                return (
                  <g
                    key={za.zone_id}
                    transform={`translate(${za.sx}, ${za.sy})`}
                    style={{ cursor: 'pointer' }}
                    onMouseEnter={() => setHoveredZoneId(za.zone_id)}
                    onMouseLeave={() => setHoveredZoneId(null)}
                  >
                    <circle r={isHover ? 12 : 9.5} fill={fill} stroke="#f8fafc" strokeWidth={isHover ? 2 : 1.2} />
                    <text textAnchor="middle" dy="3.5" className="ran-map-badge-txt">
                      {za.rank}
                    </text>
                  </g>
                );
              })}
            </svg>
          ) : (
            <div className="ran-muted">World X/Z track outline unavailable for this session.</div>
          )}

          <div className="ran-map-legend">
            <span><i style={{ background: '#c084fc' }} /> Primary {lbl}</span>
            <span><i style={{ background: '#38bdf8' }} /> Secondary {lbl}</span>
            <span><i style={{ background: '#00ff87' }} /> {data.is_2026_regulations ? 'Active Aero' : 'DRS'}</span>
            <span><i style={{ background: '#f59e0b' }} /> MGU-K Clipping</span>
            <span><i style={{ background: '#ef4444' }} /> Braking Harvest</span>
            <span><i className="ring" /> Wasted {lbl}</span>
          </div>

          {/* Wasted Boost Breakdown */}
          <div className="ran-waste-card">
            <h4>Wasted {lbl} Breakdown ({data.wasted_boost.laps_audited} laps audited)</h4>
            <div className="ran-waste-bars">
              <div>
                <span>Braking / Lift</span>
                <strong className="mono">{data.wasted_boost.breakdown_sec_per_lap.braking_or_lift.toFixed(2)}s/L</strong>
              </div>
              <div>
                <span>Traction / Cornering</span>
                <strong className="mono">{data.wasted_boost.breakdown_sec_per_lap.traction_limited.toFixed(2)}s/L</strong>
              </div>
              <div>
                <span>Late (&lt;120m pre-brake)</span>
                <strong className="mono">{data.wasted_boost.breakdown_sec_per_lap.pre_braking_late.toFixed(2)}s/L</strong>
              </div>
            </div>
            {data.wasted_boost.hotspots.length > 0 && (
              <div className="ran-waste-list">
                {data.wasted_boost.hotspots.map((hs, i) => (
                  <span key={i} className="ran-waste-pill">
                    {hs.sector} {hs.start_m}–{hs.end_m}m · {hs.cause}
                  </span>
                ))}
              </div>
            )}
          </div>
        </section>

        {/* Ranked Zones Table */}
        <section className="ran-panel">
          <div className="ran-panel-head">
            <h3>Ranked {lbl} Zones ({data.zones.length} Full-Throttle Segments)</h3>
            <span className="ran-muted">Hover a row to highlight on track</span>
          </div>
          <div className="ran-table-wrap">
            <table className="ran-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Zone</th>
                  <th>Priority</th>
                  <th>Value</th>
                  <th>Optimal Window</th>
                  <th>Est. Gain</th>
                  <th>Your Usage</th>
                  <th>Empirical Δ</th>
                </tr>
              </thead>
              <tbody>
                {data.zones.map((z) => (
                  <tr
                    key={z.zone_id}
                    className={hoveredZoneId === z.zone_id ? 'hovered' : ''}
                    onMouseEnter={() => setHoveredZoneId(z.zone_id)}
                    onMouseLeave={() => setHoveredZoneId(null)}
                  >
                    <td className="mono">{z.rank}</td>
                    <td>
                      <div className="ran-zone-name">
                        <strong>{z.label}</strong>
                        <div className="ran-zone-tags">
                          {z.has_active_aero && (
                            <span className="ran-mini-tag green">
                              {data.is_2026_regulations ? 'AERO' : 'DRS'}
                            </span>
                          )}
                          {z.is_primary_overtake_zone && <span className="ran-mini-tag blue">PASS</span>}
                          {z.clipping_length_m >= 80 && (
                            <span className="ran-mini-tag amber">CLIP {z.clipping_length_m}m</span>
                          )}
                        </div>
                        <span className="ran-zone-sub">{z.reasons.join(' · ')}</span>
                      </div>
                    </td>
                    <td>
                      <span className={`ran-prio prio-${z.priority.toLowerCase()}`}>{z.priority}</span>
                    </td>
                    <td className="mono">
                      <strong>{z.physics_ms_per_100kj.toFixed(1)}</strong>
                      <span className="ran-unit"> ms/100kJ</span>
                    </td>
                    <td className="mono">
                      {z.recommended_kj > 0 ? (
                        <>
                          {z.deploy_start_m}–{z.recommended_end_m}m
                          <div className="ran-unit">
                            {z.recommended_seconds}s · {z.recommended_kj} kJ
                          </div>
                        </>
                      ) : (
                        <span className="ran-muted">Save battery</span>
                      )}
                    </td>
                    <td className={`mono ${z.est_time_gain_ms > 0 ? 'good' : 'ran-muted'}`}>
                      {z.est_time_gain_ms > 0 ? `−${z.est_time_gain_ms}ms` : '—'}
                    </td>
                    <td className="mono">
                      {z.actual_boost_usage_pct.toFixed(0)}%
                      {z.avg_mguk_kw !== null && <div className="ran-unit">{z.avg_mguk_kw} kW avg</div>}
                    </td>
                    <td className="mono">
                      {z.empirical_delta_ms !== null ? (
                        <>
                          <span className={z.empirical_delta_ms < 0 ? 'good' : 'warn'}>
                            {z.empirical_delta_ms > 0 ? '+' : ''}
                            {z.empirical_delta_ms}ms
                          </span>
                          <div className="ran-unit">
                            {z.empirical_speed_gain_kph !== null
                              ? `${z.empirical_speed_gain_kph >= 0 ? '+' : ''}${z.empirical_speed_gain_kph} kph · `
                              : ''}
                            {z.empirical_boosted_laps}v{z.empirical_base_laps}L
                          </div>
                        </>
                      ) : (
                        <span className="ran-muted" title="Needs both boosted and baseline laps in this zone">
                          n/a
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {data.harvest_zones.length > 0 && (
            <div className="ran-harvest-strip">
              <span className="ran-harvest-lbl">Top Harvest Braking Zones:</span>
              {data.harvest_zones
                .slice()
                .sort((a, b) => b.est_harvest_kj - a.est_harvest_kj)
                .slice(0, 4)
                .map((h) => (
                  <span key={h.zone_id} className="ran-harvest-chip mono">
                    {h.sector} {h.start_m}m (−{h.speed_drop_kph.toFixed(0)} kph · ~{h.est_harvest_kj.toFixed(0)} kJ)
                  </span>
                ))}
            </div>
          )}
        </section>
      </div>

      <details className="ran-details">
        <summary>Physics &amp; Empirical Methodology</summary>
        <ul>
          {data.formula_notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}
