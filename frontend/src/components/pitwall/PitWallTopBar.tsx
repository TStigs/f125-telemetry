import { useEffect, useId, useRef, useState } from 'react';
import {
  API_BASE,
  formatLapTime,
  formatSessionDate,
  type PitWallLayoutData,
  type ReplayableCapture,
  type ReplayableLap,
} from '../../types';
import type { LiveSnapshot } from '../../hooks/useLiveTelemetry';
import './PitWallTopBar.css';

interface PitWallTopBarProps {
  live: LiveSnapshot | null;
  streamState: 'connecting' | 'connected' | 'reconnecting';
  layouts: PitWallLayoutData[];
  activeLayout: PitWallLayoutData | null;
  editMode: boolean;
  fullBleed: boolean;
  previewEnabled: boolean;
  demoMode?: boolean;
  saving: boolean;
  selectedLapId: number | null;
  inspectSessionId: number | null;
  inspectSessionLabel: string | null;
  onSelectLayout: (layoutId: number) => void;
  onOpenNewPage: () => void;
  onOpenPageSettings: () => void;
  onOpenAddWidget: () => void;
  onToggleEditMode: () => void;
  onToggleFitMode: () => void;
  onToggleFullBleed: () => void;
  onTogglePreview: () => void;
  onOpenConnectionSettings: () => void;
  onResetTrace: () => void;
}

const RULE_TAG: Record<string, string> = {
  race: 'R',
  quali: 'Q',
  practice: 'P',
  time_trial: 'TT',
};

