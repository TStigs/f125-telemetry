import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from 'react';
import {
  API_BASE,
  formatLapTime,
  formatSectorTime,
  formatSessionDate,
  getTyreBadgeClass,
  type CarSetupData,
  type LapData,
  type ParticipantData,
  type SessionData,
} from '../types';
import { navigateTo, type SessionTab } from '../router';
import { useVisibilityInterval } from '../hooks/useVisibilityInterval';
import { TyreStrategyTimeline, type SessionStintsPayload } from './TyreStrategyTimeline';
import { TelemetryLab } from './TelemetryLab';
import { PowerFuelTab } from './PowerFuelTab';
import { RaceResultsTab } from './RaceResultsTab';
import { StrategySimulatorPanel } from './StrategySimulatorPanel';
import { BoostOptimizerPanel } from './BoostOptimizerPanel';
import { PaceAnalysisPanel } from './PaceAnalysisPanel';
import { TyreThermalPanel } from './TyreThermalPanel';
import './SessionDetailPage.css';

interface SessionDetailPageProps {
  sessionId: number;
  activeTab: SessionTab;
  activeView?: string;
  demoMode?: boolean;
  sessions: SessionData[];
  selectedLap: LapData | null;
  onSelectLap: Dispatch<SetStateAction<LapData | null>>;
  onOpenLiveReplay: (lap: LapData) => void;
  onSessionUpdated: () => void;
  onSessionDeleted: () => void;
}

interface TabDef {
  id: SessionTab;
  label: string;
}

const SESSION_TABS: TabDef[] = [
  { id: 'laps', label: 'Laps' },
  { id: 'results', label: 'Results' },
  { id: 'strategy', label: 'Tyre Strategy' },
  { id: 'telemetry', label: 'Telemetry Lab' },
  { id: 'power-fuel', label: 'ERS & Fuel' },
  { id: 'setups', label: 'Setups & Grid' },
];

