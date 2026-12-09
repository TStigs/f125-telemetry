import { useEffect, useState } from 'react';
import { API_BASE, type SeasonData, type SessionData } from '../types';
import './SeasonsPage.css';

interface SeasonsPageProps {
  sessions: SessionData[];
}

export function SeasonsPage({ sessions }: SeasonsPageProps) {
  const [seasons, setSeasons] = useState<SeasonData[]>([]);
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let cancelled = false;

    const loadSeasons = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/seasons`);
        if (res.ok && !cancelled) {
          setSeasons(await res.json());
        }
      } catch (err) {
        console.error('Failed to load seasons', err);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    loadSeasons();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="page-stack seasons-page">
      <div className="page-header">
        <div>
          <h1 className="page-title">Seasons</h1>
        </div>
        <div className="page-header-actions">
          <a href="#/sessions" className="btn-secondary-link">
            Browse All Sessions →
          </a>
        </div>
      </div>

      {loading ? (
        <div className="empty-state-panel">Loading seasons...</div>
      ) : seasons.length === 0 ? (
        <div className="empty-state-panel">
          <h2>No seasons grouped yet</h2>
          <p>
            Career and MyTeam weekends automatically group into seasons here once recorded from PS5.
            Standalone sessions like Time Trial and Practice appear in{' '}
            <a href="#/sessions" className="inline-link">
              Sessions
            </a>
            .
          </p>
        </div>
      ) : (
        <div className="seasons-list">
          {seasons.map((season) => {
            const seasonSessions = sessions.filter((s) => s.season_id === season.id);
            return (
              <section key={season.id} className="season-card">
                <div className="season-card-header">
                  <div>
                    <h2>{season.name}</h2>
                    <div className="season-meta-row">
                      {season.game_year && <span>F1 {String(season.game_year).slice(-2)}</span>}
                      {season.game_mode && <span>{season.game_mode}</span>}
                      <span>
                        {season.event_count} {season.event_count === 1 ? 'Round' : 'Rounds'}
                      </span>
                    </div>
                  </div>
                </div>

                {season.events.length > 0 && (
                  <div className="season-events-section">
                    <h3>Race Weekends</h3>
                    <div className="season-events-grid">
                      {season.events.map((ev) => {
                        const evSessions = seasonSessions.filter((s) => s.event_id === ev.id);
                        return (
                          <div key={ev.id} className="season-event-card">
                            <div className="season-event-top">
                              <span className="event-round-badge">
                                R{ev.round_number ?? '—'}
                              </span>
                              <strong>{ev.track_name || ev.name}</strong>
                            </div>
                            {evSessions.length > 0 ? (
                              <div className="event-session-links">
                                {evSessions.map((s) => (
                                  <a
                                    key={s.id}
                                    href={`#/sessions/${s.id}`}
                                    className="event-session-chip"
                                  >
                                    {s.session_type}
                                  </a>
                                ))}
                              </div>
                            ) : (
                              <span className="event-empty-note">No linked sessions</span>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {season.standings.length > 0 && (
                  <div className="season-standings-section">
                    <h3>Championship Standings</h3>
                    <div className="table-wrapper">
                      <table className="f1-table">
                        <thead>
                          <tr>
                            <th>POS</th>
                            <th>DRIVER</th>
                            <th>TEAM</th>
                            <th>RACES</th>
                            <th>WINS</th>
                            <th>PODIUMS</th>
                            <th>POINTS</th>
                          </tr>
                        </thead>
                        <tbody>
                          {season.standings.map((row, idx) => (
                            <tr key={row.driver_id} className={row.is_player ? 'row-selected' : ''}>
                              <td className="cell-lap-num">P{idx + 1}</td>
                              <td className="cell-driver">
                                {row.driver_name}
                                {row.is_player ? <span className="player-mini-tag">YOU</span> : null}
                              </td>
                              <td>{row.latest_team_name || '—'}</td>
                              <td>{row.races_entered}</td>
                              <td>{row.wins}</td>
                              <td>{row.podiums}</td>
                              <td className="cell-time">{row.total_points}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </section>
            );
          })}
        </div>
      )}
    </div>
  );
}
