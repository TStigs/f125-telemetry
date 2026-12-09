import { useEffect, useState } from 'react';
import { API_BASE, formatLapTime, type ReplayableLap } from '../types';
import {
  MAX_TRACE_SAMPLES,
  type LiveSnapshot,
  type TraceSample,
} from '../hooks/useLiveTelemetry';
import './LiveTelemetryPanel.css';

interface LiveTelemetryPanelProps {
  selectedLapId: number | null;
  live: LiveSnapshot | null;
  streamState: 'connecting' | 'connected' | 'reconnecting';
  trace: TraceSample[];
  onResetTrace: () => void;
  showInspector?: boolean;
}

const REV_LIGHT_COUNT = 15;

function formatMs(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '--:--.---';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = (totalSec % 60).toFixed(3).padStart(6, '0');
  return `${mins}:${secs}`;
}

function formatSector(ms: number | null | undefined): string {
  if (!ms || ms <= 0) return '—';
  return `${(ms / 1000).toFixed(3)}s`;
}

function formatGear(gear: number): string {
  if (gear < 0) return 'R';
  if (gear === 0) return 'N';
  return String(gear);
}

function wearSeverity(wear: number): 'ok' | 'warn' | 'crit' {
  if (wear >= 55) return 'crit';
  if (wear >= 25) return 'warn';
  return 'ok';
}

