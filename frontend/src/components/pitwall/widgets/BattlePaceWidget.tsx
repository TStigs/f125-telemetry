import type { LiveBattleRival, LiveSnapshot } from '../../../hooks/useLiveTelemetry';
import { formatLapTime } from '../../../types';
import './BattlePaceWidget.css';

interface BattlePaceWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

function formatGap(ms: number | null | undefined, sign: '+' | '-'): string {
  if (ms === null || ms === undefined || ms <= 0) return '—';
  const sec = ms / 1000;
  return `${sign}${sec >= 60 ? `${Math.floor(sec / 60)}:${(sec % 60).toFixed(1).padStart(4, '0')}` : sec.toFixed(sec < 10 ? 2 : 1)}s`;
}

function formatDelta(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sign = ms > 0 ? '+' : ms < 0 ? '−' : '';
  return `${sign}${(Math.abs(ms) / 1000).toFixed(3)}s`;
}

function compoundDot(compound: string | null | undefined): { letter: string; cls: string } {
  const c = (compound || '').toLowerCase();
  if (c.includes('soft') || c === 'c5' || c === 'c4' || c === 'c6') return { letter: 'S', cls: 'soft' };
  if (c.includes('med') || c === 'c3') return { letter: 'M', cls: 'medium' };
  if (c.includes('hard') || c === 'c2' || c === 'c1') return { letter: 'H', cls: 'hard' };
  if (c.includes('inter')) return { letter: 'I', cls: 'inter' };
  if (c.includes('wet')) return { letter: 'W', cls: 'wet' };
  return { letter: '—', cls: 'unknown' };
}

