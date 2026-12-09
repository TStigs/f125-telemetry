import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { API_BASE } from '../types';
import './StrategySimulatorPanel.css';

interface StopSpec {
  lap: number;
  compound: string;
}

interface CompoundModelInfo {
  compound: string;
  base_zero_fuel_ms: number;
  deg_ms_per_pct: number;
  deg_ms_per_lap: number;
  wear_pct_per_lap: number;
  cliff_wear_pct: number;
  source: string;
  confidence: string;
  clean_laps: number;
  formula_note: string;
}

interface PlanStint {
  compound: string;
  start_lap: number;
  end_lap: number;
  laps: number;
  peak_wear_pct: number;
  cliff_wear_pct: number;
}

interface StopRejoin {
  lap: number;
  compound: string;
  rejoin_position: number | null;
  in_traffic: boolean;
  gap_to_car_ahead_ms?: number | null;
}

interface SimulatedPlan {
  label: string;
  sequence: string[];
  stops: StopSpec[];
  num_stops: number;
  total_time_ms: number;
  total_pit_loss_ms: number;
  max_wear_pct: number;
  is_legal_compounds: boolean;
  stints: PlanStint[];
  rejoins?: StopRejoin[];
  delta_vs_actual_ms?: number | null;
  delta_vs_optimal_ms?: number | null;
}

interface RankedPlan {
  rank: number;
  label: string;
  sequence: string[];
  stops: StopSpec[];
  num_stops: number;
  total_time_ms: number;
  delta_to_best_ms: number;
  max_wear_pct: number;
  is_legal_compounds: boolean;
}

interface LapDeltaPoint {
  lap_num: number;
  custom_vs_actual_ms: number;
  optimal_vs_actual_ms: number;
  custom_wear_pct: number;
  actual_wear_pct: number;
  custom_compound: string;
  actual_compound: string | null;
  rain_pct: number;
  sc_mode: string;
  custom_pit: boolean;
  actual_pit: boolean;
}

interface StrategySimResponse {
  session_id: number;
  track_name: string;
  session_type: string | null;
  is_race: boolean;
  available: boolean;
  reason?: string;
  evaluated_laps: number;
  observed_laps: number;
  total_laps: number;
  starting_compound: string;
  starting_fuel_kg: number;
  fuel_burn_kg_per_lap: number;
  pit_loss_s: number;
  default_pit_loss_s: number;
  fuel_effect_s_per_kg: number;
  confidence: string;
  compound_models: Record<string, CompoundModelInfo>;
  actual_stops: StopSpec[];
  actual_plan: SimulatedPlan | null;
  optimal_plan: SimulatedPlan | null;
  custom_plan?: SimulatedPlan | null;
  ranked_plans: RankedPlan[];
  one_stop_curve: { lap: number; total_time_ms: number; delta_ms: number }[];
  pit_window: {
    earliest_lap: number;
    ideal_lap: number;
    latest_lap: number;
    target_compound: string;
  } | null;
  game_pit_window: {
    ideal_lap: number | null;
    latest_lap: number | null;
  };
  rain_crossover?: {
    peak_rain_pct: number;
    inter_lap: number | null;
    wet_lap: number | null;
    slick_return_lap: number | null;
  } | null;
  verdict: {
    headline: string;
    tone: string;
    delta_vs_optimal_ms: number;
    actual_label: string;
    optimal_label: string;
    is_partial_race: boolean;
  } | null;
  formula_notes: string[];
  lap_deltas?: LapDeltaPoint[];
}

const COMPOUND_OPTIONS = ['Soft', 'Medium', 'Hard', 'Inter', 'Wet'] as const;
const COMP_COLOR: Record<string, string> = {
  Soft: '#ff3b30',
  Medium: '#facc15',
  Hard: '#e5e7eb',
  Inter: '#22c55e',
  Wet: '#38bdf8',
};

function fmtSignedSec(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const s = ms / 1000;
  if (Math.abs(s) < 0.005) return '0.00s';
  return `${s > 0 ? '+' : '−'}${Math.abs(s).toFixed(2)}s`;
}

