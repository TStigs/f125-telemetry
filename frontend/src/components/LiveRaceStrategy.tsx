import { Fragment, useMemo, useState } from 'react';
import type { LiveRaceState, LiveSnapshot, LiveStandingRow } from '../hooks/useLiveTelemetry';
import { formatLapTime } from '../types';
import './LiveRaceStrategy.css';

interface PitExitProjection {
  projectedPosition: number;
  positionsDelta: number; // positive = positions lost, 0 = hold
  effectivePitLossSec: number;
  scDiscountPct: number;
  penaltyAddedSec: number;
  projectedGapLeaderMs: number;
  carAheadOnRejoin: LiveStandingRow | null;
  gapToAheadMs: number | null;
  carBehindOnRejoin: LiveStandingRow | null;
  gapToBehindMs: number | null;
  trafficStatus: 'clear' | 'traffic' | 'tight';
  insertAfterCarIndex: number | null; // null => insert before first car (rejoin P1)
}

function formatGapSeconds(ms: number | null | undefined, sign: '+' | '-' | '' = '+'): string {
  if (ms === null || ms === undefined) return '—';
  const sec = Math.abs(ms) / 1000;
  const formatted = sec >= 60
    ? `${Math.floor(sec / 60)}:${(sec % 60).toFixed(1).padStart(4, '0')}`
    : `${sec.toFixed(sec < 10 ? 3 : 2)}s`;
  return `${sign}${formatted}`;
}

function formatShortGap(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sec = Math.abs(ms) / 1000;
  return `${sec.toFixed(1)}s`;
}

function compoundShort(compound: string | null | undefined): { letter: string; cls: string } {
  const c = (compound || '').toLowerCase();
  if (c.includes('soft') || c === 'c5' || c === 'c4') return { letter: 'S', cls: 'soft' };
  if (c.includes('med')) return { letter: 'M', cls: 'medium' };
  if (c.includes('hard')) return { letter: 'H', cls: 'hard' };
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

  // Require valid live race gaps (not practice/quali or pre-start lights-out zeroes)
  if (playerRow.position > 1 && playerRow.gap_leader_ms <= 0) return null;

  const competitors = race.standings.filter(
    (s) => !s.is_player && !s.is_retired && (s.position === 1 || s.gap_leader_ms > 0),
  );
  if (!competitors.some((c) => c.gap_leader_ms > 0)) return null;

  // Under Safety Car / VSC the field laps much slower while pit lane stays constant speed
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
  if (gapToAheadMs !== null && gapToAheadMs < 2000) {
    trafficStatus = 'traffic';
  } else if (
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
    projectedGapLeaderMs,
    carAheadOnRejoin,
    gapToAheadMs,
    carBehindOnRejoin,
    gapToBehindMs,
    trafficStatus,
    insertAfterCarIndex: carAheadOnRejoin ? carAheadOnRejoin.car_index : playerRow.car_index,
  };
}

interface LiveSafetyCarBannerProps {
  live: LiveSnapshot | null;
}

