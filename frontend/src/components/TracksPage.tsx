import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  API_BASE,
  formatLapTime,
  formatSessionDate,
  getScoreTierClass,
  getTyreBadgeClass,
  type StatusData,
  type TrackSummaryData,
} from '../types';
import { useVisibilityInterval } from '../hooks/useVisibilityInterval';
import './TracksPage.css';

interface TracksPageProps {
  status: StatusData | null;
  includeArchived: boolean;
  onToggleIncludeArchived: () => void;
}

type SortKey = 'recent' | 'rating' | 'sessions' | 'laps' | 'finish' | 'wear';

const CATEGORY_OPTIONS = ['All', 'Race', 'Qualifying', 'Practice', 'Time Trial'] as const;

export function TracksPage({
  status,
  includeArchived,
  onToggleIncludeArchived,
}: TracksPageProps) {
  const [tracks, setTracks] = useState<TrackSummaryData[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [search, setSearch] = useState<string>('');
  const [category, setCategory] = useState<string>('All');
  const [sortBy, setSortBy] = useState<SortKey>('recent');
  const abortRef = useRef<AbortController | null>(null);

  const fetchTracks = useCallback(
    async (isInitial: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      if (isInitial) setLoading(true);
      try {
        const params = new URLSearchParams();
        if (includeArchived) params.set('include_archived', 'true');
        if (category !== 'All') params.set('category', category);
        const qs = params.toString() ? `?${params.toString()}` : '';
        const res = await fetch(`${API_BASE}/api/tracks${qs}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (res.ok) {
          setTracks(await res.json());
        }
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          // Retain last data on transient hiccup
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    },
    [includeArchived, category],
  );

  useEffect(() => {
    fetchTracks(true);
    return () => abortRef.current?.abort();
  }, [fetchTracks]);

  useVisibilityInterval(() => fetchTracks(false), 5000);

  const filteredTracks = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = tracks.filter((t) => {
      if (!q) return true;
      return (
        t.name.toLowerCase().includes(q) ||
        (t.country ?? '').toLowerCase().includes(q) ||
        t.slug.toLowerCase().includes(q)
      );
    });

    const sorted = [...list];
    sorted.sort((a, b) => {
      switch (sortBy) {
        case 'rating': {
          const ra = a.avg_overall_rating ?? -1;
          const rb = b.avg_overall_rating ?? -1;
          return rb - ra || (b.avg_consistency_score ?? -1) - (a.avg_consistency_score ?? -1);
        }
        case 'sessions':
          return b.session_count - a.session_count || b.total_laps - a.total_laps;
        case 'laps':
          return b.total_laps - a.total_laps || b.session_count - a.session_count;
        case 'finish': {
          const fa = a.avg_finish_position ?? 999;
          const fb = b.avg_finish_position ?? 999;
          return fa - fb || b.race_count - a.race_count;
        }
        case 'wear': {
          const wa = a.avg_wear_per_lap_pct ?? -1;
          const wb = b.avg_wear_per_lap_pct ?? -1;
          return wb - wa;
        }
        case 'recent':
        default:
          return (b.last_session_id ?? 0) - (a.last_session_id ?? 0);
      }
    });
    return sorted;
  }, [tracks, search, sortBy]);

  const totals = useMemo(() => {
    const totalSessions = tracks.reduce((acc, t) => acc + t.session_count, 0);
    const totalLaps = tracks.reduce((acc, t) => acc + t.total_laps, 0);
    const races = tracks.reduce((acc, t) => acc + t.race_count, 0);
    const podiums = tracks.reduce((acc, t) => acc + t.podiums, 0);
    return { totalSessions, totalLaps, races, podiums };
  }, [tracks]);

  return (
    <div className="page-stack tracks-page">
      <div className="page-header">
        <div className="sessions-header-title-row">
          <h1 className="page-title">Tracks</h1>
          <div className="view-mode-switch" role="group" aria-label="Session view mode">
            <a href="#/sessions" className="view-mode-btn">
              All Sessions
            </a>
            <a href="#/tracks" className="view-mode-btn active" aria-current="page">
              By Track
            </a>
          </div>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className={`btn-archive-toggle ${includeArchived ? 'active' : ''}`}
            onClick={onToggleIncludeArchived}
          >
            {includeArchived ? 'Hide Archived' : 'Show Archived'}
          </button>
          <a href="#/live" className="btn-primary-link">
            <span className="live-dot-inline" aria-hidden="true" />
            Live Pit Wall
          </a>
        </div>
      </div>

      {/* Track Directory Summary Strip */}
      <section className="overview-strip" aria-label="Track overview">
        <div className="overview-metric">
          <span className="overview-label">Circuits Driven</span>
          <strong className="overview-value">{tracks.length}</strong>
        </div>
        <div className="overview-metric">
          <span className="overview-label">Sessions</span>
          <strong className="overview-value">
            {category === 'All' && status ? status.counts.sessions : totals.totalSessions}
          </strong>
        </div>
        <div className="overview-metric">
          <span className="overview-label">Player Laps</span>
          <strong className="overview-value">{totals.totalLaps}</strong>
        </div>
        <div className="overview-metric accent">
          <span className="overview-label">Races / Podiums</span>
          <strong className="overview-value">
            {totals.races}
            {totals.podiums > 0 ? ` · ${totals.podiums} 🏆` : ''}
          </strong>
        </div>
      </section>

      {/* Filter & Sort Bar */}
      <div className="sessions-filter-bar tracks-filter-bar">
        <input
          type="search"
          className="sessions-search-input"
          placeholder="Search circuits..."
          aria-label="Filter tracks"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />

        <div className="sessions-type-pills" role="group" aria-label="Filter by session category">
          {CATEGORY_OPTIONS.map((opt) => (
            <button
              key={opt}
              type="button"
              className={`filter-pill ${category === opt ? 'active' : ''}`}
              onClick={() => setCategory(opt)}
              aria-pressed={category === opt}
            >
              {opt}
            </button>
          ))}
        </div>

        <label className="tracks-sort-control">
          <span className="tracks-sort-label">Sort</span>
          <select
            className="tracks-sort-select"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as SortKey)}
          >
            <option value="recent">Most Recent</option>
            <option value="rating">Highest Race Rating</option>
            <option value="sessions">Most Sessions</option>
            <option value="laps">Most Laps</option>
            <option value="finish">Best Avg Finish</option>
            <option value="wear">Highest Tyre Wear</option>
          </select>
        </label>
      </div>

      {loading ? (
        <div className="empty-state-panel">Aggregating track analytics...</div>
      ) : filteredTracks.length === 0 ? (
        <div className="empty-state-panel">
          <h2>{tracks.length === 0 ? 'No track data matching this filter' : 'No matching circuits'}</h2>
          <p>
            {category !== 'All'
              ? `No ${category} sessions recorded yet. Switch back to All categories to see every circuit.`
              : 'Record a session from PS5 and circuits will aggregate automatically here.'}
          </p>
          {category !== 'All' && (
            <button type="button" className="btn-primary-link" onClick={() => setCategory('All')}>
              Show All Categories
            </button>
          )}
        </div>
      ) : (
        <section className="tracks-grid" aria-label="Aggregated circuits">
          {filteredTracks.map((track) => {
            const lengthKm = track.length_m ? `${(track.length_m / 1000).toFixed(2)} km` : null;
            const compoundEntries = Object.entries(track.avg_wear_by_compound || {});
            const previewSessions = track.sessions.slice(0, 3);
            const remainingSessions = Math.max(0, track.sessions.length - previewSessions.length);

            return (
              <article key={track.id} className="track-card">
                <a href={`#/tracks/${track.id}`} className="track-card-main-link">
                  <div className="track-card-header">
                    <div className="track-card-title-block">
                      <h2 className="track-card-name">{track.name}</h2>
                      <div className="track-card-meta">
                        {track.country && <span>{track.country}</span>}
                        {lengthKm && <span>{lengthKm}</span>}
                        <span>
                          {track.session_count} {track.session_count === 1 ? 'session' : 'sessions'}
                        </span>
                        <span>{track.total_laps} laps</span>
                      </div>
                    </div>
                    <div className="track-card-badges">
                      {track.has_live_session && <span className="capture-live-pill">LIVE</span>}
                      {track.avg_overall_rating !== null && track.avg_overall_rating !== undefined && (
                        <span
                          className={`track-rating-pill ${getScoreTierClass(track.avg_overall_rating)}`}
                          title={`Avg Race Rating: ${track.avg_overall_rating}/100${
                            track.avg_consistency_score != null
                              ? ` · Avg Consistency: ${track.avg_consistency_score}`
                              : ''
                          }`}
                        >
                          RTG {Math.round(track.avg_overall_rating)}
                        </span>
                      )}
                      {track.podiums > 0 && (
                        <span className="track-podium-pill">
                          {track.wins > 0
                            ? `${track.wins}W · ${track.podiums} POD`
                            : `${track.podiums} POD`}
                        </span>
                      )}
                    </div>
                  </div>

                  {/* Aggregated Track KPIs */}
                  <div className="track-kpi-grid">
                    <div className="track-kpi">
                      <span className="session-stat-label">Best Lap</span>
                      <strong className="track-kpi-val best">
                        {formatLapTime(track.best_lap_ms)}
                      </strong>
                      <span className="track-kpi-sub">
                        {track.theoretical_best_ms
                          ? `Theo ${formatLapTime(track.theoretical_best_ms)}`
                          : track.best_lap_session_type || '—'}
                      </span>
                    </div>

                    <div className="track-kpi">
                      <span className="session-stat-label">Avg Pace</span>
                      <strong className="track-kpi-val">
                        {formatLapTime(track.avg_lap_ms)}
                      </strong>
                      <span className="track-kpi-sub">
                        {track.top_speed_kph ? `Top ${track.top_speed_kph} kph` : `${track.completed_valid_laps} clean laps`}
                      </span>
                    </div>

                    <div className="track-kpi">
                      <span className="session-stat-label">Avg Finish</span>
                      <strong className="track-kpi-val">
                        {track.avg_finish_position !== null
                          ? `P${track.avg_finish_position.toFixed(1)}`
                          : '—'}
                      </strong>
                      <span className="track-kpi-sub">
                        {track.best_finish_position !== null
                          ? `Best P${track.best_finish_position}${
                              track.avg_positions_gained !== null
                                ? ` · ${track.avg_positions_gained >= 0 ? '+' : ''}${track.avg_positions_gained.toFixed(1)} pos`
                                : ''
                            }`
                          : track.race_count === 0
                            ? 'No races yet'
                            : '—'}
                      </span>
                    </div>

                    <div className="track-kpi">
                      <span className="session-stat-label">Avg Wear / Lap</span>
                      <strong className="track-kpi-val wear">
                        {track.avg_wear_per_lap_pct !== null
                          ? `${track.avg_wear_per_lap_pct.toFixed(2)}%`
                          : '—'}
                      </strong>
                      <span className="track-kpi-sub">
                        {track.limiting_corner ? `Limit ${track.limiting_corner}` : ''}
                        {track.limiting_corner && track.avg_fuel_burn_kg_per_lap ? ' · ' : ''}
                        {track.avg_fuel_burn_kg_per_lap !== null
                          ? `${track.avg_fuel_burn_kg_per_lap.toFixed(2)} kg/L`
                          : !track.limiting_corner
                            ? '—'
                            : ''}
                      </span>
                    </div>
                  </div>

                  {/* Per-Compound Wear Mini Pills */}
                  {compoundEntries.length > 0 && (
                    <div className="track-compound-strip">
                      {compoundEntries.map(([comp, rate]) => (
                        <span
                          key={comp}
                          className={`track-compound-chip ${getTyreBadgeClass(comp)}`}
                        >
                          <strong>{comp}</strong> {rate.toFixed(2)}%/L
                        </span>
                      ))}
                    </div>
                  )}
                </a>

                {/* Inline Recent Sessions at this Track */}
                {previewSessions.length > 0 && (
                  <div className="track-sessions-preview">
                    {previewSessions.map((sess) => (
                      <a
                        key={sess.session_id}
                        href={`#/sessions/${sess.session_id}`}
                        className="track-session-row-link"
                      >
                        <div className="track-session-row-left">
                          <span className="track-session-type-tag">{sess.session_type}</span>
                          {sess.custom_name && (
                            <span className="track-session-custom-name">{sess.custom_name}</span>
                          )}
                          <span className="track-session-date">
                            {formatSessionDate(sess.started_at)}
                          </span>
                        </div>
                        <div className="track-session-row-right">
                          {sess.is_race && sess.finish_position !== null && (
                            <span className={`track-pos-pill ${sess.finish_position <= 3 ? 'podium' : ''}`}>
                              P{sess.finish_position}
                            </span>
                          )}
                          <span className="track-row-laptime">
                            {formatLapTime(sess.best_lap_ms)}
                          </span>
                          <span className="track-row-laps">{sess.lap_count}L</span>
                        </div>
                      </a>
                    ))}
                  </div>
                )}

                <div className="track-card-footer">
                  <span className="track-card-more">
                    {remainingSessions > 0 ? `+${remainingSessions} older sessions` : ''}
                  </span>
                  <a href={`#/tracks/${track.id}`} className="session-card-cta">
                    Track Analytics &amp; Trends →
                  </a>
                </div>
              </article>
            );
          })}
        </section>
      )}
    </div>
  );
}
