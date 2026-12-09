import { Fragment, useMemo, useState } from 'react';
import {
  MAX_TRACE_SAMPLES,
  type LiveRaceState,
  type LiveSnapshot,
  type LiveStandingRow,
  type TraceSample,
} from '../../hooks/useLiveTelemetry';
import { formatLapTime, getTyreBadgeClass, type PitWallWidgetPlacement } from '../../types';
import { LivePersonalStints } from '../LivePersonalStints';
import { TrackMapWidget } from './widgets/TrackMapWidget';
import { WeatherForecastWidget } from './widgets/WeatherForecastWidget';
import { BattlePaceWidget } from './widgets/BattlePaceWidget';
import { FuelErsWidget } from './widgets/FuelErsWidget';
import { StrategyAdvisorWidget } from './widgets/StrategyAdvisorWidget';
import { LapTimeVsWearWidget } from './widgets/LapTimeVsWearWidget';
import './PitWallAtomicWidgets.css';

interface PitExitProjection {
  projectedPosition: number;
  positionsDelta: number;
  effectivePitLossSec: number;
  scDiscountPct: number;
  penaltyAddedSec: number;
  carAheadOnRejoin: LiveStandingRow | null;
  gapToAheadMs: number | null;
  carBehindOnRejoin: LiveStandingRow | null;
  gapToBehindMs: number | null;
  trafficStatus: 'clear' | 'traffic' | 'tight';
  insertAfterCarIndex: number | null;
}

function formatMs(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '--:--.---';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(3).padStart(6, '0');
  return `${mins}:${secs}`;
}

function formatSector(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  return `${(ms / 1000).toFixed(3)}s`;
}

function formatDeltaMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sign = ms > 0 ? '+' : ms < 0 ? '−' : '';
  return `${sign}${(Math.abs(ms) / 1000).toFixed(3)}s`;
}

function formatGapSeconds(ms: number | null | undefined, sign: '+' | '-' | '' = '+'): string {
  if (ms === null || ms === undefined) return '—';
  const sec = Math.abs(ms) / 1000;
  const formatted =
    sec >= 60
      ? `${Math.floor(sec / 60)}:${(sec % 60).toFixed(1).padStart(4, '0')}`
      : `${sec.toFixed(sec < 10 ? 2 : 1)}s`;
  return `${sign}${formatted}`;
}

function formatShortGap(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  return `${(Math.abs(ms) / 1000).toFixed(1)}s`;
}

function formatGear(gear: number): string {
  if (gear < 0) return 'R';
  if (gear === 0) return 'N';
  return String(gear);
}

function compoundShort(compound: string | null | undefined): { letter: string; cls: string } {
  const c = (compound || '').toLowerCase();
  if (c.includes('soft') || c === 'c5' || c === 'c4' || c === 'c6') return { letter: 'S', cls: 'soft' };
  if (c.includes('med') || c === 'c3') return { letter: 'M', cls: 'medium' };
  if (c.includes('hard') || c === 'c2' || c === 'c1') return { letter: 'H', cls: 'hard' };
  if (c.includes('inter')) return { letter: 'I', cls: 'inter' };
  if (c.includes('wet')) return { letter: 'W', cls: 'wet' };
  return { letter: '—', cls: 'unknown' };
}

