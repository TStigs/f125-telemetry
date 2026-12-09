import { useMemo, useState } from 'react';
import {
  formatLapTime,
  formatSessionDate,
  type SessionData,
  type StatusData,
} from '../types';
import './SessionsPage.css';

interface SessionsPageProps {
  sessions: SessionData[];
  status: StatusData | null;
  loading: boolean;
  includeArchived: boolean;
  onToggleIncludeArchived: () => void;
}

export function SessionsPage({
  sessions,
  status,
  loading,
  includeArchived,
  onToggleIncludeArchived,
}: SessionsPageProps) {
  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState<string>('all');

  const sessionTypes = useMemo(() => {
    const types = Array.from(new Set(sessions.map((s) => s.session_type).filter(Boolean)));
    return types;
  }, [sessions]);

  const filteredSessions = useMemo(() => {
    const q = search.trim().toLowerCase();
    return sessions.filter((s) => {
      if (typeFilter !== 'all' && s.session_type !== typeFilter) return false;
      if (!q) return true;
      return (
        s.track_name.toLowerCase().includes(q) ||
        s.session_type.toLowerCase().includes(q) ||
        s.event_name.toLowerCase().includes(q) ||
        (s.custom_name ?? '').toLowerCase().includes(q)
      );
    });
  }, [sessions, search, typeFilter]);

  return (
    <div className="page-stack sessions-page">
      <div className="page-header">
        <div className="sessions-header-title-row">
          <h1 className="page-title">Sessions</h1>
          <div className="view-mode-switch" role="group" aria-label="Session view mode">
            <a href="#/sessions" className="view-mode-btn active" aria-current="page">
              All Sessions
            </a>
            <a href="#/tracks" className="view-mode-btn">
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

      {status && (
        <section className="overview-strip" aria-label="Database summary">
          <div className="overview-metric">
            <span className="overview-label">Sessions</span>
            <strong className="overview-value">{status.counts.sessions}</strong>
          </div>
          <div className="overview-metric">
            <span className="overview-label">Recorded Laps</span>
            <strong className="overview-value">{status.counts.laps}</strong>
          </div>
          <div className="overview-metric">
            <span className="overview-label">Tyre Stints</span>
            <strong className="overview-value">{status.counts.tyre_stints ?? 0}</strong>
          </div>
          <div className="overview-metric accent">
            <span className="overview-label">Telemetry Frames</span>
            <strong className="overview-value">
              {status.counts.telemetry_frames.toLocaleString()}
            </strong>
          </div>
        </section>
      )}

      {sessions.length > 3 && (
        <div className="sessions-filter-bar">
          <input
            type="search"
            className="sessions-search-input"
            placeholder="Filter by track, event, or session..."
            aria-label="Filter sessions"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {sessionTypes.length > 1 && (
            <div className="sessions-type-pills" role="group" aria-label="Filter by session type">
              <button
                type="button"
                className={`filter-pill ${typeFilter === 'all' ? 'active' : ''}`}
                onClick={() => setTypeFilter('all')}
              >
                All
              </button>
              {sessionTypes.map((st) => (
                <button
                  key={st}
                  type="button"
                  className={`filter-pill ${typeFilter === st ? 'active' : ''}`}
                  onClick={() => setTypeFilter(st)}
                >
                  {st}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {loading ? (
        <div className="empty-state-panel">Connecting to telemetry database...</div>
      ) : filteredSessions.length === 0 ? (
        <div className="empty-state-panel">
          <h2>{sessions.length === 0 ? 'No sessions recorded yet' : 'No matching sessions'}</h2>
          <p>
            {sessions.length === 0
              ? 'Start driving on PS5 with UDP telemetry enabled or open Live Telemetry to monitor incoming packets.'
              : 'Try clearing your filter to view all recorded sessions.'}
          </p>
          {sessions.length === 0 && (
            <a href="#/live" className="btn-primary-link">
              Open Live Telemetry
            </a>
          )}
        </div>
      ) : (
        <section className="sessions-grid" aria-label="Recorded sessions">
          {filteredSessions.map((session) => {
            const title = session.custom_name || session.track_name;
            const dateLabel = formatSessionDate(session.started_at);
            return (
              <a
                key={session.id}
                href={`#/sessions/${session.id}`}
                className="session-card"
              >
                <div className="session-card-top">
                  <div className="session-card-heading">
                    <h2 className="session-card-track">{title}</h2>
                    <span className="session-type-pill">{session.session_type}</span>
                  </div>
                  <div className="session-card-badges">
                    {session.is_live_now && <span className="capture-live-pill">LIVE</span>}
                    {session.is_archived && <span className="archived-pill">ARCHIVED</span>}
                  </div>
                </div>

                <div className="session-card-sub">
                  <span>{session.event_name}</span>
                  {session.game_year ? <span>F1 {String(session.game_year).slice(-2)}</span> : null}
                  {session.ai_difficulty ? <span>AI {session.ai_difficulty}</span> : null}
                  {dateLabel ? <span>{dateLabel}</span> : null}
                </div>

                {session.notes && <p className="session-card-notes">{session.notes}</p>}

                <div className="session-card-stats">
                  <div className="session-stat">
                    <span className="session-stat-label">Best Lap</span>
                    <strong className="session-stat-val best">
                      {formatLapTime(session.best_lap_ms)}
                    </strong>
                  </div>
                  <div className="session-stat">
                    <span className="session-stat-label">Laps</span>
                    <strong className="session-stat-val">
                      {session.lap_count}
                      {session.total_grid_laps && session.total_grid_laps > session.lap_count
                        ? ` / ${session.total_grid_laps} grid`
                        : ''}
                    </strong>
                  </div>
                  <div className="session-stat">
                    <span className="session-stat-label">Conditions</span>
                    <strong className="session-stat-val">
                      {session.weather}
                      {session.track_temp ? ` · ${session.track_temp}°C` : ''}
                    </strong>
                  </div>
                </div>

                <div className="session-card-footer">
                  <span className="session-card-cta">Open Session →</span>
                </div>
              </a>
            );
          })}
        </section>
      )}
    </div>
  );
}
