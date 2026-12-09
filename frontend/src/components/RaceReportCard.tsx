import { useState } from 'react';
import {
  formatLapTime,
  getScoreTierClass,
  getTyreBadgeClass,
  type SessionPerformanceMetrics,
} from '../types';
import './RaceReportCard.css';

interface RaceReportCardProps {
  metrics: SessionPerformanceMetrics | null;
}

function formatSlope(msPerLap: number | null | undefined): string {
  if (msPerLap === null || msPerLap === undefined) return '—';
  const sec = msPerLap / 1000;
  const sign = sec > 0 ? '+' : sec < 0 ? '−' : '';
  return `${sign}${Math.abs(sec).toFixed(2)}s/L`;
}

function formatSignedInt(val: number | null | undefined): string {
  if (val === null || val === undefined) return '—';
  if (val > 0) return `+${val}`;
  if (val < 0) return `−${Math.abs(val)}`;
  return '0';
}

export function RaceReportCard({ metrics }: RaceReportCardProps) {
  const [showMath, setShowMath] = useState(false);

  if (!metrics) return null;

  const {
    is_race,
    overall_rating,
    consistency,
    pace_vs_field,
    clean_driving,
    optimal_execution,
    tyre_management,
    racecraft,
  } = metrics;

  const hasAnySignal =
    overall_rating.score !== null ||
    consistency.score !== null ||
    clean_driving.score !== null ||
    optimal_execution.score !== null ||
    tyre_management.stints.length > 0;

  if (!hasAnySignal) return null;

  const overallTier = getScoreTierClass(overall_rating.score);

  return (
    <section className="rrc-card" aria-label="Race Performance Report Card">
      <div className="rrc-header">
        <div className="rrc-header-left">
          {overall_rating.score !== null && (
            <div className={`rrc-overall-badge ${overallTier}`}>
              <span className="rrc-overall-num">{overall_rating.score}</span>
              <span className="rrc-overall-denom">/100</span>
            </div>
          )}
          <div className="rrc-title-block">
            <div className="rrc-title-row">
              <h2>{is_race ? 'Race Performance Report' : 'Session Performance Metrics'}</h2>
              {clean_driving.is_clean_race && is_race && (
                <span className="rrc-pill elite">CLEAN RACE</span>
              )}
              {consistency.low_sample && consistency.score !== null && (
                <span className="rrc-pill muted" title="Fewer than 5 clean flying laps">
                  LOW SAMPLE ({consistency.clean_laps_count}L)
                </span>
              )}
            </div>
            <p className="rrc-subtitle">
              {overall_rating.score !== null
                ? 'Weighted Overall Rating · 35% Consistency · 35% Pace · 20% Clean · 10% Optimal'
                : 'Consistency, discipline, optimal execution, and tyre degradation'}
            </p>
          </div>
        </div>

        <button
          type="button"
          className={`rrc-math-toggle ${showMath ? 'active' : ''}`}
          onClick={() => setShowMath((v) => !v)}
          aria-expanded={showMath}
        >
          {showMath ? 'Hide Formulas' : "How it's calculated"}
        </button>
      </div>

      {/* Expandable Formula & Inputs Breakdown */}
      {showMath && (
        <div className="rrc-math-drawer">
          <div className="rrc-math-row">
            <strong>Overall Rating</strong>
            <span>{overall_rating.formula}</span>
          </div>
          <div className="rrc-math-row">
            <strong>Consistency (35%)</strong>
            <span>{consistency.formula}</span>
          </div>
          {is_race && (
            <div className="rrc-math-row">
              <strong>Pace vs. Field (35%)</strong>
              <span>{pace_vs_field.formula}</span>
            </div>
          )}
          <div className="rrc-math-row">
            <strong>Clean Driving (20%)</strong>
            <span>{clean_driving.formula}</span>
          </div>
          <div className="rrc-math-row">
            <strong>Optimal Execution (10%)</strong>
            <span>{optimal_execution.formula}</span>
          </div>
          <div className="rrc-math-row">
            <strong>Tyre Mgmt (Raw)</strong>
            <span>
              Linear lap-time slope (OLS) across clean flying laps per stint (≥3 laps) + consecutive
              same-stint wear delta vs. your same-circuit race compound average (when ≥2 races exist).
            </span>
          </div>
        </div>
      )}

      {/* 4 Scored Pillars */}
      <div className="rrc-pillars-grid">
        {/* 1. Consistency Rating */}
        <div className="rrc-pillar-card">
          <div className="rrc-pillar-top">
            <span className="rrc-pillar-label">Consistency</span>
            <span className="rrc-pillar-weight">35%</span>
          </div>
          <div className="rrc-pillar-score-row">
            <strong className={`rrc-pillar-score ${getScoreTierClass(consistency.score)}`}>
              {consistency.score ?? '—'}
            </strong>
            {consistency.low_sample && consistency.score !== null && (
              <span className="rrc-mini-tag">Low sample</span>
            )}
          </div>
          <div className="rrc-bar-track">
            <div
              className={`rrc-bar-fill ${getScoreTierClass(consistency.score)}`}
              style={{ width: `${consistency.score ?? 0}%` }}
            />
          </div>
          <span className="rrc-pillar-detail">
            {consistency.std_dev_ms !== null && consistency.cv_pct !== null
              ? `±${(consistency.std_dev_ms / 1000).toFixed(3)}s · ${consistency.cv_pct.toFixed(2)}% CV · ${consistency.clean_laps_count} laps`
              : `${consistency.clean_laps_count} clean flying ${consistency.clean_laps_count === 1 ? 'lap' : 'laps'} (need ≥2)`}
          </span>
        </div>

        {/* 2. Pace vs. Field */}
        <div className="rrc-pillar-card">
          <div className="rrc-pillar-top">
            <span className="rrc-pillar-label">Pace vs. Field</span>
            <span className="rrc-pillar-weight">35%</span>
          </div>
          <div className="rrc-pillar-score-row">
            <strong className={`rrc-pillar-score ${getScoreTierClass(pace_vs_field.score)}`}>
              {pace_vs_field.score ?? '—'}
            </strong>
            {pace_vs_field.pace_rank !== null && (
              <span className="rrc-mini-tag rank">
                P{pace_vs_field.pace_rank} / {pace_vs_field.ranked_cars} pace
              </span>
            )}
          </div>
          <div className="rrc-bar-track">
            <div
              className={`rrc-bar-fill ${getScoreTierClass(pace_vs_field.score)}`}
              style={{ width: `${pace_vs_field.score ?? 0}%` }}
            />
          </div>
          <span className="rrc-pillar-detail">
            {pace_vs_field.gap_to_winner_pct !== null
              ? `${pace_vs_field.gap_to_winner_pct >= 0 ? '+' : '−'}${Math.abs(pace_vs_field.gap_to_winner_pct).toFixed(2)}% vs. ${pace_vs_field.benchmark_label || 'Winner'}${
                  pace_vs_field.gap_to_winner_ms !== null
                    ? ` (${pace_vs_field.gap_to_winner_ms >= 0 ? '+' : '−'}${(Math.abs(pace_vs_field.gap_to_winner_ms) / 1000).toFixed(2)}s)`
                    : ''
                }`
              : is_race
                ? 'Insufficient rival laps'
                : 'Race sessions only'}
          </span>
        </div>

        {/* 3. Clean Driving / Discipline */}
        <div className="rrc-pillar-card">
          <div className="rrc-pillar-top">
            <span className="rrc-pillar-label">Clean Driving</span>
            <span className="rrc-pillar-weight">20%</span>
          </div>
          <div className="rrc-pillar-score-row">
            <strong className={`rrc-pillar-score ${getScoreTierClass(clean_driving.score)}`}>
              {clean_driving.score ?? '—'}
            </strong>
            {clean_driving.penalty_seconds > 0 && (
              <span className="rrc-mini-tag danger">+{clean_driving.penalty_seconds}s pen</span>
            )}
          </div>
          <div className="rrc-bar-track">
            <div
              className={`rrc-bar-fill ${getScoreTierClass(clean_driving.score)}`}
              style={{ width: `${clean_driving.score ?? 0}%` }}
            />
          </div>
          <span className="rrc-pillar-detail">
            {clean_driving.total_warnings} {clean_driving.total_warnings === 1 ? 'warn' : 'warns'}
            {clean_driving.collision_warnings > 0
              ? ` (${clean_driving.collision_warnings} coll)`
              : ''}
            {' · '}
            {clean_driving.invalid_laps} invalid · {clean_driving.peak_damage_pct}% dmg
            {clean_driving.flashbacks > 0 ? ` · ${clean_driving.flashbacks} flbk` : ''}
          </span>
        </div>

        {/* 4. Optimal Execution */}
        <div className="rrc-pillar-card">
          <div className="rrc-pillar-top">
            <span className="rrc-pillar-label">Optimal Execution</span>
            <span className="rrc-pillar-weight">10%</span>
          </div>
          <div className="rrc-pillar-score-row">
            <strong className={`rrc-pillar-score ${getScoreTierClass(optimal_execution.score)}`}>
              {optimal_execution.score ?? '—'}
            </strong>
            {optimal_execution.efficiency_pct !== null && (
              <span className="rrc-mini-tag">{optimal_execution.efficiency_pct.toFixed(2)}%</span>
            )}
          </div>
          <div className="rrc-bar-track">
            <div
              className={`rrc-bar-fill ${getScoreTierClass(optimal_execution.score)}`}
              style={{ width: `${optimal_execution.score ?? 0}%` }}
            />
          </div>
          <span className="rrc-pillar-detail">
            {optimal_execution.gap_ms !== null && optimal_execution.theoretical_best_ms !== null
              ? `+${(optimal_execution.gap_ms / 1000).toFixed(3)}s off theo (${formatLapTime(optimal_execution.theoretical_best_ms)})`
              : 'Needs valid S1 + S2 + S3 splits'}
          </span>
        </div>
      </div>

      {/* 2 Raw Factual Motorsport Cards: Tyre Management & Racecraft */}
      <div className="rrc-factual-grid">
        {/* Tyre Management (Raw) */}
        <div className="rrc-factual-card">
          <div className="rrc-factual-header">
            <h3>Tyre Management</h3>
            <div className="rrc-factual-badges">
              {tyre_management.avg_wear_per_lap_pct !== null && (
                <span className="rrc-fact-chip wear">
                  {tyre_management.avg_wear_per_lap_pct.toFixed(2)}%/L
                </span>
              )}
              {tyre_management.limiting_corner && (
                <span className="rrc-fact-chip muted">Limit {tyre_management.limiting_corner}</span>
              )}
              {tyre_management.avg_pace_slope_ms_per_lap !== null && (
                <span
                  className={`rrc-fact-chip ${
                    tyre_management.avg_pace_slope_ms_per_lap <= 100 ? 'elite' : 'mid'
                  }`}
                >
                  Slope {formatSlope(tyre_management.avg_pace_slope_ms_per_lap)}
                </span>
              )}
            </div>
          </div>

          {tyre_management.stints.length === 0 ? (
            <p className="rrc-factual-empty">No completed stint wear data recorded.</p>
          ) : (
            <div className="rrc-stints-list">
              {tyre_management.stints.map((st) => (
                <div key={st.stint_number} className="rrc-stint-row">
                  <div className="rrc-stint-left">
                    <span className={`tyre-badge ${getTyreBadgeClass(st.compound)}`}>
                      {st.compound}
                    </span>
                    <span className="rrc-stint-laps">{st.laps_count}L</span>
                  </div>
                  <div className="rrc-stint-metrics">
                    <span
                      className={
                        st.pace_slope_ms_per_lap !== null && st.pace_slope_ms_per_lap > 200
                          ? 'text-warn'
                          : ''
                      }
                    >
                      Deg {formatSlope(st.pace_slope_ms_per_lap)}
                    </span>
                    <span>
                      Wear{' '}
                      {st.wear_per_lap_pct !== null ? `${st.wear_per_lap_pct.toFixed(2)}%/L` : '—'}
                    </span>
                    {st.ending_wear_pct !== null && (
                      <span className="muted-inline">end {st.ending_wear_pct}%</span>
                    )}
                    {st.wear_delta_vs_track_pct !== null && (
                      <span
                        className={`rrc-baseline-tag ${
                          st.wear_delta_vs_track_pct <= 0 ? 'better' : 'worse'
                        }`}
                        title={`Compared to your ${st.baseline_sessions}-race ${st.compound} average (${st.track_baseline_wear_pct}%/L) at this track`}
                      >
                        {st.wear_delta_vs_track_pct <= 0 ? '−' : '+'}
                        {Math.abs(st.wear_delta_vs_track_pct).toFixed(2)}% vs avg
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Racecraft & Starts (Raw) */}
        {is_race && (
          <div className="rrc-factual-card">
            <div className="rrc-factual-header">
              <h3>Racecraft &amp; Starts</h3>
              {racecraft.finish_vs_pace_rank !== null && (
                <span
                  className={`rrc-fact-chip ${
                    racecraft.finish_vs_pace_rank > 0
                      ? 'elite'
                      : racecraft.finish_vs_pace_rank < 0
                        ? 'mid'
                        : 'muted'
                  }`}
                >
                  {racecraft.finish_vs_pace_rank > 0
                    ? `+${racecraft.finish_vs_pace_rank} above raw pace`
                    : racecraft.finish_vs_pace_rank < 0
                      ? `${racecraft.finish_vs_pace_rank} vs raw pace`
                      : 'Matched raw pace'}
                </span>
              )}
            </div>

            <div className="rrc-craft-grid">
              <div className="rrc-craft-stat">
                <span className="rrc-craft-label">Lap 1 Launch</span>
                <strong
                  className={`rrc-craft-val ${
                    (racecraft.lap_1_gain ?? 0) > 0
                      ? 'pos'
                      : (racecraft.lap_1_gain ?? 0) < 0
                        ? 'neg'
                        : ''
                  }`}
                >
                  {formatSignedInt(racecraft.lap_1_gain)}
                </strong>
                <span className="rrc-craft-sub">
                  {racecraft.grid_position && racecraft.lap_1_end_position
                    ? `G${racecraft.grid_position} → P${racecraft.lap_1_end_position}`
                    : '—'}
                </span>
              </div>

              <div className="rrc-craft-stat">
                <span className="rrc-craft-label">Grid → Finish</span>
                <strong
                  className={`rrc-craft-val ${
                    (racecraft.net_positions_gained ?? 0) > 0
                      ? 'pos'
                      : (racecraft.net_positions_gained ?? 0) < 0
                        ? 'neg'
                        : ''
                  }`}
                >
                  {formatSignedInt(racecraft.net_positions_gained)}
                </strong>
                <span className="rrc-craft-sub">
                  {racecraft.grid_position && racecraft.finish_position
                    ? `G${racecraft.grid_position} → P${racecraft.finish_position}`
                    : '—'}
                </span>
              </div>

              <div className="rrc-craft-stat">
                <span className="rrc-craft-label">Overtakes</span>
                <strong className="rrc-craft-val">
                  {racecraft.overtakes_made} / {racecraft.overtakes_suffered}
                </strong>
                <span className="rrc-craft-sub">
                  Made / Lost ({formatSignedInt(racecraft.net_overtakes)})
                </span>
              </div>

              <div className="rrc-craft-stat">
                <span className="rrc-craft-label">Finish vs Pace</span>
                <strong
                  className={`rrc-craft-val ${
                    (racecraft.finish_vs_pace_rank ?? 0) > 0
                      ? 'pos'
                      : (racecraft.finish_vs_pace_rank ?? 0) < 0
                        ? 'neg'
                        : ''
                  }`}
                >
                  {formatSignedInt(racecraft.finish_vs_pace_rank)}
                </strong>
                <span className="rrc-craft-sub">
                  {pace_vs_field.pace_rank && racecraft.finish_position
                    ? `Pace P${pace_vs_field.pace_rank} · Fin P${racecraft.finish_position}`
                    : '—'}
                </span>
              </div>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
