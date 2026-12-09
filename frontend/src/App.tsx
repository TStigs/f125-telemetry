import { useCallback, useEffect, useState } from 'react';
import './App.css';
import { API_BASE, type LapData, type SessionData, type StatusData } from './types';
import { useHashRoute } from './router';
import { useVisibilityInterval } from './hooks/useVisibilityInterval';
import { Navbar } from './components/Navbar';
import { DemoTourBanner } from './components/DemoTourBanner';
import { ConnectionSettingsDialog } from './components/ConnectionSettingsDialog';
import { ErrorBoundary } from './components/ErrorBoundary';
import { SessionsPage } from './components/SessionsPage';
import { SessionDetailPage } from './components/SessionDetailPage';
import { TracksPage } from './components/TracksPage';
import { TrackDetailPage } from './components/TrackDetailPage';
import { LivePage } from './components/LivePage';
import { SeasonsPage } from './components/SeasonsPage';

function App() {
  const [route, navigate] = useHashRoute();
  const [health, setHealth] = useState<'online' | 'error' | 'disconnected'>('disconnected');
  const [status, setStatus] = useState<StatusData | null>(null);
  const [sessions, setSessions] = useState<SessionData[]>([]);
  const [includeArchived, setIncludeArchived] = useState<boolean>(false);
  const [selectedLap, setSelectedLap] = useState<LapData | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [connectionOpen, setConnectionOpen] = useState<boolean>(false);
  const [tourDismissed, setTourDismissed] = useState<boolean>(false);
  const [demoRedirected, setDemoRedirected] = useState<boolean>(false);
  const [pitWallFullBleed, setPitWallFullBleed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem('f1_pitwall_full_bleed_v1') === '1';
    } catch {
      return false;
    }
  });

  const handleTogglePitWallFullBleed = useCallback(() => {
    setPitWallFullBleed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem('f1_pitwall_full_bleed_v1', next ? '1' : '0');
      } catch {
        // ignore
      }
      return next;
    });
  }, []);

  const fetchBackendData = useCallback(async () => {
    try {
      const sessQuery = includeArchived ? '?include_archived=true' : '';
      const [healthRes, statusRes, sessionsRes] = await Promise.all([
        fetch(`${API_BASE}/api/health`),
        fetch(`${API_BASE}/api/status`),
        fetch(`${API_BASE}/api/sessions${sessQuery}`),
      ]);

      setHealth(healthRes.ok ? 'online' : 'error');

      if (statusRes.ok) {
        const data: StatusData = await statusRes.json();
        setStatus(data);
      }

      if (sessionsRes.ok) {
        const sessData: SessionData[] = await sessionsRes.json();
        setSessions(sessData);
      }
    } catch {
      setHealth('disconnected');
      setStatus(null);
    } finally {
      setLoading(false);
    }
  }, [includeArchived]);

  useEffect(() => {
    fetchBackendData();
  }, [fetchBackendData]);

  useVisibilityInterval(fetchBackendData, 3000);

  // Reset scroll position when switching top-level pages or sessions
  const pageKey =
    route.page === 'session-detail'
      ? `session-${route.sessionId}`
      : route.page === 'track-detail'
        ? `track-${route.trackId}`
        : route.page;

  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'auto' });
  }, [pageKey]);

  const handleOpenLiveReplay = (lap: LapData) => {
    setSelectedLap(lap);
    navigate({ page: 'live' });
  };

  const handleSessionDeleted = () => {
    setSelectedLap(null);
    fetchBackendData();
    navigate({ page: 'sessions' });
  };

  const demoMode = Boolean(status?.demo_mode);
  const featuredSessionId =
    status?.demo_featured_session_id ??
    sessions.find((s) => s.session_type.toLowerCase().includes('race'))?.id ??
    sessions[0]?.id ??
    null;

  // In public demo mode, land visitors directly on the live streaming Pit Wall when no hash is specified
  useEffect(() => {
    if (!demoMode || demoRedirected) return;
    const raw = window.location.hash.replace(/^#\/?/, '').trim();
    setDemoRedirected(true);
    if (!raw) {
      navigate({ page: 'live' });
    }
  }, [demoMode, demoRedirected, navigate]);

  const isFullBleedLive = route.page === 'live' && pitWallFullBleed;

  return (
    <div className={`app-container ${isFullBleedLive ? 'is-pitwall-fullbleed' : ''}`}>
      {!isFullBleedLive && (
        <Navbar
          route={route}
          health={health}
          listenerActive={Boolean(status?.listener_active)}
          demoMode={demoMode}
          broadcastActive={Boolean(status?.demo_broadcast_filename)}
          udpPort={status?.udp_port ?? 20777}
          currentTrack={status?.current_track ?? ''}
          onOpenConnectionSettings={() => setConnectionOpen(true)}
        />
      )}

      {demoMode && !tourDismissed && !isFullBleedLive && (
        <DemoTourBanner
          featuredSessionId={featuredSessionId}
          onOpenSelfHost={() => setConnectionOpen(true)}
          onDismiss={() => setTourDismissed(true)}
        />
      )}

      {!loading && health !== 'online' && (
        <div className="offline-banner" role="alert">
          <span>
            {health === 'error'
              ? 'Backend API returned an error — retrying automatically.'
              : `Backend API offline at ${API_BASE} — retrying automatically.`}
          </span>
          <button type="button" className="btn-banner-retry" onClick={fetchBackendData}>
            Retry Now
          </button>
        </div>
      )}

      <main
        className={`app-content ${
          route.page === 'live' ? (isFullBleedLive ? 'app-content-fullbleed' : 'app-content-live') : ''
        }`}
      >
        <ErrorBoundary resetKey={pageKey}>
          {route.page === 'sessions' && (
            <SessionsPage
              sessions={sessions}
              status={status}
              loading={loading}
              includeArchived={includeArchived}
              onToggleIncludeArchived={() => setIncludeArchived((v) => !v)}
            />
          )}

          {route.page === 'session-detail' && (
            <SessionDetailPage
              sessionId={route.sessionId}
              activeTab={route.tab}
              activeView={route.view}
              demoMode={demoMode}
              sessions={sessions}
              selectedLap={selectedLap}
              onSelectLap={setSelectedLap}
              onOpenLiveReplay={handleOpenLiveReplay}
              onSessionUpdated={fetchBackendData}
              onSessionDeleted={handleSessionDeleted}
            />
          )}

          {route.page === 'tracks' && (
            <TracksPage
              status={status}
              includeArchived={includeArchived}
              onToggleIncludeArchived={() => setIncludeArchived((v) => !v)}
            />
          )}

          {route.page === 'track-detail' && (
            <TrackDetailPage
              trackId={route.trackId}
              includeArchived={includeArchived}
              onToggleIncludeArchived={() => setIncludeArchived((v) => !v)}
            />
          )}

          {route.page === 'live' && (
            <LivePage
              selectedLapId={selectedLap?.id ?? null}
              latestSession={sessions[0] ?? null}
              demoMode={demoMode}
              fullBleed={pitWallFullBleed}
              onToggleFullBleed={handleTogglePitWallFullBleed}
              onOpenConnectionSettings={() => setConnectionOpen(true)}
            />
          )}

          {route.page === 'seasons' && <SeasonsPage sessions={sessions} />}
        </ErrorBoundary>
      </main>

      <ConnectionSettingsDialog
        open={connectionOpen}
        onClose={() => setConnectionOpen(false)}
        onSettingsChanged={() => void fetchBackendData()}
      />

      {!isFullBleedLive && (
        <footer className="app-footer">
          <p>
            {demoMode
              ? 'F1 Telemetry Hub — Interactive Read-Only F1 26 Live Demo (Zero Files Saved Locally)'
              : 'F1 Telemetry Hub — Local PS5 / Xbox / PC Telemetry & Performance Lab'}
          </p>
        </footer>
      )}
    </div>
  );
}

export default App;