export function LiveSafetyCarBanner({ live }: LiveSafetyCarBannerProps) {
  const race = live?.race;
  const isFullFeed =
    live?.source === 'ps5' || (live?.source === 'replay' && live?.replay?.mode === 'capture');
  if (!isFullFeed || !race) return null;

  const scStatus = race.safety_car_status;
  const yellowZones = race.yellow_flag_zones || 0;
  if (scStatus === 0 && yellowZones === 0) return null;

  const pitStatus = live?.lap?.pit_status ?? 0;
  const basePitLoss = race.default_pit_loss_s || 21.5;
  const projection = computePitExitProjection(race, pitStatus, basePitLoss);

  // Slim local yellow flag notice when racing under green
  if (scStatus === 0 && yellowZones > 0) {
    return (
      <div className="sc-banner yellow-local" role="status" aria-live="polite">
        <div className="sc-banner-left">
          <span className="sc-badge yellow">YELLOW FLAG</span>
          <span className="sc-banner-detail">
            {yellowZones} active marshal {yellowZones === 1 ? 'sector' : 'sectors'}
          </span>
        </div>
        {race.rain_percentage > 0 && (
          <span className="sc-meta-pill">Rain {Math.round(race.rain_percentage)}%</span>
        )}
      </div>
    );
  }

  const isFullSc = scStatus === 1;
  const isVsc = scStatus === 2;
  const isFormation = scStatus === 3;
  const deltaS = race.safety_car_delta_s ?? 0;
  const deltaSafe = deltaS >= 0;

  return (
    <div
      className={`sc-banner ${isFullSc ? 'full-sc' : isVsc ? 'vsc' : 'formation'}`}
      role="alert"
      aria-live="assertive"
    >
      <div className="sc-banner-left">
        <span className={`sc-badge ${isFormation ? 'formation' : 'amber'}`}>
          {isFullSc ? 'SAFETY CAR' : isVsc ? 'VIRTUAL SAFETY CAR' : 'FORMATION LAP'}
        </span>

        {(isFullSc || isVsc) && (
          <div className={`sc-delta-box ${deltaSafe ? 'safe' : 'danger'}`}>
            <span className="sc-delta-label">DELTA</span>
            <span className="sc-delta-value">
              {deltaS >= 0 ? `+${deltaS.toFixed(2)}s` : `${deltaS.toFixed(2)}s`}
            </span>
            {!deltaSafe && <span className="sc-delta-warn">SLOW DOWN</span>}
          </div>
        )}

        {isFormation && (
          <span className="sc-banner-detail">
            Track {live?.session?.track_temp_c ?? '—'}°C · Air {live?.session?.air_temp_c ?? '—'}°C
            {race.rain_percentage > 0 ? ` · Rain ${Math.round(race.rain_percentage)}%` : ''}
          </span>
        )}
      </div>

      {(isFullSc || isVsc) && (
        <div className="sc-banner-right">
          <span className="sc-cheap-pit-pill">
            CHEAP PIT WINDOW (−{isFullSc ? '42' : '35'}% LOSS)
          </span>
          {projection && (
            <span className="sc-rejoin-pill">
              Box now → Est. <strong>P{projection.projectedPosition}</strong> (
              {projection.effectivePitLossSec.toFixed(1)}s)
            </span>
          )}
        </div>
      )}
    </div>
  );
}

interface LiveRaceStrategyProps {
  live: LiveSnapshot | null;
}

