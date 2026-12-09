import { useEffect, useState } from 'react';
import { API_BASE } from '../../../types';
import type { LiveSnapshot } from '../../../hooks/useLiveTelemetry';
import './StrategyAdvisorWidget.css';

interface StrategyPlanCompact {
  rank: number;
  label: string;
  sequence: string[];
  stops: { lap: number; compound: string }[];
  num_stops: number;
  total_time_ms: number;
  delta_to_best_ms: number;
  max_wear_pct: number;
  is_legal_compounds: boolean;
}

interface UndercutAttack {
  driver_name: string | null;
  position: number | null;
  gap_ms: number;
  rival_compound: string;
  rival_age_laps: number;
  est_1lap_gain_ms: number;
  verdict: string;
  reason: string;
}

interface UndercutDefense {
  driver_name: string | null;
  position: number | null;
  gap_ms: number;
  rival_compound: string;
  rival_age_laps: number;
  threat_1lap_ms: number;
  buffer_ms: number;
  verdict: string;
  reason: string;
}

interface LiveStrategyPayload {
  active: boolean;
  source: string;
  track_name?: string;
  session_type?: string;
  is_race: boolean;
  current_lap?: number;
  total_laps?: number;
  laps_remaining?: number;
  current_compound?: string;
  current_wear_pct?: number;
  laps_to_cliff?: number;
  safety_car_type?: string;
  effective_pit_loss_s?: number;
  green_pit_loss_s?: number;
  confidence?: 'high' | 'medium' | 'low';
  data_source?: string;
  call: string;
  call_tone: 'ok' | 'warn' | 'crit' | 'blue' | 'purple' | 'muted';
  call_detail: string;
  fuel_note?: string | null;
  pit_window?: {
    earliest_lap: number;
    ideal_lap: number;
    latest_lap: number;
    target_compound: string;
  } | null;
  game_pit_window?: {
    ideal_lap: number | null;
    latest_lap: number | null;
    rejoin_position: number | null;
  } | null;
  rejoin_if_box_now?: {
    rejoin_position: number;
    positions_lost: number;
    in_traffic: boolean;
    gap_to_car_ahead_ms: number | null;
  } | null;
  box_now_delta_ms?: number | null;
  undercut?: {
    attack_ahead: UndercutAttack | null;
    defend_behind: UndercutDefense | null;
  } | null;
  plans: StrategyPlanCompact[];
}

interface StrategyAdvisorWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

function compLetter(c: string): { ch: string; cls: string } {
  const k = (c || '').toLowerCase();
  if (k.includes('soft')) return { ch: 'S', cls: 'soft' };
  if (k.includes('hard')) return { ch: 'H', cls: 'hard' };
  if (k.includes('inter')) return { ch: 'I', cls: 'inter' };
  if (k.includes('wet')) return { ch: 'W', cls: 'wet' };
  return { ch: 'M', cls: 'medium' };
}

function sourceLabel(src?: string): string {
  if (src === 'live_session') return 'Live Fit';
  if (src === 'track_history') return 'Track Hist.';
  return 'Prior Est.';
}