function computePitExitProjection(
  race: LiveRaceState | null | undefined,
  pitStatus: number,
  basePitLossSec: number,
): PitExitProjection | null {
  if (!race || !race.standings || race.standings.length < 2) return null;
  if (pitStatus > 0) return null;
  const playerRow = race.standings.find((s) => s.is_player);
  if (!playerRow || playerRow.is_retired) return null;
  if (playerRow.position > 1 && playerRow.gap_leader_ms <= 0) return null;

  const competitors = race.standings.filter(
    (s) => !s.is_player && !s.is_retired && (s.position === 1 || s.gap_leader_ms > 0),
  );
  if (!competitors.some((c) => c.gap_leader_ms > 0)) return null;

  let scDiscountPct = 0;
  if (race.safety_car_status === 1) scDiscountPct = 42;
  else if (race.safety_car_status === 2) scDiscountPct = 35;

  const discountedBaseSec = Math.round(basePitLossSec * (1 - scDiscountPct / 100) * 10) / 10;
  const penaltyAddedSec = race.pit_stop_should_serve_pen ? race.player_penalties_s : 0;
  const effectivePitLossSec = Math.round((discountedBaseSec + penaltyAddedSec) * 10) / 10;
  const projectedGapLeaderMs = playerRow.gap_leader_ms + Math.round(effectivePitLossSec * 1000);

  const aheadCars = competitors.filter((c) => c.gap_leader_ms <= projectedGapLeaderMs);
  const behindCars = competitors.filter((c) => c.gap_leader_ms > projectedGapLeaderMs);

  const projectedPosition = aheadCars.length + 1;
  const positionsDelta = Math.max(0, projectedPosition - playerRow.position);
  const carAheadOnRejoin = aheadCars.length > 0 ? aheadCars[aheadCars.length - 1] : null;
  const carBehindOnRejoin = behindCars.length > 0 ? behindCars[0] : null;
  const gapToAheadMs = carAheadOnRejoin
    ? Math.max(0, projectedGapLeaderMs - carAheadOnRejoin.gap_leader_ms)
    : null;
  const gapToBehindMs = carBehindOnRejoin
    ? Math.max(0, carBehindOnRejoin.gap_leader_ms - projectedGapLeaderMs)
    : null;

  let trafficStatus: 'clear' | 'traffic' | 'tight' = 'clear';
  if (gapToAheadMs !== null && gapToAheadMs < 2000) trafficStatus = 'traffic';
  else if (
    (gapToAheadMs !== null && gapToAheadMs < 3500) ||
    (gapToBehindMs !== null && gapToBehindMs < 1500)
  ) {
    trafficStatus = 'tight';
  }

  return {
    projectedPosition,
    positionsDelta,
    effectivePitLossSec,
    scDiscountPct,
    penaltyAddedSec,
    carAheadOnRejoin,
    gapToAheadMs,
    carBehindOnRejoin,
    gapToBehindMs,
    trafficStatus,
    insertAfterCarIndex: carAheadOnRejoin ? carAheadOnRejoin.car_index : playerRow.car_index,
  };
}

/* -------------------------------------------------------------------------- */
/* 1. Speed, Gear, RPM & DRS                                                  */
/* -------------------------------------------------------------------------- */

function SpeedHudWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const car = live?.car;
  const units = config.units === 'mph' ? 'mph' : 'kph';
  const rawSpeed = car?.speed_kph ?? 0;
  const speed = units === 'mph' ? Math.round(rawSpeed * 0.621371) : Math.round(rawSpeed);
  const activeRevLights = Math.round(((car?.rev_lights_percent ?? 0) / 100) * 15);

  return (
    <div className="pw-card pw-speed-card">
      <div className="pw-rev-strip" aria-label={`Rev lights ${car?.rev_lights_percent ?? 0}%`}>
        {Array.from({ length: 15 }, (_, i) => {
          const lit = i < activeRevLights;
          const zone = i < 5 ? 'green' : i < 10 ? 'red' : 'purple';
          return <span key={i} className={`pw-rev-led ${zone} ${lit ? 'lit' : ''}`} />;
        })}
      </div>

      <div className="pw-speed-main">
        <div className="pw-speed-readout">
          <span className="pw-speed-num">{speed}</span>
          <span className="pw-speed-unit">{units === 'mph' ? 'MPH' : 'KM/H'}</span>
        </div>
        <div className="pw-gear-box">
          <span className="pw-micro-label">GEAR</span>
          <span className="pw-gear-val">{formatGear(car?.gear ?? 0)}</span>
        </div>
      </div>

      <div className="pw-speed-footer">
        <span className="pw-rpm-text">
          {(car?.engine_rpm ?? 0).toLocaleString()} <small>RPM</small>
        </span>
        <span
          className={`pw-pill ${
            car?.drs ? 'green' : car?.drs_allowed ? 'amber' : 'muted'
          }`}
        >
          {car?.active_aero_mode
            ? `AERO ${car.active_aero_mode.toUpperCase()}`
            : car?.drs
              ? 'DRS OPEN'
              : car?.drs_allowed
                ? 'DRS AVAIL'
                : 'DRS OFF'}
        </span>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 2. Pedals & Rolling Live Trace                                             */
/* -------------------------------------------------------------------------- */

function PedalsTraceWidget({
  live,
  trace,
  config,
}: {
  live: LiveSnapshot | null;
  trace: TraceSample[];
  config: Record<string, unknown>;
}) {
  const car = live?.car;
  const thrPct = Math.round((car?.throttle ?? 0) * 100);
  const brkPct = Math.round((car?.brake ?? 0) * 100);
  const steerPct = Math.max(-1, Math.min(1, car?.steer ?? 0));

  const showSpeed = config.showSpeed !== false;
  const showThrottle = config.showThrottle !== false;
  const showBrake = config.showBrake !== false;

  const svgW = 520;
  const svgH = 100;
  const buildPath = (getVal: (s: TraceSample) => number, maxVal: number) => {
    if (trace.length < 2) return '';
    return trace
      .map((s, idx) => {
        const x = (idx / (MAX_TRACE_SAMPLES - 1)) * svgW;
        const clamped = Math.max(0, Math.min(maxVal, getVal(s)));
        const y = svgH - 6 - (clamped / maxVal) * (svgH - 12);
        return `${idx === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  };

  return (
    <div className="pw-card pw-pedals-card">
      <div className="pw-card-head">
        <span className="pw-card-label">PEDALS &amp; LIVE TRACE</span>
        <div className="pw-legend-inline">
          {showSpeed && <span className="pw-dot-label blue">SPD</span>}
          {showThrottle && <span className="pw-dot-label green">THR</span>}
          {showBrake && <span className="pw-dot-label red">BRK</span>}
        </div>
      </div>

      <div className="pw-bars-stack">
        <div className="pw-bar-row">
          <span className="pw-bar-key">THR</span>
          <div className="pw-bar-track">
            <div className="pw-bar-fill green" style={{ width: `${thrPct}%` }} />
          </div>
          <span className="pw-bar-val">{thrPct}%</span>
        </div>
        <div className="pw-bar-row">
          <span className="pw-bar-key">BRK</span>
          <div className="pw-bar-track">
            <div className="pw-bar-fill red" style={{ width: `${brkPct}%` }} />
          </div>
          <span className="pw-bar-val">{brkPct}%</span>
        </div>
        <div className="pw-bar-row">
          <span className="pw-bar-key">STR</span>
          <div className="pw-steer-track">
            <div className="pw-steer-mid" />
            <div
              className="pw-steer-fill"
              style={{
                left: steerPct >= 0 ? '50%' : `${50 + steerPct * 50}%`,
                width: `${Math.abs(steerPct) * 50}%`,
              }}
            />
          </div>
          <span className="pw-bar-val">
            {steerPct > 0.01 ? '+' : ''}
            {Math.round(steerPct * 100)}%
          </span>
        </div>
      </div>

      <div className="pw-trace-area">
        {trace.length < 2 ? (
          <div className="pw-muted-empty">Waiting for telemetry samples…</div>
        ) : (
          <svg
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="pw-trace-svg"
            preserveAspectRatio="none"
            role="img"
            aria-label="Rolling speed, throttle, and brake trace"
          >
            <line x1="0" y1={svgH / 2} x2={svgW} y2={svgH / 2} stroke="rgba(255,255,255,0.06)" />
            {showThrottle && (
              <path
                d={buildPath((s) => s.throttle, 1)}
                fill="none"
                stroke="#00ff87"
                strokeWidth="1.6"
                opacity="0.7"
              />
            )}
            {showBrake && (
              <path
                d={buildPath((s) => s.brake, 1)}
                fill="none"
                stroke="#ff3b30"
                strokeWidth="1.6"
                opacity="0.8"
              />
            )}
            {showSpeed && (
              <path
                d={buildPath((s) => s.speed, 360)}
                fill="none"
                stroke="#00b0ff"
                strokeWidth="2.2"
              />
            )}
          </svg>
        )}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 3. Lap Clock, PB Delta & Colored Sectors                                   */
/* -------------------------------------------------------------------------- */

function LapSectorsWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const lap = live?.lap;
  const refMode = String(config.pbReference ?? 'session_best');
  const deltaMs =
    refMode === 'track_pb'
      ? lap?.delta_track_pb_ms
      : refMode === 'last_lap'
        ? lap?.delta_last_lap_ms
        : lap?.delta_session_best_ms;
  const deltaLabel =
    refMode === 'track_pb' ? 'vs Track PB' : refMode === 'last_lap' ? 'vs Last' : 'vs Best';

  const deltaCls =
    deltaMs === null || deltaMs === undefined
      ? 'muted'
      : deltaMs <= 0
        ? 'green'
        : 'red';

  return (
    <div className="pw-card pw-lap-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          LAP {lap?.current_lap_num ?? '—'}
          {live?.session?.total_laps ? ` / ${live.session.total_laps}` : ''}
        </span>
        <span className={`pw-pill ${lap?.is_valid === false ? 'red' : 'green'}`}>
          {lap?.is_valid === false ? 'INVALID' : 'VALID'}
        </span>
      </div>

      <div className="pw-lap-clock-row">
        <span className="pw-lap-clock">{formatMs(lap?.lap_time_ms)}</span>
        <span className={`pw-delta-badge ${deltaCls}`} title={deltaLabel}>
          {formatDeltaMs(deltaMs)}
          <small>{deltaLabel}</small>
        </span>
      </div>

      <div className="pw-sectors-grid">
        <div
          className={`pw-sector-box ${lap?.current_sector === 1 ? 'active' : ''} ${
            lap?.sector_1_status ?? ''
          }`}
        >
          <span>S1</span>
          <strong>{formatSector(lap?.sector_1_ms)}</strong>
        </div>
        <div
          className={`pw-sector-box ${lap?.current_sector === 2 ? 'active' : ''} ${
            lap?.sector_2_status ?? ''
          }`}
        >
          <span>S2</span>
          <strong>{formatSector(lap?.sector_2_ms)}</strong>
        </div>
        <div className={`pw-sector-box ${lap?.current_sector === 3 ? 'active' : ''}`}>
          <span>S3</span>
          <strong>{lap?.current_sector === 3 ? 'LIVE' : '—'}</strong>
        </div>
      </div>

      <div className="pw-card-foot">
        <span>
          Best: <strong>{formatLapTime(lap?.best_lap_ms)}</strong>
        </span>
        <span>
          Top: <strong>{Math.round(lap?.top_speed_kph ?? 0)} kph</strong>
        </span>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 4. 4-Corner Tyre Wear, Temps & PSI                                         */
/* -------------------------------------------------------------------------- */

function TyreCornersWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const tyres = live?.tyres;
  const wearTarget = Number(config.wearTarget ?? 70);
  const showTemps = config.showTemps !== false;
  const showPsi = Boolean(config.showPsi);
  const compound = tyres?.compound ?? '—';
  const compoundCls = getTyreBadgeClass(tyres?.compound);

  const corners = [
    { key: 'FL', wear: tyres?.wear.fl ?? 0, surf: tyres?.surface_temp_c.fl ?? 0, inner: tyres?.inner_temp_c?.fl ?? 0, psi: tyres?.pressure_psi?.fl ?? 0 },
    { key: 'FR', wear: tyres?.wear.fr ?? 0, surf: tyres?.surface_temp_c.fr ?? 0, inner: tyres?.inner_temp_c?.fr ?? 0, psi: tyres?.pressure_psi?.fr ?? 0 },
    { key: 'RL', wear: tyres?.wear.rl ?? 0, surf: tyres?.surface_temp_c.rl ?? 0, inner: tyres?.inner_temp_c?.rl ?? 0, psi: tyres?.pressure_psi?.rl ?? 0 },
    { key: 'RR', wear: tyres?.wear.rr ?? 0, surf: tyres?.surface_temp_c.rr ?? 0, inner: tyres?.inner_temp_c?.rr ?? 0, psi: tyres?.pressure_psi?.rr ?? 0 },
  ];

  const peak = Math.max(...corners.map((c) => c.wear));

  return (
    <div className="pw-card pw-tyres-card">
      <div className="pw-card-head">
        <span className="pw-card-label">TYRES</span>
        <span className={`tyre-badge ${compoundCls} pw-tyre-chip`}>
          {compound}
          {tyres?.age_laps ? ` · ${tyres.age_laps}L` : ''}
        </span>
      </div>

      <div className="pw-tyre-grid">
        {corners.map((c) => {
          const sev = c.wear >= wearTarget ? 'crit' : c.wear >= wearTarget * 0.72 ? 'warn' : 'ok';
          const isLimiting = peak > 0 && c.wear === peak;
          return (
            <div key={c.key} className={`pw-tyre-cell ${sev} ${isLimiting ? 'limiting' : ''}`}>
              <div className="pw-tyre-cell-top">
                <span className="pw-tyre-corner">{c.key}</span>
                <strong className="pw-tyre-wear">{c.wear.toFixed(1)}%</strong>
              </div>
              <div className="pw-tyre-bar">
                <div
                  className={`pw-tyre-bar-fill ${sev}`}
                  style={{ width: `${Math.min(100, Math.max(0, c.wear))}%` }}
                />
                <span className="pw-tyre-target-tick" style={{ left: `${wearTarget}%` }} />
              </div>
              {(showTemps || showPsi) && (
                <div className="pw-tyre-sub">
                  {showTemps && c.surf > 0 && (
                    <span>
                      {c.surf}°{c.inner > 0 ? `/${c.inner}°` : 'C'}
                    </span>
                  )}
                  {showPsi && c.psi > 0 && <span>{c.psi.toFixed(1)} psi</span>}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 5. Live Timing Tower                                                       */
/* -------------------------------------------------------------------------- */

function TimingTowerWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const [scopeOverride, setScopeOverride] = useState<'around' | 'top10' | 'all' | null>(null);
  const [gapOverride, setGapOverride] = useState<'interval' | 'leader' | null>(null);

  const scope = (scopeOverride ?? (config.scope as 'around' | 'top10' | 'all')) || 'around';
  const gapMode = (gapOverride ?? (config.gapMode as 'interval' | 'leader')) || 'interval';
  const showPitMarker = config.showPitMarker !== false;

  const race = live?.race ?? null;
  const standings = useMemo(() => race?.standings ?? [], [race]);
  const pitStatus = live?.lap?.pit_status ?? 0;
  const defaultPitLoss = race?.default_pit_loss_s ?? 21.5;

  const projection = useMemo(
    () => (showPitMarker ? computePitExitProjection(race, pitStatus, defaultPitLoss) : null),
    [race, pitStatus, defaultPitLoss, showPitMarker],
  );

  const visibleRows = useMemo(() => {
    if (!standings.length) return [] as Array<{ type: 'car'; row: LiveStandingRow } | { type: 'divider'; label: string }>;
    if (scope === 'all') return standings.map((row) => ({ type: 'car' as const, row }));
    if (scope === 'top10') return standings.slice(0, 10).map((row) => ({ type: 'car' as const, row }));

    const pIdx = standings.findIndex((s) => s.is_player);
    if (pIdx < 0) return standings.slice(0, 10).map((row) => ({ type: 'car' as const, row }));

    const keep = new Set<number>([0]);
    for (let i = Math.max(0, pIdx - 3); i <= Math.min(standings.length - 1, pIdx + 3); i++) {
      keep.add(i);
    }
    if (projection?.carAheadOnRejoin) {
      const idx = standings.findIndex((s) => s.car_index === projection.carAheadOnRejoin?.car_index);
      if (idx >= 0) keep.add(idx);
    }
    const sorted = Array.from(keep).sort((a, b) => a - b);
    const out: Array<{ type: 'car'; row: LiveStandingRow } | { type: 'divider'; label: string }> = [];
    for (let i = 0; i < sorted.length; i++) {
      const idx = sorted[i];
      if (i > 0 && idx > sorted[i - 1] + 1) {
        out.push({ type: 'divider', label: `••• ${idx - sorted[i - 1] - 1} •••` });
      }
      out.push({ type: 'car', row: standings[idx] });
    }
    return out;
  }, [standings, scope, projection]);

  return (
    <div className="pw-card pw-tower-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          TIMING TOWER {standings.length > 0 ? `(${race?.active_cars ?? standings.length})` : ''}
        </span>
        <div className="pw-mini-toggles">
          <button
            type="button"
            className={`pw-mini-btn ${scope === 'around' ? 'active' : ''}`}
            onClick={() => setScopeOverride(scope === 'around' ? 'all' : 'around')}
            title="Toggle Around You / Full Grid"
          >
            {scope === 'all' ? 'ALL' : scope === 'top10' ? 'P10' : 'YOU'}
          </button>
          <button
            type="button"
            className={`pw-mini-btn ${gapMode === 'interval' ? 'active' : ''}`}
            onClick={() => setGapOverride(gapMode === 'interval' ? 'leader' : 'interval')}
            title="Toggle Interval / Leader gap"
          >
            {gapMode === 'interval' ? 'INT' : 'LDR'}
          </button>
        </div>
      </div>

      {standings.length === 0 ? (
        <div className="pw-muted-empty">Waiting for live grid standings…</div>
      ) : (
        <div className="pw-tower-scroll">
          <table className="pw-tower-table">
            <thead>
              <tr>
                <th>P</th>
                <th>Driver</th>
                <th>{gapMode === 'interval' ? 'Int' : 'Ldr'}</th>
                <th>Tyre</th>
                <th className="pw-col-lastlap">Last</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((item, idx) => {
                if (item.type === 'divider') {
                  return (
                    <tr key={`d-${idx}`} className="pw-tower-div">
                      <td colSpan={5}>{item.label}</td>
                    </tr>
                  );
                }
                const row = item.row;
                const c = compoundShort(row.compound);
                const gapMs = gapMode === 'interval' ? row.gap_ahead_ms : row.gap_leader_ms;
                const gapTxt = row.is_retired
                  ? 'OUT'
                  : row.position === 1
                    ? 'LDR'
                    : gapMs > 0
                      ? formatGapSeconds(gapMs, '+')
                      : '—';
                return (
                  <Fragment key={row.car_index}>
                    <tr className={`${row.is_player ? 'is-player' : ''} ${row.is_retired ? 'is-out' : ''}`}>
                      <td className="pw-t-pos">{row.position}</td>
                      <td className="pw-t-driver">
                        <span className="pw-t-bar" style={{ backgroundColor: row.team_color || '#94a3b8' }} />
                        <span className="pw-t-name">{row.driver_name}</span>
                        {row.pit_status > 0 && <span className="pw-t-tag pit">PIT</span>}
                        {row.penalties_s > 0 && <span className="pw-t-tag pen">+{row.penalties_s}s</span>}
                      </td>
                      <td
                        className={`pw-t-gap ${
                          row.position > 1 && gapMode === 'interval' && gapMs > 0 && gapMs <= 1000 ? 'tight' : ''
                        }`}
                      >
                        {gapTxt}
                      </td>
                      <td className="pw-t-tyre">
                        <span className={`pw-tyre-dot ${c.cls}`}>{c.letter}</span>
                        <span className="pw-t-age">{row.age_laps ?? ''}</span>
                      </td>
                      <td className="pw-t-lap pw-col-lastlap">
                        {row.last_lap_time_ms > 0 ? formatLapTime(row.last_lap_time_ms) : '—'}
                      </td>
                    </tr>
                    {projection && projection.insertAfterCarIndex === row.car_index && (
                      <tr className={`pw-pit-marker ${projection.trafficStatus}`}>
                        <td colSpan={5}>
                          ▼ PIT EXIT · <strong>Est. P{projection.projectedPosition}</strong> (
                          {projection.trafficStatus === 'clear'
                            ? 'CLEAR AIR'
                            : projection.trafficStatus === 'traffic'
                              ? 'TRAFFIC'
                              : 'TIGHT'}
                          )
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 6. Pit-Exit Rejoin Estimator                                               */
/* -------------------------------------------------------------------------- */

function PitExitWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const [nudgeLoss, setNudgeLoss] = useState<number | null>(null);
  const race = live?.race ?? null;
  const pitStatus = live?.lap?.pit_status ?? 0;
  const currentLap = live?.lap?.current_lap_num ?? null;
  const defaultLoss = race?.default_pit_loss_s ?? 21.5;
  const configLoss = typeof config.pitLossOverride === 'number' ? config.pitLossOverride : null;
  const activeBaseLoss = nudgeLoss ?? configLoss ?? defaultLoss;

  const projection = useMemo(
    () => computePitExitProjection(race, pitStatus, activeBaseLoss),
    [race, pitStatus, activeBaseLoss],
  );

  const inPitWindow =
    race &&
    currentLap !== null &&
    race.pit_window_ideal_lap > 0 &&
    currentLap >= race.pit_window_ideal_lap &&
    (race.pit_window_latest_lap === 0 || currentLap <= race.pit_window_latest_lap);

  return (
    <div className="pw-card pw-pitexit-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          PIT REJOIN {inPitWindow ? '· WINDOW OPEN' : ''}
        </span>
        <div className="pw-mini-toggles">
          <button
            type="button"
            className="pw-mini-btn"
            onClick={() => setNudgeLoss(Math.max(10, Math.round((activeBaseLoss - 1) * 2) / 2))}
            aria-label="Decrease pit loss"
          >
            −
          </button>
          <span className="pw-loss-readout">{activeBaseLoss.toFixed(1)}s</span>
          <button
            type="button"
            className="pw-mini-btn"
            onClick={() => setNudgeLoss(Math.min(40, Math.round((activeBaseLoss + 1) * 2) / 2))}
            aria-label="Increase pit loss"
          >
            +
          </button>
          {nudgeLoss !== null && (
            <button type="button" className="pw-mini-btn" onClick={() => setNudgeLoss(null)}>
              Auto
            </button>
          )}
        </div>
      </div>

      {pitStatus > 0 ? (
        <div className="pw-pitexit-main">
          <strong className="pw-big-stat amber">IN PIT LANE</strong>
          <span className="pw-sub-line">Limit {race?.pit_speed_limit_kph ?? 80} kph</span>
        </div>
      ) : projection ? (
        <div className="pw-pitexit-main">
          <div className="pw-pitexit-hero">
            <strong className="pw-big-stat">
              P{projection.projectedPosition}
              <small>{projection.positionsDelta === 0 ? ' HOLD' : ` −${projection.positionsDelta}`}</small>
            </strong>
            <span
              className={`pw-pill ${
                projection.trafficStatus === 'clear'
                  ? 'green'
                  : projection.trafficStatus === 'traffic'
                    ? 'red'
                    : 'amber'
              }`}
            >
              {projection.trafficStatus === 'clear'
                ? 'CLEAR AIR'
                : projection.trafficStatus === 'traffic'
                  ? 'TRAFFIC'
                  : 'TIGHT'}
            </span>
          </div>
          <span className="pw-sub-line">
            {projection.carAheadOnRejoin
              ? `Behind P${projection.carAheadOnRejoin.position} ${projection.carAheadOnRejoin.driver_name} (+${formatShortGap(projection.gapToAheadMs)})`
              : 'Rejoins in clean lead'}
            {projection.scDiscountPct > 0 ? ` · SC −${projection.scDiscountPct}%` : ''}
          </span>
        </div>
      ) : (
        <div className="pw-muted-empty">
          {race?.pit_window_ideal_lap
            ? `Ideal window L${race.pit_window_ideal_lap}–L${race.pit_window_latest_lap} · Loss ${activeBaseLoss.toFixed(1)}s`
            : 'Needs live race gaps to project pit exit'}
        </div>
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 7. Car Setup & UDP Diagnostics                                             */
/* -------------------------------------------------------------------------- */

function CarSetupWidget({ live }: { live: LiveSnapshot | null }) {
  const s = live?.setup;
  return (
    <div className="pw-card pw-setup-card">
      <div className="pw-card-head">
        <span className="pw-card-label">ACTIVE CAR SETUP</span>
        {live?.car?.front_brake_bias && (
          <span className="pw-pill blue">Live Bias {live.car.front_brake_bias}%</span>
        )}
      </div>
      {!s ? (
        <div className="pw-muted-empty">Waiting for Packet #5 (Car Setups)…</div>
      ) : (
        <div className="pw-setup-metrics">
          <div>
            <span>Wings</span>
            <strong>{s.front_wing} / {s.rear_wing}</strong>
          </div>
          <div>
            <span>Diff On/Off</span>
            <strong>{s.on_throttle_diff}% / {s.off_throttle_diff}%</strong>
          </div>
          <div>
            <span>Brakes</span>
            <strong>{s.brake_pressure}% ({s.front_brake_bias}%)</strong>
          </div>
          <div>
            <span>PSI (FL/FR/RL/RR)</span>
            <strong>
              {s.front_left_tyre_pressure}/{s.front_right_tyre_pressure}/{s.rear_left_tyre_pressure}/{s.rear_right_tyre_pressure}
            </strong>
          </div>
        </div>
      )}
    </div>
  );
}

function UdpDiagnosticsWidget({ live, config }: { live: LiveSnapshot | null; config: Record<string, unknown> }) {
  const [showAllLocal, setShowAllLocal] = useState<boolean | null>(null);
  const showAll = showAllLocal ?? Boolean(config.showAllPackets);
  const ing = live?.ingestion;
  const visible = (ing?.packets_by_type ?? []).filter(
    (p) => showAll || p.handled || p.received > 0 || p.id === 5 || p.id === 11,
  );

  return (
    <div className="pw-card pw-udp-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          UDP INGESTION · :{ing?.udp_port ?? 20777}
          {ing?.packet_format ? ` · F1 ${ing.packet_format}` : ''}
        </span>
        <button
          type="button"
          className="pw-mini-btn"
          onClick={() => setShowAllLocal(!showAll)}
        >
          {showAll ? 'Key Packets' : 'All 16'}
        </button>
      </div>

      <div className="pw-udp-stats">
        <span>Rate <strong>{ing?.packets_per_sec ?? 0}/s</strong></span>
        <span>Total <strong>{(ing?.packets_total ?? 0).toLocaleString()}</strong></span>
        <span className={(ing?.parse_errors ?? 0) > 0 ? 'err' : ''}>
          Parse Err <strong>{ing?.parse_errors ?? 0}</strong>
        </span>
        <span className={(ing?.db_errors ?? 0) > 0 ? 'err' : ''}>
          DB Err <strong>{ing?.db_errors ?? 0}</strong>
        </span>
      </div>

      <div className="pw-udp-chips">
        {visible.map((pkt) => (
          <div
            key={pkt.id}
            className={`pw-pkt-chip ${pkt.active ? 'active' : ''}`}
            title={`#${pkt.id} ${pkt.name}: ${pkt.received} recv / ${pkt.parsed} parsed`}
          >
            <span className={`pw-pkt-dot ${pkt.active ? 'live' : ''}`} />
            <span>#{pkt.id} {pkt.name}</span>
            <strong>{pkt.received}</strong>
          </div>
        ))}
      </div>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Dispatcher                                                                 */
/* -------------------------------------------------------------------------- */

export function PitWallWidgetRenderer({
  widget,
  live,
  trace,
}: {
  widget: PitWallWidgetPlacement;
  live: LiveSnapshot | null;
  trace: TraceSample[];
}) {
  const cfg = widget.config ?? {};
  switch (widget.type) {
    case 'speed-hud':
      return <SpeedHudWidget live={live} config={cfg} />;
    case 'pedals-trace':
      return <PedalsTraceWidget live={live} trace={trace} config={cfg} />;
    case 'lap-sectors':
      return <LapSectorsWidget live={live} config={cfg} />;
    case 'tyre-corners':
      return <TyreCornersWidget live={live} config={cfg} />;
    case 'timing-tower':
      return <TimingTowerWidget live={live} config={cfg} />;
    case 'pit-exit':
      return <PitExitWidget live={live} config={cfg} />;
    case 'stint-strategy':
      return (
        <div className="pw-stints-wrap">
          <LivePersonalStints live={live} />
        </div>
      );
    case 'lap-time-wear':
      return <LapTimeVsWearWidget live={live} config={cfg} />;
    case 'track-map':
      return <TrackMapWidget live={live} config={cfg} />;
    case 'weather-forecast':
      return <WeatherForecastWidget live={live} config={cfg} />;
    case 'battle-pace':
      return <BattlePaceWidget live={live} config={cfg} />;
    case 'fuel-ers':
      return <FuelErsWidget live={live} config={cfg} />;
    case 'strategy-advisor':
      return <StrategyAdvisorWidget live={live} config={cfg} />;
    case 'car-setup':
      return <CarSetupWidget live={live} />;
    case 'udp-diagnostics':
      return <UdpDiagnosticsWidget live={live} config={cfg} />;
    default:
      return <div className="pw-card pw-muted-empty">Unknown widget: {widget.type}</div>;
  }
}
