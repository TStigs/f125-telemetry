import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { API_BASE, type ListenerSettingsData } from '../types';
import { CaptureStorageManager } from './CaptureStorageManager';
import './pitwall/PitWallModals.css';
import './ConnectionSettingsDialog.css';

interface ConnectionSettingsDialogProps {
  open: boolean;
  onClose: () => void;
  onSettingsChanged?: () => void;
}

const IPV4_REGEX =
  /^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/;

function isValidIpv4(value: string): boolean {
  return IPV4_REGEX.test(value.trim());
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to legacy textarea copy for plain-HTTP LAN origins
  }
  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

export function ConnectionSettingsDialog({
  open,
  onClose,
  onSettingsChanged,
}: ConnectionSettingsDialogProps) {
  const titleId = useId();
  const bindHelpId = useId();
  const senderHelpId = useId();
  const displayHelpId = useId();
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  const [data, setData] = useState<ListenerSettingsData | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [toggleBusy, setToggleBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<'ip' | 'port' | null>(null);

  // Editable form state
  const [udpHost, setUdpHost] = useState('0.0.0.0');
  const [udpPort, setUdpPort] = useState('20777');
  const [allowedSenderIp, setAllowedSenderIp] = useState('');
  const [displayHostIp, setDisplayHostIp] = useState('');
  const [rawCaptureEnabled, setRawCaptureEnabled] = useState(false);
  const [modalTab, setModalTab] = useState<'setup' | 'storage'>('setup');
  const dirtyRef = useRef(false);

  const hydrateForm = useCallback((settings: ListenerSettingsData) => {
    setUdpHost(settings.udp_host);
    setUdpPort(String(settings.udp_port));
    setAllowedSenderIp(settings.allowed_sender_ip ?? '');
    setDisplayHostIp(settings.display_host_ip ?? '');
    setRawCaptureEnabled(settings.raw_capture_enabled);
    dirtyRef.current = false;
  }, []);

  const fetchSettings = useCallback(
    async (forceHydrate: boolean) => {
      try {
        const res = await fetch(`${API_BASE}/api/listener/settings`);
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const payload: ListenerSettingsData = await res.json();
        setData(payload);
        if (forceHydrate || !dirtyRef.current) {
          hydrateForm(payload);
        }
      } catch (err) {
        if (forceHydrate) {
          setError(
            err instanceof Error
              ? `Could not load connection settings: ${err.message}`
              : 'Could not reach backend API.',
          );
        }
      } finally {
        if (forceHydrate) {
          setLoading(false);
        }
      }
    },
    [hydrateForm],
  );

  // Open / close native <dialog>
  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    if (open) {
      if (!el.open) {
        try {
          el.showModal();
        } catch {
          // Ignore if already open
        }
      }
    } else if (el.open) {
      el.close();
    }
  }, [open]);

  // Native close event + Safari light-dismiss pointer fallback
  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    const handleClose = () => {
      el.returnValue = '';
      onClose();
    };
    el.addEventListener('close', handleClose);

    const supportsClosedBy =
      typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype;
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const handlePointerDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const handlePointerUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e) && el.open) {
        el.close();
      }
      pressedOutside = false;
    };
    if (!supportsClosedBy) {
      el.addEventListener('pointerdown', handlePointerDown);
      el.addEventListener('pointerup', handlePointerUp);
    }
    return () => {
      el.removeEventListener('close', handleClose);
      if (!supportsClosedBy) {
        el.removeEventListener('pointerdown', handlePointerDown);
        el.removeEventListener('pointerup', handlePointerUp);
      }
    };
  }, [onClose]);

  // Load settings when opened, and refresh live packet counters every 2s while visible
  useEffect(() => {
    if (!open) return;
    setLoading(true);
    setError(null);
    setNotice(null);
    dirtyRef.current = false;
    void fetchSettings(true);

    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void fetchSettings(false);
      }
    }, 2000);
    return () => {
      window.clearInterval(timer);
    };
  }, [open, fetchSettings]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async (key: 'ip' | 'port', value: string) => {
    const ok = await copyText(value);
    if (!ok) return;
    setCopiedKey(key);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedKey(null);
    }, 1800);
  };

  const handleToggleListener = async () => {
    if (!data || data.demo_mode) return;
    setToggleBusy(true);
    setError(null);
    setNotice(null);
    try {
      const endpoint = data.listener_running ? '/api/listener/stop' : '/api/listener/start';
      const res = await fetch(`${API_BASE}${endpoint}`, { method: 'POST' });
      const body = (await res.json().catch(() => ({}))) as {
        success?: boolean;
        running?: boolean;
        error?: string | null;
        detail?: string;
      };
      if (!res.ok) {
        setError(body.detail || `Failed with HTTP ${res.status}`);
      } else if (!data.listener_running && body.success === false) {
        setError(body.error || 'Could not start UDP listener.');
      } else {
        setNotice(body.running ? 'UDP listener started.' : 'UDP listener stopped.');
      }
      await fetchSettings(false);
      onSettingsChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Network error updating listener state.');
    } finally {
      setToggleBusy(false);
    }
  };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (data?.demo_mode) return;
    setError(null);
    setNotice(null);

    const trimmedHost = udpHost.trim();
    const trimmedSender = allowedSenderIp.trim();
    const trimmedDisplay = displayHostIp.trim();
    const parsedPort = Number.parseInt(udpPort.trim(), 10);

    if (!isValidIpv4(trimmedHost)) {
      setError('Bind IP must be a valid IPv4 address (for example 0.0.0.0 or 127.0.0.1).');
      return;
    }
    if (!Number.isInteger(parsedPort) || parsedPort < 1 || parsedPort > 65535) {
      setError('UDP Port must be a whole number between 1 and 65535.');
      return;
    }
    if (trimmedSender && !isValidIpv4(trimmedSender)) {
      setError('Allowed Console / Sender IP must be a valid IPv4 address or left blank.');
      return;
    }
    if (trimmedDisplay && !isValidIpv4(trimmedDisplay)) {
      setError('Display Host IP must be a valid IPv4 address or left blank.');
      return;
    }

    setSaving(true);
    try {
      const res = await fetch(`${API_BASE}/api/listener/settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          udp_host: trimmedHost,
          udp_port: parsedPort,
          allowed_sender_ip: trimmedSender || null,
          display_host_ip: trimmedDisplay || null,
          raw_capture_enabled: rawCaptureEnabled,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as ListenerSettingsData & {
        detail?: string;
      };
      if (!res.ok) {
        setError(body.detail || `Could not save settings (HTTP ${res.status}).`);
        return;
      }
      setData(body);
      hydrateForm(body);
      setNotice(
        body.listener_running
          ? `Saved & listening on ${body.active_udp_host}:${body.active_udp_port}.`
          : `Saved (${body.udp_host}:${body.udp_port}). Click Start Listener when ready to record.`,
      );
      onSettingsChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Network error saving connection settings.');
    } finally {
      setSaving(false);
    }
  };

  const handleResetDefaults = async () => {
    if (data?.demo_mode) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`${API_BASE}/api/listener/settings/reset`, {
        method: 'POST',
      });
      const body = (await res.json().catch(() => ({}))) as ListenerSettingsData & {
        detail?: string;
      };
      if (!res.ok) {
        setError(body.detail || `Could not reset settings (HTTP ${res.status}).`);
        return;
      }
      setData(body);
      hydrateForm(body);
      setNotice(`Restored defaults (${body.udp_host}:${body.udp_port}).`);
      onSettingsChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Network error resetting settings.');
    } finally {
      setSaving(false);
    }
  };

  const parsedDraftPort = Number.parseInt(udpPort.trim(), 10);
  const previewPort =
    Number.isInteger(parsedDraftPort) && parsedDraftPort >= 1 && parsedDraftPort <= 65535
      ? String(parsedDraftPort)
      : String(data?.udp_port ?? 20777);

  const previewGameIp = data?.demo_mode
    ? null
    : (isValidIpv4(displayHostIp) ? displayHostIp.trim() : null) ||
      (isValidIpv4(udpHost) && udpHost.trim() !== '0.0.0.0' ? udpHost.trim() : null) ||
      data?.recommended_game_ip ||
      data?.detected_lan_ip ||
      null;

  const isReceiving = (data?.packets_per_sec ?? 0) > 0;
  const hasBindError = Boolean(data?.bind_error);
  const isFilteredWarn =
    Boolean(data?.allowed_sender_ip) &&
    (data?.filtered_packets ?? 0) > 0 &&
    !isReceiving;
  const showPrivilegedPortHint =
    Number.isInteger(parsedDraftPort) && parsedDraftPort >= 1 && parsedDraftPort < 1024;
  const isReadOnly = Boolean(data?.demo_mode);

  const statusTone = hasBindError
    ? 'error'
    : isReceiving
      ? 'live'
      : isFilteredWarn
        ? 'warn'
        : data?.listener_running
          ? 'listening'
          : 'stopped';

  const statusLabel = hasBindError
    ? 'Bind Error'
    : isReceiving
      ? `Receiving ${data?.packets_per_sec ?? 0} pkt/s${data?.packet_format ? ` · F1 ${data.packet_format}` : ''}`
      : isFilteredWarn
        ? `Filtering Packets (${data?.filtered_packets ?? 0} ignored)`
        : data?.listener_running
          ? `Listening on ${data.active_udp_host}:${data.active_udp_port}`
          : data?.listener_disabled_by_env
            ? 'Offline Mode (F1_DISABLE_LISTENER=1)'
            : 'Listener Stopped';

  const bindPresets: Array<{ label: string; value: string }> = [
    { label: '0.0.0.0 (All)', value: '0.0.0.0' },
  ];
  for (const ip of data?.local_ips ?? []) {
    bindPresets.push({ label: `${ip} (LAN)`, value: ip });
  }
  bindPresets.push({ label: '127.0.0.1 (Same PC)', value: '127.0.0.1' });

  return (
    <dialog
      ref={dialogRef}
      className="pw-modal conn-modal"
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="pw-modal-header">
        <div>
          <h1 id={titleId} className="pw-modal-title">
            Connection Settings
          </h1>
          <p className="conn-subtitle">
            Configure this host&apos;s UDP listener and copy the address into F1 25 / F1 26.
          </p>
        </div>
        <button
          type="button"
          className="pw-modal-close"
          onClick={onClose}
          aria-label="Close connection settings"
        >
          ×
        </button>
      </div>

      <div className="conn-tab-bar" role="tablist" aria-label="Settings sections">
        <button
          type="button"
          role="tab"
          aria-selected={modalTab === 'setup'}
          className={`subview-btn ${modalTab === 'setup' ? 'active' : ''}`}
          onClick={() => setModalTab('setup')}
        >
          Console Setup
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={modalTab === 'storage'}
          className={`subview-btn ${modalTab === 'storage' ? 'active' : ''}`}
          onClick={() => setModalTab('storage')}
        >
          Storage &amp; Replays
        </button>
      </div>

      {modalTab === 'storage' ? (
        <div className="conn-form">
          <div className="pw-modal-body">
            <CaptureStorageManager
              open={open && modalTab === 'storage'}
              demoMode={isReadOnly}
              onChanged={onSettingsChanged}
            />
          </div>
          <div className="pw-modal-footer">
            <span />
            <div className="pw-modal-footer-right">
              <button type="button" className="pw-btn-secondary" onClick={onClose}>
                Close
              </button>
            </div>
          </div>
        </div>
      ) : (
      <form onSubmit={handleSubmit} className="conn-form" noValidate>
        <div className="pw-modal-body">
          {loading && !data ? (
            <p className="pw-modal-hint">Loading UDP listener configuration…</p>
          ) : (
            <>
              {isReadOnly && (
                <>
                  <div className="conn-banner info" role="status">
                    Public demo mode (<code>F1_DEMO_MODE=1</code>). Live UDP controls and host LAN
                    IPs are hidden, and <strong>zero files are written to your computer</strong>.
                  </div>
                  <div className="conn-docker-card">
                    <strong>Run locally with your own PS5 / Xbox / PC (Docker):</strong>
                    <pre>{`docker compose up -d\n# Open http://localhost:8000 · In F1 25/26 set UDP Broadcast = Off, Port = 20777`}</pre>
                    <span>
                      Your telemetry stays strictly on your own machine (SQLite ~2 MB/race; raw{' '}
                      <code>.f1udp.gz</code> replay capture defaults OFF).
                    </span>
                  </div>
                </>
              )}
              {!isReadOnly && data?.docker_subnet_warning && (
                <div className="conn-banner info" role="status">
                  Detected a container bridge IP (<code>{data.detected_lan_ip}</code>). In F1 25/26,
                  enter your host Mac/PC&apos;s LAN IP (or set <code>F1_DISPLAY_HOST_IP</code> in{' '}
                  <code>docker-compose.yml</code>) with <strong>UDP Broadcast Mode: Off</strong>.
                </div>
              )}

              {/* Live status & in-game setup guide card */}
              <section className="conn-guide-card" aria-label="In-game telemetry setup">
                <div className="conn-status-row">
                  <div className={`conn-status-pill ${statusTone}`}>
                    <span className="conn-status-dot" aria-hidden="true" />
                    <span>{statusLabel}</span>
                  </div>
                  {!isReadOnly && data && !data.listener_disabled_by_env && (
                    <button
                      type="button"
                      className={`pw-btn-sm ${data.listener_running ? 'secondary' : 'primary'}`}
                      onClick={handleToggleListener}
                      disabled={toggleBusy || saving}
                    >
                      {toggleBusy
                        ? 'Working…'
                        : data.listener_running
                          ? 'Stop Listener'
                          : 'Start Listener'}
                    </button>
                  )}
                </div>

                {data?.bind_error && (
                  <div className="conn-banner error" role="alert">
                    {data.bind_error}
                  </div>
                )}

                {isFilteredWarn && data?.last_sender_ip && (
                  <div className="conn-banner warn" role="status">
                    <span>
                      Packets arrived from <code>{data.last_sender_ip}</code>, but the sender filter
                      only allows <code>{data.allowed_sender_ip}</code>.
                    </span>
                    <button
                      type="button"
                      className="conn-inline-action"
                      onClick={() => {
                        setAllowedSenderIp(data.last_sender_ip ?? '');
                        dirtyRef.current = true;
                      }}
                    >
                      Use {data.last_sender_ip}
                    </button>
                  </div>
                )}

                <div className="conn-guide-heading">
                  Enter in <strong>F1 25 / F1 26 → Settings → Telemetry Settings</strong>
                </div>

                <dl className="conn-kv-grid">
                  <div className="conn-kv-item highlight">
                    <dt>UDP IP Address</dt>
                    <dd>
                      <code>{previewGameIp ?? 'Run locally to detect LAN IP'}</code>
                      {previewGameIp && (
                        <button
                          type="button"
                          className="conn-copy-btn"
                          onClick={() => void handleCopy('ip', previewGameIp)}
                        >
                          {copiedKey === 'ip' ? 'Copied' : 'Copy'}
                        </button>
                      )}
                    </dd>
                  </div>

                  <div className="conn-kv-item highlight">
                    <dt>UDP Port</dt>
                    <dd>
                      <code>{previewPort}</code>
                      <button
                        type="button"
                        className="conn-copy-btn"
                        onClick={() => void handleCopy('port', previewPort)}
                      >
                        {copiedKey === 'port' ? 'Copied' : 'Copy'}
                      </button>
                    </dd>
                  </div>

                  <div className="conn-kv-item">
                    <dt>UDP Telemetry</dt>
                    <dd>On</dd>
                  </div>
                  <div className="conn-kv-item">
                    <dt>Broadcast Mode</dt>
                    <dd>Off (Unicast)</dd>
                  </div>
                  <div className="conn-kv-item">
                    <dt>Send Rate</dt>
                    <dd>20Hz or 60Hz</dd>
                  </div>
                  <div className="conn-kv-item">
                    <dt>UDP Format</dt>
                    <dd>2025 / 2026 (Auto)</dd>
                  </div>
                </dl>

                {data && (
                  <div className="conn-telemetry-foot">
                    <span>
                      Total packets: <strong>{data.packets_total.toLocaleString()}</strong>
                    </span>
                    {data.last_sender_ip && !isReadOnly && (
                      <span>
                        Last device: <code>{data.last_sender_ip}</code>
                      </span>
                    )}
                    <span>
                      Config source:{' '}
                      <strong>{data.source === 'database' ? 'Saved in SQLite' : 'Defaults'}</strong>
                    </span>
                  </div>
                )}
              </section>

              {/* Editable settings */}
              <div className="pw-field-row two-col">
                <label className="pw-field">
                  <span>Bind IP (This Computer)</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={udpHost}
                    onChange={(e) => {
                      setUdpHost(e.target.value);
                      dirtyRef.current = true;
                    }}
                    placeholder="0.0.0.0"
                    aria-describedby={bindHelpId}
                    disabled={isReadOnly || saving}
                    required
                  />
                  <small id={bindHelpId} className="conn-field-help">
                    Keep <code>0.0.0.0</code> to listen on all adapters. Do not enter your
                    PS5/Xbox IP here.
                  </small>
                </label>

                <label className="pw-field">
                  <span>UDP Port</span>
                  <input
                    type="number"
                    min={1}
                    max={65535}
                    step={1}
                    value={udpPort}
                    onChange={(e) => {
                      setUdpPort(e.target.value);
                      dirtyRef.current = true;
                    }}
                    placeholder="20777"
                    disabled={isReadOnly || saving}
                    required
                  />
                  <small className="conn-field-help">
                    {showPrivilegedPortHint
                      ? 'Ports below 1024 usually require admin privileges.'
                      : 'Default 20777. Change if SimHub or another app uses it.'}
                  </small>
                </label>
              </div>

              {!isReadOnly && (
                <div className="conn-preset-row" aria-label="Quick bind IP presets">
                  <span className="conn-preset-label">Bind quick-pick:</span>
                  {bindPresets.map((preset) => (
                    <button
                      key={preset.value}
                      type="button"
                      className={`conn-preset-chip ${udpHost.trim() === preset.value ? 'active' : ''}`}
                      onClick={() => {
                        setUdpHost(preset.value);
                        dirtyRef.current = true;
                      }}
                      disabled={saving}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              )}

              <div className="pw-field-row two-col">
                <label className="pw-field">
                  <span>Allowed Console / Sender IP (Optional)</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={allowedSenderIp}
                    onChange={(e) => {
                      setAllowedSenderIp(e.target.value);
                      dirtyRef.current = true;
                    }}
                    placeholder="Any device on LAN"
                    aria-describedby={senderHelpId}
                    disabled={isReadOnly || saving}
                  />
                  <small id={senderHelpId} className="conn-field-help">
                    Optional PS5/Xbox/PC IP filter. Leave blank to accept any sender on your network.
                    {data?.last_sender_ip &&
                      !isReadOnly &&
                      allowedSenderIp.trim() !== data.last_sender_ip && (
                        <>
                          {' '}
                          <button
                            type="button"
                            className="conn-inline-link"
                            onClick={() => {
                              setAllowedSenderIp(data.last_sender_ip ?? '');
                              dirtyRef.current = true;
                            }}
                          >
                            Use {data.last_sender_ip}
                          </button>
                        </>
                      )}
                  </small>
                </label>

                <label className="pw-field">
                  <span>Display Host IP Override (Optional)</span>
                  <input
                    type="text"
                    inputMode="decimal"
                    value={displayHostIp}
                    onChange={(e) => {
                      setDisplayHostIp(e.target.value);
                      dirtyRef.current = true;
                    }}
                    placeholder={
                      data?.detected_lan_ip ? `Auto (${data.detected_lan_ip})` : 'Auto-detect'
                    }
                    aria-describedby={displayHelpId}
                    disabled={isReadOnly || saving}
                  />
                  <small id={displayHelpId} className="conn-field-help">
                    Optional override for the setup card above if a VPN adapter hides your LAN IP.
                  </small>
                </label>
              </div>

              <label className="pw-checkbox-field">
                <input
                  type="checkbox"
                  checked={rawCaptureEnabled}
                  onChange={(e) => {
                    setRawCaptureEnabled(e.target.checked);
                    dirtyRef.current = true;
                  }}
                  disabled={isReadOnly || saving}
                />
                <span>
                  Opt-in: record lossless raw <code>.f1udp.gz</code> files for full 24-car replays{' '}
                  <small className="conn-field-help">
                    (Default OFF — SQLite alone is ~2 MB/race and powers all analysis. Raw captures add
                    ~30–40 MB per 25% race, ~70–90 MB per 50%, or 140–180+ MB per 100%.)
                  </small>
                </span>
              </label>

              <p className="conn-firewall-note">
                Tip: Both your game device and this computer must be on the same LAN, with inbound
                UDP port <strong>{previewPort}</strong> allowed through your firewall.
              </p>

              {error && (
                <div className="conn-banner error" role="alert">
                  {error}
                </div>
              )}
              {notice && (
                <div className="conn-banner success" role="status">
                  {notice}
                </div>
              )}
            </>
          )}
        </div>

        <div className="pw-modal-footer">
          {!isReadOnly ? (
            <button
              type="button"
              className="pw-btn-secondary"
              onClick={() => void handleResetDefaults()}
              disabled={saving || loading}
            >
              Reset Defaults
            </button>
          ) : (
            <span />
          )}
          <div className="pw-modal-footer-right">
            <button type="button" className="pw-btn-secondary" onClick={onClose}>
              {isReadOnly ? 'Close' : 'Cancel'}
            </button>
            {!isReadOnly && (
              <button
                type="submit"
                className="pw-btn-primary"
                disabled={saving || loading || !data}
              >
                {saving ? 'Applying…' : 'Save & Apply'}
              </button>
            )}
          </div>
        </div>
      </form>
      )}
    </dialog>
  );
}