function RivalCard({
  rival,
  direction,
}: {
  rival: LiveBattleRival | null;
  direction: 'ahead' | 'behind';
}) {
  const isAhead = direction === 'ahead';
  const closing = rival?.closing_rate_s_per_lap ?? null;
  const isClosing = closing !== null && closing > 0.05;
  const isPulling = closing !== null && closing < -0.05;

  const badge = (() => {
    if (!rival) return null;
    if (rival.pit_status > 0) return { text: 'IN PIT', cls: 'amber' };
    if (isAhead) {
      if (rival.in_drs_range) return { text: 'DRS RANGE', cls: 'green' };
      if (rival.est_laps_to_drs !== null && rival.est_laps_to_drs > 0) {
        return { text: `DRS ~${rival.est_laps_to_drs}L`, cls: 'green' };
      }
      if (rival.est_laps_to_catch !== null) {
        return { text: `CATCH ~${rival.est_laps_to_catch}L`, cls: 'blue' };
      }
      return null;
    }
    if (rival.undercut_threat) return { text: 'UNDERCUT', cls: 'red' };
    if (rival.in_drs_range) return { text: 'DRS THREAT', cls: 'amber' };
    if (rival.est_laps_to_drs !== null && rival.est_laps_to_drs > 0) {
      return { text: `THREAT ~${rival.est_laps_to_drs}L`, cls: 'amber' };
    }
    return null;
  })();

  const cardState = !rival
    ? ''
    : isAhead
      ? rival.in_drs_range
        ? 'state-attack'
        : ''
      : rival.undercut_threat
        ? 'state-danger'
        : rival.in_drs_range
          ? 'state-warn'
          : '';

  const cDot = compoundDot(rival?.compound);

  return (
    <div className={`pw-bp-rival ${cardState}`}>
      <div className="pw-bp-rival-top">
        <span className="pw-bp-role">{isAhead ? '▲ AHEAD' : '▼ BEHIND'}</span>
        {rival ? (
          <>
            <span className="pw-bp-who">
              <span className="pw-t-bar" style={{ backgroundColor: rival.team_color || '#94a3b8' }} />
              <strong>P{rival.position}</strong>
              <span className="pw-bp-name">{rival.driver_name}</span>
              {rival.compound && (
                <span className="pw-bp-tyre">
                  <span className={`pw-tyre-dot ${cDot.cls}`}>{cDot.letter}</span>
                  <span>{rival.age_laps ?? ''}</span>
                </span>
              )}
            </span>
            <strong className="pw-bp-gap">{formatGap(rival.gap_ms, isAhead ? '-' : '+')}</strong>
          </>
        ) : (
          <span className="pw-bp-empty">{isAhead ? 'Clear road / Race leader' : 'No active car behind'}</span>
        )}
      </div>

      {rival && (
        <div className="pw-bp-rival-mid">
          <span
            className={`pw-bp-rate ${
              isAhead
                ? isClosing
                  ? 'good'
                  : isPulling
                    ? 'bad'
                    : ''
                : isClosing
                  ? 'bad'
                  : isPulling
                    ? 'good'
                    : ''
            }`}
          >
            {closing !== null
              ? isAhead
                ? `${closing >= 0 ? 'Catching +' : 'Losing '}${closing.toFixed(2)}s/L`
                : `${closing >= 0 ? 'Closing +' : 'Gapping '}${Math.abs(closing).toFixed(2)}s/L`
              : rival.last_lap_ms
                ? `Last ${formatLapTime(rival.last_lap_ms)}`
                : 'Building pace…'}
          </span>

          {badge && <span className={`pw-pill ${badge.cls}`}>{badge.text}</span>}
        </div>
      )}

      {rival && rival.recent_laps_ms.length > 0 && (
        <div className="pw-bp-history">
          <span className="pw-bp-hist-lbl">Last {rival.recent_laps_ms.length}L</span>
          <div className="pw-bp-hist-times">
            {rival.recent_laps_ms.map((ms, i) => (
              <span key={i}>{formatLapTime(ms)}</span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function BattlePaceWidget({ live, config }: BattlePaceWidgetProps) {
  const battle = live?.battle ?? null;
  const lap = live?.lap ?? null;
  const refMode = String(config.pbReference ?? 'session_best');

  const deltaMs =
    refMode === 'track_pb'
      ? lap?.delta_track_pb_ms
      : refMode === 'last_lap'
        ? lap?.delta_last_lap_ms
        : lap?.delta_session_best_ms;
  const refLabel =
    refMode === 'track_pb' ? 'Track PB' : refMode === 'last_lap' ? 'Last Lap' : 'Session Best';

  // Bidirectional delta bar clamped to ±1.5s
  const maxBarMs = 1500;
  const clampedDelta =
    deltaMs !== null && deltaMs !== undefined
      ? Math.max(-maxBarMs, Math.min(maxBarMs, deltaMs))
      : 0;
  const barPct = (Math.abs(clampedDelta) / maxBarMs) * 50;
  const isFaster = deltaMs !== null && deltaMs !== undefined && deltaMs <= 0;

  return (
    <div className="pw-card pw-bp-card">
      <div className="pw-card-head">
        <span className="pw-card-label">BATTLE &amp; PACE INTELLIGENCE</span>
        <span className={`pw-pill ${deltaMs === null || deltaMs === undefined ? 'muted' : isFaster ? 'green' : 'red'}`}>
          {formatDelta(deltaMs)} · {refLabel}
        </span>
      </div>

      {/* Bidirectional Live PB Delta Bar */}
      <div className="pw-bp-delta-strip" aria-label={`Live delta ${formatDelta(deltaMs)} versus ${refLabel}`}>
        <span className="pw-bp-delta-end good">FASTER</span>
        <div className="pw-bp-delta-track">
          <span className="pw-bp-delta-center" />
          {deltaMs !== null && deltaMs !== undefined && (
            <span
              className={`pw-bp-delta-fill ${isFaster ? 'faster' : 'slower'}`}
              style={
                isFaster
                  ? { right: '50%', width: `${barPct}%` }
                  : { left: '50%', width: `${barPct}%` }
              }
            />
          )}
        </div>
        <span className="pw-bp-delta-end bad">SLOWER</span>
      </div>

      {/* Dual Attack / Defend Rival Panels */}
      <div className="pw-bp-rivals">
        <RivalCard rival={battle?.ahead ?? null} direction="ahead" />
        <RivalCard rival={battle?.behind ?? null} direction="behind" />
      </div>

      {/* Player Pace Summary & Sector Color Chips */}
      <div className="pw-card-foot pw-bp-foot">
        <span>
          3L Pace <strong>{formatLapTime(battle?.player_avg_3_ms)}</strong>
        </span>
        <div className="pw-bp-sectors">
          <span className={`pw-bp-sec ${lap?.sector_1_status ?? ''}`}>S1</span>
          <span className={`pw-bp-sec ${lap?.sector_2_status ?? ''}`}>S2</span>
          <span className={`pw-bp-sec ${lap?.current_sector === 3 ? 'live' : ''}`}>S3</span>
        </div>
        <span>
          Best <strong>{formatLapTime(lap?.best_lap_ms)}</strong>
        </span>
      </div>
    </div>
  );
}
