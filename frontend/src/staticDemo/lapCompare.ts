/**
 * Client-side distance-interpolated two-lap comparator mirroring
 * `GET /api/laps/compare` in `backend/app/main.py` for static demo builds.
 */

export interface LapCompareMeta {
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

export interface ExportedTelemetryFrame {
  sample_index: number;
  lap_time_ms: number | null;
  distance: number;
  speed: number;
  engine_rpm: number | null;
  gear: number | null;
  throttle: number;
  brake: number;
  steer: number;
  x_coord: number;
  z_coord: number;
}

export interface ExportedCarStateSample {
  sample_index: number;
  distance_m: number;
  ers_store_pct: number | null;
  ers_deployed_kj: number | null;
  ers_harvested_mguk_kj: number | null;
  ers_deploy_mode_label: string | null;
  fuel_remaining_kg: number | null;
}

interface MonotonicCarState {
  distance_m: number;
  sample_index: number;
  ers_store_pct: number | null;
  ers_deployed_kj: number | null;
  ers_harvested_kj: number | null;
  ers_mode: string | null;
  fuel_kg: number | null;
}

function roundTo(val: number, digits: number): number {
  const f = 10 ** digits;
  return Math.round(val * f) / f;
}

function bisectRight(arr: number[], target: number): number {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (target < arr[mid]) {
      hi = mid;
    } else {
      lo = mid + 1;
    }
  }
  return lo;
}

function prepareMonotonicFrames(raw: ExportedTelemetryFrame[]): {
  rows: ExportedTelemetryFrame[];
  dists: number[];
} {
  if (raw.length === 0) return { rows: [], dists: [] };
  const pos = raw.filter((f) => (f.distance ?? 0) >= 0);
  const working = pos.length >= 2 ? pos : raw;
  const ordered = [...working].sort(
    (a, b) => (a.distance ?? 0) - (b.distance ?? 0) || (a.sample_index ?? 0) - (b.sample_index ?? 0),
  );
  const dedup: ExportedTelemetryFrame[] = [];
  for (const f of ordered) {
    const d = f.distance ?? 0;
    if (dedup.length > 0 && Math.abs(d - (dedup[dedup.length - 1].distance ?? 0)) < 1e-4) {
      dedup[dedup.length - 1] = f;
    } else {
      dedup.push(f);
    }
  }
  return { rows: dedup, dists: dedup.map((f) => f.distance ?? 0) };
}

function interpFrame(rows: ExportedTelemetryFrame[], dists: number[], targetD: number) {
  const idx = bisectRight(dists, targetD);
  const clamped = (f: ExportedTelemetryFrame) => ({
    lap_time_ms: Number(f.lap_time_ms ?? 0),
    speed: Number(f.speed ?? 0),
    throttle: Number(f.throttle ?? 0),
    brake: Number(f.brake ?? 0),
    gear: Math.trunc(f.gear ?? 0),
    rpm: f.engine_rpm !== null && f.engine_rpm !== undefined ? Math.trunc(f.engine_rpm) : null,
    x: Number(f.x_coord ?? 0),
    z: Number(f.z_coord ?? 0),
  });
  if (idx <= 0) return clamped(rows[0]);
  if (idx >= rows.length) return clamped(rows[rows.length - 1]);

  const f0 = rows[idx - 1];
  const f1 = rows[idx];
  const span = dists[idx] - dists[idx - 1];
  const t = span > 1e-6 ? (targetD - dists[idx - 1]) / span : 0;
  const lerp = (v0: number | null | undefined, v1: number | null | undefined) => {
    const a = Number(v0 ?? 0);
    const b = Number(v1 ?? 0);
    return a + (b - a) * t;
  };
  const nearest = t < 0.5 ? f0 : f1;
  const rpm =
    f0.engine_rpm !== null && f1.engine_rpm !== null
      ? Math.round(lerp(f0.engine_rpm, f1.engine_rpm))
      : nearest.engine_rpm !== null
        ? Math.trunc(nearest.engine_rpm)
        : null;

  return {
    lap_time_ms: lerp(f0.lap_time_ms, f1.lap_time_ms),
    speed: lerp(f0.speed, f1.speed),
    throttle: lerp(f0.throttle, f1.throttle),
    brake: lerp(f0.brake, f1.brake),
    gear: Math.trunc(nearest.gear ?? 0),
    rpm,
    x: lerp(f0.x_coord, f1.x_coord),
    z: lerp(f0.z_coord, f1.z_coord),
  };
}