export function PitWallTopBar({
  live,
  streamState,
  layouts,
  activeLayout,
  editMode,
  fullBleed,
  previewEnabled,
  demoMode = false,
  saving,
  selectedLapId,
  inspectSessionId,
  inspectSessionLabel,
  onSelectLayout,
  onOpenNewPage,
  onOpenPageSettings,
  onOpenAddWidget,
  onToggleEditMode,
  onToggleFitMode,
  onToggleFullBleed,
  onTogglePreview,
  onOpenConnectionSettings,
  onResetTrace,
}: PitWallTopBarProps) {
  const [replayDialogOpen, setReplayDialogOpen] = useState(false);
  const [replayTab, setReplayTab] = useState<'captures' | 'laps'>('captures');
  const [captures, setCaptures] = useState<ReplayableCapture[]>([]);
  const [laps, setLaps] = useState<ReplayableLap[]>([]);
  const [replayBusy, setReplayBusy] = useState(false);
  const [captureSpeed, setCaptureSpeed] = useState<number>(2);
  const [lapSpeed, setLapSpeed] = useState<number>(1);

  const replayDialogRef = useRef<HTMLDialogElement | null>(null);
  const replayTitleId = useId();

  useEffect(() => {
    const el = replayDialogRef.current;
    if (!el) return;
    if (replayDialogOpen) {
      if (!el.open) {
        try {
          el.showModal();
        } catch {
          // ignore
        }
      }
    } else if (el.open) {
      el.close();
    }
  }, [replayDialogOpen]);

  useEffect(() => {
    const el = replayDialogRef.current;
    if (!el) return;
    const onClose = () => {
      el.returnValue = '';
      setReplayDialogOpen(false);
    };
    el.addEventListener('close', onClose);
    const supportsClosedBy =
      typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype;
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e) && el.open) el.close();
      pressedOutside = false;
    };
    if (!supportsClosedBy) {
      el.addEventListener('pointerdown', onDown);
      el.addEventListener('pointerup', onUp);
    }
    return () => {
      el.removeEventListener('close', onClose);
      if (!supportsClosedBy) {
        el.removeEventListener('pointerdown', onDown);
        el.removeEventListener('pointerup', onUp);
      }
    };
  }, []);

  const loadReplaySources = async () => {
    try {
      const [capRes, lapRes] = await Promise.all([
        fetch(`${API_BASE}/api/live/replay/captures?limit=30`),
        fetch(`${API_BASE}/api/live/replay/laps?limit=30`),
      ]);
      if (capRes.ok) {
        const capData: ReplayableCapture[] = await capRes.json();
        if (Array.isArray(capData)) {
          setCaptures(capData);
          if (capData.length === 0) setReplayTab('laps');
        }
      }
      if (lapRes.ok) {
        const lapData: ReplayableLap[] = await lapRes.json();
        if (Array.isArray(lapData)) setLaps(lapData);
      }
    } catch {
      // Ignore transient network errors
    }
  };

  const openReplayPicker = () => {
    setReplayDialogOpen(true);
    void loadReplaySources();
  };

  const startCaptureReplay = async (filename: string, speed = captureSpeed) => {
    setReplayBusy(true);
    try {
      onResetTrace();
      const params = new URLSearchParams({ filename, speed: String(speed), loop: 'true' });
      await fetch(`${API_BASE}/api/live/replay/capture/start?${params.toString()}`, {
        method: 'POST',
      });
      setReplayDialogOpen(false);
    } finally {
      setReplayBusy(false);
    }
  };

  const startLapReplay = async (lapId: number, speed = lapSpeed) => {
    setReplayBusy(true);
    try {
      onResetTrace();
      const params = new URLSearchParams({ lap_id: String(lapId), speed: String(speed) });
      await fetch(`${API_BASE}/api/live/replay/start?${params.toString()}`, {
        method: 'POST',
      });
      setReplayDialogOpen(false);
    } finally {
      setReplayBusy(false);
    }
  };

  const stopReplay = async () => {
    setReplayBusy(true);
    try {
      await fetch(`${API_BASE}/api/live/replay/stop`, { method: 'POST' });
      onResetTrace();
    } finally {
      setReplayBusy(false);
    }
  };

  const toggleCapturePause = async () => {
    await fetch(`${API_BASE}/api/live/replay/capture/pause`, { method: 'POST' });
  };

  const changeActiveReplaySpeed = async (nextSpeed: number) => {
    if (live?.replay?.mode === 'capture') {
      setCaptureSpeed(nextSpeed);
      await fetch(`${API_BASE}/api/live/replay/capture/speed?speed=${nextSpeed}`, {
        method: 'POST',
      });
    } else if (live?.replay?.active) {
      setLapSpeed(nextSpeed);
      const params = new URLSearchParams({ speed: String(nextSpeed) });
      if (live.replay.lap_id) params.set('lap_id', String(live.replay.lap_id));
      await fetch(`${API_BASE}/api/live/replay/start?${params.toString()}`, { method: 'POST' });
    }
  };

  const source = live?.source ?? 'idle';
  const replay = live?.replay;
  const isCaptureReplay = Boolean(replay?.active && replay.mode === 'capture');
  const isLapReplay = Boolean(replay?.active && replay.mode !== 'capture');
  const scStatus = live?.race?.safety_car_status ?? 0;
  const yellowZones = live?.race?.yellow_flag_zones ?? 0;

  const flagBadge =
    source === 'idle'
      ? null
      : scStatus === 1
        ? { label: 'SC', cls: 'amber' }
        : scStatus === 2
          ? { label: 'VSC', cls: 'amber' }
          : scStatus === 3
            ? { label: 'FORM', cls: 'blue' }
            : yellowZones > 0
              ? { label: `YEL (${yellowZones})`, cls: 'amber' }
              : { label: 'GREEN', cls: 'green' };

  return (
    <>
      <div className="pw-topbar" role="region" aria-label="Live Pit Wall Controls">
        {/* Left: Live Status & Track Context */}
        <div className="pw-topbar-left">
          {fullBleed && (
            <button
              type="button"
              className="pw-tb-btn subtle"
              onClick={onToggleFullBleed}
              title="Exit Full-Bleed mode and show navigation bar"
            >
              ← Hub
            </button>
          )}

          <span
            className={`pw-source-pill ${
              previewEnabled && source === 'idle'
                ? 'preview'
                : source === 'ps5'
                  ? 'ps5'
                  : source === 'replay'
                    ? 'replay'
                    : 'idle'
            }`}
            title={`SSE Stream: ${streamState}`}
          >
            <span className="pw-source-dot" aria-hidden="true" />
            {previewEnabled && source === 'idle'
              ? 'PREVIEW'
              : source === 'ps5'
                ? 'LIVE PS5'
                : isCaptureReplay
                  ? `CAPTURE ${replay?.progress_pct?.toFixed(0) ?? 0}%`
                  : isLapReplay
                    ? `LAP #${replay?.lap_num ?? ''}`
                    : 'STANDBY'}
          </span>

          {live?.session?.track_name && source !== 'idle' && (
            <span className="pw-context-text">
              <strong>{live.session.track_name}</strong>
              {live.lap?.current_lap_num
                ? ` · L${live.lap.current_lap_num}${live.session.total_laps ? `/${live.session.total_laps}` : ''}`
                : ''}
            </span>
          )}

          {flagBadge && <span className={`pw-flag-pill ${flagBadge.cls}`}>{flagBadge.label}</span>}
        </div>

        {/* Center: Multi-Page Tab Deck */}
        <nav className="pw-page-tabs" aria-label="Pit Wall Pages">
          {layouts.map((layout) => {
            const isActive = activeLayout?.id === layout.id;
            const ruleTag = layout.auto_switch_rule ? RULE_TAG[layout.auto_switch_rule] : null;
            return (
              <button
                key={layout.id}
                type="button"
                className={`pw-page-tab ${isActive ? 'active' : ''}`}
                aria-current={isActive ? 'page' : undefined}
                onClick={() => onSelectLayout(layout.id)}
              >
                <span>{layout.name}</span>
                {ruleTag && (
                  <span
                    className="pw-rule-badge"
                    title={`Auto-activates on ${layout.auto_switch_rule} sessions`}
                  >
                    {ruleTag}
                  </span>
                )}
              </button>
            );
          })}
          <button
            type="button"
            className="pw-page-tab add"
            onClick={onOpenNewPage}
            aria-label="Create new Pit Wall page"
            title="New Page"
          >
            +
          </button>
        </nav>

        {/* Right: Replay, Edit & Viewport Controls */}
        <div className="pw-topbar-right">
          {/* Active Replay Inline Transport (locked in public demo broadcast mode) */}
          {demoMode ? (
            <span
              className="pw-pill green"
              title="Shared read-only broadcast demo — layout edits stay local in your browser, zero files downloaded"
            >
              ● DEMO BROADCAST{live?.session?.track_name ? ` · ${live.session.track_name.toUpperCase()}` : ''}
            </span>
          ) : replay?.active && source !== 'ps5' ? (
            <div className="pw-replay-transport">
              {isCaptureReplay && (
                <button
                  type="button"
                  className="pw-tb-btn"
                  onClick={toggleCapturePause}
                  aria-label={replay.paused ? 'Resume capture replay' : 'Pause capture replay'}
                >
                  {replay.paused ? '▶' : '⏸'}
                </button>
              )}
              <div className="pw-speed-group" role="group" aria-label="Replay speed">
                {(isCaptureReplay ? [1, 2, 4, 8] : [1, 2]).map((spd) => (
                  <button
                    key={spd}
                    type="button"
                    className={`pw-speed-btn ${replay.speed === spd ? 'active' : ''}`}
                    onClick={() => changeActiveReplaySpeed(spd)}
                  >
                    {spd}x
                  </button>
                ))}
              </div>
              <button
                type="button"
                className="pw-tb-btn danger"
                onClick={stopReplay}
                disabled={replayBusy}
              >
                ⏹ Stop
              </button>
            </div>
          ) : (
            source !== 'ps5' && (
              <button
                type="button"
                className="pw-tb-btn"
                onClick={openReplayPicker}
                disabled={streamState !== 'connected'}
                title="Replay a full-session .f1udp.gz capture or single recorded lap"
              >
                ▶ Replay
              </button>
            )
          )}

          {editMode && (
            <>
              <button type="button" className="pw-tb-btn accent" onClick={onOpenAddWidget}>
                + Widget
              </button>
              {activeLayout && (
                <button
                  type="button"
                  className="pw-tb-btn"
                  onClick={onToggleFitMode}
                  title="Switch between zero-scroll Fit to Screen and Scrollable Canvas"
                >
                  {activeLayout.fit_mode === 'fit' ? 'Fit: Screen' : 'Fit: Scroll'}
                </button>
              )}
              {source === 'idle' && (
                <button
                  type="button"
                  className={`pw-tb-btn ${previewEnabled ? 'active-blue' : ''}`}
                  onClick={onTogglePreview}
                  title="Show realistic sample race data while arranging widgets"
                >
                  {previewEnabled ? 'Preview: ON' : 'Preview'}
                </button>
              )}
              <button
                type="button"
                className="pw-tb-btn"
                onClick={onOpenPageSettings}
                aria-label="Page settings"
                title="Page Settings, Auto-Switch, Import/Export"
              >
                ⚙ Page
              </button>
            </>
          )}

          <button
            type="button"
            className={`pw-tb-btn ${!demoMode && live?.ingestion?.bind_error ? 'danger' : !demoMode && (live?.ingestion?.filtered_packets ?? 0) > 0 && source === 'idle' ? 'warn' : ''}`}
            onClick={onOpenConnectionSettings}
            disabled={streamState !== 'connected'}
            title={
              demoMode
                ? 'Public read-only demo — view self-hosting guide and storage privacy details'
                : live?.ingestion?.bind_error
                  ? `UDP bind error: ${live.ingestion.bind_error}`
                  : `UDP :${live?.ingestion?.udp_port ?? 20777} — Configure Bind IP, port, sender filter, and in-game telemetry setup`
            }
          >
            {demoMode ? 'Self-Host Guide' : 'Connection Settings'}
          </button>

          <button
            type="button"
            className={`pw-tb-btn ${editMode ? 'done' : ''}`}
            onClick={onToggleEditMode}
            title={editMode ? 'Lock Pit Wall layout for driving' : 'Unlock grid to move, resize, or add widgets'}
          >
            {saving ? 'Saving…' : editMode ? '✓ Done' : '✎ Edit'}
          </button>

          <button
            type="button"
            className={`pw-tb-btn ${fullBleed ? 'active-blue' : ''}`}
            onClick={onToggleFullBleed}
            aria-label={fullBleed ? 'Exit full-bleed Pit Wall mode' : 'Enter full-bleed Pit Wall mode'}
            title={fullBleed ? 'Show Main Navbar' : 'Full-Bleed Pit Wall (Hide Navbar)'}
          >
            {fullBleed ? '⤡' : '⤢'}
          </button>

          {!fullBleed && !editMode && inspectSessionId && inspectSessionLabel && (
            <a
              href={`#/sessions/${inspectSessionId}`}
              className="pw-tb-link"
              title={`Inspect ${inspectSessionLabel}`}
            >
              Inspect →
            </a>
          )}
        </div>
      </div>

      {/* Replay Picker Native Modal Dialog */}
      <dialog
        ref={replayDialogRef}
        className="pw-modal pw-modal-wide"
        aria-labelledby={replayTitleId}
        {...({ closedby: 'any' } as Record<string, string>)}
      >
        <div className="pw-modal-header">
          <h1 id={replayTitleId} className="pw-modal-title">
            Offline Pit Wall Replay
          </h1>
          <button
            type="button"
            className="pw-modal-close"
            onClick={() => setReplayDialogOpen(false)}
            aria-label="Close replay picker"
          >
            ×
          </button>
        </div>

        <div className="pw-modal-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={replayTab === 'captures'}
            className={`pw-chip-btn ${replayTab === 'captures' ? 'active' : ''}`}
            onClick={() => setReplayTab('captures')}
          >
            Full-Session Captures ({captures.length})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={replayTab === 'laps'}
            className={`pw-chip-btn ${replayTab === 'laps' ? 'active' : ''}`}
            onClick={() => setReplayTab('laps')}
          >
            Single Recorded Laps ({laps.length})
          </button>
        </div>

        <div className="pw-modal-body">
          {replayTab === 'captures' ? (
            <>
              <div className="pw-replay-speed-bar">
                <span>Playback Speed</span>
                <div className="pw-speed-group">
                  {[1, 2, 4, 8].map((spd) => (
                    <button
                      key={spd}
                      type="button"
                      className={`pw-speed-btn ${captureSpeed === spd ? 'active' : ''}`}
                      onClick={() => setCaptureSpeed(spd)}
                    >
                      {spd}x
                    </button>
                  ))}
                </div>
              </div>
              {captures.length === 0 ? (
                <p className="pw-modal-hint">
                  No raw <code>.f1udp.gz</code> captures found yet. Drive a session on PS5 / Xbox / PC to record one automatically.
                </p>
              ) : (
                <div className="pw-replay-list">
                  {captures.map((cap) => (
                    <div key={cap.filename} className="pw-replay-item">
                      <div className="pw-replay-meta">
                        <strong>
                          {cap.track_name || 'Recorded Session'}
                          {cap.session_type ? ` · ${cap.session_type}` : ''}
                        </strong>
                        <span>
                          {cap.size_mb.toFixed(1)} MB
                          {cap.player_laps > 0 ? ` · ${cap.player_laps} laps` : ''}
                          {' · '}
                          {formatSessionDate(cap.modified_at)}
                        </span>
                      </div>
                      <button
                        type="button"
                        className="pw-btn-sm primary"
                        disabled={replayBusy}
                        onClick={() => startCaptureReplay(cap.filename)}
                      >
                        ▶ Play
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : (
            <>
              <div className="pw-replay-speed-bar">
                <span>Playback Speed</span>
                <div className="pw-speed-group">
                  {[1, 2].map((spd) => (
                    <button
                      key={spd}
                      type="button"
                      className={`pw-speed-btn ${lapSpeed === spd ? 'active' : ''}`}
                      onClick={() => setLapSpeed(spd)}
                    >
                      {spd}x
                    </button>
                  ))}
                </div>
              </div>
              {laps.length === 0 ? (
                <p className="pw-modal-hint">No recorded laps with frame telemetry available yet.</p>
              ) : (
                <div className="pw-replay-list">
                  {laps.map((lap) => (
                    <div
                      key={lap.lap_id}
                      className={`pw-replay-item ${selectedLapId === lap.lap_id ? 'selected' : ''}`}
                    >
                      <div className="pw-replay-meta">
                        <strong>
                          {lap.track_name} · L{lap.lap_num} ({formatLapTime(lap.lap_time_ms)})
                        </strong>
                        <span>
                          {lap.session_type} · {lap.driver_name}
                          {lap.tyre_compound ? ` · ${lap.tyre_compound}` : ''}
                        </span>
                      </div>
                      <button
                        type="button"
                        className="pw-btn-sm primary"
                        disabled={replayBusy}
                        onClick={() => startLapReplay(lap.lap_id)}
                      >
                        ▶ Play
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </dialog>
    </>
  );
}