export function StrategyAdvisorWidget({ live, config }: StrategyAdvisorWidgetProps) {
  const [data, setData] = useState<LiveStrategyPayload | null>(null);
  const showUndercut = config.showUndercut !== false;
  const rawOverride = config.pitLossOverride;
  const pitOverride =
    rawOverride !== null && rawOverride !== undefined && rawOverride !== '' && Number.isFinite(Number(rawOverride))
      ? Number(rawOverride)
      : null;

  const isPreview = live?.source === 'idle' && Boolean(live?.session?.track_name);
  const curLapKey = live?.lap?.current_lap_num ?? 0;
  const sourceKey = live?.source ?? 'idle';

  useEffect(() => {
    if (isPreview) return;
    let cancelled = false;
    const load = async () => {
      try {
        const qs = pitOverride !== null ? `?pit_loss_override_s=${encodeURIComponent(pitOverride)}` : '';
        const res = await fetch(`${API_BASE}/api/live/strategy${qs}`);
        if (!res.ok) return;
        const json: LiveStrategyPayload = await res.json();
        if (!cancelled) setData(json);
      } catch {
        // Keep last good forecast on transient poll failure
      }
    };
    void load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        void load();
      }
    }, 2500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [pitOverride, curLapKey, sourceKey, isPreview]);

  const effective: LiveStrategyPayload | null = isPreview
    ? {
        active: true,
        source: 'preview',
        track_name: live?.session?.track_name ?? 'Silverstone',
        session_type: 'Race',
        is_race: true,
        current_lap: 5,
        total_laps: 13,
        laps_remaining: 9,
        current_compound: 'Soft',
        current_wear_pct: 27.6,
        laps_to_cliff: 6.1,
        effective_pit_loss_s: 21.0,
        confidence: 'medium',
        data_source: 'live_session',
        call: 'WINDOW OPEN',
        call_tone: 'blue',
        call_detail: 'Target L6 (window L4–L7) → Medium.',
        pit_window: { earliest_lap: 4, ideal_lap: 6, latest_lap: 7, target_compound: 'Medium' },
        rejoin_if_box_now: { rejoin_position: 6, positions_lost: 2, in_traffic: false, gap_to_car_ahead_ms: 4800 },
        plans: [
          { rank: 1, label: 'S → M (Pit L6)', sequence: ['Soft', 'Medium'], stops: [{ lap: 6, compound: 'Medium' }], num_stops: 1, total_time_ms: 0, delta_to_best_ms: 0, max_wear_pct: 33.0, is_legal_compounds: true },
          { rank: 2, label: 'S → H (Pit L5)', sequence: ['Soft', 'Hard'], stops: [{ lap: 5, compound: 'Hard' }], num_stops: 1, total_time_ms: 0, delta_to_best_ms: 1590, max_wear_pct: 27.4, is_legal_compounds: true },
        ],
      }
    : data;

  const tone = effective?.call_tone ?? 'muted';
  const curLap = effective?.current_lap ?? 1;
  const totalLaps = Math.max(1, effective?.total_laps ?? 1);
  const pw = effective?.pit_window ?? null;

  const winStartPct = pw ? Math.min(100, Math.max(0, ((pw.earliest_lap - 1) / totalLaps) * 100)) : 0;
  const winWidthPct = pw
    ? Math.max(5, Math.min(100 - winStartPct, ((pw.latest_lap - pw.earliest_lap + 1) / totalLaps) * 100))
    : 0;
  const curLapPct = Math.min(100, Math.max(0, ((curLap - 0.5) / totalLaps) * 100));
  const idealPct = pw ? Math.min(100, Math.max(0, ((pw.ideal_lap - 0.5) / totalLaps) * 100)) : 0;

  return (
    <div className="pw-card pw-sa-card">
      <div className="pw-card-head">
        <span className="pw-card-label">STRATEGY ADVISOR</span>
        <div className="pw-mini-toggles">
          {effective?.effective_pit_loss_s !== undefined && effective.is_race && (
            <span className="pw-pill muted">PIT {effective.effective_pit_loss_s.toFixed(1)}s</span>
          )}
          {effective?.confidence && effective.is_race && (
            <span
              className={`pw-pill ${
                effective.confidence === 'high'
                  ? 'green'
                  : effective.confidence === 'medium'
                    ? 'blue'
                    : 'amber'
              }`}
              title={`Data source: ${sourceLabel(effective.data_source)}`}
            >
              {sourceLabel(effective.data_source).toUpperCase()}
            </span>
          )}
        </div>
      </div>

      <div className={`pw-sa-banner tone-${tone}`}>
        <div className="pw-sa-banner-top">
          <strong className="pw-sa-call">{effective?.call ?? 'ANALYZING'}</strong>
          {effective?.rejoin_if_box_now && effective.is_race && (
            <span className={`pw-sa-rejoin ${effective.rejoin_if_box_now.in_traffic ? 'traffic' : 'clear'}`}>
              Rejoin P{effective.rejoin_if_box_now.rejoin_position}{' '}
              {effective.rejoin_if_box_now.in_traffic ? '· Traffic' : '· Clear'}
            </span>
          )}
        </div>
        <p className="pw-sa-detail">
          {effective?.call_detail ?? 'Calculating fuel-corrected stint trajectories…'}
        </p>
        {effective?.fuel_note && <span className="pw-sa-fuel-warn">{effective.fuel_note}</span>}
      </div>

      {effective?.is_race && pw && (
        <div className="pw-sa-window">
          <div className="pw-sa-window-meta">
            <span>
              PIT WINDOW <strong>L{pw.earliest_lap}–L{pw.latest_lap}</strong> (Ideal L{pw.ideal_lap})
            </span>
            <span className="pw-sa-lap-tag">
              L{curLap}/{totalLaps}
              {effective.laps_to_cliff !== undefined ? ` · Cliff ~${effective.laps_to_cliff.toFixed(1)}L` : ''}
            </span>
          </div>
          <div className="pw-sa-track" aria-label={`Pit window lap ${pw.earliest_lap} to ${pw.latest_lap}`}>
            <div
              className="pw-sa-track-win"
              style={{ left: `${winStartPct}%`, width: `${winWidthPct}%` }}
            />
            <span className="pw-sa-track-ideal" style={{ left: `${idealPct}%` }} title={`Ideal L${pw.ideal_lap}`} />
            <span className="pw-sa-track-now" style={{ left: `${curLapPct}%` }} title={`Current L${curLap}`} />
          </div>
        </div>
      )}

      {effective?.is_race && effective.plans.length > 0 && (
        <div className="pw-sa-plans">
          {effective.plans.slice(0, 3).map((plan) => (
            <div key={plan.rank} className={`pw-sa-plan ${plan.rank === 1 ? 'best' : ''}`}>
              <span className="pw-sa-plan-rank">#{plan.rank}</span>
              <span className="pw-sa-plan-seq">
                {plan.sequence.map((c, idx) => {
                  const dot = compLetter(c);
                  return (
                    <span key={idx} className="pw-sa-seq-step">
                      {idx > 0 && <span className="pw-sa-arrow">→</span>}
                      <span className={`pw-tyre-dot ${dot.cls}`}>{dot.ch}</span>
                    </span>
                  );
                })}
              </span>
              <span className="pw-sa-plan-stops">
                {plan.stops.length > 0 ? plan.stops.map((s) => `L${s.lap}`).join(', ') : 'To flag'}
              </span>
              <span className="pw-sa-plan-delta">
                {plan.delta_to_best_ms === 0 ? 'OPT' : `+${(plan.delta_to_best_ms / 1000).toFixed(1)}s`}
              </span>
            </div>
          ))}
        </div>
      )}

      {showUndercut && effective?.is_race && effective.undercut && (effective.undercut.attack_ahead || effective.undercut.defend_behind) && (
        <div className="pw-sa-uc-row">
          {effective.undercut.attack_ahead && (
            <div className="pw-sa-uc-chip" title={effective.undercut.attack_ahead.reason}>
              <span className="pw-sa-uc-lbl">▲ P{effective.undercut.attack_ahead.position}</span>
              <strong
                className={
                  effective.undercut.attack_ahead.verdict.includes('STRONG')
                    ? 'good'
                    : effective.undercut.attack_ahead.verdict.includes('MARGINAL')
                      ? 'blue'
                      : ''
                }
              >
                {effective.undercut.attack_ahead.verdict}
              </strong>
            </div>
          )}
          {effective.undercut.defend_behind && (
            <div className="pw-sa-uc-chip" title={effective.undercut.defend_behind.reason}>
              <span className="pw-sa-uc-lbl">▼ P{effective.undercut.defend_behind.position}</span>
              <strong
                className={
                  effective.undercut.defend_behind.verdict === 'COVER NOW'
                    ? 'crit'
                    : effective.undercut.defend_behind.verdict === 'WATCH UNDERCUT'
                      ? 'warn'
                      : 'good'
                }
              >
                {effective.undercut.defend_behind.verdict}
              </strong>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
