import { useEffect, useId, useMemo, useState } from 'react';
import { API_BASE, formatLapTime } from '../types';
import './TelemetryLab.css';

interface TelemetryFrame {
  id: number;
  frame_id: number;
  distance: number;
  speed: number;
  engine_rpm?: number | null;
  gear: number;
  throttle: number;
  brake: number;
  steer: number;
  x_coord: number;
  z_coord: number;
  lap_time_ms: number;
}

interface CompareLapMeta {
  lap_id: number;
  session_id: number | null;
  track_name: string;
  session_type: string | null;
  lap_num: number;
  driver_name: string;
  lap_time_ms: number | null;
  sector_1_ms: number | null;
  sector_2_ms: number | null;
  sector_3_ms: number | null;
  tyre_compound: string;
  is_valid: boolean;
  frame_count: number;
}

interface ComparePoint {
  distance: number;
  delta_ms: number;
  speed_a: number;
  speed_b: number;
  throttle_a: number;
  throttle_b: number;
  brake_a: number;
  brake_b: number;
  gear_a: number;
  gear_b: number;
  rpm_a: number | null;
  rpm_b: number | null;
  x_a: number;
  z_a: number;
  x_b: number;
  z_b: number;
}

interface ComparePayload {
  lap_a: CompareLapMeta;
  lap_b: CompareLapMeta;
  step_m: number;
  start_distance_m: number;
  end_distance_m: number;
  summary: {
    final_delta_ms: number;
    sector_deltas_ms: {
      s1: number | null;
      s2: number | null;
      s3: number | null;
    };
    max_gain_ms: number;
    max_gain_dist_m: number;
    max_loss_ms: number;
    max_loss_dist_m: number;
    top_speed_a: number;
    top_speed_b: number;
    top_speed_delta: number;
    full_throttle_pct_a: number;
    full_throttle_pct_b: number;
    braking_pct_a: number;
    braking_pct_b: number;
  };
  points: ComparePoint[];
}

interface TelemetryLabProps {
  selectedLapId: number | null;
  compareLapId?: number | null;
  lapNum: number;
  driverName: string;
}

const CHART_WIDTH = 800;
const PAD_LEFT = 54;
const PAD_RIGHT = 16;
const PLOT_W = CHART_WIDTH - PAD_LEFT - PAD_RIGHT;

const DELTA_HEIGHT = 152;
const DELTA_PAD_TOP = 16;
const DELTA_PAD_BOTTOM = 26;
const DELTA_PLOT_H = DELTA_HEIGHT - DELTA_PAD_TOP - DELTA_PAD_BOTTOM;

const SPEED_HEIGHT = 192;
const SPEED_PAD_TOP = 16;
const SPEED_PAD_BOTTOM = 26;
const SPEED_PLOT_H = SPEED_HEIGHT - SPEED_PAD_TOP - SPEED_PAD_BOTTOM;

const PEDAL_HEIGHT = 150;
const PEDAL_PAD_TOP = 16;
const PEDAL_PAD_BOTTOM = 26;
const PEDAL_PLOT_H = PEDAL_HEIGHT - PEDAL_PAD_TOP - PEDAL_PAD_BOTTOM;

const OVERLAY_PEDAL_HEIGHT = 122;
const OVERLAY_PEDAL_PAD_TOP = 14;
const OVERLAY_PEDAL_PAD_BOTTOM = 24;
const OVERLAY_PEDAL_PLOT_H =
  OVERLAY_PEDAL_HEIGHT - OVERLAY_PEDAL_PAD_TOP - OVERLAY_PEDAL_PAD_BOTTOM;

const COLOR_A = '#00b0ff';
const COLOR_B = '#ff9f1c';

function findNearestByDistance<T extends { distance: number }>(items: T[], targetDist: number): number {
  let lo = 0;
  let hi = items.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (items[mid].distance < targetDist) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  if (lo > 0) {
    const dCurr = Math.abs(items[lo].distance - targetDist);
    const dPrev = Math.abs(items[lo - 1].distance - targetDist);
    if (dPrev <= dCurr) return lo - 1;
  }
  return lo;
}

function formatGear(gear: number): string {
  if (gear < 0) return 'R';
  if (gear === 0) return 'N';
  return String(gear);
}

function formatDeltaMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sec = ms / 1000;
  const sign = sec > 0 ? '+' : '';
  return `${sign}${sec.toFixed(3)}s`;
}

function buildDistanceTicks(minDist: number, maxDist: number): number[] {
  const distSpan = Math.max(1, maxDist - minDist);
  const rawStep = distSpan / 5;
  const distStep =
    rawStep <= 100
      ? 100
      : rawStep <= 250
        ? 250
        : rawStep <= 500
          ? 500
          : rawStep <= 1000
            ? 1000
            : 2000;
  const ticks: number[] = [];
  for (let d = Math.ceil(minDist / distStep) * distStep; d <= maxDist; d += distStep) {
    ticks.push(d);
  }
  return ticks;
}

function getSvgXFromPointer(e: React.PointerEvent<SVGSVGElement>): number | null {
  const svg = e.currentTarget;
  const ctm = svg.getScreenCTM();
  if (ctm) {
    return new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm.inverse()).x;
  }
  const rect = svg.getBoundingClientRect();
  if (rect.width <= 0) return null;
  return ((e.clientX - rect.left) / rect.width) * CHART_WIDTH;
}

