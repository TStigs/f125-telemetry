import { useCallback, useEffect, useRef, useState, type ChangeEvent } from 'react';
import { API_BASE } from '../types';
import './CaptureStorageManager.css';

interface CaptureFileItem {
  filename: string;
  size_bytes: number;
  size_mb: number;
  modified_at: string;
  session_id: number | null;
  session_uid: string | null;
  track_name: string | null;
  session_type: string | null;
  total_laps: number | null;
  player_laps: number;
  is_active: boolean;
  is_orphan: boolean;
}

interface CaptureStorageResponse {
  demo_mode: boolean;
  raw_capture_enabled: boolean;
  captures_dir_display: string | null;
  db_size_bytes: number;
  db_size_mb: number;
  captures_count: number;
  captures_size_bytes: number;
  captures_size_mb: number;
  orphan_count: number;
  orphan_size_mb: number;
  max_upload_mb: number;
  files: CaptureFileItem[];
}

export function CaptureStorageManager({
  open,
  demoMode,
  onChanged,
}: {
  open: boolean;
  demoMode: boolean;
  onChanged?: () => void;
}) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [data, setData] = useState<CaptureStorageResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyFile, setBusyFile] = useState<string | null>(null);
  const [pruning, setPruning] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [reingestOnUpload, setReingestOnUpload] = useState(true);
  const [msg, setMsg] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/captures`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload: CaptureStorageResponse = await res.json();
      setData(payload);
    } catch (err) {
      setMsg({
        tone: 'err',
        text: err instanceof Error ? `Failed to load storage: ${err.message}` : 'Could not load storage.',
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      setMsg(null);
      void load();
    }
  }, [open, load]);

  const handleDelete = async (filename: string) => {
    if (demoMode) return;
    setBusyFile(filename);
    setMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/captures/${encodeURIComponent(filename)}`, {
        method: 'DELETE',
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setMsg({ tone: 'ok', text: `Deleted ${filename} (SQLite session telemetry kept intact).` });
      await load();
      onChanged?.();
    } catch (err) {
      setMsg({ tone: 'err', text: err instanceof Error ? err.message : 'Delete failed' });
    } finally {
      setBusyFile(null);
    }
  };

  const handlePruneOrphans = async () => {
    if (demoMode) return;
    setPruning(true);
    setMsg(null);
    try {
      const res = await fetch(`${API_BASE}/api/captures/prune-orphans`, { method: 'POST' });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const r = await res.json();
      setMsg({
        tone: 'ok',
        text: `Removed ${r.deleted_count} orphaned capture${r.deleted_count === 1 ? '' : 's'} (${r.freed_mb} MB freed).`,
      });
      await load();
      onChanged?.();
    } catch (err) {
      setMsg({ tone: 'err', text: err instanceof Error ? err.message : 'Prune failed' });
    } finally {
      setPruning(false);
    }
  };

  const handleUploadChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || demoMode) return;
    if (!file.name.endsWith('.f1udp.gz')) {
      setMsg({ tone: 'err', text: 'Please select a valid .f1udp.gz capture file.' });
      return;
    }
    setUploading(true);
    setMsg(null);
    try {
      const qs = new URLSearchParams({
        filename: file.name,
        reingest: reingestOnUpload ? 'true' : 'false',
      });
      const res = await fetch(`${API_BASE}/api/captures/upload?${qs}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: file,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
      setMsg({
        tone: 'ok',
        text: body.reingested
          ? `Imported ${body.filename} (${body.size_mb} MB) and re-ingested into SQLite.`
          : `Uploaded ${body.filename} (${body.size_mb} MB) for offline Pit Wall replay.`,
      });
      await load();
      onChanged?.();
    } catch (err) {
      setMsg({ tone: 'err', text: err instanceof Error ? err.message : 'Upload failed' });
    } finally {
      setUploading(false);
    }
  };

  const totalMb = (data?.db_size_mb ?? 0) + (data?.captures_size_mb ?? 0);
  const dbPct = totalMb > 0 ? Math.max(4, ((data?.db_size_mb ?? 0) / totalMb) * 100) : 50;

  if (loading && !data) {
    return <p className="pw-modal-hint">Inspecting local storage usage…</p>;
  }

  return (
    <div className="csm-root">
      {demoMode ? (
        <div className="csm-privacy-banner">
          <strong>Zero files stored on your device.</strong>
          <span>
            This public demo streams curated <code>.f1udp.gz</code> race captures strictly in server
            memory over SSE JSON. Nothing is downloaded unless you explicitly export CSV/JSON.
          </span>
        </div>
      ) : (
        <div className="csm-privacy-banner self">
          <strong>Privacy-first local storage (raw captures default OFF).</strong>
          <span>
            SQLite (~2 MB/race) powers all analysis, strategy forecasting, and single-lap replay.
            Optional <code>.f1udp.gz</code> files (~30–40 MB per 25% race, ~70–90 MB per 50%, up to
            180+ MB per 100%) live strictly on your host disk for full 24-car replays.
          </span>
        </div>
      )}

      {data && (
        <>
          <div className="csm-stats-grid">
            <div className="csm-stat">
              <span>SQLite Database</span>
              <strong className="mono">{data.db_size_mb.toFixed(1)} MB</strong>
              <small>All laps, setups &amp; analytics</small>
            </div>
            <div className="csm-stat">
              <span>Raw .f1udp.gz Captures</span>
              <strong className="mono">{data.captures_size_mb.toFixed(1)} MB</strong>
              <small>{data.captures_count} file{data.captures_count === 1 ? '' : 's'}</small>
            </div>
            <div className="csm-stat">
              <span>Orphaned Captures</span>
              <strong className={`mono ${data.orphan_count > 0 ? 'warn' : ''}`}>
                {data.orphan_count} ({data.orphan_size_mb.toFixed(1)} MB)
              </strong>
              <small>Unlinked from any session</small>
            </div>
          </div>

          <div className="csm-bar-wrap" aria-label="Storage split between SQLite and raw captures">
            <div className="csm-bar-db" style={{ width: `${dbPct}%` }} title={`SQLite ${data.db_size_mb} MB`} />
            <div className="csm-bar-cap" style={{ width: `${100 - dbPct}%` }} title={`Captures ${data.captures_size_mb} MB`} />
          </div>

          {!demoMode && data.captures_dir_display && (
            <div className="csm-path-row">
              <span>Host folder:</span>
              <code>{data.captures_dir_display}</code>
            </div>
          )}

          {!demoMode && (
            <div className="csm-actions-row">
              <div className="csm-upload-group">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".gz,.f1udp.gz"
                  style={{ display: 'none' }}
                  onChange={(e) => void handleUploadChange(e)}
                />
                <button
                  type="button"
                  className="pw-btn-secondary"
                  disabled={uploading}
                  onClick={() => fileInputRef.current?.click()}
                >
                  {uploading ? 'Importing…' : 'Import .f1udp.gz'}
                </button>
                <label className="csm-inline-chk">
                  <input
                    type="checkbox"
                    checked={reingestOnUpload}
                    onChange={(e) => setReingestOnUpload(e.target.checked)}
                    disabled={uploading}
                  />
                  <span>Re-ingest into DB</span>
                </label>
              </div>

              {data.orphan_count > 0 && (
                <button
                  type="button"
                  className="csm-btn-warn"
                  disabled={pruning}
                  onClick={() => void handlePruneOrphans()}
                >
                  {pruning ? 'Pruning…' : `Prune ${data.orphan_count} Orphan${data.orphan_count === 1 ? '' : 's'}`}
                </button>
              )}
            </div>
          )}

          {msg && (
            <div className={`conn-banner ${msg.tone === 'ok' ? 'success' : 'error'}`} role="status">
              {msg.text}
            </div>
          )}

          {data.files.length === 0 ? (
            <p className="pw-modal-hint">
              No <code>.f1udp.gz</code> capture files stored on disk. Enable opt-in capture recording
              in Console Setup if you want full 24-car post-race replays.
            </p>
          ) : (
            <div className="csm-list">
              {data.files.map((f) => (
                <div key={f.filename} className={`csm-file-row ${f.is_orphan ? 'orphan' : ''}`}>
                  <div className="csm-file-meta">
                    <div className="csm-file-title">
                      <strong>
                        {f.track_name
                          ? `${f.track_name} — ${f.session_type ?? 'Session'}`
                          : 'Unlinked Capture'}
                      </strong>
                      {f.is_active && <span className="csm-pill live">PLAYING</span>}
                      {f.is_orphan && <span className="csm-pill warn">ORPHAN</span>}
                    </div>
                    <code className="csm-file-name">{f.filename}</code>
                  </div>
                  <span className="csm-file-size mono">{f.size_mb.toFixed(1)} MB</span>
                  {!demoMode && (
                    <div className="csm-file-btns">
                      <a
                        className="csm-mini-btn"
                        href={`${API_BASE}/api/captures/${encodeURIComponent(f.filename)}/download`}
                        download={f.filename}
                      >
                        Download
                      </a>
                      <button
                        type="button"
                        className="csm-mini-btn danger"
                        disabled={busyFile === f.filename}
                        onClick={() => void handleDelete(f.filename)}
                      >
                        {busyFile === f.filename ? '…' : 'Delete'}
                      </button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