function fmtTotalTime(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${secs.toFixed(1).padStart(4, '0')}`;
}

export function StrategySimulatorPanel({ sessionId }: { sessionId: number }) {
  const chartTitleId = useId();
  const [data, setData] = useState<StrategySimResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [simBusy, setSimBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Interactive What-If controls
  const [startCompound, setStartCompound] = useState<string>('Soft');
  const [stops, setStops] = useState<StopSpec[]>([]);
  const [pitLossS, setPitLossS] = useState<number>(21.5);
  const [fuelEffect, setFuelEffect] = useState<number>(0.033);
  const [scEnabled, setScEnabled] = useState(false);
  const [scLap, setScLap] = useState<number>(6);
  const [scType, setScType] = useState<'sc' | 'vsc'>('sc');
  const [rainEnabled, setRainEnabled] = useState(false);
  const [rainStart, setRainStart] = useState<number>(5);
  const [rainEnd, setRainEnd] = useState<number>(9);
  const [rainPeak, setRainPeak] = useState<number>(58);
  const [hydratedForSession, setHydratedForSession] = useState<number | null>(null);

  const runSimulation = useCallback(
    async (
      sid: number,
      opts: {
        starting_compound: string;
        stops: StopSpec[];
        pit_loss_override_s: number;
        fuel_effect_s_per_kg: number;
        sc_lap: number | null;
        sc_type: string | null;
        rain_window: { enabled: boolean; start_lap: number; end_lap: number; peak_rain_pct: number } | null;
      },
    ) => {
      setSimBusy(true);
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sid}/strategy/simulate`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(opts),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload: StrategySimResponse = await res.json();
        setData(payload);
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Simulation failed');
      } finally {
        setSimBusy(false);
      }
    },
    [],
  );

  // Initial forecast hydration on session change
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setScEnabled(false);
    setRainEnabled(false);
    setHydratedForSession(null);

    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sessionId}/strategy/forecast`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const payload: StrategySimResponse = await res.json();
        if (cancelled) return;
        setData(payload);
        if (payload.available) {
          const evalL = Math.max(2, payload.evaluated_laps);
          const initStops =
            payload.optimal_plan?.stops?.length
              ? payload.optimal_plan.stops.map((s) => ({ ...s }))
              : payload.actual_stops.map((s) => ({ ...s }));
          setStartCompound(payload.starting_compound || 'Soft');
          setStops(initStops);
          setPitLossS(payload.default_pit_loss_s || 21.5);
          setFuelEffect(payload.fuel_effect_s_per_kg || 0.033);
          setScLap(Math.max(1, Math.min(evalL - 1, Math.round(evalL * 0.45))));
          setRainStart(Math.max(1, Math.min(evalL - 2, Math.round(evalL * 0.35))));
          setRainEnd(Math.max(2, Math.min(evalL, Math.round(evalL * 0.7))));
          setHydratedForSession(sessionId);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Could not load forecast');
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  // Debounced live re-simulation whenever sliders/toggles move
  useEffect(() => {
    if (hydratedForSession !== sessionId) return;
    const handle = window.setTimeout(() => {
      void runSimulation(sessionId, {
        starting_compound: startCompound,
        stops,
        pit_loss_override_s: pitLossS,
        fuel_effect_s_per_kg: fuelEffect,
        sc_lap: scEnabled ? scLap : null,
        sc_type: scEnabled ? scType : null,
        rain_window: rainEnabled
          ? {
              enabled: true,
              start_lap: Math.min(rainStart, rainEnd),
              end_lap: Math.max(rainStart, rainEnd),
              peak_rain_pct: rainPeak,
            }
          : null,
      });
    }, 110);
    return () => window.clearTimeout(handle);
  }, [
    hydratedForSession,
    sessionId,
    startCompound,
    stops,
    pitLossS,
    fuelEffect,
    scEnabled,
    scLap,
    scType,
    rainEnabled,
    rainStart,
    rainEnd,
    rainPeak,
    runSimulation,
  ]);

  const maxLap = Math.max(2, data?.evaluated_laps ?? 10);

  const applyPlan = (plan: RankedPlan) => {
    if (plan.sequence.length > 0) setStartCompound(plan.sequence[0]);
    setStops(plan.stops.map((s) => ({ lap: s.lap, compound: s.compound })));
  };

  const addStop = () => {
    if (stops.length >= 3) return;
    const lastLap = stops.length > 0 ? stops[stops.length - 1].lap : Math.round(maxLap * 0.35);
    const nextLap = Math.min(maxLap - 1, Math.max(1, lastLap + Math.max(2, Math.round(maxLap * 0.25))));
    const prevComp = stops.length > 0 ? stops[stops.length - 1].compound : startCompound;
    const nextComp = rainEnabled ? 'Inter' : prevComp === 'Medium' ? 'Hard' : 'Medium';
    setStops([...stops, { lap: nextLap, compound: nextComp }]);
  };

  const removeStop = (idx: number) => {
    setStops(stops.filter((_, i) => i !== idx));
  };

  const updateStop = (idx: number, patch: Partial<StopSpec>) => {
    setStops(stops.map((s, i) => (i === idx ? { ...s, ...patch } : s)));
  };

  // Cumulative gap-vs-actual SVG geometry
  const deltaSvg = useMemo(() => {
    const pts = data?.lap_deltas ?? [];
    if (pts.length < 2) return null;
    const W = 720;
    const H = 220;
    const padL = 54;
    const padR = 18;
    const padT = 18;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = pts.flatMap((p) => [p.custom_vs_actual_ms / 1000, p.optimal_vs_actual_ms / 1000, 0]);
    const minY = Math.min(-2, Math.floor(Math.min(...allVals) - 1));
    const maxY = Math.max(2, Math.ceil(Math.max(...allVals) + 1));
    const spanY = Math.max(1, maxY - minY);

    const xOf = (lap: number) => padL + ((lap - pts[0].lap_num) / Math.max(1, pts[pts.length - 1].lap_num - pts[0].lap_num)) * plotW;
    const yOf = (sec: number) => padT + ((maxY - sec) / spanY) * plotH;

    const customPath = pts
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.lap_num).toFixed(1)},${yOf(p.custom_vs_actual_ms / 1000).toFixed(1)}`)
      .join(' ');
    const optPath = pts
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${xOf(p.lap_num).toFixed(1)},${yOf(p.optimal_vs_actual_ms / 1000).toFixed(1)}`)
      .join(' ');

    return { W, H, padL, padR, padT, padB, plotW, plotH, minY, maxY, xOf, yOf, customPath, optPath, pts };
  }, [data?.lap_deltas]);

  if (loading) {
    return <div className="ssim-empty">Computing fuel-corrected strategy models…</div>;
  }
  if (error) {
    return <div className="ssim-empty error">Failed to load strategy forecast: {error}</div>;
  }
  if (!data || !data.available) {
    return (
      <div className="ssim-empty">
        {data?.reason ?? 'Not enough completed laps in this session to simulate strategy.'}
      </div>
    );
  }

  const custom = data.custom_plan ?? data.optimal_plan;
  const actual = data.actual_plan;
  const optimal = data.optimal_plan;

  return (
    <div className="ssim-root">
      {/* Top Verdict Strip */}
      <div className="ssim-hero-grid">
        <div className={`ssim-kpi tone-${data.verdict?.tone ?? 'ok'}`}>
          <span className="ssim-kpi-lbl">ACTUAL VS. OPTIMAL</span>
          <strong className="ssim-kpi-val">{data.verdict?.headline ?? '—'}</strong>
          <span className="ssim-kpi-sub">
            Actual: {actual?.label ?? '—'} · Optimal: {optimal?.label ?? '—'}
          </span>
        </div>

        <div className="ssim-kpi">
          <span className="ssim-kpi-lbl">WHAT-IF VS. ACTUAL</span>
          <strong
            className={`ssim-kpi-val mono ${
              (custom?.delta_vs_actual_ms ?? 0) < -100
                ? 'good'
                : (custom?.delta_vs_actual_ms ?? 0) > 100
                  ? 'bad'
                  : ''
            }`}
          >
            {fmtSignedSec(custom?.delta_vs_actual_ms)}
          </strong>
          <span className="ssim-kpi-sub">
            {custom?.label ?? '—'} · Est. total {fmtTotalTime(custom?.total_time_ms)}
          </span>
        </div>

        <div className="ssim-kpi">
          <span className="ssim-kpi-lbl">PIT WINDOW &amp; MODEL</span>
          <strong className="ssim-kpi-val mono">
            {data.pit_window
              ? `L${data.pit_window.earliest_lap}–L${data.pit_window.latest_lap} (Ideal L${data.pit_window.ideal_lap})`
              : '0-Stop'}
          </strong>
          <span className="ssim-kpi-sub">
            {data.game_pit_window.ideal_lap
              ? `Game ref: L${data.game_pit_window.ideal_lap}–L${data.game_pit_window.latest_lap ?? '?'} · `
              : ''}
            Confidence: {data.confidence.toUpperCase()} · {simBusy ? 'Updating…' : `${data.evaluated_laps}L`}
          </span>
        </div>
      </div>

      {/* Main Split: Controls + Chart */}
      <div className="ssim-main-grid">
        {/* Interactive Controls */}
        <section className="ssim-panel ssim-controls" aria-label="What-If strategy parameters">
          <div className="ssim-panel-head">
            <h3>What-If Strategy Builder</h3>
            <button
              type="button"
              className="ssim-btn-ghost"
              onClick={() => {
                setStartCompound(data.starting_compound);
                setStops(data.actual_stops.map((s) => ({ ...s })));
                setPitLossS(data.default_pit_loss_s);
                setFuelEffect(0.033);
                setScEnabled(false);
                setRainEnabled(false);
              }}
            >
              Reset to Actual
            </button>
          </div>

          <div className="ssim-field">
            <label htmlFor={`start-comp-${sessionId}`}>Starting Compound</label>
            <div className="ssim-comp-pills" id={`start-comp-${sessionId}`}>
              {COMPOUND_OPTIONS.map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`ssim-comp-btn ${startCompound === c ? 'active' : ''}`}
                  style={{ '--comp-c': COMP_COLOR[c] } as React.CSSProperties}
                  onClick={() => setStartCompound(c)}
                >
                  {c[0]} · {c}
                </button>
              ))}
            </div>
          </div>

          <div className="ssim-stops-block">
            <div className="ssim-stops-head">
              <span>Pit Stops ({stops.length})</span>
              <button
                type="button"
                className="ssim-btn-add"
                onClick={addStop}
                disabled={stops.length >= 3}
              >
                + Add Stop
              </button>
            </div>
            {stops.length === 0 && (
              <p className="ssim-muted-note">No stops configured (0-stop to checkered flag).</p>
            )}
            {stops.map((st, idx) => (
              <div key={idx} className="ssim-stop-card">
                <div className="ssim-stop-top">
                  <strong>
                    Stop #{idx + 1} — End of Lap <span className="mono">{st.lap}</span>
                  </strong>
                  <button
                    type="button"
                    className="ssim-btn-remove"
                    onClick={() => removeStop(idx)}
                    aria-label={`Remove stop ${idx + 1}`}
                  >
                    Remove
                  </button>
                </div>
                <input
                  type="range"
                  min={1}
                  max={Math.max(1, maxLap - 1)}
                  step={1}
                  value={st.lap}
                  aria-label={`Stop ${idx + 1} lap`}
                  onChange={(e) => updateStop(idx, { lap: Number(e.target.value) })}
                />
                <div className="ssim-comp-pills compact">
                  {COMPOUND_OPTIONS.map((c) => (
                    <button
                      key={c}
                      type="button"
                      className={`ssim-comp-btn ${st.compound === c ? 'active' : ''}`}
                      style={{ '--comp-c': COMP_COLOR[c] } as React.CSSProperties}
                      onClick={() => updateStop(idx, { compound: c })}
                    >
                      {c}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>

          {custom && !custom.is_legal_compounds && (
            <div className="ssim-alert warn">
              Dry two-compound rule violation: add a different dry compound (or Inter/Wet).
            </div>
          )}

          {/* Scenario Injection: SC/VSC & Synthetic Rain Shower */}
          <div className="ssim-scenario-grid">
            <div className="ssim-toggle-box">
              <label className="ssim-check">
                <input
                  type="checkbox"
                  checked={scEnabled}
                  onChange={(e) => setScEnabled(e.target.checked)}
                />
                <span>Inject Safety Car / VSC</span>
              </label>
              {scEnabled && (
                <div className="ssim-sub-controls">
                  <div className="ssim-inline-row">
                    <button
                      type="button"
                      className={`ssim-mini-btn ${scType === 'sc' ? 'active' : ''}`}
                      onClick={() => setScType('sc')}
                    >
                      Full SC (−44% pit loss)
                    </button>
                    <button
                      type="button"
                      className={`ssim-mini-btn ${scType === 'vsc' ? 'active' : ''}`}
                      onClick={() => setScType('vsc')}
                    >
                      VSC (−30% pit loss)
                    </button>
                  </div>
                  <label className="ssim-slider-lbl">
                    Deploy Lap: <strong className="mono">L{scLap}</strong>
                    <input
                      type="range"
                      min={1}
                      max={Math.max(1, maxLap - 1)}
                      value={scLap}
                      onChange={(e) => setScLap(Number(e.target.value))}
                    />
                  </label>
                </div>
              )}
            </div>

            <div className="ssim-toggle-box">
              <label className="ssim-check">
                <input
                  type="checkbox"
                  checked={rainEnabled}
                  onChange={(e) => setRainEnabled(e.target.checked)}
                />
                <span>Simulate What-If Rain Shower</span>
              </label>
              {rainEnabled && (
                <div className="ssim-sub-controls">
                  <label className="ssim-slider-lbl">
                    Window: <strong className="mono">L{Math.min(rainStart, rainEnd)}–L{Math.max(rainStart, rainEnd)}</strong>
                    <div className="ssim-dual-range">
                      <input
                        type="range"
                        min={1}
                        max={maxLap}
                        value={rainStart}
                        aria-label="Rain start lap"
                        onChange={(e) => setRainStart(Number(e.target.value))}
                      />
                      <input
                        type="range"
                        min={1}
                        max={maxLap}
                        value={rainEnd}
                        aria-label="Rain end lap"
                        onChange={(e) => setRainEnd(Number(e.target.value))}
                      />
                    </div>
                  </label>
                  <label className="ssim-slider-lbl">
                    Peak Intensity: <strong className="mono">{rainPeak}%</strong>{' '}
                    ({rainPeak >= 64 ? 'Full Wet' : rainPeak >= 24 ? 'Inter' : 'Damp'})
                    <input
                      type="range"
                      min={15}
                      max={95}
                      step={1}
                      value={rainPeak}
                      onChange={(e) => setRainPeak(Number(e.target.value))}
                    />
                  </label>
                  {data.rain_crossover && (
                    <span className="ssim-crossover-note">
                      Crossover: Inter L{data.rain_crossover.inter_lap ?? '—'}
                      {data.rain_crossover.wet_lap ? ` · Wet L${data.rain_crossover.wet_lap}` : ''}
                      {data.rain_crossover.slick_return_lap
                        ? ` · Slicks L${data.rain_crossover.slick_return_lap}`
                        : ''}
                    </span>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Model tuning sliders */}
          <div className="ssim-tuning-row">
            <label className="ssim-slider-lbl">
              Pit Loss: <strong className="mono">{pitLossS.toFixed(1)}s</strong>
              <input
                type="range"
                min={12}
                max={34}
                step={0.5}
                value={pitLossS}
                onChange={(e) => setPitLossS(Number(e.target.value))}
              />
            </label>
            <label className="ssim-slider-lbl">
              Fuel Penalty: <strong className="mono">{(fuelEffect * 1000).toFixed(0)} ms/kg</strong>
              <input
                type="range"
                min={0.01}
                max={0.07}
                step={0.002}
                value={fuelEffect}
                onChange={(e) => setFuelEffect(Number(e.target.value))}
              />
            </label>
          </div>
        </section>

        {/* Right Side: Cumulative Delta SVG + Visual Stint Bars + Ranked Table */}
        <div className="ssim-visual-col">
          <section className="ssim-panel">
            <div className="ssim-panel-head">
              <h3 id={chartTitleId}>Cumulative Gap vs. Actual Strategy (negative = faster)</h3>
              <div className="ssim-legend">
                <span className="lg-custom">● What-If Plan</span>
                <span className="lg-opt">--- Optimal Plan</span>
                <span className="lg-zero">0.0s Actual</span>
              </div>
            </div>
            {deltaSvg ? (
              <svg
                className="ssim-svg"
                viewBox={`0 0 ${deltaSvg.W} ${deltaSvg.H}`}
                role="img"
                aria-labelledby={chartTitleId}
              >
                {/* Rain shading */}
                {deltaSvg.pts.map((p) =>
                  p.rain_pct >= 20 ? (
                    <rect
                      key={`rain-${p.lap_num}`}
                      x={deltaSvg.xOf(p.lap_num) - deltaSvg.plotW / Math.max(2, deltaSvg.pts.length * 2)}
                      y={deltaSvg.padT}
                      width={deltaSvg.plotW / Math.max(1, deltaSvg.pts.length - 1)}
                      height={deltaSvg.plotH}
                      fill={`rgba(56, 189, 248, ${Math.min(0.28, (p.rain_pct / 100) * 0.32)})`}
                    />
                  ) : null,
                )}
                {/* Horizontal gridlines */}
                {[deltaSvg.minY, 0, deltaSvg.maxY].map((yv) => (
                  <g key={yv}>
                    <line
                      x1={deltaSvg.padL}
                      x2={deltaSvg.W - deltaSvg.padR}
                      y1={deltaSvg.yOf(yv)}
                      y2={deltaSvg.yOf(yv)}
                      stroke={yv === 0 ? 'rgba(255,255,255,0.32)' : 'rgba(255,255,255,0.08)'}
                      strokeDasharray={yv === 0 ? undefined : '4 4'}
                    />
                    <text
                      x={deltaSvg.padL - 8}
                      y={deltaSvg.yOf(yv) + 4}
                      textAnchor="end"
                      className="ssim-axis-txt"
                    >
                      {yv > 0 ? `+${yv}s` : `${yv}s`}
                    </text>
                  </g>
                ))}
                {/* Optimal line */}
                <path
                  d={deltaSvg.optPath}
                  fill="none"
                  stroke="#00ff87"
                  strokeWidth={2}
                  strokeDasharray="6 4"
                  opacity={0.85}
                />
                {/* Custom What-If line */}
                <path d={deltaSvg.customPath} fill="none" stroke="#38bdf8" strokeWidth={2.8} />
                {/* Pit stop dots */}
                {deltaSvg.pts.map((p) => (
                  <g key={p.lap_num}>
                    {p.custom_pit && (
                      <circle
                        cx={deltaSvg.xOf(p.lap_num)}
                        cy={deltaSvg.yOf(p.custom_vs_actual_ms / 1000)}
                        r={4.5}
                        fill="#38bdf8"
                        stroke="#0a0a0f"
                        strokeWidth={1.5}
                      />
                    )}
                    {(p.lap_num === 1 || p.lap_num === maxLap || p.lap_num % Math.max(1, Math.ceil(maxLap / 8)) === 0) && (
                      <text
                        x={deltaSvg.xOf(p.lap_num)}
                        y={deltaSvg.H - 8}
                        textAnchor="middle"
                        className="ssim-axis-txt"
                      >
                        L{p.lap_num}
                      </text>
                    )}
                  </g>
                ))}
              </svg>
            ) : (
              <div className="ssim-muted-note">Adjust a slider to render lap-by-lap delta curve.</div>
            )}

            {/* Stint visual bar comparison */}
            <div className="ssim-bars-stack">
              {[
                { name: 'Actual', plan: actual },
                { name: 'Optimal', plan: optimal },
                { name: 'What-If', plan: custom },
              ].map(({ name, plan }) =>
                plan ? (
                  <div key={name} className="ssim-bar-row">
                    <span className="ssim-bar-lbl">{name}</span>
                    <div className="ssim-bar-track">
                      {plan.stints.map((st, idx) => (
                        <div
                          key={idx}
                          className="ssim-stint-seg"
                          style={{
                            width: `${(st.laps / Math.max(1, data.evaluated_laps)) * 100}%`,
                            backgroundColor: COMP_COLOR[st.compound] ?? '#94a3b8',
                            color: st.compound === 'Hard' || st.compound === 'Medium' ? '#0f172a' : '#f8fafc',
                          }}
                          title={`${st.compound}: L${st.start_lap}–L${st.end_lap} (${st.laps}L), peak wear ${st.peak_wear_pct}%`}
                        >
                          {st.compound[0]} {st.laps}L · {st.peak_wear_pct}%
                        </div>
                      ))}
                    </div>
                    <span className="ssim-bar-time mono">
                      {plan.rejoins && plan.rejoins.length > 0 && plan.rejoins[0].rejoin_position
                        ? `Rej P${plan.rejoins[0].rejoin_position}`
                        : `${plan.max_wear_pct}% max`}
                    </span>
                  </div>
                ) : null,
              )}
            </div>
          </section>

          {/* Ranked Candidate Strategies */}
          <section className="ssim-panel">
            <div className="ssim-panel-head">
              <h3>Ranked Strategies (Click to Load into Simulator)</h3>
              <span className="ssim-muted-note">
                Burn {data.fuel_burn_kg_per_lap.toFixed(2)} kg/L · Start {data.starting_fuel_kg.toFixed(1)} kg
              </span>
            </div>
            <div className="ssim-table-wrap">
              <table className="ssim-table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Plan</th>
                    <th>Stops</th>
                    <th>Est. Time</th>
                    <th>Delta</th>
                    <th>Peak Wear</th>
                  </tr>
                </thead>
                <tbody>
                  {data.ranked_plans.map((p) => (
                    <tr
                      key={p.rank}
                      className={p.rank === 1 ? 'best' : ''}
                      onClick={() => applyPlan(p)}
                      role="button"
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          applyPlan(p);
                        }
                      }}
                    >
                      <td className="mono">{p.rank}</td>
                      <td>
                        <strong>{p.label}</strong>
                      </td>
                      <td className="mono">{p.num_stops}</td>
                      <td className="mono">{fmtTotalTime(p.total_time_ms)}</td>
                      <td className={`mono ${p.delta_to_best_ms === 0 ? 'good' : ''}`}>
                        {p.delta_to_best_ms === 0 ? 'OPTIMAL' : `+${(p.delta_to_best_ms / 1000).toFixed(2)}s`}
                      </td>
                      <td className={`mono ${p.max_wear_pct >= 65 ? 'warn' : ''}`}>{p.max_wear_pct.toFixed(1)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </div>

      {/* Transparent Formula & Compound Model Drawer */}
      <details className="ssim-formula-details">
        <summary>Compound Degradation Models &amp; Formula Breakdown ({Object.keys(data.compound_models).length} compounds)</summary>
        <div className="ssim-models-grid">
          {COMPOUND_OPTIONS.map((c) => {
            const m = data.compound_models[c];
            if (!m) return null;
            return (
              <div key={c} className="ssim-model-card">
                <div className="ssim-model-head">
                  <span className="ssim-dot" style={{ backgroundColor: COMP_COLOR[c] }} />
                  <strong>{c}</strong>
                  <span className={`ssim-conf conf-${m.confidence}`}>
                    {m.source === 'live_session'
                      ? 'LIVE FIT'
                      : m.source === 'track_history'
                        ? 'TRACK HIST'
                        : 'PRIOR'}
                  </span>
                </div>
                <p>{m.formula_note}</p>
              </div>
            );
          })}
        </div>
        <ul className="ssim-notes-list">
          {data.formula_notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}
