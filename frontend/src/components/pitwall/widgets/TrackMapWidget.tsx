import { useEffect, useMemo, useState } from 'react';
import {
  API_BASE,
  type TrackOutlineData,
  type TrackOutlinePoint,
} from '../../../types';
import type { LiveSnapshot, LiveTrackMapCar } from '../../../hooks/useLiveTelemetry';
import './TrackMapWidget.css';

interface TrackMapWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

/** Generate a realistic Imola-inspired closed circuit for Edit-Mode Sample Preview. */
function buildPreviewOutline(): TrackOutlineData {
  const waypoints: Array<[number, number]> = [
    [-360, 120],
    [-120, 165],
    [130, 190],
    [320, 140],
    [385, 35],
    [320, -110],
    [185, -210],
    [20, -235],
    [-110, -180],
    [-190, -80],
    [-295, -145],
    [-410, -75],
    [-425, 45],
  ];
  // Catmull-Rom closed loop interpolation for smooth realistic corners
  const pts: TrackOutlinePoint[] = [];
  const n = waypoints.length;
  const subSteps = 12;
  let totalDist = 0;
  let prevX = 0;
  let prevZ = 0;

  for (let i = 0; i < n; i++) {
    const p0 = waypoints[(i - 1 + n) % n];
    const p1 = waypoints[i];
    const p2 = waypoints[(i + 1) % n];
    const p3 = waypoints[(i + 2) % n];
    for (let s = 0; s < subSteps; s++) {
      const t = s / subSteps;
      const t2 = t * t;
      const t3 = t2 * t;
      const x =
        0.5 *
        (2 * p1[0] +
          (-p0[0] + p2[0]) * t +
          (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 +
          (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3);
      const z =
        0.5 *
        (2 * p1[1] +
          (-p0[1] + p2[1]) * t +
          (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 +
          (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3);
      if (pts.length > 0) {
        totalDist += Math.hypot(x - prevX, z - prevZ);
      }
      pts.push({ d: totalDist, x: Number(x.toFixed(1)), z: Number(z.toFixed(1)) });
      prevX = x;
      prevZ = z;
    }
  }
  const scale = totalDist > 0 ? 4909 / totalDist : 1;
  const scaled = pts.map((p) => ({ d: Number((p.d * scale).toFixed(1)), x: p.x, z: p.z }));
  const xs = scaled.map((p) => p.x);
  const zs = scaled.map((p) => p.z);
  return {
    track_id: null,
    game_track_id: 27,
    track_name: 'Imola (Preview)',
    length_m: 4909,
    sector_1_end_m: 1620,
    sector_2_end_m: 3290,
    source: 'db',
    point_count: scaled.length,
    bounds: {
      min_x: Math.min(...xs),
      max_x: Math.max(...xs),
      min_z: Math.min(...zs),
      max_z: Math.max(...zs),
    },
    points: scaled,
  };
}

const PREVIEW_OUTLINE = buildPreviewOutline();

function driverShortCode(car: LiveTrackMapCar): string {
  if (car.is_player) return 'YOU';
  const parts = (car.driver_name || '').trim().split(/\s+/);
  const last = parts[parts.length - 1] || car.driver_name || `C${car.car_index}`;
  return last.replace(/[^A-Za-z]/g, '').slice(0, 3).toUpperCase() || `P${car.position}`;
}

function interpolateOnOutline(
  points: TrackOutlinePoint[],
  distM: number,
  lengthM: number,
): { x: number; z: number } | null {
  if (points.length < 2 || lengthM <= 0) return null;
  const d = ((distM % lengthM) + lengthM) % lengthM;
  // Binary search on monotonic d
  let lo = 0;
  let hi = points.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (points[mid].d < d) lo = mid + 1;
    else hi = mid;
  }
  const idx = lo;
  if (idx === 0) {
    const p0 = points[points.length - 1];
    const p1 = points[0];
    const span = Math.max(1, lengthM - p0.d + p1.d);
    const frac = Math.max(0, Math.min(1, (lengthM - p0.d + d) / span));
    return { x: p0.x + (p1.x - p0.x) * frac, z: p0.z + (p1.z - p0.z) * frac };
  }
  const p0 = points[idx - 1];
  const p1 = points[idx];
  const span = Math.max(0.01, p1.d - p0.d);
  const frac = Math.max(0, Math.min(1, (d - p0.d) / span));
  return { x: p0.x + (p1.x - p0.x) * frac, z: p0.z + (p1.z - p0.z) * frac };
}

function sliceOutlineSubpath(
  points: TrackOutlinePoint[],
  startD: number,
  endD: number,
  project: (x: number, z: number) => { sx: number; sy: number },
): string {
  const seg = points.filter((p) => p.d >= startD && p.d <= endD);
  if (seg.length < 2) return '';
  return seg
    .map((p, idx) => {
      const { sx, sy } = project(p.x, p.z);
      return `${idx === 0 ? 'M' : 'L'}${sx.toFixed(1)},${sy.toFixed(1)}`;
    })
    .join(' ');
}

export function TrackMapWidget({ live, config }: TrackMapWidgetProps) {
  const [outline, setOutline] = useState<TrackOutlineData | null>(null);
  const [liveTraceTick, setLiveTraceTick] = useState(0);

  const tmap = live?.track_map ?? null;
  const isPreview = live?.session?.session_uid === 'preview-session';
  const trackDbId = tmap?.track_db_id ?? live?.session?.track_db_id ?? null;
  const gameTrackId = tmap?.track_id ?? live?.session?.track_id ?? null;
  const trackName = tmap?.track_name ?? live?.session?.track_name ?? null;

  const labelMode = String(config.labels ?? 'around') as 'none' | 'around' | 'all';
  const showPitGhost = config.showPitGhost !== false;
  const showMarshalZones = config.showMarshalZones !== false;

  // Fetch circuit outline whenever track changes (or refresh live-trace on unseen tracks)
  useEffect(() => {
    if (isPreview) {
      setOutline(PREVIEW_OUTLINE);
      return;
    }
    if (!trackDbId && gameTrackId === null && !trackName) {
      setOutline(null);
      return;
    }

    const controller = new AbortController();
    const url = trackDbId
      ? `${API_BASE}/api/tracks/${trackDbId}/outline`
      : `${API_BASE}/api/live/track-outline${
          gameTrackId !== null ? `?game_track_id=${gameTrackId}` : ''
        }`;

    fetch(url, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: TrackOutlineData | null) => {
        if (controller.signal.aborted || !data) return;
        setOutline(data);
      })
      .catch((err) => {
        if ((err as Error)?.name === 'AbortError') return;
      });

    return () => controller.abort();
  }, [isPreview, trackDbId, gameTrackId, trackName, liveTraceTick]);

  // If circuit is still being live-traced on a brand-new unseen track, refresh outline every 5s
  useEffect(() => {
    if (isPreview || !live || live.source === 'idle') return;
    if (outline && outline.source === 'db' && outline.point_count >= 20) return;
    const id = window.setInterval(() => setLiveTraceTick((v) => v + 1), 5000);
    return () => window.clearInterval(id);
  }, [isPreview, live, outline]);

  const cars = useMemo(() => tmap?.cars ?? [], [tmap]);
  const marshalZones = useMemo(() => tmap?.marshal_zones ?? [], [tmap]);
  const yellowZones = useMemo(
    () => marshalZones.filter((z) => z.flag === 'yellow'),
    [marshalZones],
  );
  const ghost = tmap?.pit_exit_ghost ?? null;

  const activeOutline = isPreview ? PREVIEW_OUTLINE : outline;
  const points = useMemo(() => activeOutline?.points ?? [], [activeOutline]);
  const lengthM =
    tmap?.track_length_m ??
    activeOutline?.length_m ??
    live?.session?.track_length_m ??
    0;
  const s1EndM = tmap?.sector_1_end_m ?? activeOutline?.sector_1_end_m ?? null;
  const s2EndM = tmap?.sector_2_end_m ?? activeOutline?.sector_2_end_m ?? null;

  // Build unified SVG projection covering circuit outline + any live cars
  const viewW = 360;
  const viewH = 260;
  const pad = 26;

  const projection = useMemo(() => {
    let minX = Infinity;
    let maxX = -Infinity;
    let minZ = Infinity;
    let maxZ = -Infinity;

    for (const p of points) {
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.z < minZ) minZ = p.z;
      if (p.z > maxZ) maxZ = p.z;
    }
    if (points.length < 10) {
      for (const c of cars) {
        if (c.x !== null && c.z !== null) {
          if (c.x < minX) minX = c.x;
          if (c.x > maxX) maxX = c.x;
          if (c.z < minZ) minZ = c.z;
          if (c.z > maxZ) maxZ = c.z;
        }
      }
    }
    if (!Number.isFinite(minX) || !Number.isFinite(maxX)) return null;

    const spanX = Math.max(10, maxX - minX);
    const spanZ = Math.max(10, maxZ - minZ);
    const scale = Math.min((viewW - pad * 2) / spanX, (viewH - pad * 2) / spanZ);
    const offsetX = (viewW - spanX * scale) / 2;
    const offsetY = (viewH - spanZ * scale) / 2;

    const project = (x: number, z: number) => ({
      sx: offsetX + (x - minX) * scale,
      sy: offsetY + (maxZ - z) * scale,
    });

    const outlinePath =
      points.length >= 3
        ? points
            .map((p, idx) => {
              const { sx, sy } = project(p.x, p.z);
              return `${idx === 0 ? 'M' : 'L'}${sx.toFixed(1)},${sy.toFixed(1)}`;
            })
            .join(' ') + (activeOutline?.source === 'db' ? ' Z' : '')
        : '';

    const s1Path =
      points.length >= 10 && s1EndM && s1EndM > 0
        ? sliceOutlineSubpath(points, 0, s1EndM, project)
        : '';
    const s2Path =
      points.length >= 10 && s1EndM && s2EndM && s2EndM > s1EndM
        ? sliceOutlineSubpath(points, s1EndM, s2EndM, project)
        : '';
    const s3Path =
      points.length >= 10 && s2EndM && lengthM > s2EndM
        ? sliceOutlineSubpath(points, s2EndM, lengthM + 50, project)
        : '';

    const sfPoint = points.length > 0 ? project(points[0].x, points[0].z) : null;
    const s1Tick =
      points.length >= 10 && s1EndM && lengthM > 0
        ? (() => {
            const pt = interpolateOnOutline(points, s1EndM, lengthM);
            return pt ? project(pt.x, pt.z) : null;
          })()
        : null;
    const s2Tick =
      points.length >= 10 && s2EndM && lengthM > 0
        ? (() => {
            const pt = interpolateOnOutline(points, s2EndM, lengthM);
            return pt ? project(pt.x, pt.z) : null;
          })()
        : null;

    return { project, outlinePath, s1Path, s2Path, s3Path, sfPoint, s1Tick, s2Tick };
  }, [points, cars, activeOutline?.source, s1EndM, s2EndM, lengthM]);

  // Determine which car indices should show driver labels
  const labeledCarIndices = useMemo(() => {
    const set = new Set<number>();
    if (labelMode === 'none') return set;
    if (labelMode === 'all') {
      for (const c of cars) {
        if (!c.is_retired) set.add(c.car_index);
      }
      return set;
    }
    const player = cars.find((c) => c.is_player);
    for (const c of cars) {
      if (c.is_retired) continue;
      if (c.is_player || c.position === 1) {
        set.add(c.car_index);
      } else if (player && Math.abs(c.position - player.position) <= 2) {
        set.add(c.car_index);
      }
    }
    return set;
  }, [cars, labelMode]);

  // Project yellow marshal zone arcs onto the circuit outline
  const yellowZonePaths = useMemo(() => {
    if (!showMarshalZones || !projection || points.length < 10 || lengthM <= 0) return [];
    return yellowZones
      .map((z) =>
        sliceOutlineSubpath(points, z.start_frac * lengthM, z.end_frac * lengthM, projection.project),
      )
      .filter(Boolean);
  }, [showMarshalZones, projection, points, lengthM, yellowZones]);

  // Project Pit-Exit Ghost coordinates (exact x/z or interpolated on outline by lap_progress)
  const projectedGhost = useMemo(() => {
    if (!showPitGhost || !ghost || !projection) return null;
    if (!isPreview && ghost.x !== null && ghost.z !== null) {
      return projection.project(ghost.x, ghost.z);
    }
    if (points.length >= 10 && lengthM > 0) {
      const pt = interpolateOnOutline(points, ghost.lap_progress * lengthM, lengthM);
      if (pt) return projection.project(pt.x, pt.z);
    }
    return null;
  }, [showPitGhost, ghost, projection, isPreview, points, lengthM]);

  // Project cars (competitors first, player on top so player is never occluded)
  const projectedCars = useMemo(() => {
    if (!projection) return [];
    const ordered = [...cars].sort((a, b) => {
      if (a.is_player !== b.is_player) return a.is_player ? 1 : -1;
      if (a.is_retired !== b.is_retired) return a.is_retired ? -1 : 1;
      return b.position - a.position;
    });
    return ordered
      .map((car) => {
        let coords: { x: number; z: number } | null = null;
        if (!isPreview && car.x !== null && car.z !== null) {
          coords = { x: car.x, z: car.z };
        } else if (car.lap_progress !== null && points.length >= 10 && lengthM > 0) {
          coords = interpolateOnOutline(points, car.lap_progress * lengthM, lengthM);
        } else if (car.x !== null && car.z !== null) {
          coords = { x: car.x, z: car.z };
        }
        if (!coords) return null;
        const { sx, sy } = projection.project(coords.x, coords.z);
        return { car, sx, sy };
      })
      .filter((item): item is { car: LiveTrackMapCar; sx: number; sy: number } => item !== null);
  }, [cars, projection, isPreview, points, lengthM]);

  const hasMapData = Boolean(projection && (points.length >= 3 || projectedCars.length > 0));

  return (
    <div className="pw-card pw-trackmap-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          2D TRACK MAP {trackName ? `· ${trackName}` : ''}
        </span>
        <div className="pw-mini-toggles">
          {yellowZones.length > 0 && (
            <span className="pw-pill amber">YEL ×{yellowZones.length}</span>
          )}
          <span className="pw-pill blue">
            {cars.length > 0 ? `${cars.filter((c) => !c.is_retired).length} ON TRACK` : 'STANDBY'}
          </span>
        </div>
      </div>

      {!hasMapData ? (
        <div className="pw-muted-empty">
          2D circuit radar loads automatically during a live PS5 session or Capture Replay.
        </div>
      ) : (
        <div className="pw-trackmap-stage">
          <svg
            viewBox={`0 0 ${viewW} ${viewH}`}
            className="pw-trackmap-svg"
            preserveAspectRatio="xMidYMid meet"
            role="img"
            aria-label={`Live 2D track map for ${trackName ?? 'circuit'} with ${projectedCars.length} cars`}
          >
            {/* Track outer casing + dark asphalt ribbon */}
            {projection?.outlinePath && (
              <>
                <path d={projection.outlinePath} className="pw-tm-track-outer" />
                <path d={projection.outlinePath} className="pw-tm-track-inner" />
              </>
            )}

            {/* Subtle Sector 1 / 2 / 3 color hairlines */}
            {projection?.s1Path && <path d={projection.s1Path} className="pw-tm-sector s1" />}
            {projection?.s2Path && <path d={projection.s2Path} className="pw-tm-sector s2" />}
            {projection?.s3Path && <path d={projection.s3Path} className="pw-tm-sector s3" />}

            {/* Yellow Flag Marshal Zone highlights */}
            {yellowZonePaths.map((d, idx) => (
              <path key={idx} d={d} className="pw-tm-yellow-zone" />
            ))}

            {/* Start/Finish & Sector Boundary Markers */}
            {projection?.sfPoint && (
              <g className="pw-tm-sf-marker" transform={`translate(${projection.sfPoint.sx}, ${projection.sfPoint.sy})`}>
                <circle r="4.5" fill="#ffffff" stroke="#0a0a0f" strokeWidth="1.5" />
                <text x="7" y="3" className="pw-tm-sector-tag sf">
                  S/F
                </text>
              </g>
            )}
            {projection?.s1Tick && (
              <g transform={`translate(${projection.s1Tick.sx}, ${projection.s1Tick.sy})`}>
                <circle r="2.6" fill="#00b0ff" />
                <text x="5" y="3" className="pw-tm-sector-tag">
                  S1
                </text>
              </g>
            )}
            {projection?.s2Tick && (
              <g transform={`translate(${projection.s2Tick.sx}, ${projection.s2Tick.sy})`}>
                <circle r="2.6" fill="#fbbf24" />
                <text x="5" y="3" className="pw-tm-sector-tag">
                  S2
                </text>
              </g>
            )}

            {/* Live Pit-Exit Rejoin Ghost Marker */}
            {projectedGhost && (
              <g
                className="pw-tm-ghost"
                transform={`translate(${projectedGhost.sx.toFixed(1)}, ${projectedGhost.sy.toFixed(1)})`}
              >
                <circle r="9.5" className="pw-tm-ghost-halo" />
                <circle r="5.5" className="pw-tm-ghost-ring" />
                <text x="0" y="-11" textAnchor="middle" className="pw-tm-ghost-label">
                  PIT EXIT
                </text>
              </g>
            )}

            {/* All 22/24 Cars */}
            {projectedCars.map(({ car, sx, sy }) => {
              const showLabel = labeledCarIndices.has(car.car_index);
              const r = car.is_player ? 6.2 : 4.2;
              return (
                <g
                  key={car.car_index}
                  className={`pw-tm-car ${car.is_player ? 'is-player' : ''} ${
                    car.is_retired ? 'is-retired' : ''
                  } ${car.pit_status > 0 ? 'in-pit' : ''}`}
                  transform={`translate(${sx.toFixed(1)}, ${sy.toFixed(1)})`}
                >
                  <title>
                    P{car.position} {car.driver_name}
                    {car.pit_status > 0 ? ' (IN PIT)' : ''}
                  </title>
                  {car.is_player && <circle r="11" className="pw-tm-player-pulse" />}
                  <circle
                    r={r}
                    fill={car.team_color || '#94a3b8'}
                    stroke={car.is_player ? '#ffffff' : '#0a0a0f'}
                    strokeWidth={car.is_player ? 2 : 1.2}
                    strokeDasharray={car.pit_status > 0 ? '2 1.5' : undefined}
                  />
                  {showLabel && (
                    <text
                      x={car.is_player ? 9 : 7}
                      y={3}
                      className={`pw-tm-car-label ${car.is_player ? 'is-player' : ''}`}
                    >
                      {car.is_player ? `P${car.position} YOU` : `${car.position} ${driverShortCode(car)}`}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
      )}

      <div className="pw-card-foot pw-tm-foot">
        <span className="pw-tm-legend">
          <span className="pw-tm-dot s1" />S1
          <span className="pw-tm-dot s2" />S2
          <span className="pw-tm-dot s3" />S3
        </span>
        {ghost && showPitGhost ? (
          <span className="pw-tm-ghost-stat">
            Pit Ghost: <strong>{ghost.effective_pit_loss_s.toFixed(1)}s</strong> (
            {Math.round(ghost.lap_progress * 100)}% lap)
          </span>
        ) : (
          <span>
            {lengthM > 0 ? `${(lengthM / 1000).toFixed(3)} km` : '—'}
          </span>
        )}
      </div>
    </div>
  );
}