export function SessionDetailPage({
  sessionId,
  activeTab,
  activeView,
  demoMode = false,
  sessions,
  selectedLap,
  onSelectLap,
  onOpenLiveReplay,
  onSessionUpdated,
  onSessionDeleted,
}: SessionDetailPageProps) {
  const [participants, setParticipants] = useState<ParticipantData[]>([]);
  const [setups, setSetups] = useState<CarSetupData[]>([]);
  const [stintsData, setStintsData] = useState<SessionStintsPayload | null>(null);
  const [laps, setLaps] = useState<LapData[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [lapScope, setLapScope] = useState<'player' | 'all' | 'bookmarked'>('all');
  const [compareLapId, setCompareLapId] = useState<number | null>(null);

  // Inline session curation drawer state
  const [editing, setEditing] = useState<boolean>(false);
  const [editName, setEditName] = useState<string>('');
  const [editNotes, setEditNotes] = useState<string>('');
  const [savingEdit, setSavingEdit] = useState<boolean>(false);
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);
  const [deleteCapture, setDeleteCapture] = useState<boolean>(true);
  const [deleting, setDeleting] = useState<boolean>(false);

  const tabButtonRefs = useRef<Record<SessionTab, HTMLButtonElement | null>>({
    laps: null,
    results: null,
    strategy: null,
    telemetry: null,
    'power-fuel': null,
    setups: null,
  });

  const session = useMemo(
    () => sessions.find((s) => s.id === sessionId) ?? null,
    [sessions, sessionId],
  );

  // Close edit drawer, delete confirmation, and comparison selection if switching sessions
  useEffect(() => {
    setEditing(false);
    setConfirmDelete(false);
    setCompareLapId(null);
  }, [sessionId]);

  const abortRef = useRef<AbortController | null>(null);

  const loadDetails = useCallback(
    async (isInitial: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      if (isInitial) {
        setLoading(true);
      }
      try {
        const [partRes, setupsRes, stintsRes, lapsRes] = await Promise.all([
          fetch(`${API_BASE}/api/sessions/${sessionId}/participants`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/setups`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/stints`, { signal: controller.signal }),
          fetch(`${API_BASE}/api/sessions/${sessionId}/laps`, { signal: controller.signal }),
        ]);

        if (controller.signal.aborted) return;

        if (partRes.ok) {
          setParticipants(await partRes.json());
        }
        if (setupsRes.ok) {
          setSetups(await setupsRes.json());
        }
        if (stintsRes.ok) {
          setStintsData(await stintsRes.json());
        }
        if (lapsRes.ok) {
          const lapData: LapData[] = await lapsRes.json();
          setLaps(lapData);
          onSelectLap((prev) => {
            if (lapData.length === 0) return null;
            if (prev && lapData.some((l) => l.id === prev.id)) {
              return lapData.find((l) => l.id === prev.id) ?? lapData[0];
            }
            return lapData.reduce(
              (best, l) => (l.frame_count > (best?.frame_count || 0) ? l : best),
              lapData[0],
            );
          });
        }
      } catch (err) {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to fetch session details', err);
      } finally {
        if (!controller.signal.aborted && isInitial) {
          setLoading(false);
        }
      }
    },
    [sessionId, onSelectLap],
  );

  useEffect(() => {
    loadDetails(true);
    return () => {
      abortRef.current?.abort();
    };
  }, [loadDetails]);

  useVisibilityInterval(() => {
    loadDetails(false);
  }, 3000);

  const openEditDrawer = () => {
    setEditName(session?.custom_name ?? '');
    setEditNotes(session?.notes ?? '');
    setConfirmDelete(false);
    setEditing((v) => !v);
  };

  const handleSaveCuration = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingEdit(true);
    try {
      const res = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          custom_name: editName.trim() || null,
          notes: editNotes.trim() || null,
        }),
      });
      if (res.ok) {
        onSessionUpdated();
        setEditing(false);
      }
    } catch (err) {
      console.error('Failed to save session curation', err);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleToggleArchive = async () => {
    if (!session) return;
    setSavingEdit(true);
    try {
      const res = await fetch(`${API_BASE}/api/sessions/${sessionId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_archived: !session.is_archived }),
      });
      if (res.ok) {
        onSessionUpdated();
      }
    } catch (err) {
      console.error('Failed to toggle session archive', err);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDeleteSession = async () => {
    if (demoMode) return;
    setDeleting(true);
    try {
      const qs = session?.raw_capture_path && deleteCapture ? '?delete_capture=true' : '';
      const res = await fetch(`${API_BASE}/api/sessions/${sessionId}${qs}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        onSessionDeleted();
      }
    } catch (err) {
      console.error('Failed to delete session', err);
    } finally {
      setDeleting(false);
    }
  };

  const handleToggleBookmark = async (lap: LapData) => {
    if (demoMode) return;
    const nextVal = !lap.is_bookmarked;
    // Optimistic update
    setLaps((prev) =>
      prev.map((l) => (l.id === lap.id ? { ...l, is_bookmarked: nextVal } : l)),
    );
    try {
      const res = await fetch(`${API_BASE}/api/laps/${lap.id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ is_bookmarked: nextVal }),
      });
      if (!res.ok) {
        setLaps((prev) =>
          prev.map((l) => (l.id === lap.id ? { ...l, is_bookmarked: !nextVal } : l)),
        );
      }
    } catch {
      setLaps((prev) =>
        prev.map((l) => (l.id === lap.id ? { ...l, is_bookmarked: !nextVal } : l)),
      );
    }
  };

  const hasPlayerLaps = useMemo(() => laps.some((l) => l.is_player), [laps]);
  const bookmarkedCount = useMemo(
    () => laps.filter((l) => l.is_bookmarked).length,
    [laps],
  );

  const displayedLaps = useMemo(() => {
    if (lapScope === 'bookmarked' && bookmarkedCount > 0) {
      return laps.filter((l) => l.is_bookmarked);
    }
    if (lapScope === 'player' && hasPlayerLaps) {
      return laps.filter((l) => l.is_player);
    }
    return laps;
  }, [laps, lapScope, hasPlayerLaps, bookmarkedCount]);

  const telemetryLaps = useMemo(() => {
    const withFrames = laps.filter((l) => l.frame_count > 0);
    return withFrames.length > 0 ? withFrames : laps;
  }, [laps]);

  const handleSelectTab = (tab: SessionTab) => {
    navigateTo({ page: 'session-detail', sessionId, tab });
  };

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let nextIdx: number | null = null;
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % SESSION_TABS.length;
    else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + SESSION_TABS.length) % SESSION_TABS.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = SESSION_TABS.length - 1;

    if (nextIdx !== null) {
      e.preventDefault();
      const nextTab = SESSION_TABS[nextIdx].id;
      handleSelectTab(nextTab);
      tabButtonRefs.current[nextTab]?.focus();
    }
  };

  const handleAnalyzeLap = (lap: LapData) => {
    onSelectLap(lap);
    navigateTo({ page: 'session-detail', sessionId, tab: 'telemetry' });
  };

  const getTabCount = (tabId: SessionTab): number | null => {
    if (tabId === 'laps' && laps.length > 0) return laps.length;
    return null;
  };

  const activeTabId = `session-tab-${activeTab}`;
  const activePanelId = `session-panel-${activeTab}`;

  if (!session && !loading && sessions.length > 0) {
    return (
      <div className="page-stack">
        <div className="detail-top-nav">
          <a href="#/sessions" className="back-link">
            ← All Sessions
          </a>
        </div>
        <div className="empty-state-panel">
          <h2>Session #{sessionId} not found</h2>
          <p>This session may have been archived or removed.</p>
          <a href="#/sessions" className="btn-primary-link">
            Back to Sessions
          </a>
        </div>
      </div>
    );
  }

  return (
    <div className="page-stack session-detail-page">
      {/* Top breadcrumb + quick switcher + export */}
      <div className="detail-top-nav">
        <a href="#/sessions" className="back-link">
          ← All Sessions
        </a>
        <div className="detail-top-actions">
          {sessions.length > 1 && (
            <label className="session-switcher-label">
              <span className="sr-only">Switch session</span>
              <select
                className="session-switcher-select"
                value={sessionId}
                onChange={(e) => {
                  const nextId = Number.parseInt(e.target.value, 10);
                  if (Number.isFinite(nextId)) {
                    onSelectLap(null);
                    navigateTo({ page: 'session-detail', sessionId: nextId, tab: activeTab });
                  }
                }}
              >
                {sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.custom_name || s.track_name} — {s.session_type} ({s.lap_count} laps)
                  </option>
                ))}
              </select>
            </label>
          )}
          {session && session.track_id && (
            <a href={`#/tracks/${session.track_id}`} className="btn-secondary-link">
              Track Stats: {session.track_name} →
            </a>
          )}
          {session && !demoMode && (
            <button
              type="button"
              className={`btn-secondary-action ${editing ? 'active' : ''}`}
              onClick={openEditDrawer}
            >
              {editing ? 'Close Edit' : 'Edit Session'}
            </button>
          )}
          <a
            href={
              import.meta.env.VITE_STATIC_DEMO === '1'
                ? `${import.meta.env.BASE_URL}demo-data/sessions/${sessionId}/export.csv`
                : `${API_BASE}/api/sessions/${sessionId}/export?format=csv`
            }
            className="btn-secondary-link"
            download={
              import.meta.env.VITE_STATIC_DEMO === '1' ? `session-${sessionId}-laps.csv` : true
            }
          >
            Export CSV
          </a>
        </div>
      </div>

      {/* Inline Session Curation Drawer */}
      {editing && session && (
        <form className="session-curation-drawer" onSubmit={handleSaveCuration}>
          <div className="curation-fields">
            <label className="curation-field">
              <span>Custom Name</span>
              <input
                type="text"
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                placeholder={session.track_name}
                maxLength={120}
              />
            </label>
            <label className="curation-field curation-notes-field">
              <span>Session Notes</span>
              <textarea
                rows={2}
                value={editNotes}
                onChange={(e) => setEditNotes(e.target.value)}
                placeholder="Setup impressions, tyre deg notes, fuel target..."
                maxLength={1000}
              />
            </label>
          </div>

          <div className="curation-actions-row">
            <div className="curation-left-actions">
              <button type="submit" className="btn-save-curation" disabled={savingEdit}>
                {savingEdit ? 'Saving...' : 'Save Changes'}
              </button>
              <button
                type="button"
                className="btn-secondary-action"
                onClick={handleToggleArchive}
                disabled={savingEdit}
              >
                {session.is_archived ? 'Unarchive' : 'Archive Session'}
              </button>
            </div>

            <div className="curation-danger-actions">
              {!confirmDelete ? (
                <button
                  type="button"
                  className="btn-danger-outline"
                  onClick={() => setConfirmDelete(true)}
                >
                  Delete Session
                </button>
              ) : (
                <>
                  <span className="delete-confirm-text">Delete all laps &amp; telemetry?</span>
                  {session?.raw_capture_path && (
                    <label className="ran-check-inline">
                      <input
                        type="checkbox"
                        checked={deleteCapture}
                        onChange={(e) => setDeleteCapture(e.target.checked)}
                      />
                      <span>Also delete .f1udp.gz file</span>
                    </label>
                  )}
                  <button
                    type="button"
                    className="btn-danger-solid"
                    disabled={deleting}
                    onClick={handleDeleteSession}
                  >
                    {deleting ? 'Deleting...' : 'Confirm Delete'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary-action"
                    onClick={() => setConfirmDelete(false)}
                  >
                    Cancel
                  </button>
                </>
              )}
            </div>
          </div>
        </form>
      )}

      {/* Session Header Banner */}
      <section className="session-hero">
        <div className="session-hero-title-row">
          <div className="session-hero-heading">
            <h1 className="page-title">
              {session ? session.custom_name || session.track_name : `Session #${sessionId}`}
            </h1>
            {session && <span className="session-type-pill">{session.session_type}</span>}
            {session?.is_archived && <span className="archived-pill">ARCHIVED</span>}
          </div>
          {session && (
            <div className="session-hero-tags">
              <span>{session.event_name}</span>
              {session.game_year ? <span>F1 {String(session.game_year).slice(-2)}</span> : null}
              {session.ai_difficulty ? <span>AI {session.ai_difficulty}</span> : null}
              {session.started_at ? <span>{formatSessionDate(session.started_at)}</span> : null}
            </div>
          )}
        </div>

        {session?.notes && <p className="session-hero-notes">{session.notes}</p>}

        {session && (
          <div className="session-metadata-banner">
            <div className="meta-item">
              <span className="meta-label">Weather</span>
              <span className="meta-val">{session.weather}</span>
            </div>
            <div className="meta-item">
              <span className="meta-label">Track Temp</span>
              <span className="meta-val">
                {session.track_temp ? `${session.track_temp}°C` : '—'}
              </span>
            </div>
            <div className="meta-item">
              <span className="meta-label">Air Temp</span>
              <span className="meta-val">{session.air_temp ? `${session.air_temp}°C` : '—'}</span>
            </div>
            <div className="meta-item">
              <span className="meta-label">Laps Logged</span>
              <span className="meta-val">{laps.length || session.lap_count}</span>
            </div>
            <div className="meta-item">
              <span className="meta-label">Best Lap</span>
              <span className="meta-val highlight">{formatLapTime(session.best_lap_ms)}</span>
            </div>
          </div>
        )}
      </section>

      {/* Section Tabs (single horizontal scrolling row, ARIA tablist pattern) */}
      <div className="session-tabs-shell">
        <div role="tablist" aria-label="Session sections" className="session-tablist">
          {SESSION_TABS.map((tab, idx) => {
            const isSelected = activeTab === tab.id;
            const count = getTabCount(tab.id);
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabButtonRefs.current[tab.id] = el;
                }}
                type="button"
                role="tab"
                id={`session-tab-${tab.id}`}
                aria-selected={isSelected}
                tabIndex={isSelected ? 0 : -1}
                className="session-tab-btn"
                onClick={() => handleSelectTab(tab.id)}
                onKeyDown={(e) => handleTabKeyDown(e, idx)}
              >
                <span>{tab.label}</span>
                {count !== null && <span className="tab-count-badge">{count}</span>}
              </button>
            );
          })}
        </div>

        {/* Active Tab Panel */}
        <div
          role="tabpanel"
          id={activePanelId}
          aria-labelledby={activeTabId}
          tabIndex={0}
          className="session-tabpanel"
        >
          {activeTab === 'laps' && (
            <section className="detail-panel-card">
              <div className="panel-card-header">
                <h2>Completed Laps &amp; Sector Timing</h2>
                {(hasPlayerLaps || bookmarkedCount > 0) && (
                  <div className="scope-toggle" role="group" aria-label="Driver lap filter">
                    <button
                      type="button"
                      className={`scope-btn ${lapScope === 'all' ? 'active' : ''}`}
                      onClick={() => setLapScope('all')}
                    >
                      All Drivers ({laps.length})
                    </button>
                    {hasPlayerLaps && (
                      <button
                        type="button"
                        className={`scope-btn ${lapScope === 'player' ? 'active' : ''}`}
                        onClick={() => setLapScope('player')}
                      >
                        Player ({laps.filter((l) => l.is_player).length})
                      </button>
                    )}
                    {bookmarkedCount > 0 && (
                      <button
                        type="button"
                        className={`scope-btn ${lapScope === 'bookmarked' ? 'active' : ''}`}
                        onClick={() => setLapScope('bookmarked')}
                      >
                        ★ Bookmarked ({bookmarkedCount})
                      </button>
                    )}
                  </div>
                )}
              </div>

              <div className="table-wrapper">
                <table className="f1-table">
                  <thead>
                    <tr>
                      <th aria-label="Bookmark">★</th>
                      <th>LAP</th>
                      <th>DRIVER</th>
                      <th>LAP TIME</th>
                      <th>SECTOR 1</th>
                      <th>SECTOR 2</th>
                      <th>SECTOR 3</th>
                      <th>TYRE</th>
                      <th>TOP SPEED</th>
                      <th>MAX WEAR</th>
                      <th>STATUS</th>
                      <th>ACTION</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayedLaps.length === 0 ? (
                      <tr>
                        <td colSpan={12} className="no-data">
                          {loading ? 'Loading laps...' : 'No laps recorded in this session yet.'}
                        </td>
                      </tr>
                    ) : (
                      displayedLaps.map((lap) => (
                        <tr
                          key={lap.id}
                          onClick={() => onSelectLap(lap)}
                          className={`table-row-clickable ${lap.id === selectedLap?.id ? 'row-selected' : ''} ${lap.is_fastest ? 'row-fastest' : ''}`}
                        >
                          <td className="cell-bookmark">
                            <button
                              type="button"
                              className={`btn-star ${lap.is_bookmarked ? 'bookmarked' : ''}`}
                              aria-label={lap.is_bookmarked ? 'Remove lap bookmark' : 'Bookmark lap'}
                              aria-pressed={Boolean(lap.is_bookmarked)}
                              disabled={demoMode}
                              title={demoMode ? 'Lap bookmarks are read-only in demo mode' : undefined}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleToggleBookmark(lap);
                              }}
                            >
                              {lap.is_bookmarked ? '★' : '☆'}
                            </button>
                          </td>
                          <td className="cell-lap-num">#{lap.lap_num}</td>
                          <td className="cell-driver">
                            {lap.driver_name}
                            {lap.is_player && <span className="player-mini-tag">YOU</span>}
                          </td>
                          <td className="cell-time">
                            <span className={`time-badge ${lap.is_fastest ? 'purple' : ''}`}>
                              {formatLapTime(lap.lap_time_ms)}
                            </span>
                          </td>
                          <td className="cell-sector">{formatSectorTime(lap.sector_1_ms)}</td>
                          <td className="cell-sector">{formatSectorTime(lap.sector_2_ms)}</td>
                          <td className="cell-sector">{formatSectorTime(lap.sector_3_ms)}</td>
                          <td>
                            <span className={`tyre-badge ${getTyreBadgeClass(lap.tyre_compound)}`}>
                              {lap.tyre_compound || 'Soft'}
                            </span>
                          </td>
                          <td className="cell-speed">
                            {lap.top_speed ? (
                              <>
                                {lap.top_speed} <small>km/h</small>
                              </>
                            ) : (
                              '—'
                            )}
                          </td>
                          <td className="cell-wear">{lap.max_wear}%</td>
                          <td>
                            {lap.lap_status === 'active' ? (
                              <span className="badge-active">IN PROGRESS</span>
                            ) : lap.is_valid ? (
                              <span className="badge-valid">VALID</span>
                            ) : (
                              <span className="badge-invalid">TRACK LIMITS</span>
                            )}
                          </td>
                          <td>
                            <button
                              type="button"
                              className={`btn-analyze ${selectedLap?.id === lap.id ? 'active' : ''}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                handleAnalyzeLap(lap);
                              }}
                            >
                              {lap.frame_count > 0 ? 'Analyze' : 'View'}
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {activeTab === 'results' && (() => {
            const rView = activeView === 'pace' ? 'pace' : 'classification';
            return (
              <div>
                <div className="subview-bar" role="tablist" aria-label="Results views">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={rView === 'classification'}
                    className={`subview-btn ${rView === 'classification' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'results' })}
                  >
                    Classification &amp; Positions
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={rView === 'pace'}
                    className={`subview-btn ${rView === 'pace' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'results', view: 'pace' })}
                  >
                    Fuel-Corrected Pace vs. Rivals
                  </button>
                </div>
                {rView === 'pace' ? (
                  <PaceAnalysisPanel sessionId={sessionId} />
                ) : (
                  <RaceResultsTab sessionId={sessionId} />
                )}
              </div>
            );
          })()}

          {activeTab === 'strategy' && (() => {
            const sView =
              activeView === 'simulator'
                ? 'simulator'
                : activeView === 'thermal'
                  ? 'thermal'
                  : 'stints';
            return (
              <div>
                <div className="subview-bar" role="tablist" aria-label="Tyre strategy views">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={sView === 'stints'}
                    className={`subview-btn ${sView === 'stints' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'strategy' })}
                  >
                    Stints Timeline
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={sView === 'simulator'}
                    className={`subview-btn ${sView === 'simulator' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'strategy', view: 'simulator' })}
                  >
                    What-If Strategy Simulator
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={sView === 'thermal'}
                    className={`subview-btn ${sView === 'thermal' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'strategy', view: 'thermal' })}
                  >
                    Tyre Thermal &amp; Balance
                  </button>
                </div>
                {sView === 'simulator' ? (
                  <StrategySimulatorPanel sessionId={sessionId} />
                ) : sView === 'thermal' ? (
                  <TyreThermalPanel sessionId={sessionId} />
                ) : (
                  <TyreStrategyTimeline data={stintsData} laps={laps} />
                )}
              </div>
            );
          })()}

          {activeTab === 'telemetry' && (
            <div className="telemetry-tab-stack">
              {telemetryLaps.length > 0 && (
                <div className="telemetry-lap-bar">
                  <div className="telemetry-lap-pills" role="group" aria-label="Select primary lap">
                    {telemetryLaps.map((lap) => {
                      const activeA = selectedLap?.id === lap.id;
                      const activeB = compareLapId === lap.id;
                      return (
                        <button
                          key={lap.id}
                          type="button"
                          className={`telemetry-lap-pill ${activeA ? 'active' : ''} ${activeB ? 'compare-b' : ''}`}
                          onClick={() => {
                            if (compareLapId === lap.id && selectedLap) {
                              setCompareLapId(selectedLap.id);
                            }
                            onSelectLap(lap);
                          }}
                        >
                          <span className="lap-pill-num">L{lap.lap_num}</span>
                          <span className="lap-pill-time">{formatLapTime(lap.lap_time_ms)}</span>
                          <span className="lap-pill-frames">{lap.frame_count}f</span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="telemetry-bar-actions">
                    {telemetryLaps.length >= 2 && selectedLap && (
                      <div className="compare-controls">
                        <label className="compare-select-label">
                          <span>Compare:</span>
                          <select
                            className="compare-lap-select"
                            aria-label="Select second lap to overlay"
                            value={compareLapId ?? ''}
                            onChange={(e) => {
                              const raw = e.target.value;
                              setCompareLapId(raw ? Number.parseInt(raw, 10) : null);
                            }}
                          >
                            <option value="">Single Lap</option>
                            {telemetryLaps
                              .filter((l) => l.id !== selectedLap.id && l.frame_count > 1)
                              .map((l) => (
                                <option key={l.id} value={l.id}>
                                  L{l.lap_num} · {formatLapTime(l.lap_time_ms)}
                                  {l.is_fastest ? ' ★' : ''}
                                </option>
                              ))}
                          </select>
                        </label>

                        {compareLapId !== null ? (
                          <button
                            type="button"
                            className="btn-secondary-action"
                            onClick={() => {
                              const prevA = selectedLap.id;
                              const lapB = telemetryLaps.find((l) => l.id === compareLapId);
                              if (lapB) {
                                onSelectLap(lapB);
                                setCompareLapId(prevA);
                              }
                            }}
                          >
                            Swap A ↔ B
                          </button>
                        ) : (
                          (() => {
                            const fastestOther = telemetryLaps
                              .filter(
                                (l) =>
                                  l.id !== selectedLap.id &&
                                  l.frame_count > 1 &&
                                  l.lap_status === 'completed' &&
                                  l.lap_time_ms &&
                                  l.lap_time_ms > 10000,
                              )
                              .sort((a, b) => (a.lap_time_ms ?? 9e9) - (b.lap_time_ms ?? 9e9))[0];
                            return fastestOther ? (
                              <button
                                type="button"
                                className="btn-compare-quick"
                                onClick={() => setCompareLapId(fastestOther.id)}
                              >
                                vs. Best (L{fastestOther.lap_num})
                              </button>
                            ) : null;
                          })()
                        )}
                      </div>
                    )}

                    {selectedLap && selectedLap.frame_count > 0 && (
                      <button
                        type="button"
                        className="btn-secondary-action"
                        onClick={() => onOpenLiveReplay(selectedLap)}
                      >
                        Replay in Live HUD →
                      </button>
                    )}
                  </div>
                </div>
              )}

              <TelemetryLab
                selectedLapId={selectedLap?.id ?? null}
                compareLapId={compareLapId}
                lapNum={selectedLap?.lap_num ?? 1}
                driverName={selectedLap?.driver_name ?? 'Host Player'}
              />
            </div>
          )}

          {activeTab === 'power-fuel' && (() => {
            const pView = activeView === 'boost' ? 'boost' : 'energy';
            const is2026 = Boolean(
              (session?.packet_format && session.packet_format >= 2026) ||
                (session?.game_year && String(session.game_year).includes('26')),
            );
            return (
              <div>
                <div className="subview-bar" role="tablist" aria-label="ERS and boost views">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={pView === 'energy'}
                    className={`subview-btn ${pView === 'energy' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'power-fuel' })}
                  >
                    Session Energy &amp; Fuel
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={pView === 'boost'}
                    className={`subview-btn ${pView === 'boost' ? 'active' : ''}`}
                    onClick={() => navigateTo({ page: 'session-detail', sessionId, tab: 'power-fuel', view: 'boost' })}
                  >
                    {is2026 ? 'Boost Optimizer & Track Map' : 'ERS Deploy Optimizer'}
                  </button>
                </div>
                {pView === 'boost' ? (
                  <BoostOptimizerPanel sessionId={sessionId} laps={laps} />
                ) : (
                  <PowerFuelTab
                    sessionId={sessionId}
                    selectedLap={selectedLap}
                    laps={laps}
                    onSelectLap={(lap) => onSelectLap(lap)}
                  />
                )}
              </div>
            );
          })()}

          {activeTab === 'setups' && (
            <div className="setups-tab-stack">
              <section className="detail-panel-card">
                <div className="panel-card-header">
                  <h2>Captured Car Setups ({setups.length})</h2>
                </div>
                {setups.length === 0 ? (
                  <p className="empty-inline-msg">No car setups captured for this session yet.</p>
                ) : (
                  <div className="setups-grid">
                    {setups.slice(0, 6).map((s, idx) => (
                      <div key={s.id} className="setup-card">
                        <div className="setup-card-header">
                          <span className="setup-rev">
                            {idx === 0 ? 'Latest Setup' : `Setup #${setups.length - idx}`} ·{' '}
                            {s.driver_name}
                          </span>
                          <span className="setup-wings-pill">
                            Wings {s.front_wing ?? '—'} / {s.rear_wing ?? '—'}
                          </span>
                        </div>
                        <div className="setup-metrics">
                          <div>
                            <span>Diff On/Off</span>
                            <strong>
                              {s.on_throttle_diff ?? '—'}% / {s.off_throttle_diff ?? '—'}%
                            </strong>
                          </div>
                          <div>
                            <span>Camber F/R</span>
                            <strong>
                              {s.front_camber ?? '—'} / {s.rear_camber ?? '—'}
                            </strong>
                          </div>
                          <div>
                            <span>Toe F/R</span>
                            <strong>
                              {s.front_toe ?? '—'} / {s.rear_toe ?? '—'}
                            </strong>
                          </div>
                          <div>
                            <span>Susp F/R</span>
                            <strong>
                              {s.front_suspension ?? '—'} / {s.rear_suspension ?? '—'}
                            </strong>
                          </div>
                          <div>
                            <span>ARB F/R</span>
                            <strong>
                              {s.front_anti_roll_bar ?? '—'} / {s.rear_anti_roll_bar ?? '—'}
                            </strong>
                          </div>
                          <div>
                            <span>Ride Height</span>
                            <strong>
                              {s.front_ride_height ?? '—'} / {s.rear_ride_height ?? '—'}
                            </strong>
                          </div>
                          <div>
                            <span>Brakes</span>
                            <strong>
                              {s.brake_pressure ?? '—'}% · Bias {s.front_brake_bias ?? '—'}%
                            </strong>
                          </div>
                          <div>
                            <span>Tyres PSI (FL/FR/RL/RR)</span>
                            <strong>
                              {s.front_left_tyre_pressure ?? '—'} /{' '}
                              {s.front_right_tyre_pressure ?? '—'} /{' '}
                              {s.rear_left_tyre_pressure ?? '—'} /{' '}
                              {s.rear_right_tyre_pressure ?? '—'}
                            </strong>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <section className="detail-panel-card">
                <div className="panel-card-header">
                  <h2>Session Participants &amp; Grid ({participants.length})</h2>
                </div>
                {participants.length === 0 ? (
                  <p className="empty-inline-msg">No participants logged for this session yet.</p>
                ) : (
                  <div className="participants-grid">
                    {participants.map((p) => (
                      <div
                        key={p.id}
                        className={`participant-card ${p.is_player ? 'is-player' : ''}`}
                      >
                        <div className="card-top">
                          <span className="car-num">
                            #{p.race_number !== null ? p.race_number : p.car_index}
                          </span>
                          <span className="car-slot">Slot {p.car_index}</span>
                          <span
                            className={`tag-badge ${p.is_player ? 'player' : p.is_ai ? 'ai' : 'human'}`}
                          >
                            {p.is_player ? 'PLAYER' : p.is_ai ? 'AI' : 'HUMAN'}
                          </span>
                        </div>
                        <div className="driver-name">{p.driver_name}</div>
                        <div className="team-badge-row">
                          <span className="team-pill">{p.team}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