function prepareMonotonicCarStates(raw: ExportedCarStateSample[]): {
  rows: MonotonicCarState[];
  dists: number[];
} {
  if (raw.length === 0) return { rows: [], dists: [] };
  const pos = raw.filter((s) => (s.distance_m ?? 0) >= 0);
  const working = pos.length >= 2 ? pos : raw;
  const mapped: MonotonicCarState[] = working
    .map((s) => ({
      distance_m: Number(s.distance_m ?? 0),
      sample_index: Math.trunc(s.sample_index ?? 0),
      ers_store_pct: s.ers_store_pct ?? null,
      ers_deployed_kj: s.ers_deployed_kj ?? null,
      ers_harvested_kj: s.ers_harvested_mguk_kj ?? null,
      ers_mode: s.ers_deploy_mode_label ?? null,
      fuel_kg: s.fuel_remaining_kg ?? null,
    }))
    .sort((a, b) => a.distance_m - b.distance_m || a.sample_index - b.sample_index);

  const dedup: MonotonicCarState[] = [];
  for (const r of mapped) {
    if (dedup.length > 0 && Math.abs(r.distance_m - dedup[dedup.length - 1].distance_m) < 1e-4) {
      dedup[dedup.length - 1] = r;
    } else {
      dedup.push(r);
    }
  }
  return { rows: dedup, dists: dedup.map((r) => r.distance_m) };
}

function interpCarState(rows: MonotonicCarState[], dists: number[], targetD: number) {
  if (rows.length === 0) return null;
  const idx = bisectRight(dists, targetD);
  if (idx <= 0) return rows[0];
  if (idx >= rows.length) return rows[rows.length - 1];

  const r0 = rows[idx - 1];
  const r1 = rows[idx];
  const span = dists[idx] - dists[idx - 1];
  const t = span > 1e-6 ? (targetD - dists[idx - 1]) / span : 0;
  const nearest = t < 0.5 ? r0 : r1;
  const lerpOpt = (v0: number | null, v1: number | null): number | null => {
    if (v0 !== null && v1 !== null) return v0 + (v1 - v0) * t;
    return (t < 0.5 ? v0 : v1) ?? v0 ?? v1 ?? null;
  };
  return {
    ers_store_pct: lerpOpt(r0.ers_store_pct, r1.ers_store_pct),
    ers_deployed_kj: lerpOpt(r0.ers_deployed_kj, r1.ers_deployed_kj),
    ers_harvested_kj: lerpOpt(r0.ers_harvested_kj, r1.ers_harvested_kj),
    ers_mode: nearest.ers_mode,
    fuel_kg: lerpOpt(r0.fuel_kg, r1.fuel_kg),
  };
}

function maxNullable(vals: Array<number | null>): number | null {
  let best: number | null = null;
  for (const v of vals) {
    if (v !== null && (best === null || v > best)) best = v;
  }
  return best;
}