export const TelemetryLab: React.FC<TelemetryLabProps> = ({
  selectedLapId,
  compareLapId = null,
  lapNum,
  driverName,
}) => {
  const clipUid = useId().replace(/:/g, '');
  const isComparing = Boolean(selectedLapId && compareLapId && compareLapId !== selectedLapId);

  // Single-lap state
  const [frames, setFrames] = useState<TelemetryFrame[]>([]);
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [includeOutLap, setIncludeOutLap] = useState<boolean>(false);
  const [loadingSingle, setLoadingSingle] = useState<boolean>(false);

  // 2-lap comparison state
  const [compareData, setCompareData] = useState<ComparePayload | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [compareHoverIndex, setCompareHoverIndex] = useState<number | null>(null);
  const [loadingCompare, setLoadingCompare] = useState<boolean>(false);

  // Fetch single-lap frames when NOT comparing
  useEffect(() => {
    if (!selectedLapId || isComparing) {
      return;
    }
    const controller = new AbortController();
    setLoadingSingle(true);
    setHoverIndex(null);
    setIncludeOutLap(false);

    fetch(`${API_BASE}/api/laps/${selectedLapId}/telemetry`, { signal: controller.signal })
      .then((res) => res.json())
      .then((data: TelemetryFrame[]) => {
        setFrames(Array.isArray(data) ? data : []);
        setLoadingSingle(false);
      })
      .catch((err) => {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to load lap telemetry', err);
        setLoadingSingle(false);
      });

    return () => {
      controller.abort();
    };
  }, [selectedLapId, isComparing]);

  // Fetch 2-lap distance-interpolated comparison when comparing
  useEffect(() => {
    if (!isComparing || !selectedLapId || !compareLapId) {
      setCompareData(null);
      setCompareError(null);
      setCompareHoverIndex(null);
      return;
    }
    const controller = new AbortController();
    setLoadingCompare(true);
    setCompareError(null);
    setCompareHoverIndex(null);

    fetch(
      `${API_BASE}/api/laps/compare?lap_a=${selectedLapId}&lap_b=${compareLapId}&step_m=10`,
      { signal: controller.signal },
    )
      .then(async (res) => {
        if (!res.ok) {
          const errBody = await res.json().catch(() => ({}));
          throw new Error(errBody.detail || `Comparison failed (${res.status})`);
        }
        return res.json();
      })
      .then((payload: ComparePayload) => {
        setCompareData(payload);
        setLoadingCompare(false);
      })
      .catch((err) => {
        if ((err as Error)?.name === 'AbortError') return;
        setCompareError((err as Error)?.message || 'Failed to compare laps');
        setCompareData(null);
        setLoadingCompare(false);
      });

    return () => {
      controller.abort();
    };
  }, [isComparing, selectedLapId, compareLapId]);

  const sortedFrames = useMemo(
    () => [...frames].sort((a, b) => a.distance - b.distance),
    [frames],
  );

  const hasOutLapSegment = useMemo(() => {
    if (sortedFrames.length < 2) return false;
    return (
      sortedFrames[0].distance < -50 &&
      sortedFrames[sortedFrames.length - 1].distance > 100
    );
  }, [sortedFrames]);

  const displayFrames = useMemo(() => {
    if (!hasOutLapSegment || includeOutLap) return sortedFrames;
    const positive = sortedFrames.filter((f) => f.distance >= 0);
    return positive.length >= 2 ? positive : sortedFrames;
  }, [sortedFrames, hasOutLapSegment, includeOutLap]);

  useEffect(() => {
    setHoverIndex(null);
  }, [includeOutLap]);

  if (!selectedLapId) {
    return (
      <div className="telemetry-lab-placeholder">
        <h3>Telemetry &amp; Track Map Lab</h3>
        <p>
          Select a lap above or from the Laps tab to view corner-by-corner speed traces, pedal
          inputs, and the SVG track map.
        </p>
      </div>
    );
  }

  // ==================== 2-LAP OVERLAY COMPARISON MODE ====================
  if (isComparing) {
    if (loadingCompare) {
      return <div className="telemetry-lab-loading">Interpolating 2-lap comparison...</div>;
    }
    if (compareError) {
      return (
        <div className="telemetry-lab-placeholder">
          <h3>Unable to Compare Selected Laps</h3>
          <p>{compareError}</p>
        </div>
      );
    }
    if (!compareData || compareData.points.length < 2) {
      return (
        <div className="telemetry-lab-placeholder">
          <h3>No Overlapping Telemetry Found</h3>
          <p>Choose two completed laps with frame-by-frame telemetry to overlay them.</p>
        </div>
      );
    }

    const { lap_a: lapA, lap_b: lapB, summary, points } = compareData;
    const minDist = points[0].distance;
    const maxDist = points[points.length - 1].distance;
    const distSpan = Math.max(1, maxDist - minDist);
    const xForDist = (d: number) => PAD_LEFT + ((d - minDist) / distSpan) * PLOT_W;
    const distTicks = buildDistanceTicks(minDist, maxDist);

    // Symmetric Time Delta scale (seconds) centered at 0
    const maxAbsDeltaMs = Math.max(
      250,
      ...points.map((p) => Math.abs(p.delta_ms)),
    );
    const deltaAxisSec = Math.ceil((maxAbsDeltaMs / 1000) * 4) / 4; // round to nearest 0.25s
    const deltaZeroY = DELTA_PAD_TOP + DELTA_PLOT_H / 2;
    const yForDeltaMs = (ms: number) => {
      const sec = Math.max(-deltaAxisSec, Math.min(deltaAxisSec, ms / 1000));
      return deltaZeroY - (sec / deltaAxisSec) * (DELTA_PLOT_H / 2);
    };

    const deltaCoords = points.map((p) => ({
      x: xForDist(p.distance),
      y: yForDeltaMs(p.delta_ms),
    }));
    const deltaPolyline = deltaCoords
      .map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`)
      .join(' ');
    const deltaAreaD =
      `M ${deltaCoords[0].x.toFixed(1)} ${deltaZeroY.toFixed(1)} ` +
      deltaCoords.map((c) => `L ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ') +
      ` L ${deltaCoords[deltaCoords.length - 1].x.toFixed(1)} ${deltaZeroY.toFixed(1)} Z`;

    // Speed Y axis
    const rawMaxSpeed = Math.max(
      100,
      ...points.map((p) => Math.max(p.speed_a, p.speed_b)),
    );
    const speedAxisMax = Math.max(200, Math.ceil(rawMaxSpeed / 50) * 50);
    const speedTickStep = speedAxisMax > 300 ? 100 : 50;
    const speedTicks: number[] = [];
    for (let s = 0; s <= speedAxisMax; s += speedTickStep) speedTicks.push(s);
    const yForSpeed = (spd: number) =>
      SPEED_PAD_TOP + (1 - Math.max(0, Math.min(speedAxisMax, spd)) / speedAxisMax) * SPEED_PLOT_H;

    // Pedal Y axis
    const yForOverlayPedal = (val: number) =>
      OVERLAY_PEDAL_PAD_TOP +
      (1 - Math.max(0, Math.min(1, val))) * OVERLAY_PEDAL_PLOT_H;

    const speedPointsA = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForSpeed(p.speed_a).toFixed(1)}`)
      .join(' ');
    const speedPointsB = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForSpeed(p.speed_b).toFixed(1)}`)
      .join(' ');

    const throttlePointsA = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForOverlayPedal(p.throttle_a).toFixed(1)}`)
      .join(' ');
    const throttlePointsB = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForOverlayPedal(p.throttle_b).toFixed(1)}`)
      .join(' ');

    const brakePointsA = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForOverlayPedal(p.brake_a).toFixed(1)}`)
      .join(' ');
    const brakePointsB = points
      .map((p) => `${xForDist(p.distance).toFixed(1)},${yForOverlayPedal(p.brake_b).toFixed(1)}`)
      .join(' ');

    // Uniform 1:1 Track Map bounds across both laps
    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;
    for (const p of points) {
      if (p.x_a < minX) minX = p.x_a;
      if (p.x_a > maxX) maxX = p.x_a;
      if (p.z_a < minZ) minZ = p.z_a;
      if (p.z_a > maxZ) maxZ = p.z_a;
    }
    const rangeX = Math.max(1, maxX - minX);
    const rangeZ = Math.max(1, maxZ - minZ);
    const mapWidth = 360;
    const mapHeight = 290;
    const mapPad = 24;
    const mapScale = Math.min(
      (mapWidth - 2 * mapPad) / rangeX,
      (mapHeight - 2 * mapPad) / rangeZ,
    );
    const mapOffsetX = (mapWidth - rangeX * mapScale) / 2;
    const mapOffsetY = (mapHeight - rangeZ * mapScale) / 2;

    const getMapCoords = (x: number, z: number) => ({
      svgX: mapOffsetX + (x - minX) * mapScale,
      svgY: mapOffsetY + (maxZ - z) * mapScale,
    });

    const trackPathD = points
      .map((p, idx) => {
        const { svgX, svgY } = getMapCoords(p.x_a, p.z_a);
        return `${idx === 0 ? 'M' : 'L'} ${svgX.toFixed(1)} ${svgY.toFixed(1)}`;
      })
      .join(' ');

    const handleComparePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
      const svgX = getSvgXFromPointer(e);
      if (svgX === null) return;
      const clampedX = Math.max(PAD_LEFT, Math.min(CHART_WIDTH - PAD_RIGHT, svgX));
      const targetDist = minDist + ((clampedX - PAD_LEFT) / PLOT_W) * distSpan;
      setCompareHoverIndex(findNearestByDistance(points, targetDist));
    };

    const activePt =
      compareHoverIndex !== null && compareHoverIndex < points.length
        ? points[compareHoverIndex]
        : null;
    const readoutPt = activePt ?? points[points.length - 1];
    const activeX = activePt ? xForDist(activePt.distance) : null;
    const markerA = getMapCoords(readoutPt.x_a, readoutPt.z_a);
    const markerB = getMapCoords(readoutPt.x_b, readoutPt.z_b);

    const speedDiff = Math.round(readoutPt.speed_b - readoutPt.speed_a);
    const finalDeltaClass = summary.final_delta_ms <= 0 ? 'faster' : 'slower';
    const readoutDeltaClass = readoutPt.delta_ms <= 0 ? 'faster' : 'slower';

    const clipAboveId = `delta-above-${clipUid}`;
    const clipBelowId = `delta-below-${clipUid}`;

    return (
      <div className="telemetry-lab-container">
        {/* Comparison Summary Banner */}
        <div className="compare-summary-bar">
          <div className="compare-lap-pill lap-a">
            <span className="cmp-dot a" />
            <span className="cmp-tag">LAP A</span>
            <strong>L{lapA.lap_num}</strong>
            <span className="cmp-time">{formatLapTime(lapA.lap_time_ms)}</span>
            <span className="cmp-compound">{lapA.tyre_compound}</span>
          </div>

          <span className="cmp-vs">vs</span>

          <div className="compare-lap-pill lap-b">
            <span className="cmp-dot b" />
            <span className="cmp-tag">LAP B</span>
            <strong>L{lapB.lap_num}</strong>
            <span className="cmp-time">{formatLapTime(lapB.lap_time_ms)}</span>
            <span className="cmp-compound">{lapB.tyre_compound}</span>
          </div>

          <div className="compare-kpis">
            <span className={`cmp-delta-badge ${finalDeltaClass}`}>
              {formatDeltaMs(summary.final_delta_ms)}
            </span>
            {(['s1', 's2', 's3'] as const).map((secKey, idx) => {
              const val = summary.sector_deltas_ms[secKey];
              if (val === null) return null;
              return (
                <span key={secKey} className={`cmp-sector-chip ${val <= 0 ? 'faster' : 'slower'}`}>
                  S{idx + 1} {formatDeltaMs(val)}
                </span>
              );
            })}
            <span className="cmp-metric-chip">
              Top: <strong>{Math.round(summary.top_speed_a)}</strong> vs{' '}
              <strong>{Math.round(summary.top_speed_b)}</strong> km/h
            </span>
            <span className="cmp-metric-chip">
              Full Thr: <strong>{summary.full_throttle_pct_a.toFixed(0)}%</strong> vs{' '}
              <strong>{summary.full_throttle_pct_b.toFixed(0)}%</strong>
            </span>
          </div>
        </div>

        {/* Synchronized Scrub Readout */}
        <div className="compare-readout-bar">
          <span>
            Dist: <strong>{Math.round(readoutPt.distance)}m</strong>
          </span>
          <span className={`cmp-readout-delta ${readoutDeltaClass}`}>
            Delta (B vs A): <strong>{formatDeltaMs(readoutPt.delta_ms)}</strong>
          </span>
          <span>
            Speed:{' '}
            <strong className="val-a">{Math.round(readoutPt.speed_a)}</strong> /{' '}
            <strong className="val-b">{Math.round(readoutPt.speed_b)}</strong> km/h{' '}
            <small className={speedDiff >= 0 ? 'faster' : 'slower'}>
              ({speedDiff >= 0 ? '+' : ''}
              {speedDiff})
            </small>
          </span>
          <span>
            Gear: <strong className="val-a">{formatGear(readoutPt.gear_a)}</strong> /{' '}
            <strong className="val-b">{formatGear(readoutPt.gear_b)}</strong>
          </span>
          <span>
            Thr: <strong className="val-a">{Math.round(readoutPt.throttle_a * 100)}%</strong> /{' '}
            <strong className="val-b">{Math.round(readoutPt.throttle_b * 100)}%</strong>
          </span>
          <span>
            Brk: <strong className="val-a">{Math.round(readoutPt.brake_a * 100)}%</strong> /{' '}
            <strong className="val-b">{Math.round(readoutPt.brake_b * 100)}%</strong>
          </span>
        </div>

        <div className="lab-grid">
          {/* Left Column: 4 Synchronized Overlay Charts */}
          <div className="charts-column">
            {/* 1. Time Delta (Lap B vs Lap A) */}
            <div className="chart-box">
              <div className="chart-box-header">
                <h4>
                  Time Delta — L{lapB.lap_num} vs L{lapA.lap_num} (s)
                </h4>
                <div className="delta-legend">
                  <span className="delta-leg faster">− L{lapB.lap_num} faster</span>
                  <span className="delta-leg slower">+ L{lapB.lap_num} slower</span>
                </div>
              </div>
              <svg
                className="telemetry-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${DELTA_HEIGHT}`}
                onPointerMove={handleComparePointerMove}
                onPointerLeave={() => setCompareHoverIndex(null)}
                role="img"
                aria-label={`Time delta between Lap ${lapB.lap_num} and Lap ${lapA.lap_num}`}
              >
                <defs>
                  <clipPath id={clipAboveId}>
                    <rect
                      x={PAD_LEFT}
                      y={DELTA_PAD_TOP}
                      width={PLOT_W}
                      height={deltaZeroY - DELTA_PAD_TOP}
                    />
                  </clipPath>
                  <clipPath id={clipBelowId}>
                    <rect
                      x={PAD_LEFT}
                      y={deltaZeroY}
                      width={PLOT_W}
                      height={DELTA_PAD_TOP + DELTA_PLOT_H - deltaZeroY}
                    />
                  </clipPath>
                </defs>

                {/* Y Gridlines (+max, 0, -max) */}
                {[deltaAxisSec, 0, -deltaAxisSec].map((sec) => {
                  const y = yForDeltaMs(sec * 1000);
                  return (
                    <g key={sec}>
                      <line
                        x1={PAD_LEFT}
                        y1={y}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y2={y}
                        stroke={sec === 0 ? 'rgba(255,255,255,0.24)' : 'rgba(255,255,255,0.06)'}
                        strokeDasharray={sec === 0 ? '4 3' : '4 4'}
                      />
                      <text
                        x={PAD_LEFT - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill={sec === 0 ? '#d1d5db' : sec > 0 ? '#ff6b5c' : '#00ff87'}
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {sec > 0 ? `+${sec.toFixed(2)}` : sec.toFixed(2)}s
                      </text>
                    </g>
                  );
                })}

                {distTicks.map((d) => {
                  const x = xForDist(d);
                  return (
                    <g key={d}>
                      <line
                        x1={x}
                        y1={DELTA_PAD_TOP}
                        x2={x}
                        y2={DELTA_PAD_TOP + DELTA_PLOT_H}
                        stroke="rgba(255,255,255,0.04)"
                      />
                      <text
                        x={x}
                        y={DELTA_HEIGHT - 7}
                        textAnchor="middle"
                        fill="#6b7280"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {d}m
                      </text>
                    </g>
                  );
                })}

                {/* Red fill above 0 (Lap B slower), Green fill below 0 (Lap B faster) */}
                <path
                  d={deltaAreaD}
                  fill="rgba(255, 24, 1, 0.18)"
                  clipPath={`url(#${clipAboveId})`}
                />
                <path
                  d={deltaAreaD}
                  fill="rgba(0, 255, 135, 0.18)"
                  clipPath={`url(#${clipBelowId})`}
                />

                <polyline
                  fill="none"
                  stroke="#f3f4f6"
                  strokeWidth="2.1"
                  strokeLinejoin="round"
                  points={deltaPolyline}
                />

                {activePt && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={DELTA_PAD_TOP}
                      x2={activeX}
                      y2={DELTA_PAD_TOP + DELTA_PLOT_H}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    <circle
                      cx={activeX}
                      cy={yForDeltaMs(activePt.delta_ms)}
                      r="4.5"
                      fill={activePt.delta_ms <= 0 ? '#00ff87' : '#ff3b30'}
                      stroke="#0a0a0f"
                      strokeWidth="2"
                    />
                  </g>
                )}
              </svg>
            </div>

            {/* 2. Speed Overlay (km/h) */}
            <div className="chart-box">
              <div className="chart-box-header">
                <h4>Speed Overlay (km/h)</h4>
                <div className="overlay-legend">
                  <span className="overlay-leg a">L{lapA.lap_num}</span>
                  <span className="overlay-leg b">L{lapB.lap_num}</span>
                </div>
              </div>
              <svg
                className="telemetry-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${SPEED_HEIGHT}`}
                onPointerMove={handleComparePointerMove}
                onPointerLeave={() => setCompareHoverIndex(null)}
                role="img"
                aria-label={`Speed comparison between Lap ${lapA.lap_num} and Lap ${lapB.lap_num}`}
              >
                {speedTicks.map((s) => {
                  const y = yForSpeed(s);
                  return (
                    <g key={s}>
                      <line
                        x1={PAD_LEFT}
                        y1={y}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y2={y}
                        stroke={s === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                        strokeDasharray={s === 0 ? undefined : '4 4'}
                      />
                      <text
                        x={PAD_LEFT - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="#9ca3af"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {s}
                      </text>
                    </g>
                  );
                })}

                {distTicks.map((d) => {
                  const x = xForDist(d);
                  return (
                    <g key={d}>
                      <line
                        x1={x}
                        y1={SPEED_PAD_TOP}
                        x2={x}
                        y2={SPEED_PAD_TOP + SPEED_PLOT_H}
                        stroke="rgba(255,255,255,0.04)"
                      />
                      <text
                        x={x}
                        y={SPEED_HEIGHT - 7}
                        textAnchor="middle"
                        fill="#6b7280"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {d}m
                      </text>
                    </g>
                  );
                })}

                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  points={speedPointsA}
                />
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  opacity="0.92"
                  points={speedPointsB}
                />

                {activePt && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={SPEED_PAD_TOP}
                      x2={activeX}
                      y2={SPEED_PAD_TOP + SPEED_PLOT_H}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    <circle
                      cx={activeX}
                      cy={yForSpeed(activePt.speed_a)}
                      r="4.2"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                    <circle
                      cx={activeX}
                      cy={yForSpeed(activePt.speed_b)}
                      r="4.2"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  </g>
                )}
              </svg>
            </div>

            {/* 3. Throttle Overlay (%) */}
            <div className="chart-box">
              <div className="chart-box-header">
                <h4>Throttle Overlay (%)</h4>
                <div className="overlay-legend">
                  <span className="overlay-leg a">L{lapA.lap_num}</span>
                  <span className="overlay-leg b">L{lapB.lap_num}</span>
                </div>
              </div>
              <svg
                className="telemetry-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${OVERLAY_PEDAL_HEIGHT}`}
                onPointerMove={handleComparePointerMove}
                onPointerLeave={() => setCompareHoverIndex(null)}
                role="img"
                aria-label="Throttle comparison overlay"
              >
                {[0, 0.5, 1].map((pct) => {
                  const y = yForOverlayPedal(pct);
                  return (
                    <g key={pct}>
                      <line
                        x1={PAD_LEFT}
                        y1={y}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y2={y}
                        stroke={pct === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                        strokeDasharray={pct === 0 ? undefined : '4 4'}
                      />
                      <text
                        x={PAD_LEFT - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="#9ca3af"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {Math.round(pct * 100)}%
                      </text>
                    </g>
                  );
                })}

                {distTicks.map((d) => {
                  const x = xForDist(d);
                  return (
                    <g key={d}>
                      <line
                        x1={x}
                        y1={OVERLAY_PEDAL_PAD_TOP}
                        x2={x}
                        y2={OVERLAY_PEDAL_PAD_TOP + OVERLAY_PEDAL_PLOT_H}
                        stroke="rgba(255,255,255,0.04)"
                      />
                      <text
                        x={x}
                        y={OVERLAY_PEDAL_HEIGHT - 6}
                        textAnchor="middle"
                        fill="#6b7280"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {d}m
                      </text>
                    </g>
                  );
                })}

                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2"
                  strokeLinejoin="round"
                  points={throttlePointsA}
                />
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2"
                  strokeLinejoin="round"
                  opacity="0.9"
                  points={throttlePointsB}
                />

                {activePt && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={OVERLAY_PEDAL_PAD_TOP}
                      x2={activeX}
                      y2={OVERLAY_PEDAL_PAD_TOP + OVERLAY_PEDAL_PLOT_H}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    <circle
                      cx={activeX}
                      cy={yForOverlayPedal(activePt.throttle_a)}
                      r="3.8"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.6"
                    />
                    <circle
                      cx={activeX}
                      cy={yForOverlayPedal(activePt.throttle_b)}
                      r="3.8"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.6"
                    />
                  </g>
                )}
              </svg>
            </div>

            {/* 4. Brake Overlay (%) */}
            <div className="chart-box">
              <div className="chart-box-header">
                <h4>Brake Overlay (%)</h4>
                <div className="overlay-legend">
                  <span className="overlay-leg a">L{lapA.lap_num}</span>
                  <span className="overlay-leg b">L{lapB.lap_num}</span>
                </div>
              </div>
              <svg
                className="telemetry-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${OVERLAY_PEDAL_HEIGHT}`}
                onPointerMove={handleComparePointerMove}
                onPointerLeave={() => setCompareHoverIndex(null)}
                role="img"
                aria-label="Brake comparison overlay"
              >
                {[0, 0.5, 1].map((pct) => {
                  const y = yForOverlayPedal(pct);
                  return (
                    <g key={pct}>
                      <line
                        x1={PAD_LEFT}
                        y1={y}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y2={y}
                        stroke={pct === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                        strokeDasharray={pct === 0 ? undefined : '4 4'}
                      />
                      <text
                        x={PAD_LEFT - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="#9ca3af"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {Math.round(pct * 100)}%
                      </text>
                    </g>
                  );
                })}

                {distTicks.map((d) => {
                  const x = xForDist(d);
                  return (
                    <g key={d}>
                      <line
                        x1={x}
                        y1={OVERLAY_PEDAL_PAD_TOP}
                        x2={x}
                        y2={OVERLAY_PEDAL_PAD_TOP + OVERLAY_PEDAL_PLOT_H}
                        stroke="rgba(255,255,255,0.04)"
                      />
                      <text
                        x={x}
                        y={OVERLAY_PEDAL_HEIGHT - 6}
                        textAnchor="middle"
                        fill="#6b7280"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {d}m
                      </text>
                    </g>
                  );
                })}

                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2"
                  strokeLinejoin="round"
                  points={brakePointsA}
                />
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2"
                  strokeLinejoin="round"
                  opacity="0.9"
                  points={brakePointsB}
                />

                {activePt && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={OVERLAY_PEDAL_PAD_TOP}
                      x2={activeX}
                      y2={OVERLAY_PEDAL_PAD_TOP + OVERLAY_PEDAL_PLOT_H}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    <circle
                      cx={activeX}
                      cy={yForOverlayPedal(activePt.brake_a)}
                      r="3.8"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.6"
                    />
                    <circle
                      cx={activeX}
                      cy={yForOverlayPedal(activePt.brake_b)}
                      r="3.8"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.6"
                    />
                  </g>
                )}
              </svg>
            </div>
          </div>

          {/* Right Column: Dual-Marker Synced Track Map */}
          <div className="map-column">
            <div className="map-box">
              <h4>Track Map</h4>
              <div className="svg-map-wrapper">
                <svg viewBox={`0 0 ${mapWidth} ${mapHeight}`} className="track-svg">
                  <path
                    d={trackPathD}
                    fill="none"
                    stroke="#2a2a38"
                    strokeWidth="10"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                  <path
                    d={trackPathD}
                    fill="none"
                    stroke="rgba(255, 255, 255, 0.35)"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />

                  <circle
                    cx={markerA.svgX}
                    cy={markerA.svgY}
                    r="6"
                    fill={COLOR_A}
                    stroke="#ffffff"
                    strokeWidth="1.5"
                  />
                  <circle
                    cx={markerB.svgX}
                    cy={markerB.svgY}
                    r="5.5"
                    fill={COLOR_B}
                    stroke="#0a0a0f"
                    strokeWidth="1.5"
                  />
                </svg>
              </div>

              <div className="map-legend">
                <span className="legend-item">
                  <span className="dot blue" />
                  L{lapA.lap_num}
                </span>
                <span className="legend-item">
                  <span className="dot amber" />
                  L{lapB.lap_num}
                </span>
              </div>

              <div className="map-delta-summary">
                <div>
                  <span>Peak B Gain</span>
                  <strong className="faster">
                    {formatDeltaMs(summary.max_gain_ms)} @ {Math.round(summary.max_gain_dist_m)}m
                  </strong>
                </div>
                <div>
                  <span>Peak B Loss</span>
                  <strong className="slower">
                    {formatDeltaMs(summary.max_loss_ms)} @ {Math.round(summary.max_loss_dist_m)}m
                  </strong>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  // ==================== SINGLE-LAP MODE ====================
  if (loadingSingle) {
    return <div className="telemetry-lab-loading">Loading telemetry frames...</div>;
  }

  if (displayFrames.length === 0) {
    return (
      <div className="telemetry-lab-placeholder">
        <h3>No Telemetry Frames Found</h3>
        <p>Lap #{lapNum} does not have frame-by-frame telemetry logged yet.</p>
      </div>
    );
  }

  const minDist = displayFrames[0].distance;
  const maxDist = displayFrames[displayFrames.length - 1].distance;
  const distSpan = Math.max(1, maxDist - minDist);
  const xForDist = (d: number) => PAD_LEFT + ((d - minDist) / distSpan) * PLOT_W;
  const distTicks = buildDistanceTicks(minDist, maxDist);

  const rawMaxSpeed = Math.max(...displayFrames.map((f) => f.speed), 100);
  const speedAxisMax = Math.max(200, Math.ceil(rawMaxSpeed / 50) * 50);
  const speedTickStep = speedAxisMax > 300 ? 100 : 50;
  const speedTicks: number[] = [];
  for (let s = 0; s <= speedAxisMax; s += speedTickStep) speedTicks.push(s);

  const yForSpeed = (speed: number) =>
    SPEED_PAD_TOP + (1 - Math.max(0, Math.min(speedAxisMax, speed)) / speedAxisMax) * SPEED_PLOT_H;

  const yForPedal = (val: number) =>
    PEDAL_PAD_TOP + (1 - Math.max(0, Math.min(1, val))) * PEDAL_PLOT_H;

  let minX = Infinity;
  let maxX = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  for (const f of displayFrames) {
    if (f.x_coord < minX) minX = f.x_coord;
    if (f.x_coord > maxX) maxX = f.x_coord;
    if (f.z_coord < minZ) minZ = f.z_coord;
    if (f.z_coord > maxZ) maxZ = f.z_coord;
  }
  const rangeX = Math.max(1, maxX - minX);
  const rangeZ = Math.max(1, maxZ - minZ);
  const mapWidth = 360;
  const mapHeight = 280;
  const mapPad = 24;
  const mapScale = Math.min((mapWidth - 2 * mapPad) / rangeX, (mapHeight - 2 * mapPad) / rangeZ);
  const mapOffsetX = (mapWidth - rangeX * mapScale) / 2;
  const mapOffsetY = (mapHeight - rangeZ * mapScale) / 2;

  const getMapCoords = (x: number, z: number) => ({
    svgX: mapOffsetX + (x - minX) * mapScale,
    svgY: mapOffsetY + (maxZ - z) * mapScale,
  });

  const pathD = displayFrames
    .map((f, i) => {
      const { svgX, svgY } = getMapCoords(f.x_coord, f.z_coord);
      return `${i === 0 ? 'M' : 'L'} ${svgX.toFixed(1)} ${svgY.toFixed(1)}`;
    })
    .join(' ');

  const speedPoints = displayFrames
    .map((f) => `${xForDist(f.distance).toFixed(1)},${yForSpeed(f.speed).toFixed(1)}`)
    .join(' ');

  const throttleCoords = displayFrames.map((f) => ({
    x: xForDist(f.distance),
    y: yForPedal(f.throttle),
  }));
  const brakeCoords = displayFrames.map((f) => ({
    x: xForDist(f.distance),
    y: yForPedal(f.brake),
  }));

  const pedalBaselineY = yForPedal(0);
  const throttlePoints = throttleCoords
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(' ');
  const brakePoints = brakeCoords
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(' ');

  const throttleAreaD =
    throttleCoords.length >= 2
      ? `M ${throttleCoords[0].x.toFixed(1)} ${pedalBaselineY.toFixed(1)} ` +
        throttleCoords.map((p) => `L ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ') +
        ` L ${throttleCoords[throttleCoords.length - 1].x.toFixed(1)} ${pedalBaselineY.toFixed(1)} Z`
      : '';

  const brakeAreaD =
    brakeCoords.length >= 2
      ? `M ${brakeCoords[0].x.toFixed(1)} ${pedalBaselineY.toFixed(1)} ` +
        brakeCoords.map((p) => `L ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ') +
        ` L ${brakeCoords[brakeCoords.length - 1].x.toFixed(1)} ${pedalBaselineY.toFixed(1)} Z`
      : '';

  const handleChartPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const svgX = getSvgXFromPointer(e);
    if (svgX === null) return;
    const clampedX = Math.max(PAD_LEFT, Math.min(CHART_WIDTH - PAD_RIGHT, svgX));
    const targetDist = minDist + ((clampedX - PAD_LEFT) / PLOT_W) * distSpan;
    setHoverIndex(findNearestByDistance(displayFrames, targetDist));
  };

  const activeFrame =
    hoverIndex !== null && hoverIndex < displayFrames.length
      ? displayFrames[hoverIndex]
      : null;
  const readoutFrame = activeFrame ?? displayFrames[displayFrames.length - 1];
  const activeMapCoords = readoutFrame
    ? getMapCoords(readoutFrame.x_coord, readoutFrame.z_coord)
    : null;
  const activeX = activeFrame ? xForDist(activeFrame.distance) : null;

  return (
    <div className="telemetry-lab-container">
      <div className="lab-header">
        <div className="lab-title-row">
          <h3>
            Lap #{lapNum} Telemetry — {driverName}
          </h3>
          {hasOutLapSegment && (
            <div className="outlap-toggle" role="group" aria-label="Lap distance range">
              <button
                type="button"
                className={`outlap-btn ${!includeOutLap ? 'active' : ''}`}
                onClick={() => setIncludeOutLap(false)}
              >
                Flying Lap (0m+)
              </button>
              <button
                type="button"
                className={`outlap-btn ${includeOutLap ? 'active' : ''}`}
                onClick={() => setIncludeOutLap(true)}
              >
                Include Out-Lap
              </button>
            </div>
          )}
        </div>

        {readoutFrame && (
          <div className="active-readout">
            <span className="readout-item">
              Dist: <strong>{Math.round(readoutFrame.distance)}m</strong>
            </span>
            <span className="readout-item speed">
              Speed: <strong>{Math.round(readoutFrame.speed)} km/h</strong>
            </span>
            <span className="readout-item">
              Gear: <strong>{formatGear(readoutFrame.gear)}</strong>
            </span>
            <span className="readout-item throttle">
              Throttle: <strong>{Math.round(readoutFrame.throttle * 100)}%</strong>
            </span>
            <span className="readout-item brake">
              Brake: <strong>{Math.round(readoutFrame.brake * 100)}%</strong>
            </span>
          </div>
        )}
      </div>

      <div className="lab-grid">
        <div className="charts-column">
          <div className="chart-box">
            <div className="chart-box-header">
              <h4>Speed Trace (km/h)</h4>
              <span className="chart-hint">Hover chart to scrub lap</span>
            </div>
            <svg
              className="telemetry-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${SPEED_HEIGHT}`}
              onPointerMove={handleChartPointerMove}
              onPointerLeave={() => setHoverIndex(null)}
              role="img"
              aria-label={`Lap ${lapNum} speed trace over distance`}
            >
              {speedTicks.map((s) => {
                const y = yForSpeed(s);
                return (
                  <g key={s}>
                    <line
                      x1={PAD_LEFT}
                      y1={y}
                      x2={CHART_WIDTH - PAD_RIGHT}
                      y2={y}
                      stroke={s === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                      strokeDasharray={s === 0 ? undefined : '4 4'}
                    />
                    <text
                      x={PAD_LEFT - 8}
                      y={y + 3.5}
                      textAnchor="end"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {s}
                    </text>
                  </g>
                );
              })}

              {distTicks.map((d) => {
                const x = xForDist(d);
                return (
                  <g key={d}>
                    <line
                      x1={x}
                      y1={SPEED_PAD_TOP}
                      x2={x}
                      y2={SPEED_PAD_TOP + SPEED_PLOT_H}
                      stroke={
                        d === 0 && includeOutLap
                          ? 'rgba(255,255,255,0.28)'
                          : 'rgba(255,255,255,0.04)'
                      }
                      strokeDasharray={d === 0 && includeOutLap ? '3 3' : undefined}
                    />
                    <text
                      x={x}
                      y={SPEED_HEIGHT - 7}
                      textAnchor="middle"
                      fill="#6b7280"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {d === 0 && includeOutLap ? 'S/F' : `${d}m`}
                    </text>
                  </g>
                );
              })}

              <polyline
                fill="none"
                stroke={COLOR_A}
                strokeWidth="2.25"
                strokeLinejoin="round"
                points={speedPoints}
              />

              {activeFrame && activeX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={activeX}
                    y1={SPEED_PAD_TOP}
                    x2={activeX}
                    y2={SPEED_PAD_TOP + SPEED_PLOT_H}
                    stroke="rgba(255, 255, 255, 0.75)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  <circle
                    cx={activeX}
                    cy={yForSpeed(activeFrame.speed)}
                    r="4.5"
                    fill={COLOR_A}
                    stroke="#0a0a0f"
                    strokeWidth="2"
                  />
                </g>
              )}
            </svg>
          </div>

          <div className="chart-box">
            <div className="chart-box-header">
              <h4>Throttle &amp; Brake (%)</h4>
              <div className="pedal-legend">
                <span className="pedal-legend-item throttle">Throttle</span>
                <span className="pedal-legend-item brake">Brake</span>
              </div>
            </div>
            <svg
              className="telemetry-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${PEDAL_HEIGHT}`}
              onPointerMove={handleChartPointerMove}
              onPointerLeave={() => setHoverIndex(null)}
              role="img"
              aria-label={`Lap ${lapNum} throttle and brake traces over distance`}
            >
              {[0, 0.5, 1].map((pct) => {
                const y = yForPedal(pct);
                return (
                  <g key={pct}>
                    <line
                      x1={PAD_LEFT}
                      y1={y}
                      x2={CHART_WIDTH - PAD_RIGHT}
                      y2={y}
                      stroke={pct === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                      strokeDasharray={pct === 0 ? undefined : '4 4'}
                    />
                    <text
                      x={PAD_LEFT - 8}
                      y={y + 3.5}
                      textAnchor="end"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {Math.round(pct * 100)}%
                    </text>
                  </g>
                );
              })}

              {distTicks.map((d) => {
                const x = xForDist(d);
                return (
                  <g key={d}>
                    <line
                      x1={x}
                      y1={PEDAL_PAD_TOP}
                      x2={x}
                      y2={PEDAL_PAD_TOP + PEDAL_PLOT_H}
                      stroke={
                        d === 0 && includeOutLap
                          ? 'rgba(255,255,255,0.28)'
                          : 'rgba(255,255,255,0.04)'
                      }
                      strokeDasharray={d === 0 && includeOutLap ? '3 3' : undefined}
                    />
                    <text
                      x={x}
                      y={PEDAL_HEIGHT - 7}
                      textAnchor="middle"
                      fill="#6b7280"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {d === 0 && includeOutLap ? 'S/F' : `${d}m`}
                    </text>
                  </g>
                );
              })}

              {throttleAreaD && <path d={throttleAreaD} fill="rgba(0, 255, 135, 0.12)" />}
              {brakeAreaD && <path d={brakeAreaD} fill="rgba(255, 24, 1, 0.16)" />}

              <polyline
                fill="none"
                stroke="#00ff87"
                strokeWidth="2"
                strokeLinejoin="round"
                points={throttlePoints}
              />
              <polyline
                fill="none"
                stroke="#ff1801"
                strokeWidth="2"
                strokeLinejoin="round"
                points={brakePoints}
              />

              {activeFrame && activeX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={activeX}
                    y1={PEDAL_PAD_TOP}
                    x2={activeX}
                    y2={PEDAL_PAD_TOP + PEDAL_PLOT_H}
                    stroke="rgba(255, 255, 255, 0.75)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  <circle
                    cx={activeX}
                    cy={yForPedal(activeFrame.throttle)}
                    r="4"
                    fill="#00ff87"
                    stroke="#0a0a0f"
                    strokeWidth="1.75"
                  />
                  <circle
                    cx={activeX}
                    cy={yForPedal(activeFrame.brake)}
                    r="4"
                    fill="#ff1801"
                    stroke="#0a0a0f"
                    strokeWidth="1.75"
                  />
                </g>
              )}
            </svg>
          </div>
        </div>

        <div className="map-column">
          <div className="map-box">
            <h4>Track Map</h4>
            <div className="svg-map-wrapper">
              <svg viewBox={`0 0 ${mapWidth} ${mapHeight}`} className="track-svg">
                <path
                  d={pathD}
                  fill="none"
                  stroke="#2a2a38"
                  strokeWidth="10"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <path
                  d={pathD}
                  fill="none"
                  stroke="#00ff87"
                  strokeWidth="2.75"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />

                {activeMapCoords && (
                  <g className="car-marker">
                    <circle
                      cx={activeMapCoords.svgX}
                      cy={activeMapCoords.svgY}
                      r="6"
                      fill="#ff1801"
                      stroke="#ffffff"
                      strokeWidth="1.5"
                    />
                    <circle
                      cx={activeMapCoords.svgX}
                      cy={activeMapCoords.svgY}
                      r="11"
                      fill="none"
                      stroke="#ff1801"
                      strokeWidth="1.5"
                      className="marker-pulse"
                    />
                  </g>
                )}
              </svg>
            </div>
            <div className="map-legend">
              <span className="legend-item">
                <span className="dot green" />
                Track Line
              </span>
              <span className="legend-item">
                <span className="dot red" />
                Car Position
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
