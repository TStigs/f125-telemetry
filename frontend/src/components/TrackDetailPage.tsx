import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  API_BASE,
  formatLapTime,
  formatSectorTime,
  formatSessionDate,
  getScoreTierClass,
  getTyreBadgeClass,
  type TrackAnalyticsData,
  type TrackSessionTrendRow,
  type TrackSummaryData,
} from '../types';
import { navigateTo } from '../router';
import './TrackDetailPage.css';

interface TrackDetailPageProps {
  trackId: number;
  includeArchived: boolean;
  onToggleIncludeArchived: () => void;
}

type TrendMetric = 'pace' | 'finish' | 'ratings' | 'wear';

function formatSignedDeltaMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sign = ms > 0 ? '+' : ms < 0 ? '−' : '';
  return `${sign}${(Math.abs(ms) / 1000).toFixed(3)}s`;
}

function shortAxisDate(iso: string | null, fallback: string): string {
  if (!iso) return fallback;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return fallback;
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function TrackDetailPage({
  trackId,
  includeArchived,
  onToggleIncludeArchived,
}: TrackDetailPageProps) {
  const [data, setData] = useState<TrackAnalyticsData | null>(null);
  const [allTracks, setAllTracks] = useState<TrackSummaryData[]>([]);
  const [category, setCategory] = useState<string>('All');
  const [trendMetric, setTrendMetric] = useState<TrendMetric>('pace');
  const [showRollupMath, setShowRollupMath] = useState<boolean>(false);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // Reset category filter & hover when switching circuits
  useEffect(() => {
    setCategory('All');
    setHoveredIdx(null);
  }, [trackId]);

  const loadTrack = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams();
      if (includeArchived) params.set('include_archived', 'true');
      if (category !== 'All') params.set('category', category);
      const qs = params.toString() ? `?${params.toString()}` : '';
      const archQs = includeArchived ? '?include_archived=true' : '';

      const [detailRes, listRes] = await Promise.all([
        fetch(`${API_BASE}/api/tracks/${trackId}${qs}`, { signal: controller.signal }),
        fetch(`${API_BASE}/api/tracks${archQs}`, { signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;

      if (!detailRes.ok) {
        setError(`Track #${trackId} not found.`);
        setData(null);
      } else {
        setData(await detailRes.json());
      }
      if (listRes.ok) {
        setAllTracks(await listRes.json());
      }
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setError('Could not load track analytics.');
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [trackId, includeArchived, category]);

  useEffect(() => {
    loadTrack();
    return () => abortRef.current?.abort();
  }, [loadTrack]);

  // Filter session trend rows relevant to the selected chart tab
  const chartPoints = useMemo<TrackSessionTrendRow[]>(() => {
    if (!data) return [];
    const rows = data.session_trends;
    if (trendMetric === 'pace') {
      return rows.filter((r) => r.best_lap_ms !== null || r.avg_lap_ms !== null);
    }
    if (trendMetric === 'finish') {
      return rows.filter((r) => r.is_race && r.finish_position !== null);
    }
    if (trendMetric === 'ratings') {
      return rows.filter(
        (r) =>
          (r.overall_rating !== null && r.overall_rating !== undefined) ||
          (r.consistency_score !== null && r.consistency_score !== undefined),
      );
    }
    return rows.filter((r) => r.avg_wear_per_lap_pct !== null || r.avg_fuel_burn_kg_per_lap !== null);
  }, [data, trendMetric]);

  useEffect(() => {
    setHoveredIdx(null);
  }, [trendMetric, category, trackId]);

  if (loading && !data) {
    return (
      <div className="page-stack track-detail-page">
        <div className="detail-top-nav">
          <a href="#/tracks" className="back-link">
            ← All Tracks
          </a>
        </div>
        <div className="empty-state-panel">Loading track analytics...</div>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="page-stack track-detail-page">
        <div className="detail-top-nav">
          <a href="#/tracks" className="back-link">
            ← All Tracks
          </a>
        </div>
        <div className="empty-state-panel">
          <h2>{error || 'Track not found'}</h2>
          <a href="#/tracks" className="btn-primary-link">
            Back to Tracks
          </a>
        </div>
      </div>
    );
  }

  const { track, summary, compound_breakdown, session_trends, top_laps, categories_available } = data;
  const lengthKm = track.length_m ? `${(track.length_m / 1000).toFixed(2)} km` : null;

  // Build SVG geometry for the active trend chart
  const svgW = 860;
  const svgH = 240;
  const pad = { top: 24, right: 28, bottom: 38, left: 68 };
  const plotW = svgW - pad.left - pad.right;
  const plotH = svgH - pad.top - pad.bottom;

  const xFor = (idx: number, count: number): number => {
    if (count <= 1) return pad.left + plotW / 2;
    return pad.left + (idx / (count - 1)) * plotW;
  };

  let yMin = 0;
  let yMax = 10;
  let yTicks: number[] = [];
  let yFor = (_v: number): number => pad.top + plotH / 2;
  let formatYTick = (v: number): string => String(v);

  if (chartPoints.length > 0) {
    if (trendMetric === 'pace') {
      const vals = chartPoints
        .flatMap((p) => [p.best_lap_ms, p.avg_lap_ms])
        .filter((v): v is number => v !== null && v > 0);
      const rawMin = Math.min(...vals);
      const rawMax = Math.max(...vals);
      const span = Math.max(800, rawMax - rawMin);
      yMin = rawMin - span * 0.18;
      yMax = rawMax + span * 0.18;
      // Faster (smaller ms) plotted LOWER, slower HIGHER (standard lap-time chart)
      yFor = (v) => pad.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
      yTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => yMin + t * (yMax - yMin));
      formatYTick = (v) => formatLapTime(Math.round(v));
    } else if (trendMetric === 'finish') {
      const vals = chartPoints
        .flatMap((p) => [p.finish_position, p.grid_position])
        .filter((v): v is number => v !== null && v > 0);
      const rawMax = Math.max(5, ...vals);
      yMin = 1;
      yMax = Math.min(24, rawMax + 1);
      // P1 at the TOP, P20 at the BOTTOM
      yFor = (v) => pad.top + ((v - yMin) / Math.max(1, yMax - yMin)) * plotH;
      const step = yMax <= 6 ? 1 : yMax <= 12 ? 2 : 4;
      yTicks = [1];
      for (let p = step; p < yMax; p += step) {
        if (p > 1) yTicks.push(p);
      }
      if (yTicks[yTicks.length - 1] !== yMax) yTicks.push(yMax);
      formatYTick = (v) => `P${Math.round(v)}`;
    } else if (trendMetric === 'ratings') {
      yMin = 0;
      yMax = 100;
      yFor = (v) => pad.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
      yTicks = [0, 25, 50, 75, 100];
      formatYTick = (v) => `${Math.round(v)}`;
    } else {
      const vals = chartPoints
        .map((p) => p.avg_wear_per_lap_pct)
        .filter((v): v is number => v !== null && v >= 0);
      const rawMax = vals.length > 0 ? Math.max(...vals) : 6;
      yMin = 0;
      yMax = Math.max(3, Math.ceil((rawMax * 1.2) * 2) / 2);
      yFor = (v) => pad.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
      yTicks = [0, 0.25, 0.5, 0.75, 1].map((t) => yMin + t * (yMax - yMin));
      formatYTick = (v) => `${v.toFixed(1)}%`;
    }
  }

  const buildPath = (getter: (r: TrackSessionTrendRow) => number | null): string => {
    const segs: string[] = [];
    chartPoints.forEach((pt, idx) => {
      const val = getter(pt);
      if (val === null) return;
      const cmd = segs.length === 0 ? 'M' : 'L';
      segs.push(`${cmd} ${xFor(idx, chartPoints.length).toFixed(1)} ${yFor(val).toFixed(1)}`);
    });
    return segs.join(' ');
  };

  const activePoint =
    hoveredIdx !== null && chartPoints[hoveredIdx]
      ? chartPoints[hoveredIdx]
      : chartPoints.length > 0
        ? chartPoints[chartPoints.length - 1]
        : null;

  const cornerEntries: Array<{ key: 'fl' | 'fr' | 'rl' | 'rr'; label: string; value: number | null }> = [
    { key: 'fl', label: 'FL', value: summary.avg_corner_wear_per_lap.fl },
    { key: 'fr', label: 'FR', value: summary.avg_corner_wear_per_lap.fr },
    { key: 'rl', label: 'RL', value: summary.avg_corner_wear_per_lap.rl },
    { key: 'rr', label: 'RR', value: summary.avg_corner_wear_per_lap.rr },
  ];
  const maxCornerRate = Math.max(
    1,
    ...cornerEntries.map((c) => c.value ?? 0),
  );

  const sessionsNewestFirst = [...session_trends].reverse();

  return (
    <div className="page-stack track-detail-page">
      {/* Top Bar */}
      <div className="detail-top-nav">
        <a href="#/tracks" className="back-link">
          ← All Tracks
        </a>
        <div className="detail-top-actions">
          {allTracks.length > 1 && (
            <label className="session-switcher-label">
              <span className="sr-only">Switch track</span>
              <select
                className="session-switcher-select"
                value={trackId}
                onChange={(e) => {
                  const nextId = Number.parseInt(e.target.value, 10);
                  if (Number.isFinite(nextId)) {
                    navigateTo({ page: 'track-detail', trackId: nextId });
                  }
                }}
              >
                {allTracks.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name} ({t.session_count} {t.session_count === 1 ? 'session' : 'sessions'})
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            type="button"
            className={`btn-archive-toggle ${includeArchived ? 'active' : ''}`}
            onClick={onToggleIncludeArchived}
          >
            {includeArchived ? 'Hide Archived' : 'Show Archived'}
          </button>
        </div>
      </div>

      {/* Circuit Hero Header */}
      <section className="track-hero-card">
        <div className="track-hero-top">
          <div>
            <div className="track-hero-title-row">
              <h1 className="page-title">{track.name}</h1>
              {summary.has_live_session && <span className="capture-live-pill">LIVE</span>}
              {summary.podiums > 0 && (
                <span className="track-podium-pill">
                  {summary.wins > 0
                    ? `${summary.wins}W · ${summary.podiums} Podiums`
                    : `${summary.podiums} ${summary.podiums === 1 ? 'Podium' : 'Podiums'}`}
                </span>
              )}
            </div>
            <div className="track-hero-meta">
              {track.country && <span>{track.country}</span>}
              {lengthKm && <span>{lengthKm}</span>}
              <span>Est. Pit Loss {track.default_pit_loss_s.toFixed(1)}s</span>
              <span>
                {summary.session_count} {summary.session_count === 1 ? 'session' : 'sessions'} ·{' '}
                {summary.total_laps} player laps
              </span>
            </div>
          </div>

          {categories_available.length > 1 && (
            <div className="sessions-type-pills" role="group" aria-label="Filter track by session category">
              <button
                type="button"
                className={`filter-pill ${category === 'All' ? 'active' : ''}`}
                onClick={() => setCategory('All')}
                aria-pressed={category === 'All'}
              >
                All
              </button>
              {categories_available.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  className={`filter-pill ${category === cat ? 'active' : ''}`}
                  onClick={() => setCategory(cat)}
                  aria-pressed={category === cat}
                >
                  {cat}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* 6 Aggregated Circuit KPI Cards */}
        <div className="track-detail-kpi-grid">
          <div className="track-detail-kpi">
            <span className="kpi-label">Best Lap</span>
            <strong className="kpi-big-val best">{formatLapTime(summary.best_lap_ms)}</strong>
            <span className="kpi-footnote">
              {summary.theoretical_best_ms
                ? `Theoretical ${formatLapTime(summary.theoretical_best_ms)}`
                : summary.best_lap_session_type || '—'}
              {summary.best_lap_compound ? ` · ${summary.best_lap_compound}` : ''}
            </span>
          </div>

          <div className="track-detail-kpi">
            <span className="kpi-label">Avg Clean Pace</span>
            <strong className="kpi-big-val">{formatLapTime(summary.avg_lap_ms)}</strong>
            <span className="kpi-footnote">
              {summary.pace_trend_delta_ms !== null ? (
                <span className={summary.pace_trend_delta_ms <= 0 ? 'trend-pos' : 'trend-neg'}>
                  Trend {formatSignedDeltaMs(summary.pace_trend_delta_ms)}
                </span>
              ) : (
                `${summary.completed_valid_laps} valid laps`
              )}
              {summary.consistency_std_ms !== null
                ? ` · ±${(summary.consistency_std_ms / 1000).toFixed(2)}s`
                : ''}
            </span>
          </div>

          <div className="track-detail-kpi">
            <span className="kpi-label">Avg Finish (Races)</span>
            <strong className="kpi-big-val">
              {summary.avg_finish_position !== null
                ? `P${summary.avg_finish_position.toFixed(1)}`
                : '—'}
            </strong>
            <span className="kpi-footnote">
              {summary.best_finish_position !== null
                ? `Best P${summary.best_finish_position} · ${summary.total_points} pts`
                : 'No race finishes yet'}
              {summary.avg_positions_gained !== null
                ? ` · ${summary.avg_positions_gained >= 0 ? '+' : ''}${summary.avg_positions_gained.toFixed(1)} avg gain`
                : ''}
            </span>
          </div>

          <div className="track-detail-kpi">
            <span className="kpi-label">Avg Tyre Wear</span>
            <strong className="kpi-big-val wear">
              {summary.avg_wear_per_lap_pct !== null
                ? `${summary.avg_wear_per_lap_pct.toFixed(2)}%/L`
                : '—'}
            </strong>
            <span className="kpi-footnote">
              {summary.limiting_corner
                ? `Limiting corner: ${summary.limiting_corner}`
                : 'Insufficient stint wear data'}
            </span>
          </div>

          <div className="track-detail-kpi">
            <span className="kpi-label">Avg Fuel Burn</span>
            <strong className="kpi-big-val">
              {summary.avg_fuel_burn_kg_per_lap !== null
                ? `${summary.avg_fuel_burn_kg_per_lap.toFixed(2)} kg/L`
                : '—'}
            </strong>
            <span className="kpi-footnote">
              {summary.avg_ers_deployed_kj !== null
                ? `Avg ERS ${Math.round(summary.avg_ers_deployed_kj)} kJ/L`
                : summary.top_speed_kph
                  ? `Top Speed ${summary.top_speed_kph} kph`
                  : '—'}
            </span>
          </div>

          <div className="track-detail-kpi">
            <span className="kpi-label">Best Sectors</span>
            <div className="sector-pb-row">
              <span>
                <small>S1</small> {formatSectorTime(summary.best_sector_1_ms)}
              </span>
              <span>
                <small>S2</small> {formatSectorTime(summary.best_sector_2_ms)}
              </span>
              <span>
                <small>S3</small> {formatSectorTime(summary.best_sector_3_ms)}
              </span>
            </div>
            <span className="kpi-footnote">
              {summary.top_speed_kph ? `Speed Trap ${summary.top_speed_kph} kph` : 'Personal best sectors'}
            </span>
          </div>
        </div>
      </section>

      {/* Track Performance Rating Rollups */}
      {(summary.avg_overall_rating != null ||
        summary.avg_consistency_score != null ||
        summary.avg_clean_score != null) && (
        <section className="track-section-card track-ratings-card" aria-label="Track performance ratings">
          <div className="track-section-header">
            <div className="pitwall-title-group">
              <h2>Track Performance Ratings</h2>
              {summary.clean_race_rate_pct != null && (
                <span className="rrc-pill elite">
                  {Math.round(summary.clean_race_rate_pct)}% Clean Races
                </span>
              )}
            </div>
            <button
              type="button"
              className={`rrc-math-toggle ${showRollupMath ? 'active' : ''}`}
              onClick={() => setShowRollupMath((v) => !v)}
              aria-expanded={showRollupMath}
            >
              {showRollupMath ? 'Hide Formulas' : "How it's calculated"}
            </button>
          </div>

          {showRollupMath && (
            <div className="rrc-math-drawer">
              <div className="rrc-math-row">
                <strong>Avg Race Rating</strong>
                <span>Mean weighted Race Rating (35% Consistency, 35% Pace, 20% Clean, 10% Optimal) across rated races at {track.name}.</span>
              </div>
              <div className="rrc-math-row">
                <strong>Avg Consistency</strong>
                <span>Mean Within-Stint CV% rating (Balanced F1 curve: 100 at ≤0.15% CV, −40 pts per +1% CV).</span>
              </div>
              <div className="rrc-math-row">
                <strong>Avg Pace vs Winner</strong>
                <span>Mean race median flying pace gap vs. Race Winner (100 at ≤0%, −20 pts per +1% slower).</span>
              </div>
              <div className="rrc-math-row">
                <strong>Avg Clean Driving</strong>
                <span>Mean stewards discipline score (100 minus penalties, warnings, collisions, invalid laps, peak damage, flashbacks).</span>
              </div>
            </div>
          )}

          <div className="track-ratings-grid">
            <div className="track-rating-tile">
              <span className="kpi-label">Avg Race Rating</span>
              <strong className={`track-rating-num ${getScoreTierClass(summary.avg_overall_rating)}`}>
                {summary.avg_overall_rating != null ? summary.avg_overall_rating.toFixed(1) : '—'}
              </strong>
              <span className="kpi-footnote">
                {summary.race_count > 0 ? `${summary.race_count} ${summary.race_count === 1 ? 'race' : 'races'}` : 'Races only'}
              </span>
            </div>

            <div className="track-rating-tile">
              <span className="kpi-label">Avg Consistency</span>
              <strong className={`track-rating-num ${getScoreTierClass(summary.avg_consistency_score)}`}>
                {summary.avg_consistency_score != null ? summary.avg_consistency_score.toFixed(1) : '—'}
              </strong>
              <span className="kpi-footnote">
                {summary.avg_consistency_cv_pct != null
                  ? `Mean ${summary.avg_consistency_cv_pct.toFixed(2)}% CV`
                  : 'Within-stint steadiness'}
              </span>
            </div>

            <div className="track-rating-tile">
              <span className="kpi-label">Avg Pace vs Winner</span>
              <strong className={`track-rating-num ${getScoreTierClass(summary.avg_pace_score)}`}>
                {summary.avg_pace_score != null ? summary.avg_pace_score.toFixed(1) : '—'}
              </strong>
              <span className="kpi-footnote">
                {summary.avg_pace_gap_to_winner_pct != null
                  ? `${summary.avg_pace_gap_to_winner_pct >= 0 ? '+' : '−'}${Math.abs(summary.avg_pace_gap_to_winner_pct).toFixed(2)}% vs winner`
                  : 'Race pace benchmark'}
              </span>
            </div>

            <div className="track-rating-tile">
              <span className="kpi-label">Avg Clean Driving</span>
              <strong className={`track-rating-num ${getScoreTierClass(summary.avg_clean_score)}`}>
                {summary.avg_clean_score != null ? summary.avg_clean_score.toFixed(1) : '—'}
              </strong>
              <span className="kpi-footnote">
                {summary.avg_optimal_score != null
                  ? `Optimal exec ${summary.avg_optimal_score.toFixed(0)}/100`
                  : 'Stewards discipline'}
              </span>
            </div>

            <div className="track-rating-tile">
              <span className="kpi-label">Avg Lap 1 Launch</span>
              <strong
                className={`track-rating-num ${
                  summary.avg_lap_1_gain != null
                    ? summary.avg_lap_1_gain > 0
                      ? 'elite'
                      : summary.avg_lap_1_gain < 0
                        ? 'low'
                        : 'muted'
                    : 'muted'
                }`}
              >
                {summary.avg_lap_1_gain != null
                  ? `${summary.avg_lap_1_gain > 0 ? '+' : ''}${summary.avg_lap_1_gain.toFixed(1)}`
                  : '—'}
              </strong>
              <span className="kpi-footnote">
                {summary.avg_net_overtakes != null
                  ? `Net overtakes ${summary.avg_net_overtakes > 0 ? '+' : ''}${summary.avg_net_overtakes.toFixed(1)}/race`
                  : 'Grid → End of Lap 1'}
              </span>
            </div>
          </div>
        </section>
      )}

      {/* Interactive Trend Chart Panel */}
      <section className="track-section-card" aria-label="Track performance trends">
        <div className="track-section-header">
          <div className="pitwall-title-group">
            <h2>Session Trend Analysis</h2>
            {chartPoints.length === 1 && (
              <span className="trend-single-note">
                1 session recorded — add more sessions to plot progression
              </span>
            )}
          </div>
          <div className="wear-target-group" role="group" aria-label="Trend chart metric">
            <button
              type="button"
              className={`wear-target-btn ${trendMetric === 'pace' ? 'active' : ''}`}
              onClick={() => setTrendMetric('pace')}
              aria-pressed={trendMetric === 'pace'}
            >
              Lap Times
            </button>
            <button
              type="button"
              className={`wear-target-btn ${trendMetric === 'finish' ? 'active' : ''}`}
              onClick={() => setTrendMetric('finish')}
              aria-pressed={trendMetric === 'finish'}
            >
              Race Finish
            </button>
            <button
              type="button"
              className={`wear-target-btn ${trendMetric === 'ratings' ? 'active' : ''}`}
              onClick={() => setTrendMetric('ratings')}
              aria-pressed={trendMetric === 'ratings'}
            >
              Ratings
            </button>
            <button
              type="button"
              className={`wear-target-btn ${trendMetric === 'wear' ? 'active' : ''}`}
              onClick={() => setTrendMetric('wear')}
              aria-pressed={trendMetric === 'wear'}
            >
              Tyre Wear
            </button>
          </div>
        </div>

        {chartPoints.length === 0 ? (
          <div className="pitwall-empty">
            {trendMetric === 'finish'
              ? `No race finish positions recorded at ${track.name} for this filter yet.`
              : trendMetric === 'ratings'
                ? `No performance ratings recorded at ${track.name} for this filter yet.`
                : `No ${trendMetric === 'pace' ? 'completed lap time' : 'tyre wear'} trend data recorded yet.`}
          </div>
        ) : (
          <div className="track-trend-chart-wrap">
            {/* Direct Readout Bar for Hovered / Latest Point */}
            {activePoint && (
              <div className="trend-readout-strip">
                <a href={`#/sessions/${activePoint.session_id}`} className="trend-readout-session">
                  <strong>{activePoint.label}</strong>
                  <span>{formatSessionDate(activePoint.started_at)}</span>
                </a>
                {trendMetric === 'pace' && (
                  <div className="trend-readout-metrics">
                    <span className="readout-chip best">
                      Best {formatLapTime(activePoint.best_lap_ms)}
                    </span>
                    <span className="readout-chip avg">
                      Avg {formatLapTime(activePoint.avg_lap_ms)}
                    </span>
                    <span className="readout-chip muted">{activePoint.weather}</span>
                  </div>
                )}
                {trendMetric === 'finish' && (
                  <div className="trend-readout-metrics">
                    <span className="readout-chip pos">
                      Finish P{activePoint.finish_position ?? '—'}
                    </span>
                    {activePoint.grid_position !== null && (
                      <span className="readout-chip avg">Grid P{activePoint.grid_position}</span>
                    )}
                    {activePoint.positions_gained !== null && (
                      <span
                        className={`readout-chip ${
                          activePoint.positions_gained >= 0 ? 'pos' : 'neg'
                        }`}
                      >
                        {activePoint.positions_gained >= 0 ? '+' : ''}
                        {activePoint.positions_gained} pos
                      </span>
                    )}
                  </div>
                )}
                {trendMetric === 'ratings' && (
                  <div className="trend-readout-metrics">
                    {activePoint.overall_rating != null && (
                      <span className="readout-chip pos">
                        Overall {activePoint.overall_rating}
                      </span>
                    )}
                    {activePoint.consistency_score != null && (
                      <span className="readout-chip avg">
                        Consist {activePoint.consistency_score}
                      </span>
                    )}
                    {activePoint.pace_score != null && (
                      <span className="readout-chip best">
                        Pace {activePoint.pace_score}
                      </span>
                    )}
                    {activePoint.clean_score != null && (
                      <span className="readout-chip muted">
                        Clean {activePoint.clean_score}
                      </span>
                    )}
                  </div>
                )}
                {trendMetric === 'wear' && (
                  <div className="trend-readout-metrics">
                    <span className="readout-chip wear">
                      Wear{' '}
                      {activePoint.avg_wear_per_lap_pct !== null
                        ? `${activePoint.avg_wear_per_lap_pct.toFixed(2)}%/L`
                        : '—'}
                    </span>
                    {activePoint.avg_fuel_burn_kg_per_lap !== null && (
                      <span className="readout-chip avg">
                        Fuel {activePoint.avg_fuel_burn_kg_per_lap.toFixed(2)} kg/L
                      </span>
                    )}
                    {activePoint.compounds_used.length > 0 && (
                      <span className="readout-chip muted">
                        {activePoint.compounds_used.join(' → ')}
                      </span>
                    )}
                  </div>
                )}
              </div>
            )}

            <svg
              className="track-trend-svg"
              viewBox={`0 0 ${svgW} ${svgH}`}
              role="img"
              aria-label={`${track.name} ${trendMetric} trend chart`}
            >
              {/* Horizontal Gridlines & Y-Axis Labels */}
              {yTicks.map((tickVal, i) => {
                const y = yFor(tickVal);
                return (
                  <g key={i}>
                    <line
                      x1={pad.left}
                      y1={y}
                      x2={svgW - pad.right}
                      y2={y}
                      stroke="rgba(255,255,255,0.08)"
                      strokeDasharray={i === 0 ? undefined : '3 4'}
                    />
                    <text
                      x={pad.left - 10}
                      y={y + 4}
                      textAnchor="end"
                      fill="#94a3b8"
                      fontSize="11"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {formatYTick(tickVal)}
                    </text>
                  </g>
                );
              })}

              {/* Series Lines */}
              {trendMetric === 'pace' && (
                <>
                  <path
                    d={buildPath((r) => r.avg_lap_ms)}
                    fill="none"
                    stroke="#38bdf8"
                    strokeWidth="2.2"
                    strokeDasharray="6 4"
                    opacity="0.85"
                  />
                  <path
                    d={buildPath((r) => r.best_lap_ms)}
                    fill="none"
                    stroke="#a855f7"
                    strokeWidth="2.8"
                  />
                </>
              )}

              {trendMetric === 'finish' && (
                <>
                  <path
                    d={buildPath((r) => r.grid_position)}
                    fill="none"
                    stroke="#64748b"
                    strokeWidth="2"
                    strokeDasharray="5 4"
                  />
                  <path
                    d={buildPath((r) => r.finish_position)}
                    fill="none"
                    stroke="#00ff87"
                    strokeWidth="2.8"
                  />
                </>
              )}

              {trendMetric === 'ratings' && (
                <>
                  <path
                    d={buildPath((r) => r.pace_score ?? null)}
                    fill="none"
                    stroke="#a855f7"
                    strokeWidth="2"
                    strokeDasharray="5 4"
                    opacity="0.85"
                  />
                  <path
                    d={buildPath((r) => r.consistency_score ?? null)}
                    fill="none"
                    stroke="#38bdf8"
                    strokeWidth="2.2"
                    strokeDasharray="6 4"
                    opacity="0.9"
                  />
                  <path
                    d={buildPath((r) => r.overall_rating ?? r.consistency_score ?? null)}
                    fill="none"
                    stroke="#00ff87"
                    strokeWidth="2.8"
                  />
                </>
              )}

              {trendMetric === 'wear' && (
                <path
                  d={buildPath((r) => r.avg_wear_per_lap_pct)}
                  fill="none"
                  stroke="#fbbf24"
                  strokeWidth="2.8"
                />
              )}

              {/* Data Points & X-Axis Labels */}
              {chartPoints.map((pt, idx) => {
                const cx = xFor(idx, chartPoints.length);
                const isHovered = hoveredIdx === idx;
                const primaryVal =
                  trendMetric === 'pace'
                    ? pt.best_lap_ms
                    : trendMetric === 'finish'
                      ? pt.finish_position
                      : trendMetric === 'ratings'
                        ? (pt.overall_rating ?? pt.consistency_score ?? null)
                        : pt.avg_wear_per_lap_pct;
                const secondaryVal =
                  trendMetric === 'pace'
                    ? pt.avg_lap_ms
                    : trendMetric === 'finish'
                      ? pt.grid_position
                      : trendMetric === 'ratings'
                        ? (pt.overall_rating != null ? (pt.consistency_score ?? null) : null)
                        : null;
                const tertiaryVal =
                  trendMetric === 'ratings' ? (pt.pace_score ?? null) : null;

                return (
                  <g
                    key={pt.session_id}
                    className="trend-point-group"
                    onMouseEnter={() => setHoveredIdx(idx)}
                    onClick={() =>
                      navigateTo({
                        page: 'session-detail',
                        sessionId: pt.session_id,
                        tab: trendMetric === 'ratings' || trendMetric === 'finish' ? 'results' : 'laps',
                      })
                    }
                  >
                    {isHovered && (
                      <line
                        x1={cx}
                        y1={pad.top}
                        x2={cx}
                        y2={pad.top + plotH}
                        stroke="rgba(255,255,255,0.22)"
                        strokeDasharray="3 3"
                      />
                    )}
                    {tertiaryVal !== null && (
                      <circle
                        cx={cx}
                        cy={yFor(tertiaryVal)}
                        r={isHovered ? 5 : 3.5}
                        fill="#a855f7"
                        stroke="#0f111a"
                        strokeWidth="1.5"
                      />
                    )}
                    {secondaryVal !== null && (
                      <circle
                        cx={cx}
                        cy={yFor(secondaryVal)}
                        r={isHovered ? 5.5 : 4}
                        fill={trendMetric === 'pace' || trendMetric === 'ratings' ? '#38bdf8' : '#94a3b8'}
                        stroke="#0f111a"
                        strokeWidth="1.5"
                      />
                    )}
                    {primaryVal !== null && (
                      <>
                        <circle
                          cx={cx}
                          cy={yFor(primaryVal)}
                          r={isHovered ? 7 : 5}
                          fill={
                            trendMetric === 'pace'
                              ? '#a855f7'
                              : trendMetric === 'finish' || trendMetric === 'ratings'
                                ? '#00ff87'
                                : '#fbbf24'
                          }
                          stroke="#0f111a"
                          strokeWidth="2"
                        />
                        <text
                          x={cx}
                          y={yFor(primaryVal) - 11}
                          textAnchor="middle"
                          fill="#e2e8f0"
                          fontSize="11"
                          fontWeight="700"
                          fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                        >
                          {trendMetric === 'pace'
                            ? formatLapTime(primaryVal)
                            : trendMetric === 'finish'
                              ? `P${primaryVal}`
                              : trendMetric === 'ratings'
                                ? `${Math.round(primaryVal)}`
                                : `${primaryVal.toFixed(2)}%`}
                        </text>
                      </>
                    )}
                    {/* Wide invisible hit target for easy hover/click */}
                    <rect
                      x={cx - 24}
                      y={pad.top}
                      width={48}
                      height={plotH}
                      fill="transparent"
                    />
                    <text
                      x={cx}
                      y={svgH - 12}
                      textAnchor="middle"
                      fill={isHovered ? '#f8fafc' : '#94a3b8'}
                      fontSize="11"
                      fontWeight={isHovered ? '700' : '500'}
                    >
                      {pt.session_type.replace('Short ', '').slice(0, 10)} ·{' '}
                      {shortAxisDate(pt.started_at, `#${pt.session_id}`)}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
        )}
      </section>

      {/* Compound Durability & 4-Corner Tyre Wear Profile */}
      <div className="track-two-col">
        <section className="track-section-card" aria-label="Compound wear breakdown">
          <div className="track-section-header">
            <h2>Tyre Compound Profile</h2>
            <span className="pitwall-session-meta">Estimated life to 70% wear</span>
          </div>

          {compound_breakdown.length === 0 ? (
            <div className="pitwall-empty">No compound wear data recorded at this track yet.</div>
          ) : (
            <div className="laps-table-wrap">
              <table className="laps-table track-compound-table">
                <thead>
                  <tr>
                    <th scope="col">Compound</th>
                    <th scope="col">Laps</th>
                    <th scope="col">Best Lap</th>
                    <th scope="col">Avg Pace</th>
                    <th scope="col">Wear / Lap</th>
                    <th scope="col">Est. Stint (70%)</th>
                  </tr>
                </thead>
                <tbody>
                  {compound_breakdown.map((c) => (
                    <tr key={c.compound}>
                      <td>
                        <span className={`tyre-badge ${getTyreBadgeClass(c.compound)}`}>
                          {c.compound}
                        </span>
                      </td>
                      <td className="mono-cell">{c.laps_count}</td>
                      <td className="mono-cell best-cell">{formatLapTime(c.best_lap_ms)}</td>
                      <td className="mono-cell">{formatLapTime(c.avg_lap_ms)}</td>
                      <td className="mono-cell wear-cell">
                        {c.avg_wear_per_lap_pct !== null
                          ? `${c.avg_wear_per_lap_pct.toFixed(2)}%`
                          : '—'}
                        {c.limiting_corner && (
                          <span className="limiting-mini-tag">{c.limiting_corner}</span>
                        )}
                      </td>
                      <td className="mono-cell">
                        {c.estimated_laps_to_70_pct !== null
                          ? `~${c.estimated_laps_to_70_pct.toFixed(1)} L`
                          : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="track-section-card" aria-label="Four-corner wear balance">
          <div className="track-section-header">
            <h2>4-Corner Wear Balance</h2>
            {summary.limiting_corner && (
              <span className="limiting-tag">LIMITING: {summary.limiting_corner}</span>
            )}
          </div>

          <div className="track-corner-grid">
            {cornerEntries.map((c) => {
              const isLimiting = summary.limiting_corner === c.label;
              const pct = c.value !== null ? Math.min(100, (c.value / maxCornerRate) * 100) : 0;
              return (
                <div
                  key={c.key}
                  className={`track-corner-box ${isLimiting ? 'is-limiting' : ''}`}
                >
                  <div className="track-corner-top">
                    <span className="corner-name">
                      {c.label}
                      {isLimiting && <span className="limiting-tag">MAX</span>}
                    </span>
                    <strong className="track-corner-val">
                      {c.value !== null ? `${c.value.toFixed(2)}%/L` : '—'}
                    </strong>
                  </div>
                  <div className="corner-bar-track">
                    <div
                      className={`corner-bar-fill ${isLimiting ? 'warn' : 'ok'}`}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>

      {/* All Sessions at Track */}
      <section className="track-section-card" aria-label={`Sessions at ${track.name}`}>
        <div className="track-section-header">
          <h2>
            Sessions at {track.name} ({sessionsNewestFirst.length})
          </h2>
        </div>

        <div className="laps-table-wrap">
          <table className="laps-table track-sessions-table">
            <thead>
              <tr>
                <th scope="col">Session</th>
                <th scope="col">Date</th>
                <th scope="col">Result</th>
                <th scope="col">Rating</th>
                <th scope="col">Consist.</th>
                <th scope="col">Best Lap</th>
                <th scope="col">Avg Pace</th>
                <th scope="col">Wear / Lap</th>
                <th scope="col">Fuel / Lap</th>
                <th scope="col">Compounds</th>
                <th scope="col">Laps</th>
              </tr>
            </thead>
            <tbody>
              {sessionsNewestFirst.map((s) => (
                <tr
                  key={s.session_id}
                  className="clickable-row"
                  onClick={() =>
                    navigateTo({ page: 'session-detail', sessionId: s.session_id, tab: 'laps' })
                  }
                >
                  <td>
                    <a href={`#/sessions/${s.session_id}`} className="track-table-link">
                      <strong>{s.custom_name || s.session_type}</strong>
                      {s.custom_name && <span className="track-table-sub">{s.session_type}</span>}
                    </a>
                  </td>
                  <td className="muted-cell">{formatSessionDate(s.started_at)}</td>
                  <td className="mono-cell">
                    {s.finish_position !== null ? (
                      <>
                        <span className={`track-pos-pill ${s.is_race && s.finish_position <= 3 ? 'podium' : ''}`}>
                          P{s.finish_position}
                        </span>
                        {s.grid_position !== null && (
                          <span className="muted-inline"> (G{s.grid_position})</span>
                        )}
                      </>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td className="mono-cell">
                    {s.overall_rating != null ? (
                      <span className={`track-rating-pill ${getScoreTierClass(s.overall_rating)}`}>
                        {s.overall_rating}
                      </span>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td className="mono-cell">
                    {s.consistency_score != null ? (
                      <span className={`score-text ${getScoreTierClass(s.consistency_score)}`}>
                        {s.consistency_score}
                      </span>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td className="mono-cell best-cell">{formatLapTime(s.best_lap_ms)}</td>
                  <td className="mono-cell">{formatLapTime(s.avg_lap_ms)}</td>
                  <td className="mono-cell wear-cell">
                    {s.avg_wear_per_lap_pct !== null ? `${s.avg_wear_per_lap_pct.toFixed(2)}%` : '—'}
                  </td>
                  <td className="mono-cell">
                    {s.avg_fuel_burn_kg_per_lap !== null
                      ? `${s.avg_fuel_burn_kg_per_lap.toFixed(2)} kg`
                      : '—'}
                  </td>
                  <td>
                    <div className="compounds-inline">
                      {s.compounds_used.length > 0
                        ? s.compounds_used.map((c) => (
                            <span
                              key={c}
                              className={`track-compound-chip ${getTyreBadgeClass(c)}`}
                            >
                              {c}
                            </span>
                          ))
                        : '—'}
                    </div>
                  </td>
                  <td className="mono-cell">{s.lap_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Top Fastest Laps Leaderboard at Track */}
      {top_laps.length > 0 && (
        <section className="track-section-card" aria-label={`Fastest laps at ${track.name}`}>
          <div className="track-section-header">
            <h2>Top {top_laps.length} Laps at {track.name}</h2>
          </div>

          <div className="laps-table-wrap">
            <table className="laps-table">
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">Lap Time</th>
                  <th scope="col">Delta</th>
                  <th scope="col">S1</th>
                  <th scope="col">S2</th>
                  <th scope="col">S3</th>
                  <th scope="col">Tyre</th>
                  <th scope="col">Top Speed</th>
                  <th scope="col">Session</th>
                </tr>
              </thead>
              <tbody>
                {top_laps.map((lp) => (
                  <tr
                    key={lp.lap_id}
                    className="clickable-row"
                    onClick={() =>
                      navigateTo({
                        page: 'session-detail',
                        sessionId: lp.session_id,
                        tab: 'telemetry',
                      })
                    }
                  >
                    <td className="mono-cell">{lp.rank}</td>
                    <td className={`mono-cell ${lp.rank === 1 ? 'best-cell' : ''}`}>
                      <strong>{formatLapTime(lp.lap_time_ms)}</strong>
                    </td>
                    <td className="mono-cell muted-cell">
                      {lp.rank === 1 ? 'PB' : `+${(lp.delta_to_best_ms / 1000).toFixed(3)}s`}
                    </td>
                    <td className="mono-cell">{formatSectorTime(lp.sector_1_ms)}</td>
                    <td className="mono-cell">{formatSectorTime(lp.sector_2_ms)}</td>
                    <td className="mono-cell">{formatSectorTime(lp.sector_3_ms)}</td>
                    <td>
                      {lp.tyre_compound ? (
                        <span className={`tyre-badge ${getTyreBadgeClass(lp.tyre_compound)}`}>
                          {lp.tyre_compound}
                        </span>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="mono-cell">
                      {lp.top_speed_kph !== null ? `${lp.top_speed_kph} kph` : '—'}
                    </td>
                    <td>
                      <a
                        href={`#/sessions/${lp.session_id}/telemetry`}
                        className="track-table-link"
                      >
                        {lp.session_label} · L{lp.lap_num}
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