export function compareTwoLapsClient(opts: {
  metaA: LapCompareMeta;
  metaB: LapCompareMeta;
  rawFramesA: ExportedTelemetryFrame[];
  rawFramesB: ExportedTelemetryFrame[];
  rawCarStateA?: ExportedCarStateSample[];
  rawCarStateB?: ExportedCarStateSample[];
  stepM: number;
  includeCarState: boolean;
}) {
  const stepM = Math.max(2, Math.min(50, Number.isFinite(opts.stepM) ? opts.stepM : 10));
  const { rows: framesA, dists: distA } = prepareMonotonicFrames(opts.rawFramesA);
  const { rows: framesB, dists: distB } = prepareMonotonicFrames(opts.rawFramesB);

  if (framesA.length < 2 || framesB.length < 2) {
    return { error: 'Both laps must have frame-by-frame telemetry to compare', status: 400 };
  }

  const startM = Math.max(distA[0], distB[0]);
  const endM = Math.min(distA[distA.length - 1], distB[distB.length - 1]);
  if (endM - startM < 10) {
    return {
      error: 'Selected laps do not have enough overlapping track distance to compare',
      status: 400,
    };
  }

  const csA = opts.includeCarState
    ? prepareMonotonicCarStates(opts.rawCarStateA ?? [])
    : { rows: [], dists: [] };
  const csB = opts.includeCarState
    ? prepareMonotonicCarStates(opts.rawCarStateB ?? [])
    : { rows: [], dists: [] };

  const grid: number[] = [];
  let cur = startM;
  while (cur < endM - 1e-3) {
    grid.push(cur);
    cur += stepM;
  }
  grid.push(endM);

  const baseA = interpFrame(framesA, distA, startM).lap_time_ms;
  const baseB = interpFrame(framesB, distB, startM).lap_time_ms;

  const points: Array<Record<string, number | string | null>> = [];
  let maxGainMs = 0;
  let maxGainDist = startM;
  let maxLossMs = 0;
  let maxLossDist = startM;
  let topSpeedA = 0;
  let topSpeedB = 0;
  let fullThrA = 0;
  let fullThrB = 0;
  let brakingA = 0;
  let brakingB = 0;

  for (const d of grid) {
    const ia = interpFrame(framesA, distA, d);
    const ib = interpFrame(framesB, distB, d);
    const deltaMs = Math.round(ib.lap_time_ms - baseB - (ia.lap_time_ms - baseA));

    if (deltaMs < maxGainMs) {
      maxGainMs = deltaMs;
      maxGainDist = d;
    }
    if (deltaMs > maxLossMs) {
      maxLossMs = deltaMs;
      maxLossDist = d;
    }
    if (ia.speed > topSpeedA) topSpeedA = ia.speed;
    if (ib.speed > topSpeedB) topSpeedB = ib.speed;
    if (ia.throttle >= 0.98) fullThrA += 1;
    if (ib.throttle >= 0.98) fullThrB += 1;
    if (ia.brake >= 0.05) brakingA += 1;
    if (ib.brake >= 0.05) brakingB += 1;

    const pt: Record<string, number | string | null> = {
      distance: roundTo(d, 1),
      delta_ms: deltaMs,
      speed_a: roundTo(ia.speed, 1),
      speed_b: roundTo(ib.speed, 1),
      throttle_a: roundTo(ia.throttle, 3),
      throttle_b: roundTo(ib.throttle, 3),
      brake_a: roundTo(ia.brake, 3),
      brake_b: roundTo(ib.brake, 3),
      gear_a: ia.gear,
      gear_b: ib.gear,
      rpm_a: ia.rpm,
      rpm_b: ib.rpm,
      x_a: roundTo(ia.x, 2),
      z_a: roundTo(ia.z, 2),
      x_b: roundTo(ib.x, 2),
      z_b: roundTo(ib.z, 2),
    };

    if (opts.includeCarState) {
      const csa = interpCarState(csA.rows, csA.dists, d);
      const csb = interpCarState(csB.rows, csB.dists, d);
      pt.ers_soc_a = csa && csa.ers_store_pct !== null ? roundTo(csa.ers_store_pct, 1) : null;
      pt.ers_soc_b = csb && csb.ers_store_pct !== null ? roundTo(csb.ers_store_pct, 1) : null;
      pt.ers_deployed_a =
        csa && csa.ers_deployed_kj !== null ? roundTo(csa.ers_deployed_kj, 1) : null;
      pt.ers_deployed_b =
        csb && csb.ers_deployed_kj !== null ? roundTo(csb.ers_deployed_kj, 1) : null;
      pt.ers_harvested_a =
        csa && csa.ers_harvested_kj !== null ? roundTo(csa.ers_harvested_kj, 1) : null;
      pt.ers_harvested_b =
        csb && csb.ers_harvested_kj !== null ? roundTo(csb.ers_harvested_kj, 1) : null;
      pt.ers_mode_a = csa ? csa.ers_mode : null;
      pt.ers_mode_b = csb ? csb.ers_mode : null;
      pt.fuel_a = csa && csa.fuel_kg !== null ? roundTo(csa.fuel_kg, 2) : null;
      pt.fuel_b = csb && csb.fuel_kg !== null ? roundTo(csb.fuel_kg, 2) : null;
    }

    points.push(pt);
  }

  const nPts = Math.max(1, points.length);
  const sectorDelta = (aMs: number | null, bMs: number | null): number | null =>
    aMs && bMs && aMs > 0 && bMs > 0 ? Math.trunc(bMs - aMs) : null;

  let ersSummary: Record<string, number | null> | null = null;
  if (opts.includeCarState && (csA.rows.length > 0 || csB.rows.length > 0)) {
    const depA = maxNullable(csA.rows.map((r) => r.ers_deployed_kj));
    const depB = maxNullable(csB.rows.map((r) => r.ers_deployed_kj));
    const harvA = maxNullable(csA.rows.map((r) => r.ers_harvested_kj));
    const harvB = maxNullable(csB.rows.map((r) => r.ers_harvested_kj));
    const socA = csA.rows.map((r) => r.ers_store_pct).filter((v): v is number => v !== null);
    const socB = csB.rows.map((r) => r.ers_store_pct).filter((v): v is number => v !== null);
    ersSummary = {
      ers_start_a_pct: socA.length > 0 ? roundTo(socA[0], 1) : null,
      ers_end_a_pct: socA.length > 0 ? roundTo(socA[socA.length - 1], 1) : null,
      ers_start_b_pct: socB.length > 0 ? roundTo(socB[0], 1) : null,
      ers_end_b_pct: socB.length > 0 ? roundTo(socB[socB.length - 1], 1) : null,
      ers_deployed_a_kj: depA !== null ? roundTo(depA, 1) : null,
      ers_deployed_b_kj: depB !== null ? roundTo(depB, 1) : null,
      ers_deployed_delta_kj: depA !== null && depB !== null ? roundTo(depB - depA, 1) : null,
      ers_harvested_a_kj: harvA !== null ? roundTo(harvA, 1) : null,
      ers_harvested_b_kj: harvB !== null ? roundTo(harvB, 1) : null,
      ers_harvested_delta_kj: harvA !== null && harvB !== null ? roundTo(harvB - harvA, 1) : null,
      ers_net_a_kj: depA !== null && harvA !== null ? roundTo(harvA - depA, 1) : null,
      ers_net_b_kj: depB !== null && harvB !== null ? roundTo(harvB - depB, 1) : null,
    };
  }

  return {
    status: 200,
    data: {
      lap_a: opts.metaA,
      lap_b: opts.metaB,
      step_m: stepM,
      start_distance_m: roundTo(startM, 1),
      end_distance_m: roundTo(endM, 1),
      summary: {
        final_delta_ms: points[points.length - 1].delta_ms as number,
        sector_deltas_ms: {
          s1: sectorDelta(opts.metaA.sector_1_ms, opts.metaB.sector_1_ms),
          s2: sectorDelta(opts.metaA.sector_2_ms, opts.metaB.sector_2_ms),
          s3: sectorDelta(opts.metaA.sector_3_ms, opts.metaB.sector_3_ms),
        },
        max_gain_ms: maxGainMs,
        max_gain_dist_m: roundTo(maxGainDist, 1),
        max_loss_ms: maxLossMs,
        max_loss_dist_m: roundTo(maxLossDist, 1),
        top_speed_a: roundTo(topSpeedA, 1),
        top_speed_b: roundTo(topSpeedB, 1),
        top_speed_delta: roundTo(topSpeedB - topSpeedA, 1),
        full_throttle_pct_a: roundTo((fullThrA / nPts) * 100, 1),
        full_throttle_pct_b: roundTo((fullThrB / nPts) * 100, 1),
        braking_pct_a: roundTo((brakingA / nPts) * 100, 1),
        braking_pct_b: roundTo((brakingB / nPts) * 100, 1),
        ers: ersSummary,
      },
      points,
    },
  };
}