export function LiveRaceStrategy({ live }: LiveRaceStrategyProps) {
  const [customPitLoss, setCustomPitLoss] = useState<number | null>(null);
  const [towerScope, setTowerScope] = useState<'around' | 'all'>('around');
  const [gapMode, setGapMode] = useState<'interval' | 'leader'>('interval');

  const race = live?.race ?? null;
  const isPs5Live = live?.source === 'ps5';
  const pitStatus = live?.lap?.pit_status ?? 0;
  const numPitStops = live?.lap?.num_pit_stops ?? 0;
  const currentLap = live?.lap?.current_lap_num ?? null;
  const totalLaps = live?.session?.total_laps ?? null;

  const defaultPitLoss = race?.default_pit_loss_s ?? 21.5;
  const activeBasePitLoss = customPitLoss ?? defaultPitLoss;

  const projection = useMemo(
    () => computePitExitProjection(race, pitStatus, activeBasePitLoss),
    [race, pitStatus, activeBasePitLoss],
  );

  const standings = useMemo(() => race?.standings ?? [], [race?.standings]);
  const hasStandings = isPs5Live && standings.length > 0;
  const playerRow = useMemo(
    () => standings.find((s) => s.is_player) ?? null,
    [standings],
  );

  const isRaceSession = useMemo(() => {
    const st = (live?.session?.session_type || '').toLowerCase();
    if (st.includes('race') || st.includes('sprint')) return true;
    return standings.some((s) => s.gap_leader_ms > 0);
  }, [live?.session?.session_type, standings]);

  const scStatus = race?.safety_car_status ?? 0;
  const flagPillClass =
    scStatus === 1 || scStatus === 2
      ? 'sc'
      : scStatus === 3
        ? 'formation'
        : (race?.yellow_flag_zones ?? 0) > 0
          ? 'yellow'
          : isPs5Live
            ? 'green'
            : 'idle';
  const flagPillText = !isPs5Live
    ? 'STANDBY'
    : scStatus > 0
      ? (race?.safety_car_label || 'SAFETY CAR').toUpperCase()
      : (race?.yellow_flag_zones ?? 0) > 0
        ? `YELLOW (${race?.yellow_flag_zones})`
        : 'GREEN FLAG';

  // Compute visible timing tower rows (plus optional rejoin-zone context if outside ±4)
  const visibleTowerRows = useMemo(() => {
    if (!hasStandings) return [] as Array<{ type: 'car'; row: LiveStandingRow } | { type: 'divider'; label: string }>;
    if (towerScope === 'all' || !playerRow) {
      return standings.map((row) => ({ type: 'car' as const, row }));
    }

    const pIdx = standings.findIndex((s) => s.is_player);
    const includeIndices = new Set<number>();
    // Always show race leader
    includeIndices.add(0);
    // Show ±4 around player
    for (let i = Math.max(0, pIdx - 4); i <= Math.min(standings.length - 1, pIdx + 4); i++) {
      includeIndices.add(i);
    }
    // Also include the rejoin bracket cars so the inline pit-exit marker is always visible
    if (projection) {
      if (projection.carAheadOnRejoin) {
        const aIdx = standings.findIndex((s) => s.car_index === projection.carAheadOnRejoin?.car_index);
        if (aIdx >= 0) includeIndices.add(aIdx);
      }
      if (projection.carBehindOnRejoin) {
        const bIdx = standings.findIndex((s) => s.car_index === projection.carBehindOnRejoin?.car_index);
        if (bIdx >= 0) includeIndices.add(bIdx);
      }
    }

    const sortedIndices = Array.from(includeIndices).sort((a, b) => a - b);
    const result: Array<{ type: 'car'; row: LiveStandingRow } | { type: 'divider'; label: string }> = [];
    for (let i = 0; i < sortedIndices.length; i++) {
      const idx = sortedIndices[i];
      if (i > 0 && idx > sortedIndices[i - 1] + 1) {
        const skipped = idx - sortedIndices[i - 1] - 1;
        result.push({ type: 'divider', label: `••• ${skipped} ${skipped === 1 ? 'car' : 'cars'} •••` });
      }
      result.push({ type: 'car', row: standings[idx] });
    }
    return result;
  }, [hasStandings, towerScope, playerRow, standings, projection]);

  const nudgePitLoss = (delta: number) => {
    setCustomPitLoss((prev) => {
      const base = prev ?? defaultPitLoss;
      return Math.max(10, Math.min(40, Math.round((base + delta) * 2) / 2));
    });
  };

  const pitWindowLabel =
    race && race.pit_window_ideal_lap > 0
      ? race.pit_window_latest_lap > race.pit_window_ideal_lap
        ? `Window L${race.pit_window_ideal_lap}–L${race.pit_window_latest_lap}`
        : `Ideal L${race.pit_window_ideal_lap}`
      : null;

  const inPitWindowNow =
    race &&
    currentLap !== null &&
    race.pit_window_ideal_lap > 0 &&
    currentLap >= race.pit_window_ideal_lap &&
    (race.pit_window_latest_lap === 0 || currentLap <= race.pit_window_latest_lap);

  const renderPitExitMarkerRow = () => {
    if (!projection) return null;
    const rejoinSummary =
      projection.carAheadOnRejoin && projection.carBehindOnRejoin
        ? `+${formatShortGap(projection.gapToAheadMs)} behind ${projection.carAheadOnRejoin.driver_name} · +${formatShortGap(projection.gapToBehindMs)} ahead ${projection.carBehindOnRejoin.driver_name}`
        : projection.carAheadOnRejoin
          ? `+${formatShortGap(projection.gapToAheadMs)} behind ${projection.carAheadOnRejoin.driver_name}`
          : projection.carBehindOnRejoin
            ? `+${formatShortGap(projection.gapToBehindMs)} ahead ${projection.carBehindOnRejoin.driver_name}`
            : 'Clear track';

    return (
      <tr key="pit-exit-marker" className={`pit-exit-marker-row ${projection.trafficStatus}`}>
        <td colSpan={6}>
          <div className="pit-exit-marker-inner">
            <span className="pit-exit-marker-tag">▼ PIT EXIT</span>
            <strong className="pit-exit-marker-pos">
              Est. P{projection.projectedPosition}{' '}
              {projection.positionsDelta === 0 ? '(HOLD)' : `(−${projection.positionsDelta})`}
            </strong>
            <span className="pit-exit-marker-detail">{rejoinSummary}</span>
            <span className={`rejoin-traffic-pill ${projection.trafficStatus}`}>
              {projection.trafficStatus === 'clear'
                ? 'CLEAR AIR'
                : projection.trafficStatus === 'traffic'
                  ? 'TRAFFIC'
                  : 'TIGHT'}
            </span>
          </div>
        </td>
      </tr>
    );
  };

  return (
    <section className="race-strategy-panel" aria-label="Live Race Gaps and Pit Exit Strategy">
      <div className="race-strategy-header">
        <div className="pitwall-title-group">
          <h2>Race Gaps &amp; Pit-Exit Delta</h2>
          <span className={`track-flag-pill ${flagPillClass}`}>{flagPillText}</span>
          {isPs5Live && race && race.rain_percentage > 0 && (
            <span className="rain-pill">Rain {Math.round(race.rain_percentage)}%</span>
          )}
          {isPs5Live && currentLap !== null && totalLaps !== null && totalLaps > 0 && (
            <span className="pitwall-session-meta">
              Lap {currentLap} / {totalLaps}
            </span>
          )}
        </div>

        <div className="pitwall-controls">
          <div className="pit-loss-control" role="group" aria-label="Estimated Pit Loss">
            <span className="wear-target-label">Pit Loss</span>
            <button
              type="button"
              className={`wear-target-btn ${customPitLoss === null ? 'active' : ''}`}
              onClick={() => setCustomPitLoss(null)}
              aria-pressed={customPitLoss === null}
              title={`Reset to track default (${defaultPitLoss.toFixed(1)}s)`}
            >
              Auto
            </button>
            <button
              type="button"
              className="pit-loss-step-btn"
              onClick={() => nudgePitLoss(-1)}
              aria-label="Decrease pit loss by 1 second"
            >
              −
            </button>
            <span className="pit-loss-value">{activeBasePitLoss.toFixed(1)}s</span>
            <button
              type="button"
              className="pit-loss-step-btn"
              onClick={() => nudgePitLoss(1)}
              aria-label="Increase pit loss by 1 second"
            >
              +
            </button>
          </div>
        </div>
      </div>

      {!hasStandings ? (
        <div className="pitwall-empty">
          {live?.source === 'replay'
            ? 'Live race gaps, Safety Car delta, and pit-exit rejoin estimation activate automatically during a live PS5 session.'
            : 'Waiting for live PS5 grid data — race gaps, Safety Car alerts, and pit-exit rejoin predictions appear here automatically on track.'}
        </div>
      ) : (
        <>
          {/* 4 High-Signal Race Strategy KPI Cards */}
          <div className="pitwall-kpi-grid">
            {/* 1. Position & Leader Gap */}
            <div className="pitwall-kpi-card">
              <span className="kpi-label">Position</span>
              <div className="race-kpi-row">
                <span className="kpi-big-val">
                  P{race?.player_position ?? '—'}
                  <small> / {race?.grid_size ?? standings.length}</small>
                </span>
                {(race?.player_penalties_s ?? 0) > 0 && (
                  <span className="race-pill penalty">+{race?.player_penalties_s}s PEN</span>
                )}
              </div>
              <span className="kpi-footnote">
                {race?.player_position === 1
                  ? 'Race Leader'
                  : race?.gap_leader_ms && race.gap_leader_ms > 0
                    ? `${formatGapSeconds(race.gap_leader_ms, '+')} to P1`
                    : live?.session?.session_type || 'On Track'}
                {' · '}
                {numPitStops} {numPitStops === 1 ? 'stop' : 'stops'}
              </span>
            </div>

            {/* 2. Car Ahead */}
            <div
              className={`pitwall-kpi-card ${
                isRaceSession &&
                race?.gap_ahead_ms !== null &&
                race?.gap_ahead_ms !== undefined &&
                race.gap_ahead_ms > 0 &&
                race.gap_ahead_ms <= 1000
                  ? 'drs-range'
                  : ''
              }`}
            >
              <span className="kpi-label">Gap Ahead</span>
              <div className="race-kpi-row">
                <span className="kpi-big-val">
                  {race?.player_position === 1
                    ? 'LEADER'
                    : race?.gap_ahead_ms !== null && race?.gap_ahead_ms !== undefined && race.gap_ahead_ms > 0
                      ? formatGapSeconds(race.gap_ahead_ms, '-')
                      : '—'}
                </span>
                {isRaceSession &&
                  race?.gap_ahead_ms !== null &&
                  race?.gap_ahead_ms !== undefined &&
                  race.gap_ahead_ms > 0 &&
                  race.gap_ahead_ms <= 1000 && <span className="race-pill drs">OVERTAKE</span>}
              </div>
              <span className="kpi-footnote neighbor-footnote">
                {race?.car_ahead ? (
                  <>
                    <span
                      className="team-dot"
                      style={{ backgroundColor: race.car_ahead.team_color || '#94a3b8' }}
                    />
                    P{race.car_ahead.position} {race.car_ahead.driver_name}
                    {race.car_ahead.compound && (
                      <span className={`tyre-mini-badge ${compoundShort(race.car_ahead.compound).cls}`}>
                        {compoundShort(race.car_ahead.compound).letter}
                        {race.car_ahead.age_laps !== null ? race.car_ahead.age_laps : ''}
                      </span>
                    )}
                    {race.car_ahead.pit_status > 0 && <span className="lap-pit-tag">PIT</span>}
                  </>
                ) : (
                  'Clear road ahead'
                )}
              </span>
            </div>

            {/* 3. Car Behind */}
            <div
              className={`pitwall-kpi-card ${
                isRaceSession &&
                race?.gap_behind_ms !== null &&
                race?.gap_behind_ms !== undefined &&
                race.gap_behind_ms > 0 &&
                race.gap_behind_ms <= 1000
                  ? 'warn'
                  : ''
              }`}
            >
              <span className="kpi-label">Gap Behind</span>
              <div className="race-kpi-row">
                <span className="kpi-big-val">
                  {race?.gap_behind_ms !== null && race?.gap_behind_ms !== undefined && race.gap_behind_ms > 0
                    ? formatGapSeconds(race.gap_behind_ms, '+')
                    : '—'}
                </span>
                {isRaceSession &&
                  race?.gap_behind_ms !== null &&
                  race?.gap_behind_ms !== undefined &&
                  race.gap_behind_ms > 0 &&
                  race.gap_behind_ms <= 1000 && <span className="race-pill pressure">PRESSURE</span>}
              </div>
              <span className="kpi-footnote neighbor-footnote">
                {race?.car_behind ? (
                  <>
                    <span
                      className="team-dot"
                      style={{ backgroundColor: race.car_behind.team_color || '#94a3b8' }}
                    />
                    P{race.car_behind.position} {race.car_behind.driver_name}
                    {race.car_behind.compound && (
                      <span className={`tyre-mini-badge ${compoundShort(race.car_behind.compound).cls}`}>
                        {compoundShort(race.car_behind.compound).letter}
                        {race.car_behind.age_laps !== null ? race.car_behind.age_laps : ''}
                      </span>
                    )}
                    {race.car_behind.pit_status > 0 && <span className="lap-pit-tag">PIT</span>}
                  </>
                ) : (
                  'No active car behind'
                )}
              </span>
            </div>

            {/* 4. Pit-Exit Rejoin Estimator */}
            <div
              className={`pitwall-kpi-card ${
                pitStatus > 0
                  ? 'warn'
                  : projection?.trafficStatus === 'traffic'
                    ? 'warn'
                    : projection?.trafficStatus === 'clear'
                      ? 'clear-rejoin'
                      : ''
              }`}
            >
              <div className="kpi-label-row">
                <span className="kpi-label">Est. Pit Rejoin</span>
                {inPitWindowNow && <span className="race-pill window-open">WINDOW OPEN</span>}
              </div>

              {pitStatus > 0 ? (
                <>
                  <div className="race-kpi-row">
                    <span className="kpi-big-val">IN PIT LANE</span>
                  </div>
                  <span className="kpi-footnote">
                    Speed limit {race?.pit_speed_limit_kph ?? 80} kph · Stop #{numPitStops + 1}
                  </span>
                </>
              ) : projection ? (
                <>
                  <div className="race-kpi-row">
                    <span className="kpi-big-val">
                      P{projection.projectedPosition}
                      <small>
                        {' '}
                        {projection.positionsDelta === 0
                          ? '(HOLD)'
                          : `(−${projection.positionsDelta})`}
                      </small>
                    </span>
                    <span className={`rejoin-traffic-pill ${projection.trafficStatus}`}>
                      {projection.trafficStatus === 'clear'
                        ? 'CLEAR AIR'
                        : projection.trafficStatus === 'traffic'
                          ? 'TRAFFIC'
                          : 'TIGHT'}
                    </span>
                  </div>
                  <span className="kpi-footnote">
                    {projection.carAheadOnRejoin
                      ? `Behind P${projection.carAheadOnRejoin.position} ${projection.carAheadOnRejoin.driver_name} (+${formatShortGap(projection.gapToAheadMs)})`
                      : 'Rejoins in clean lead'}
                    {projection.carBehindOnRejoin
                      ? ` · Ahead P${projection.carBehindOnRejoin.position} (+${formatShortGap(projection.gapToBehindMs)})`
                      : ''}
                  </span>
                  <span className="kpi-footnote kpi-footnote-sub">
                    Loss {projection.effectivePitLossSec.toFixed(1)}s
                    {projection.scDiscountPct > 0 ? ` (${scStatus === 1 ? 'SC' : 'VSC'} −${projection.scDiscountPct}%)` : ''}
                    {projection.penaltyAddedSec > 0 ? ` incl. +${projection.penaltyAddedSec}s pen` : ''}
                    {pitWindowLabel ? ` · ${pitWindowLabel}` : ''}
                    {race && race.game_pit_rejoin_position > 0
                      ? ` · Sim P${race.game_pit_rejoin_position}`
                      : ''}
                  </span>
                </>
              ) : (
                <>
                  <div className="race-kpi-row">
                    <span className="kpi-big-val">
                      {race && race.game_pit_rejoin_position > 0
                        ? `P${race.game_pit_rejoin_position}`
                        : `${activeBasePitLoss.toFixed(1)}s`}
                    </span>
                  </div>
                  <span className="kpi-footnote">
                    {pitWindowLabel ? `${pitWindowLabel} · ` : ''}
                    Pit limit {race?.pit_speed_limit_kph ?? 80} kph
                  </span>
                </>
              )}
            </div>
          </div>

          {/* Compact Live Timing Tower with Inline Pit-Exit Rejoin Marker */}
          <div className="timing-tower-section">
            <div className="timing-tower-toolbar">
              <span className="timeline-sub-label">
                LIVE TIMING TOWER ({race?.active_cars ?? standings.length} ACTIVE)
              </span>
              <div className="timing-tower-toggles">
                <div className="wear-target-group" role="group" aria-label="Timing tower rows">
                  <button
                    type="button"
                    className={`wear-target-btn ${towerScope === 'around' ? 'active' : ''}`}
                    onClick={() => setTowerScope('around')}
                    aria-pressed={towerScope === 'around'}
                  >
                    Around You
                  </button>
                  <button
                    type="button"
                    className={`wear-target-btn ${towerScope === 'all' ? 'active' : ''}`}
                    onClick={() => setTowerScope('all')}
                    aria-pressed={towerScope === 'all'}
                  >
                    Full Grid ({standings.length})
                  </button>
                </div>

                {isRaceSession && (
                  <div className="wear-target-group" role="group" aria-label="Gap display mode">
                    <button
                      type="button"
                      className={`wear-target-btn ${gapMode === 'interval' ? 'active' : ''}`}
                      onClick={() => setGapMode('interval')}
                      aria-pressed={gapMode === 'interval'}
                    >
                      Interval
                    </button>
                    <button
                      type="button"
                      className={`wear-target-btn ${gapMode === 'leader' ? 'active' : ''}`}
                      onClick={() => setGapMode('leader')}
                      aria-pressed={gapMode === 'leader'}
                    >
                      Leader
                    </button>
                  </div>
                )}
              </div>
            </div>

            <div className="laps-table-wrap">
              <table className="laps-table timing-tower-table">
                <thead>
                  <tr>
                    <th scope="col">Pos</th>
                    <th scope="col">Driver</th>
                    <th scope="col">{gapMode === 'interval' ? 'Interval' : 'To Leader'}</th>
                    <th scope="col">Tyre</th>
                    <th scope="col">Pits</th>
                    <th scope="col">Last Lap</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleTowerRows.map((item, idx) => {
                    if (item.type === 'divider') {
                      return (
                        <tr key={`div-${idx}`} className="tower-divider-row">
                          <td colSpan={6}>{item.label}</td>
                        </tr>
                      );
                    }
                    const row = item.row;
                    const cBadge = compoundShort(row.compound);
                    const gapMs = gapMode === 'interval' ? row.gap_ahead_ms : row.gap_leader_ms;
                    const gapText = row.is_retired
                      ? 'OUT'
                      : row.position === 1
                        ? 'LEADER'
                        : gapMs > 0
                          ? formatGapSeconds(gapMs, '+')
                          : '—';

                    return (
                      <Fragment key={row.car_index}>
                        <tr
                          className={`${row.is_player ? 'tower-player-row' : ''} ${
                            row.is_retired ? 'tower-retired-row' : ''
                          }`}
                        >
                          <td className="tower-pos-cell">P{row.position}</td>
                          <td className="tower-driver-cell">
                            <span
                              className="tower-team-bar"
                              style={{ backgroundColor: row.team_color || '#94a3b8' }}
                            />
                            <span className="tower-driver-name">{row.driver_name}</span>
                            {row.is_player && <span className="tower-you-tag">YOU</span>}
                            {row.pit_status > 0 && <span className="lap-pit-tag">IN PIT</span>}
                            {row.penalties_s > 0 && (
                              <span className="tower-pen-tag">+{row.penalties_s}s</span>
                            )}
                          </td>
                          <td
                            className={`tower-gap-cell ${
                              row.position > 1 && gapMode === 'interval' && gapMs > 0 && gapMs <= 1000
                                ? 'gap-tight'
                                : ''
                            }`}
                          >
                            {gapText}
                          </td>
                          <td>
                            {row.compound ? (
                              <span className="tower-tyre-cell">
                                <span className={`tyre-mini-badge ${cBadge.cls}`}>{cBadge.letter}</span>
                                <span className="tower-tyre-age">
                                  {row.age_laps !== null ? `${row.age_laps}L` : ''}
                                </span>
                              </span>
                            ) : (
                              '—'
                            )}
                          </td>
                          <td className="tower-pits-cell">{row.num_pit_stops}</td>
                          <td className="tower-lap-cell">
                            {row.last_lap_time_ms > 0 ? formatLapTime(row.last_lap_time_ms) : '—'}
                          </td>
                        </tr>
                        {projection &&
                          projection.insertAfterCarIndex === row.car_index &&
                          renderPitExitMarkerRow()}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