export function LiveTelemetryPanel({
  selectedLapId,
  live,
  streamState,
  trace,
  onResetTrace,
  showInspector = true,
}: LiveTelemetryPanelProps) {
  const [replayBusy, setReplayBusy] = useState(false);
  const [replaySpeed, setReplaySpeed] = useState<number>(1);
  const [replayLaps, setReplayLaps] = useState<ReplayableLap[]>([]);
  const [chosenReplayLapId, setChosenReplayLapId] = useState<number | null>(selectedLapId);

  useEffect(() => {
    if (selectedLapId !== null) {
      setChosenReplayLapId(selectedLapId);
    }
  }, [selectedLapId]);

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_BASE}/api/live/replay/laps?limit=30`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : []))
      .then((rows: ReplayableLap[]) => {
        if (!Array.isArray(rows)) return;
        setReplayLaps(rows);
        setChosenReplayLapId((prev) => {
          if (prev !== null && rows.some((r) => r.lap_id === prev)) return prev;
          return rows[0]?.lap_id ?? prev;
        });
      })
      .catch((err) => {
        if ((err as Error)?.name === 'AbortError') return;
      });
    return () => controller.abort();
  }, []);

  const handleToggleReplay = async () => {
    setReplayBusy(true);
    try {
      if (live?.replay?.active) {
        await fetch(`${API_BASE}/api/live/replay/stop`, { method: 'POST' });
        onResetTrace();
      } else {
        const params = new URLSearchParams({ speed: String(replaySpeed) });
        const targetLapId = chosenReplayLapId ?? selectedLapId;
        if (targetLapId !== null) {
          params.set('lap_id', String(targetLapId));
        }
        onResetTrace();
        await fetch(`${API_BASE}/api/live/replay/start?${params.toString()}`, {
          method: 'POST',
        });
      }
    } catch (err) {
      console.error('Failed to toggle replay', err);
    } finally {
      setReplayBusy(false);
    }
  };

  const handleSelectReplayLap = async (nextLapId: number) => {
    setChosenReplayLapId(nextLapId);
    if (live?.replay?.active) {
      setReplayBusy(true);
      try {
        onResetTrace();
        const params = new URLSearchParams({
          speed: String(replaySpeed),
          lap_id: String(nextLapId),
        });
        await fetch(`${API_BASE}/api/live/replay/start?${params.toString()}`, {
          method: 'POST',
        });
      } finally {
        setReplayBusy(false);
      }
    }
  };

  const handleChangeReplaySpeed = async (nextSpeed: number) => {
    setReplaySpeed(nextSpeed);
    if (live?.replay?.active) {
      const params = new URLSearchParams({ speed: String(nextSpeed) });
      if (live.replay.lap_id !== null) {
        params.set('lap_id', String(live.replay.lap_id));
      }
      await fetch(`${API_BASE}/api/live/replay/start?${params.toString()}`, {
        method: 'POST',
      });
    }
  };

  const source = live?.source ?? 'idle';
  const car = live?.car;
  const lap = live?.lap;
  const tyres = live?.tyres;
  const ingestion = live?.ingestion;

  const activeRevLights = Math.round(((car?.rev_lights_percent ?? 0) / 100) * REV_LIGHT_COUNT);
  const steerPct = Math.max(-1, Math.min(1, car?.steer ?? 0));

  // Build rolling SVG trace paths
  const svgW = 520;
  const svgH = 90;
  const buildPath = (getVal: (s: TraceSample) => number, maxVal: number) => {
    if (trace.length < 2) return '';
    return trace
      .map((s, idx) => {
        const x = (idx / (MAX_TRACE_SAMPLES - 1)) * svgW;
        const clamped = Math.max(0, Math.min(maxVal, getVal(s)));
        const y = svgH - 6 - (clamped / maxVal) * (svgH - 12);
        return `${idx === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  };

  const speedPath = buildPath((s) => s.speed, 360);
  const throttlePath = buildPath((s) => s.throttle, 1);
  const brakePath = buildPath((s) => s.brake, 1);

  return (
    <section className="live-panel" aria-label="Live Telemetry Feed">
      <div className="live-panel-header">
        <div className="live-title-group">
          <span className={`live-source-badge ${source}`}>
            <span className="pulse-dot" aria-hidden="true" />
            {source === 'ps5'
              ? 'LIVE PS5 UDP'
              : source === 'replay'
                ? `REPLAYING LAP #${live?.replay?.lap_num ?? ''}`
                : `WAITING ON UDP :${ingestion?.udp_port ?? 20777}`}
          </span>
          <h2>Live Telemetry</h2>
          {live?.session?.track_name && source !== 'idle' && (
            <span className="live-session-tag">
              {live.session.track_name}
              {live.session.session_type ? ` · ${live.session.session_type}` : ''}
              {live.driver?.name ? ` · ${live.driver.name}` : ''}
            </span>
          )}
        </div>

        <div className="live-controls">
          <span className={`stream-pill ${streamState}`}>
            SSE: {streamState === 'connected' ? '20 Hz' : streamState}
          </span>

          {live?.replay?.active && (
            <div className="speed-toggle" role="group" aria-label="Replay speed">
              {[1, 2].map((spd) => (
                <button
                  key={spd}
                  type="button"
                  className={`btn-speed ${replaySpeed === spd ? 'active' : ''}`}
                  onClick={() => handleChangeReplaySpeed(spd)}
                >
                  {spd}x
                </button>
              ))}
            </div>
          )}

          {replayLaps.length > 0 && source !== 'ps5' && (
            <select
              className="replay-lap-select"
              aria-label="Select recorded lap to replay"
              value={chosenReplayLapId ?? replayLaps[0].lap_id}
              onChange={(e) => handleSelectReplayLap(Number.parseInt(e.target.value, 10))}
              disabled={replayBusy}
            >
              {replayLaps.map((rl) => (
                <option key={rl.lap_id} value={rl.lap_id}>
                  {rl.track_name} · L{rl.lap_num} ({formatLapTime(rl.lap_time_ms)})
                </option>
              ))}
            </select>
          )}

          <button
            type="button"
            className={`btn-replay ${live?.replay?.active ? 'stop' : ''}`}
            onClick={handleToggleReplay}
            disabled={replayBusy || streamState !== 'connected'}
          >
            {live?.replay?.active ? '⏹ Stop Replay' : '▶ Replay Lap'}
          </button>
        </div>
      </div>

      {/* Main Telemetry HUD Grid */}
      <div className={`live-hud-grid ${source === 'idle' ? 'is-idle' : ''}`}>
        {/* 1. Speed, Gear, RPM, DRS */}
        <div className="hud-card hud-primary">
          <div className="rev-lights" aria-label={`Rev lights ${car?.rev_lights_percent ?? 0}%`}>
            {Array.from({ length: REV_LIGHT_COUNT }, (_, i) => {
              const lit = i < activeRevLights;
              const zone = i < 5 ? 'green' : i < 10 ? 'red' : 'purple';
              return <span key={i} className={`rev-led ${zone} ${lit ? 'lit' : ''}`} />;
            })}
          </div>

          <div className="speed-gear-row">
            <div className="speed-readout">
              <span className="speed-number">{Math.round(car?.speed_kph ?? 0)}</span>
              <span className="speed-unit">KM/H</span>
            </div>

            <div className="gear-box" aria-label={`Gear ${formatGear(car?.gear ?? 0)}`}>
              <span className="gear-label">GEAR</span>
              <span className="gear-value">{formatGear(car?.gear ?? 0)}</span>
            </div>
          </div>

          <div className="rpm-drs-row">
            <span className="rpm-readout">
              {(car?.engine_rpm ?? 0).toLocaleString()} <small>RPM</small>
            </span>
            <span
              className={`drs-pill ${
                car?.drs ? 'open' : car?.drs_allowed ? 'allowed' : 'off'
              }`}
            >
              {car?.active_aero_mode
                ? `AERO: ${car.active_aero_mode.toUpperCase()}`
                : car?.drs
                  ? 'DRS OPEN'
                  : car?.drs_allowed
                    ? 'DRS AVAIL'
                    : 'DRS OFF'}
            </span>
          </div>
          {(car?.ers_store_pct !== null || car?.fuel_remaining_kg !== null) && (
            <div className="timing-meta-row">
              <span>ERS: <strong>{car?.ers_store_pct !== null ? `${car?.ers_store_pct}%` : '—'}</strong></span>
              <span>Fuel: <strong>{car?.fuel_remaining_kg !== null ? `${car?.fuel_remaining_kg} kg` : '—'}</strong></span>
            </div>
          )}
        </div>

        {/* 2. Pedals & Steering */}
        <div className="hud-card hud-inputs">
          <div className="hud-card-label">PEDAL & STEERING INPUTS</div>

          <div className="input-bar-row">
            <span className="input-name">THR</span>
            <div className="input-track">
              <div
                className="input-fill throttle"
                style={{ width: `${Math.round((car?.throttle ?? 0) * 100)}%` }}
              />
            </div>
            <span className="input-pct">{Math.round((car?.throttle ?? 0) * 100)}%</span>
          </div>

          <div className="input-bar-row">
            <span className="input-name">BRK</span>
            <div className="input-track">
              <div
                className="input-fill brake"
                style={{ width: `${Math.round((car?.brake ?? 0) * 100)}%` }}
              />
            </div>
            <span className="input-pct">{Math.round((car?.brake ?? 0) * 100)}%</span>
          </div>

          <div className="steer-row">
            <span className="input-name">STR</span>
            <div className="steer-track" aria-label={`Steering ${Math.round(steerPct * 100)}%`}>
              <div className="steer-center-mark" />
              <div
                className="steer-fill"
                style={{
                  left: steerPct >= 0 ? '50%' : `${50 + steerPct * 50}%`,
                  width: `${Math.abs(steerPct) * 50}%`,
                }}
              />
            </div>
            <span className="input-pct">
              {steerPct > 0.01 ? '+' : ''}
              {Math.round(steerPct * 100)}%
            </span>
          </div>
        </div>

        {/* 3. Lap & Sector Timing */}
        <div className="hud-card hud-timing">
          <div className="timing-top">
            <span className="hud-card-label">
              LAP {lap?.current_lap_num ?? '—'}
              {live?.session?.total_laps ? ` / ${live.session.total_laps}` : ''}
            </span>
            <span className={`live-valid-pill ${lap?.is_valid === false ? 'invalid' : 'valid'}`}>
              {lap?.is_valid === false ? 'INVALID' : 'VALID'}
            </span>
          </div>

          <div className="live-lap-clock">{formatMs(lap?.lap_time_ms)}</div>

          <div className="sector-pills">
            <div className={`sector-pill ${lap?.current_sector === 1 ? 'active' : ''}`}>
              <span>S1</span>
              <strong>{formatSector(lap?.sector_1_ms)}</strong>
            </div>
            <div className={`sector-pill ${lap?.current_sector === 2 ? 'active' : ''}`}>
              <span>S2</span>
              <strong>{formatSector(lap?.sector_2_ms)}</strong>
            </div>
            <div className={`sector-pill ${lap?.current_sector === 3 ? 'active' : ''}`}>
              <span>S3</span>
              <strong>{lap?.current_sector === 3 ? 'LIVE' : '—'}</strong>
            </div>
          </div>

          <div className="timing-meta-row">
            <span>Dist: <strong>{Math.round(lap?.distance_m ?? 0)} m</strong></span>
            <span>Top: <strong>{Math.round(lap?.top_speed_kph ?? 0)} km/h</strong></span>
          </div>
        </div>

        {/* 4. Tyres */}
        <div className="hud-card hud-tyres">
          <div className="timing-top">
            <span className="hud-card-label">TYRES</span>
            <span className="compound-chip">
              {tyres?.compound ?? '—'}
              {tyres?.age_laps ? ` · ${tyres.age_laps}L` : ''}
            </span>
          </div>

          <div className="tyre-grid">
            {(
              [
                ['FL', tyres?.wear.fl ?? 0, tyres?.surface_temp_c.fl ?? 0],
                ['FR', tyres?.wear.fr ?? 0, tyres?.surface_temp_c.fr ?? 0],
                ['RL', tyres?.wear.rl ?? 0, tyres?.surface_temp_c.rl ?? 0],
                ['RR', tyres?.wear.rr ?? 0, tyres?.surface_temp_c.rr ?? 0],
              ] as const
            ).map(([corner, wear, temp]) => (
              <div key={corner} className={`tyre-cell ${wearSeverity(wear)}`}>
                <span className="tyre-corner">{corner}</span>
                <span className="tyre-wear">{wear.toFixed(1)}%</span>
                {temp > 0 && <span className="tyre-temp">{temp}°C</span>}
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Live Rolling Trace Strip */}
      <div className="live-trace-box">
        <div className="live-trace-header">
          <span>ROLLING LIVE TRACE (LAST ~6s)</span>
          <div className="trace-legend">
            <span className="legend-item speed">Speed</span>
            <span className="legend-item throttle">Throttle</span>
            <span className="legend-item brake">Brake</span>
            {live?.replay?.active && (
              <span className="replay-progress">
                Lap progress: {live.replay.progress_pct?.toFixed(0) ?? 0}%
              </span>
            )}
          </div>
        </div>
        {trace.length < 2 ? (
          <div className="live-trace-empty">
            Start driving on PS5 / Xbox / PC (UDP port {ingestion?.udp_port ?? 20777}) or click{' '}
            <strong>Replay Recorded Lap</strong> to see live telemetry streaming here.
          </div>
        ) : (
          <svg
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="live-trace-svg"
            preserveAspectRatio="none"
            role="img"
            aria-label="Live speed, throttle, and brake trace"
          >
            <line x1="0" y1={svgH / 2} x2={svgW} y2={svgH / 2} stroke="rgba(255,255,255,0.06)" />
            <path d={throttlePath} fill="none" stroke="#00ff87" strokeWidth="1.5" opacity="0.65" />
            <path d={brakePath} fill="none" stroke="#ff3b30" strokeWidth="1.5" opacity="0.75" />
            <path d={speedPath} fill="none" stroke="#00b0ff" strokeWidth="2.2" />
          </svg>
        )}
      </div>

      {showInspector && <LiveUdpInspector live={live} />}
    </section>
  );
}

export function LiveUdpInspector({ live }: { live: LiveSnapshot | null }) {
  const [showAllPackets, setShowAllPackets] = useState(false);
  const ingestion = live?.ingestion;
  const visiblePacketTypes = (ingestion?.packets_by_type ?? []).filter(
    (p) => showAllPackets || p.handled || p.received > 0 || p.id === 5 || p.id === 11,
  );

  return (
    <div className="live-diagnostics-stack">
      {/* Live Active Car Setup Strip (when Packet #5 received) */}
      {live?.setup && (
        <div className="packet-inspector">
          <div className="packet-summary">
            <span className="inspector-title">ACTIVE CAR SETUP</span>
            <span className="inspector-metric">
              Wings <strong>{live.setup.front_wing}/{live.setup.rear_wing}</strong>
            </span>
            <span className="inspector-metric">
              Diff <strong>{live.setup.on_throttle_diff}% / {live.setup.off_throttle_diff}%</strong>
            </span>
            <span className="inspector-metric">
              Brakes <strong>{live.setup.brake_pressure}% (Bias {live.setup.front_brake_bias}%)</strong>
            </span>
            <span className="inspector-metric">
              PSI{' '}
              <strong>
                {live.setup.front_left_tyre_pressure}/{live.setup.front_right_tyre_pressure}/
                {live.setup.rear_left_tyre_pressure}/{live.setup.rear_right_tyre_pressure}
              </strong>
            </span>
          </div>
        </div>
      )}

      {/* UDP Packet Ingestion Inspector */}
      <div className="packet-inspector">
        <div className="packet-inspector-header">
          <div className="packet-summary">
            <span className="inspector-title">UDP INGESTION INSPECTOR</span>
            <span className="inspector-metric">
              Port <strong>:{ingestion?.udp_port ?? 20777}</strong>
            </span>
            {ingestion?.packet_format && (
              <span className="inspector-metric">
                Format <strong>F1 {ingestion.packet_format}</strong>
              </span>
            )}
            <span className="inspector-metric">
              Rate <strong>{ingestion?.packets_per_sec ?? 0} pkt/s</strong>
            </span>
            <span className="inspector-metric">
              Total <strong>{(ingestion?.packets_total ?? 0).toLocaleString()}</strong>
            </span>
            <span
              className={`inspector-metric ${
                (ingestion?.parse_errors ?? 0) > 0 ? 'has-error' : ''
              }`}
            >
              Parse Errors <strong>{ingestion?.parse_errors ?? 0}</strong>
            </span>
            <span
              className={`inspector-metric ${
                (ingestion?.db_errors ?? 0) > 0 ? 'has-error' : ''
              }`}
            >
              DB Errors <strong>{ingestion?.db_errors ?? 0}</strong>
            </span>
          </div>

          <button
            type="button"
            className="btn-show-all-packets"
            onClick={() => setShowAllPackets((v) => !v)}
          >
            {showAllPackets ? 'Show Key Packets' : 'Show All 16 F1 25 Packets'}
          </button>
        </div>

        <div className="packet-chips-grid">
          {visiblePacketTypes.map((pkt) => (
            <div
              key={pkt.id}
              className={`packet-chip ${pkt.active ? 'active' : ''} ${
                !pkt.handled ? 'unhandled' : ''
              }`}
              title={`Packet #${pkt.id} ${pkt.name} — Received: ${pkt.received}, Parsed: ${pkt.parsed}`}
            >
              <span className={`pkt-dot ${pkt.active ? 'live' : ''}`} />
              <span className="pkt-id">#{pkt.id}</span>
              <span className="pkt-name">{pkt.name}</span>
              <span className="pkt-count">{pkt.received}</span>
              {!pkt.handled && <span className="pkt-tag">TBD</span>}
            </div>
          ))}
        </div>

        {ingestion?.last_error && (
          <div className="packet-error-banner">Last parse error: {ingestion.last_error}</div>
        )}
        {ingestion?.last_db_error && (
          <div className="packet-error-banner">Last DB error: {ingestion.last_db_error}</div>
        )}
      </div>
    </div>
  );
}
