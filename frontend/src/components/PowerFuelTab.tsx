import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { API_BASE, formatLapTime, type LapData } from '../types';
import { useVisibilityInterval } from '../hooks/useVisibilityInterval';
import './PowerFuelTab.css';

interface PowerFuelLapSummary {
  lap_id: number;
  lap_num: number;
  lap_status: string | null;
  lap_time_ms: number | null;
  is_valid: boolean;
  sample_count: number;
  has_outlap: boolean;
  ers_start_pct: number | null;
  ers_end_pct: number | null;
  ers_min_pct: number | null;
  ers_max_pct: number | null;
  ers_delta_pct: number | null;
  ers_deployed_kj: number | null;
  ers_harvested_kj: number | null;
  ers_net_kj: number | null;
  deploy_mode_pct: Record<string, number>;
  fuel_start_kg: number | null;
  fuel_end_kg: number | null;
  fuel_used_kg: number | null;
  fuel_remaining_laps_end: number | null;
  dominant_fuel_mix: string | null;
}

interface PowerFuelSummary {
  total_laps_with_data: number;
  starting_fuel_kg: number | null;
  ending_fuel_kg: number | null;
  total_fuel_used_kg: number | null;
  avg_fuel_burn_kg_per_lap: number | null;
  ending_fuel_laps_remaining: number | null;
  avg_ers_deployed_kj: number | null;
  avg_ers_harvested_kj: number | null;
  avg_ers_net_kj: number | null;
}

interface SessionPowerFuelPayload {
  session_id: number;
  track_name: string | null;
  session_type: string | null;
  driver_name: string | null;
  summary: PowerFuelSummary | null;
  laps: PowerFuelLapSummary[];
}

interface CarStatePoint {
  id: number;
  sample_index: number;
  distance_m: number;
  ers_store_pct: number | null;
  ers_deployed_kj: number | null;
  ers_harvested_mguk_kj: number | null;
  ers_deploy_mode: number | null;
  ers_deploy_mode_label: string | null;
  fuel_remaining_kg: number | null;
  fuel_remaining_laps: number | null;
  fuel_mix: number | null;
  fuel_mix_label: string | null;
}

interface CompareErsPoint {
  distance: number;
  delta_ms: number;
  speed_a: number;
  speed_b: number;
  ers_soc_a?: number | null;
  ers_soc_b?: number | null;
  ers_deployed_a?: number | null;
  ers_deployed_b?: number | null;
  ers_harvested_a?: number | null;
  ers_harvested_b?: number | null;
  ers_mode_a?: string | null;
  ers_mode_b?: string | null;
  fuel_a?: number | null;
  fuel_b?: number | null;
}

interface CompareErsPayload {
  lap_a: {
    lap_id: number;
    lap_num: number;
    lap_time_ms: number | null;
    tyre_compound: string;
  };
  lap_b: {
    lap_id: number;
    lap_num: number;
    lap_time_ms: number | null;
    tyre_compound: string;
  };
  summary: {
    final_delta_ms: number;
    sector_deltas_ms: { s1: number | null; s2: number | null; s3: number | null };
    ers: {
      ers_start_a_pct: number | null;
      ers_end_a_pct: number | null;
      ers_start_b_pct: number | null;
      ers_end_b_pct: number | null;
      ers_deployed_a_kj: number | null;
      ers_deployed_b_kj: number | null;
      ers_deployed_delta_kj: number | null;
      ers_harvested_a_kj: number | null;
      ers_harvested_b_kj: number | null;
      ers_harvested_delta_kj: number | null;
      ers_net_a_kj: number | null;
      ers_net_b_kj: number | null;
    } | null;
  };
  points: CompareErsPoint[];
}

interface PowerFuelTabProps {
  sessionId: number;
  selectedLap: LapData | null;
  laps: LapData[];
  onSelectLap: (lap: LapData) => void;
}

const CHART_WIDTH = 860;
const PAD_LEFT = 56;
const PAD_RIGHT = 18;
const PLOT_W = CHART_WIDTH - PAD_LEFT - PAD_RIGHT;

const DELTA_HEIGHT = 148;
const DELTA_PAD_TOP = 16;
const DELTA_PAD_BOTTOM = 26;
const DELTA_PLOT_H = DELTA_HEIGHT - DELTA_PAD_TOP - DELTA_PAD_BOTTOM;

const SOC_HEIGHT = 205;
const SOC_PAD_TOP = 16;
const SOC_PAD_BOTTOM = 38;
const SOC_PLOT_H = SOC_HEIGHT - SOC_PAD_TOP - SOC_PAD_BOTTOM;

const CMP_SOC_HEIGHT = 224;
const CMP_SOC_PAD_TOP = 16;
const CMP_SOC_PAD_BOTTOM = 52;
const CMP_SOC_PLOT_H = CMP_SOC_HEIGHT - CMP_SOC_PAD_TOP - CMP_SOC_PAD_BOTTOM;

const ENERGY_HEIGHT = 182;
const ENERGY_PAD_TOP = 16;
const ENERGY_PAD_BOTTOM = 28;
const ENERGY_PLOT_H = ENERGY_HEIGHT - ENERGY_PAD_TOP - ENERGY_PAD_BOTTOM;

const FUEL_CHART_WIDTH = 860;
const FUEL_HEIGHT = 185;
const FUEL_PAD_LEFT = 56;
const FUEL_PAD_RIGHT = 56;
const FUEL_PAD_TOP = 24;
const FUEL_PAD_BOTTOM = 30;
const FUEL_PLOT_W = FUEL_CHART_WIDTH - FUEL_PAD_LEFT - FUEL_PAD_RIGHT;
const FUEL_PLOT_H = FUEL_HEIGHT - FUEL_PAD_TOP - FUEL_PAD_BOTTOM;

const COLOR_A = '#00b0ff';
const COLOR_B = '#ff9f1c';

const MODE_COLORS: Record<string, string> = {
  None: '#4b5563',
  Medium: '#00b0ff',
  Hotlap: '#f59e0b',
  Overtake: '#b026ff',
};

function findNearestIndex<T>(items: T[], getDist: (x: T) => number, targetDist: number): number {
  let lo = 0;
  let hi = items.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (getDist(items[mid]) < targetDist) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  if (lo > 0) {
    const dCurr = Math.abs(getDist(items[lo]) - targetDist);
    const dPrev = Math.abs(getDist(items[lo - 1]) - targetDist);
    if (dPrev <= dCurr) return lo - 1;
  }
  return lo;
}

function buildDistTicks(minDist: number, maxDist: number): number[] {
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

function formatKj(kj: number | null | undefined, signed = false): string {
  if (kj === null || kj === undefined) return '—';
  const sign = signed && kj > 0 ? '+' : '';
  return `${sign}${Math.round(kj).toLocaleString()} kJ`;
}

function formatDeltaMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—';
  const sec = ms / 1000;
  const sign = sec > 0 ? '+' : '';
  return `${sign}${sec.toFixed(3)}s`;
}

function buildModeRibbon<T>(
  items: T[],
  getDist: (item: T) => number,
  getMode: (item: T) => string | null | undefined,
  xForDist: (d: number) => number,
): { x: number; w: number; mode: string }[] {
  const segs: { x: number; w: number; mode: string }[] = [];
  for (let i = 0; i < items.length; i++) {
    const mode = getMode(items[i]) || 'None';
    const x1 = xForDist(getDist(items[i]));
    const x2 = i + 1 < items.length ? xForDist(getDist(items[i + 1])) : PAD_LEFT + PLOT_W;
    const w = Math.max(1.5, x2 - x1);
    const prev = segs[segs.length - 1];
    if (prev && prev.mode === mode) {
      prev.w = x2 - prev.x;
    } else {
      segs.push({ x: x1, w, mode });
    }
  }
  return segs;
}

export function PowerFuelTab({
  sessionId,
  selectedLap,
  laps,
  onSelectLap,
}: PowerFuelTabProps) {
  const clipUid = useId().replace(/:/g, '');
  const [payload, setPayload] = useState<SessionPowerFuelPayload | null>(null);
  const [loadingSession, setLoadingSession] = useState<boolean>(true);
  const [activeLapId, setActiveLapId] = useState<number | null>(selectedLap?.id ?? null);
  const [compareLapId, setCompareLapId] = useState<number | null>(null);

  // Single-lap state
  const [carState, setCarState] = useState<CarStatePoint[]>([]);
  const [loadingLap, setLoadingLap] = useState<boolean>(false);
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [includeOutLap, setIncludeOutLap] = useState<boolean>(false);

  // 2-lap ERS comparison state
  const [compareData, setCompareData] = useState<CompareErsPayload | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [loadingCompare, setLoadingCompare] = useState<boolean>(false);
  const [compareHoverIndex, setCompareHoverIndex] = useState<number | null>(null);

  const isComparing = Boolean(activeLapId && compareLapId && compareLapId !== activeLapId);
  const summaryAbortRef = useRef<AbortController | null>(null);

  // Reset compare lap when switching sessions
  useEffect(() => {
    setCompareLapId(null);
  }, [sessionId]);

  const fetchSummary = useCallback(
    async (isInitial: boolean) => {
      summaryAbortRef.current?.abort();
      const controller = new AbortController();
      summaryAbortRef.current = controller;

      if (isInitial) setLoadingSession(true);
      try {
        const res = await fetch(`${API_BASE}/api/sessions/${sessionId}/power-fuel`, {
          signal: controller.signal,
        });
        if (res.ok && !controller.signal.aborted) {
          const data: SessionPowerFuelPayload = await res.json();
          setPayload(data);
          setActiveLapId((prev) => {
            if (prev && data.laps.some((l) => l.lap_id === prev)) return prev;
            if (selectedLap && data.laps.some((l) => l.lap_id === selectedLap.id)) {
              return selectedLap.id;
            }
            const cleanCompleted = data.laps.find(
              (l) => l.lap_status === 'completed' && !l.has_outlap,
            );
            return cleanCompleted?.lap_id ?? data.laps[0]?.lap_id ?? null;
          });
        }
      } catch (err) {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to load power-fuel summary', err);
      } finally {
        if (!controller.signal.aborted && isInitial) setLoadingSession(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sessionId],
  );

  useEffect(() => {
    fetchSummary(true);
    return () => {
      summaryAbortRef.current?.abort();
    };
  }, [fetchSummary]);

  useVisibilityInterval(() => {
    fetchSummary(false);
  }, 4000);

  // Load ~1 Hz car state samples for single-lap mode
  useEffect(() => {
    if (!activeLapId || isComparing) {
      return;
    }
    const controller = new AbortController();
    setLoadingLap(true);
    setHoverIndex(null);
    setIncludeOutLap(false);

    fetch(`${API_BASE}/api/laps/${activeLapId}/car-state`, { signal: controller.signal })
      .then((res) => res.json())
      .then((rows: CarStatePoint[]) => {
        setCarState(Array.isArray(rows) ? rows : []);
        setLoadingLap(false);
      })
      .catch((err) => {
        if ((err as Error)?.name === 'AbortError') return;
        console.error('Failed to load lap car state', err);
        setLoadingLap(false);
      });

    return () => {
      controller.abort();
    };
  }, [activeLapId, isComparing]);

  // Load 2-lap ERS + Time Delta comparison when comparing
  useEffect(() => {
    if (!isComparing || !activeLapId || !compareLapId) {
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
      `${API_BASE}/api/laps/compare?lap_a=${activeLapId}&lap_b=${compareLapId}&step_m=10&include_car_state=true`,
      { signal: controller.signal },
    )
      .then(async (res) => {
        if (!res.ok) {
          const errBody = await res.json().catch(() => ({}));
          throw new Error(errBody.detail || `Comparison failed (${res.status})`);
        }
        return res.json();
      })
      .then((data: CompareErsPayload) => {
        setCompareData(data);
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
  }, [isComparing, activeLapId, compareLapId]);

  const sortedPoints = useMemo(
    () => [...carState].sort((a, b) => a.distance_m - b.distance_m),
    [carState],
  );

  const hasOutLapSegment = useMemo(() => {
    if (sortedPoints.length < 2) return false;
    return (
      sortedPoints[0].distance_m < -50 &&
      sortedPoints[sortedPoints.length - 1].distance_m > 100
    );
  }, [sortedPoints]);

  const displayPoints = useMemo(() => {
    if (!hasOutLapSegment || includeOutLap) return sortedPoints;
    const pos = sortedPoints.filter((p) => p.distance_m >= 0);
    return pos.length >= 2 ? pos : sortedPoints;
  }, [sortedPoints, hasOutLapSegment, includeOutLap]);

  useEffect(() => {
    setHoverIndex(null);
  }, [includeOutLap]);

  const lapSummaries = useMemo(() => payload?.laps ?? [], [payload?.laps]);
  const activeLapSummary = useMemo(
    () => lapSummaries.find((l) => l.lap_id === activeLapId) ?? null,
    [lapSummaries, activeLapId],
  );

  const fastestLapId = useMemo(() => {
    const validCompleted = lapSummaries.filter(
      (l) => l.lap_status === 'completed' && l.is_valid && l.lap_time_ms && l.lap_time_ms > 10000,
    );
    const pool =
      validCompleted.length > 0
        ? validCompleted
        : lapSummaries.filter(
            (l) => l.lap_status === 'completed' && l.lap_time_ms && l.lap_time_ms > 10000,
          );
    if (pool.length === 0) return null;
    return pool.reduce((best, l) => ((l.lap_time_ms ?? 9e9) < (best.lap_time_ms ?? 9e9) ? l : best))
      .lap_id;
  }, [lapSummaries]);

  const handleChooseLap = (lapId: number) => {
    if (compareLapId === lapId && activeLapId) {
      setCompareLapId(activeLapId);
    }
    setActiveLapId(lapId);
    const matching = laps.find((l) => l.id === lapId);
    if (matching) {
      onSelectLap(matching);
    }
  };

  if (loadingSession) {
    return <div className="pf-empty-card">Loading ERS &amp; fuel telemetry...</div>;
  }

  const summary = payload?.summary ?? null;
  if (!summary || lapSummaries.length === 0) {
    return (
      <div className="pf-empty-card">
        <h3>No ERS or Fuel Telemetry Logged</h3>
        <p>
          Complete a player lap with PS5 UDP telemetry active to see battery state of charge,
          MGU-K harvesting, deployment modes, and fuel burn per lap.
        </p>
      </div>
    );
  }

  const fastestOther = lapSummaries
    .filter(
      (l) =>
        l.lap_id !== activeLapId &&
        l.sample_count >= 2 &&
        l.lap_status === 'completed' &&
        l.lap_time_ms &&
        l.lap_time_ms > 10000,
    )
    .sort((a, b) => (a.lap_time_ms ?? 9e9) - (b.lap_time_ms ?? 9e9))[0];

  // ==================== SINGLE-LAP CHART MATH ====================
  const minDist = displayPoints.length > 0 ? displayPoints[0].distance_m : 0;
  const maxDist =
    displayPoints.length > 0 ? displayPoints[displayPoints.length - 1].distance_m : 1;
  const distSpan = Math.max(1, maxDist - minDist);
  const xForDist = (d: number) => PAD_LEFT + ((d - minDist) / distSpan) * PLOT_W;
  const distTicks = buildDistTicks(minDist, maxDist);

  const yForSoc = (pct: number) =>
    SOC_PAD_TOP + (1 - Math.max(0, Math.min(100, pct)) / 100) * SOC_PLOT_H;

  const maxEnergyKj = Math.max(
    1000,
    ...displayPoints.map((p) =>
      Math.max(p.ers_deployed_kj ?? 0, p.ers_harvested_mguk_kj ?? 0),
    ),
  );
  const energyAxisMax = Math.ceil(maxEnergyKj / 1000) * 1000;
  const energyStep = energyAxisMax > 4000 ? 2000 : 1000;
  const energyTicks: number[] = [];
  for (let k = 0; k <= energyAxisMax; k += energyStep) energyTicks.push(k);
  if (energyTicks[energyTicks.length - 1] !== energyAxisMax) energyTicks.push(energyAxisMax);

  const yForEnergy = (kj: number) =>
    ENERGY_PAD_TOP + (1 - Math.max(0, Math.min(energyAxisMax, kj)) / energyAxisMax) * ENERGY_PLOT_H;

  const socCoords = displayPoints
    .filter((p) => p.ers_store_pct !== null)
    .map((p) => ({ x: xForDist(p.distance_m), y: yForSoc(p.ers_store_pct as number) }));
  const socPoints = socCoords.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const socBaseY = yForSoc(0);
  const socAreaD =
    socCoords.length >= 2
      ? `M ${socCoords[0].x.toFixed(1)} ${socBaseY.toFixed(1)} ` +
        socCoords.map((p) => `L ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ') +
        ` L ${socCoords[socCoords.length - 1].x.toFixed(1)} ${socBaseY.toFixed(1)} Z`
      : '';

  const depPoints = displayPoints
    .filter((p) => p.ers_deployed_kj !== null)
    .map(
      (p) =>
        `${xForDist(p.distance_m).toFixed(1)},${yForEnergy(p.ers_deployed_kj as number).toFixed(1)}`,
    )
    .join(' ');
  const harvPoints = displayPoints
    .filter((p) => p.ers_harvested_mguk_kj !== null)
    .map(
      (p) =>
        `${xForDist(p.distance_m).toFixed(1)},${yForEnergy(p.ers_harvested_mguk_kj as number).toFixed(1)}`,
    )
    .join(' ');

  const modeSegments = buildModeRibbon(
    displayPoints,
    (p) => p.distance_m,
    (p) => p.ers_deploy_mode_label,
    xForDist,
  );

  const handleSinglePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (displayPoints.length === 0) return;
    const svgX = getSvgXFromPointer(e);
    if (svgX === null) return;
    const clampedX = Math.max(PAD_LEFT, Math.min(CHART_WIDTH - PAD_RIGHT, svgX));
    const targetDist = minDist + ((clampedX - PAD_LEFT) / PLOT_W) * distSpan;
    setHoverIndex(findNearestIndex(displayPoints, (p) => p.distance_m, targetDist));
  };

  const activePoint =
    hoverIndex !== null && hoverIndex < displayPoints.length ? displayPoints[hoverIndex] : null;
  const readoutPoint = activePoint ?? displayPoints[displayPoints.length - 1] ?? null;
  const activeX = activePoint ? xForDist(activePoint.distance_m) : null;

  // ==================== SESSION FUEL LOAD CHART MATH ====================
  const fuelLaps = lapSummaries.filter((l) => l.fuel_end_kg !== null);
  const maxFuelKg = Math.max(
    2,
    ...fuelLaps.map((l) => Math.max(l.fuel_start_kg ?? 0, l.fuel_end_kg ?? 0)),
  );
  const fuelAxisMax = Math.ceil(maxFuelKg / 2) * 2;
  const maxBurnKg = Math.max(1.5, ...fuelLaps.map((l) => l.fuel_used_kg ?? 0));
  const burnAxisMax = Math.ceil(maxBurnKg * 2) / 2;

  const xForFuelIdx = (idx: number) => {
    if (fuelLaps.length <= 1) return FUEL_PAD_LEFT + FUEL_PLOT_W / 2;
    const step = FUEL_PLOT_W / fuelLaps.length;
    return FUEL_PAD_LEFT + step * idx + step / 2;
  };
  const yForFuelKg = (kg: number) =>
    FUEL_PAD_TOP + (1 - Math.max(0, Math.min(fuelAxisMax, kg)) / fuelAxisMax) * FUEL_PLOT_H;
  const yForBurnKg = (kg: number) =>
    FUEL_PAD_TOP + (1 - Math.max(0, Math.min(burnAxisMax, kg)) / burnAxisMax) * FUEL_PLOT_H;

  const fuelLinePoints = fuelLaps
    .map((l, idx) => `${xForFuelIdx(idx).toFixed(1)},${yForFuelKg(l.fuel_end_kg as number).toFixed(1)}`)
    .join(' ');
  const fuelBarW = Math.min(44, Math.max(14, (FUEL_PLOT_W / Math.max(1, fuelLaps.length)) * 0.36));

  // ==================== 2-LAP ERS COMPARISON RENDERER ====================
  const renderCompareCharts = () => {
    if (loadingCompare) {
      return <div className="pf-chart-loading">Interpolating 2-lap ERS comparison...</div>;
    }
    if (compareError) {
      return <div className="pf-chart-loading">{compareError}</div>;
    }
    if (!compareData || compareData.points.length < 2) {
      return (
        <div className="pf-chart-loading">
          Select two laps with telemetry and ERS samples to overlay them.
        </div>
      );
    }

    const { lap_a: lapA, lap_b: lapB, summary: cmpSum, points } = compareData;
    const cMinDist = points[0].distance;
    const cMaxDist = points[points.length - 1].distance;
    const cDistSpan = Math.max(1, cMaxDist - cMinDist);
    const cXForDist = (d: number) => PAD_LEFT + ((d - cMinDist) / cDistSpan) * PLOT_W;
    const cDistTicks = buildDistTicks(cMinDist, cMaxDist);

    // Time Delta scale
    const maxAbsDeltaMs = Math.max(250, ...points.map((p) => Math.abs(p.delta_ms)));
    const deltaAxisSec = Math.ceil((maxAbsDeltaMs / 1000) * 4) / 4;
    const deltaZeroY = DELTA_PAD_TOP + DELTA_PLOT_H / 2;
    const yForDeltaMs = (ms: number) => {
      const sec = Math.max(-deltaAxisSec, Math.min(deltaAxisSec, ms / 1000));
      return deltaZeroY - (sec / deltaAxisSec) * (DELTA_PLOT_H / 2);
    };
    const deltaCoords = points.map((p) => ({
      x: cXForDist(p.distance),
      y: yForDeltaMs(p.delta_ms),
    }));
    const deltaPolyline = deltaCoords.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
    const deltaAreaD =
      `M ${deltaCoords[0].x.toFixed(1)} ${deltaZeroY.toFixed(1)} ` +
      deltaCoords.map((c) => `L ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ') +
      ` L ${deltaCoords[deltaCoords.length - 1].x.toFixed(1)} ${deltaZeroY.toFixed(1)} Z`;

    const yForCmpSoc = (pct: number) =>
      CMP_SOC_PAD_TOP + (1 - Math.max(0, Math.min(100, pct)) / 100) * CMP_SOC_PLOT_H;

    // Deployed & Harvested Y-axis scales
    const maxDep = Math.max(
      1000,
      ...points.map((p) => Math.max(p.ers_deployed_a ?? 0, p.ers_deployed_b ?? 0)),
    );
    const depAxisMax = Math.ceil(maxDep / 1000) * 1000;
    const depStep = depAxisMax > 4000 ? 2000 : 1000;
    const depTicks: number[] = [];
    for (let k = 0; k <= depAxisMax; k += depStep) depTicks.push(k);
    if (depTicks[depTicks.length - 1] !== depAxisMax) depTicks.push(depAxisMax);
    const yForDep = (kj: number) =>
      ENERGY_PAD_TOP + (1 - Math.max(0, Math.min(depAxisMax, kj)) / depAxisMax) * ENERGY_PLOT_H;

    const maxHarv = Math.max(
      1000,
      ...points.map((p) => Math.max(p.ers_harvested_a ?? 0, p.ers_harvested_b ?? 0)),
    );
    const harvAxisMax = Math.ceil(maxHarv / 1000) * 1000;
    const harvStep = harvAxisMax > 4000 ? 2000 : 1000;
    const harvTicks: number[] = [];
    for (let k = 0; k <= harvAxisMax; k += harvStep) harvTicks.push(k);
    if (harvTicks[harvTicks.length - 1] !== harvAxisMax) harvTicks.push(harvAxisMax);
    const yForHarv = (kj: number) =>
      ENERGY_PAD_TOP + (1 - Math.max(0, Math.min(harvAxisMax, kj)) / harvAxisMax) * ENERGY_PLOT_H;

    const socA = points
      .filter((p) => p.ers_soc_a !== null && p.ers_soc_a !== undefined)
      .map((p) => `${cXForDist(p.distance).toFixed(1)},${yForCmpSoc(p.ers_soc_a as number).toFixed(1)}`)
      .join(' ');
    const socB = points
      .filter((p) => p.ers_soc_b !== null && p.ers_soc_b !== undefined)
      .map((p) => `${cXForDist(p.distance).toFixed(1)},${yForCmpSoc(p.ers_soc_b as number).toFixed(1)}`)
      .join(' ');

    const depA = points
      .filter((p) => p.ers_deployed_a !== null && p.ers_deployed_a !== undefined)
      .map((p) => `${cXForDist(p.distance).toFixed(1)},${yForDep(p.ers_deployed_a as number).toFixed(1)}`)
      .join(' ');
    const depB = points
      .filter((p) => p.ers_deployed_b !== null && p.ers_deployed_b !== undefined)
      .map((p) => `${cXForDist(p.distance).toFixed(1)},${yForDep(p.ers_deployed_b as number).toFixed(1)}`)
      .join(' ');

    const harvA = points
      .filter((p) => p.ers_harvested_a !== null && p.ers_harvested_a !== undefined)
      .map(
        (p) =>
          `${cXForDist(p.distance).toFixed(1)},${yForHarv(p.ers_harvested_a as number).toFixed(1)}`,
      )
      .join(' ');
    const harvB = points
      .filter((p) => p.ers_harvested_b !== null && p.ers_harvested_b !== undefined)
      .map(
        (p) =>
          `${cXForDist(p.distance).toFixed(1)},${yForHarv(p.ers_harvested_b as number).toFixed(1)}`,
      )
      .join(' ');

    const modeRibbonA = buildModeRibbon(points, (p) => p.distance, (p) => p.ers_mode_a, cXForDist);
    const modeRibbonB = buildModeRibbon(points, (p) => p.distance, (p) => p.ers_mode_b, cXForDist);

    const handleCmpPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
      const svgX = getSvgXFromPointer(e);
      if (svgX === null) return;
      const clampedX = Math.max(PAD_LEFT, Math.min(CHART_WIDTH - PAD_RIGHT, svgX));
      const targetDist = cMinDist + ((clampedX - PAD_LEFT) / PLOT_W) * cDistSpan;
      setCompareHoverIndex(findNearestIndex(points, (p) => p.distance, targetDist));
    };

    const actPt =
      compareHoverIndex !== null && compareHoverIndex < points.length
        ? points[compareHoverIndex]
        : null;
    const rdPt = actPt ?? points[points.length - 1];
    const cActiveX = actPt ? cXForDist(actPt.distance) : null;

    const clipAboveId = `pf-delta-above-${clipUid}`;
    const clipBelowId = `pf-delta-below-${clipUid}`;
    const ersSum = cmpSum.ers;
    const finalCls = cmpSum.final_delta_ms <= 0 ? 'faster' : 'slower';
    const rdDeltaCls = rdPt.delta_ms <= 0 ? 'faster' : 'slower';

    return (
      <>
        {/* Comparison Banner with Lap Times & ERS Deltas */}
        <div className="pf-compare-banner">
          <div className="pf-cmp-pill a">
            <span className="pf-dot a" />
            <span className="pf-cmp-tag">LAP A</span>
            <strong>L{lapA.lap_num}</strong>
            <span className="pf-cmp-time">{formatLapTime(lapA.lap_time_ms)}</span>
          </div>
          <span className="pf-cmp-vs">vs</span>
          <div className="pf-cmp-pill b">
            <span className="pf-dot b" />
            <span className="pf-cmp-tag">LAP B</span>
            <strong>L{lapB.lap_num}</strong>
            <span className="pf-cmp-time">{formatLapTime(lapB.lap_time_ms)}</span>
          </div>

          <div className="pf-cmp-kpis">
            <span className={`pf-delta-chip ${finalCls}`}>
              {formatDeltaMs(cmpSum.final_delta_ms)}
            </span>
            {(['s1', 's2', 's3'] as const).map((sk, idx) => {
              const v = cmpSum.sector_deltas_ms[sk];
              if (v === null) return null;
              return (
                <span key={sk} className={`pf-sec-chip ${v <= 0 ? 'faster' : 'slower'}`}>
                  S{idx + 1} {formatDeltaMs(v)}
                </span>
              );
            })}
            {ersSum && (
              <>
                <span className="pf-ers-chip">
                  Deployed Δ: <strong>{formatKj(ersSum.ers_deployed_delta_kj, true)}</strong>
                </span>
                <span className="pf-ers-chip">
                  Harvested Δ: <strong>{formatKj(ersSum.ers_harvested_delta_kj, true)}</strong>
                </span>
              </>
            )}
          </div>
        </div>

        {/* Synchronized Compare Scrub Readout */}
        <div className="pf-readout-strip">
          <span>
            Dist: <strong>{Math.round(rdPt.distance)}m</strong>
          </span>
          <span className={rdDeltaCls}>
            Delta: <strong>{formatDeltaMs(rdPt.delta_ms)}</strong>
          </span>
          <span>
            Battery:{' '}
            <strong className="val-a">
              {rdPt.ers_soc_a !== null && rdPt.ers_soc_a !== undefined ? `${rdPt.ers_soc_a.toFixed(1)}%` : '—'}
            </strong>{' '}
            /{' '}
            <strong className="val-b">
              {rdPt.ers_soc_b !== null && rdPt.ers_soc_b !== undefined ? `${rdPt.ers_soc_b.toFixed(1)}%` : '—'}
            </strong>
          </span>
          <span>
            Deployed:{' '}
            <strong className="val-a">{formatKj(rdPt.ers_deployed_a)}</strong> /{' '}
            <strong className="val-b">{formatKj(rdPt.ers_deployed_b)}</strong>
          </span>
          <span>
            Harvested:{' '}
            <strong className="val-a">{formatKj(rdPt.ers_harvested_a)}</strong> /{' '}
            <strong className="val-b">{formatKj(rdPt.ers_harvested_b)}</strong>
          </span>
          <span>
            Mode: <strong className="val-a">{rdPt.ers_mode_a ?? '—'}</strong> /{' '}
            <strong className="val-b">{rdPt.ers_mode_b ?? '—'}</strong>
          </span>
        </div>

        <div className="pf-charts-grid">
          {/* 1. Time Delta (Lap B vs Lap A) */}
          <div className="pf-chart-box">
            <div className="pf-chart-header">
              <h3>
                Time Delta — L{lapB.lap_num} vs L{lapA.lap_num} (s)
              </h3>
              <div className="pf-mode-legend">
                <span className="pf-delta-leg faster">− L{lapB.lap_num} faster</span>
                <span className="pf-delta-leg slower">+ L{lapB.lap_num} slower</span>
              </div>
            </div>
            <svg
              className="pf-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${DELTA_HEIGHT}`}
              onPointerMove={handleCmpPointerMove}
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

              {cDistTicks.map((d) => {
                const x = cXForDist(d);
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

              <path d={deltaAreaD} fill="rgba(255, 24, 1, 0.18)" clipPath={`url(#${clipAboveId})`} />
              <path d={deltaAreaD} fill="rgba(0, 255, 135, 0.18)" clipPath={`url(#${clipBelowId})`} />
              <polyline
                fill="none"
                stroke="#f3f4f6"
                strokeWidth="2.1"
                strokeLinejoin="round"
                points={deltaPolyline}
              />

              {actPt && cActiveX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={cActiveX}
                    y1={DELTA_PAD_TOP}
                    x2={cActiveX}
                    y2={DELTA_PAD_TOP + DELTA_PLOT_H}
                    stroke="rgba(255, 255, 255, 0.78)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  <circle
                    cx={cActiveX}
                    cy={yForDeltaMs(actPt.delta_ms)}
                    r="4.5"
                    fill={actPt.delta_ms <= 0 ? '#00ff87' : '#ff3b30'}
                    stroke="#0a0a0f"
                    strokeWidth="2"
                  />
                </g>
              )}
            </svg>
          </div>

          {/* 2. Battery Level (%) Overlay + Dual Deploy Mode Ribbons */}
          <div className="pf-chart-box">
            <div className="pf-chart-header">
              <h3>Battery Level (%) &amp; Deploy Modes</h3>
              <div className="pf-mode-legend">
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_A }} />
                  L{lapA.lap_num}
                </span>
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_B }} />
                  L{lapB.lap_num}
                </span>
                <span className="pf-legend-sep">|</span>
                {Object.entries(MODE_COLORS).map(([label, color]) => (
                  <span key={label} className="pf-legend-chip">
                    <span className="pf-swatch" style={{ background: color }} />
                    {label}
                  </span>
                ))}
              </div>
            </div>

            <svg
              className="pf-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${CMP_SOC_HEIGHT}`}
              onPointerMove={handleCmpPointerMove}
              onPointerLeave={() => setCompareHoverIndex(null)}
              role="img"
              aria-label="Battery state of charge overlay and dual deploy mode ribbons"
            >
              {[0, 25, 50, 75, 100].map((pct) => {
                const y = yForCmpSoc(pct);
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
                      {pct}%
                    </text>
                  </g>
                );
              })}

              {cDistTicks.map((d) => {
                const x = cXForDist(d);
                return (
                  <g key={d}>
                    <line
                      x1={x}
                      y1={CMP_SOC_PAD_TOP}
                      x2={x}
                      y2={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H}
                      stroke="rgba(255,255,255,0.04)"
                    />
                    <text
                      x={x}
                      y={CMP_SOC_HEIGHT - 6}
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

              {socA && (
                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2.3"
                  strokeLinejoin="round"
                  points={socA}
                />
              )}
              {socB && (
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2.3"
                  strokeLinejoin="round"
                  opacity="0.92"
                  points={socB}
                />
              )}

              {/* Dual Deploy Mode Ribbons (Row A + Row B) */}
              <text
                x={PAD_LEFT - 8}
                y={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H + 12}
                textAnchor="end"
                fill={COLOR_A}
                fontSize="9"
                fontWeight="700"
                fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
              >
                L{lapA.lap_num}
              </text>
              {modeRibbonA.map((seg, idx) => (
                <rect
                  key={`ma-${idx}`}
                  x={seg.x}
                  y={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H + 5}
                  width={seg.w}
                  height={7}
                  fill={MODE_COLORS[seg.mode] ?? MODE_COLORS.None}
                  opacity={seg.mode === 'None' ? 0.42 : 0.9}
                />
              ))}

              <text
                x={PAD_LEFT - 8}
                y={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H + 23}
                textAnchor="end"
                fill={COLOR_B}
                fontSize="9"
                fontWeight="700"
                fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
              >
                L{lapB.lap_num}
              </text>
              {modeRibbonB.map((seg, idx) => (
                <rect
                  key={`mb-${idx}`}
                  x={seg.x}
                  y={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H + 16}
                  width={seg.w}
                  height={7}
                  fill={MODE_COLORS[seg.mode] ?? MODE_COLORS.None}
                  opacity={seg.mode === 'None' ? 0.42 : 0.9}
                />
              ))}

              {actPt && cActiveX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={cActiveX}
                    y1={CMP_SOC_PAD_TOP}
                    x2={cActiveX}
                    y2={CMP_SOC_PAD_TOP + CMP_SOC_PLOT_H + 24}
                    stroke="rgba(255, 255, 255, 0.78)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  {actPt.ers_soc_a !== null && actPt.ers_soc_a !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForCmpSoc(actPt.ers_soc_a)}
                      r="4.2"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                  {actPt.ers_soc_b !== null && actPt.ers_soc_b !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForCmpSoc(actPt.ers_soc_b)}
                      r="4.2"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                </g>
              )}
            </svg>
          </div>

          {/* 3. ERS Deployed Overlay (kJ) */}
          <div className="pf-chart-box">
            <div className="pf-chart-header">
              <h3>ERS Deployed Overlay (kJ)</h3>
              <div className="pf-mode-legend">
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_A }} />
                  L{lapA.lap_num} ({formatKj(ersSum?.ers_deployed_a_kj)})
                </span>
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_B }} />
                  L{lapB.lap_num} ({formatKj(ersSum?.ers_deployed_b_kj)})
                </span>
              </div>
            </div>

            <svg
              className="pf-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${ENERGY_HEIGHT}`}
              onPointerMove={handleCmpPointerMove}
              onPointerLeave={() => setCompareHoverIndex(null)}
              role="img"
              aria-label="ERS deployed overlay comparison"
            >
              {depTicks.map((kj) => {
                const y = yForDep(kj);
                return (
                  <g key={kj}>
                    <line
                      x1={PAD_LEFT}
                      y1={y}
                      x2={CHART_WIDTH - PAD_RIGHT}
                      y2={y}
                      stroke={kj === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                      strokeDasharray={kj === 0 ? undefined : '4 4'}
                    />
                    <text
                      x={PAD_LEFT - 8}
                      y={y + 3.5}
                      textAnchor="end"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {kj === 0 ? '0' : `${(kj / 1000).toFixed(0)}k`}
                    </text>
                  </g>
                );
              })}

              {cDistTicks.map((d) => {
                const x = cXForDist(d);
                return (
                  <g key={d}>
                    <line
                      x1={x}
                      y1={ENERGY_PAD_TOP}
                      x2={x}
                      y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                      stroke="rgba(255,255,255,0.04)"
                    />
                    <text
                      x={x}
                      y={ENERGY_HEIGHT - 8}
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

              {depA && (
                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2.25"
                  strokeLinejoin="round"
                  points={depA}
                />
              )}
              {depB && (
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2.25"
                  strokeLinejoin="round"
                  opacity="0.92"
                  points={depB}
                />
              )}

              {actPt && cActiveX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={cActiveX}
                    y1={ENERGY_PAD_TOP}
                    x2={cActiveX}
                    y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                    stroke="rgba(255, 255, 255, 0.78)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  {actPt.ers_deployed_a !== null && actPt.ers_deployed_a !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForDep(actPt.ers_deployed_a)}
                      r="4.2"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                  {actPt.ers_deployed_b !== null && actPt.ers_deployed_b !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForDep(actPt.ers_deployed_b)}
                      r="4.2"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                </g>
              )}
            </svg>
          </div>

          {/* 4. ERS Harvested Overlay (kJ) */}
          <div className="pf-chart-box">
            <div className="pf-chart-header">
              <h3>ERS Harvested — MGU-K Overlay (kJ)</h3>
              <div className="pf-mode-legend">
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_A }} />
                  L{lapA.lap_num} ({formatKj(ersSum?.ers_harvested_a_kj)})
                </span>
                <span className="pf-legend-chip">
                  <span className="pf-swatch" style={{ background: COLOR_B }} />
                  L{lapB.lap_num} ({formatKj(ersSum?.ers_harvested_b_kj)})
                </span>
              </div>
            </div>

            <svg
              className="pf-svg-chart"
              viewBox={`0 0 ${CHART_WIDTH} ${ENERGY_HEIGHT}`}
              onPointerMove={handleCmpPointerMove}
              onPointerLeave={() => setCompareHoverIndex(null)}
              role="img"
              aria-label="ERS MGU-K harvested overlay comparison"
            >
              {harvTicks.map((kj) => {
                const y = yForHarv(kj);
                return (
                  <g key={kj}>
                    <line
                      x1={PAD_LEFT}
                      y1={y}
                      x2={CHART_WIDTH - PAD_RIGHT}
                      y2={y}
                      stroke={kj === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                      strokeDasharray={kj === 0 ? undefined : '4 4'}
                    />
                    <text
                      x={PAD_LEFT - 8}
                      y={y + 3.5}
                      textAnchor="end"
                      fill="#9ca3af"
                      fontSize="10"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      {kj === 0 ? '0' : `${(kj / 1000).toFixed(0)}k`}
                    </text>
                  </g>
                );
              })}

              {cDistTicks.map((d) => {
                const x = cXForDist(d);
                return (
                  <g key={d}>
                    <line
                      x1={x}
                      y1={ENERGY_PAD_TOP}
                      x2={x}
                      y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                      stroke="rgba(255,255,255,0.04)"
                    />
                    <text
                      x={x}
                      y={ENERGY_HEIGHT - 8}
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

              {harvA && (
                <polyline
                  fill="none"
                  stroke={COLOR_A}
                  strokeWidth="2.25"
                  strokeLinejoin="round"
                  points={harvA}
                />
              )}
              {harvB && (
                <polyline
                  fill="none"
                  stroke={COLOR_B}
                  strokeWidth="2.25"
                  strokeLinejoin="round"
                  opacity="0.92"
                  points={harvB}
                />
              )}

              {actPt && cActiveX !== null && (
                <g pointerEvents="none">
                  <line
                    x1={cActiveX}
                    y1={ENERGY_PAD_TOP}
                    x2={cActiveX}
                    y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                    stroke="rgba(255, 255, 255, 0.78)"
                    strokeWidth="1.25"
                    strokeDasharray="3 3"
                  />
                  {actPt.ers_harvested_a !== null && actPt.ers_harvested_a !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForHarv(actPt.ers_harvested_a)}
                      r="4.2"
                      fill={COLOR_A}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                  {actPt.ers_harvested_b !== null && actPt.ers_harvested_b !== undefined && (
                    <circle
                      cx={cActiveX}
                      cy={yForHarv(actPt.ers_harvested_b)}
                      r="4.2"
                      fill={COLOR_B}
                      stroke="#0a0a0f"
                      strokeWidth="1.8"
                    />
                  )}
                </g>
              )}
            </svg>
          </div>
        </div>
      </>
    );
  };

  return (
    <div className="pf-stack">
      {/* 1. Session KPI Summary Strip */}
      <section className="pf-kpi-grid" aria-label="ERS and fuel summary">
        <div className="pf-kpi-card">
          <span className="pf-kpi-label">Avg Fuel Burn</span>
          <strong className="pf-kpi-val">
            {summary.avg_fuel_burn_kg_per_lap !== null
              ? `${summary.avg_fuel_burn_kg_per_lap.toFixed(2)}`
              : '—'}
            {summary.avg_fuel_burn_kg_per_lap !== null && <small> kg / lap</small>}
          </strong>
          <span className="pf-kpi-sub">
            {summary.starting_fuel_kg !== null && summary.ending_fuel_kg !== null
              ? `${summary.starting_fuel_kg.toFixed(2)} → ${summary.ending_fuel_kg.toFixed(2)} kg`
              : 'Completed flying laps'}
          </span>
        </div>

        <div className="pf-kpi-card">
          <span className="pf-kpi-label">Fuel Remaining</span>
          <strong className="pf-kpi-val">
            {summary.ending_fuel_kg !== null ? `${summary.ending_fuel_kg.toFixed(2)}` : '—'}
            {summary.ending_fuel_kg !== null && <small> kg</small>}
          </strong>
          <span className="pf-kpi-sub">
            {summary.ending_fuel_laps_remaining !== null
              ? `~${summary.ending_fuel_laps_remaining.toFixed(1)} laps remaining`
              : 'End of session'}
          </span>
        </div>

        <div className="pf-kpi-card">
          <span className="pf-kpi-label">Avg ERS Deployed</span>
          <strong className="pf-kpi-val deploy">
            {summary.avg_ers_deployed_kj !== null
              ? `${Math.round(summary.avg_ers_deployed_kj).toLocaleString()}`
              : '—'}
            {summary.avg_ers_deployed_kj !== null && <small> kJ / lap</small>}
          </strong>
          <span className="pf-kpi-sub">
            {summary.avg_ers_deployed_kj !== null
              ? `${(summary.avg_ers_deployed_kj / 1000).toFixed(2)} MJ per lap`
              : '—'}
          </span>
        </div>

        <div className="pf-kpi-card">
          <span className="pf-kpi-label">Avg ERS Harvested</span>
          <strong className="pf-kpi-val harvest">
            {summary.avg_ers_harvested_kj !== null
              ? `${Math.round(summary.avg_ers_harvested_kj).toLocaleString()}`
              : '—'}
            {summary.avg_ers_harvested_kj !== null && <small> kJ / lap</small>}
          </strong>
          <span className="pf-kpi-sub">
            Net energy: <strong>{formatKj(summary.avg_ers_net_kj, true)}</strong> / lap
          </span>
        </div>
      </section>

      {/* 2. Lap Selector + Compare Controls + ERS Distance Charts */}
      <section className="pf-panel-card">
        <div className="pf-panel-top">
          <div className="pf-lap-selector-row">
            <div className="pf-lap-pills" role="group" aria-label="Select lap for ERS trace">
              {lapSummaries.map((l) => {
                const isA = l.lap_id === activeLapId;
                const isB = l.lap_id === compareLapId;
                return (
                  <button
                    key={l.lap_id}
                    type="button"
                    className={`pf-lap-pill ${isA ? 'active' : ''} ${isB ? 'compare-b' : ''}`}
                    onClick={() => handleChooseLap(l.lap_id)}
                  >
                    <span className="pf-pill-lap">L{l.lap_num}</span>
                    {l.lap_time_ms && l.lap_time_ms > 10000 && (
                      <span
                        className={`pf-pill-time ${l.lap_id === fastestLapId ? 'fastest' : ''}`}
                      >
                        {formatLapTime(l.lap_time_ms)}
                      </span>
                    )}
                    {l.ers_end_pct !== null && (
                      <span className="pf-pill-soc">{l.ers_end_pct.toFixed(0)}%</span>
                    )}
                  </button>
                );
              })}
            </div>

            <div className="pf-right-controls">
              {!isComparing && hasOutLapSegment && (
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

              {lapSummaries.length >= 2 && activeLapId !== null && (
                <div className="compare-controls">
                  <label className="compare-select-label">
                    <span>Compare:</span>
                    <select
                      className="compare-lap-select"
                      aria-label="Compare ERS with another lap"
                      value={compareLapId ?? ''}
                      onChange={(e) => {
                        const raw = e.target.value;
                        setCompareLapId(raw ? Number.parseInt(raw, 10) : null);
                      }}
                    >
                      <option value="">Single Lap</option>
                      {lapSummaries
                        .filter((l) => l.lap_id !== activeLapId && l.sample_count >= 2)
                        .map((l) => (
                          <option key={l.lap_id} value={l.lap_id}>
                            L{l.lap_num} · {formatLapTime(l.lap_time_ms)}
                            {l.lap_id === fastestLapId ? ' ★' : ''}
                          </option>
                        ))}
                    </select>
                  </label>

                  {compareLapId !== null ? (
                    <button
                      type="button"
                      className="btn-secondary-action"
                      onClick={() => {
                        const prevA = activeLapId;
                        setActiveLapId(compareLapId);
                        setCompareLapId(prevA);
                      }}
                    >
                      Swap A ↔ B
                    </button>
                  ) : fastestOther ? (
                    <button
                      type="button"
                      className="btn-compare-quick"
                      onClick={() => setCompareLapId(fastestOther.lap_id)}
                    >
                      vs. Best (L{fastestOther.lap_num})
                    </button>
                  ) : null}
                </div>
              )}
            </div>
          </div>

          {!isComparing && readoutPoint && (
            <div className="pf-readout-strip">
              <span>
                Lap #{activeLapSummary?.lap_num ?? '—'}:{' '}
                <strong>{formatLapTime(activeLapSummary?.lap_time_ms)}</strong>
              </span>
              <span>
                Dist: <strong>{Math.round(readoutPoint.distance_m)}m</strong>
              </span>
              <span className="soc">
                Battery:{' '}
                <strong>
                  {readoutPoint.ers_store_pct !== null
                    ? `${readoutPoint.ers_store_pct.toFixed(1)}%`
                    : '—'}
                </strong>
              </span>
              <span className="deploy">
                Deployed: <strong>{formatKj(readoutPoint.ers_deployed_kj)}</strong>
              </span>
              <span className="harvest">
                Harvested: <strong>{formatKj(readoutPoint.ers_harvested_mguk_kj)}</strong>
              </span>
              <span>
                Mode: <strong>{readoutPoint.ers_deploy_mode_label ?? '—'}</strong>
              </span>
              <span>
                Fuel:{' '}
                <strong>
                  {readoutPoint.fuel_remaining_kg !== null
                    ? `${readoutPoint.fuel_remaining_kg.toFixed(2)} kg`
                    : '—'}
                </strong>
              </span>
            </div>
          )}
        </div>

        {isComparing ? (
          renderCompareCharts()
        ) : loadingLap ? (
          <div className="pf-chart-loading">Loading lap energy samples...</div>
        ) : displayPoints.length < 2 ? (
          <div className="pf-chart-loading">
            Not enough samples logged on this lap to plot traces.
          </div>
        ) : (
          <div className="pf-charts-grid">
            {/* Single-Lap Battery SOC (%) + Deploy Mode Ribbon */}
            <div className="pf-chart-box">
              <div className="pf-chart-header">
                <h3>
                  Battery Level (%) — Lap #{activeLapSummary?.lap_num ?? '—'}
                  {activeLapSummary?.lap_time_ms
                    ? ` (${formatLapTime(activeLapSummary.lap_time_ms)})`
                    : ''}
                </h3>
                <div className="pf-mode-legend">
                  {Object.entries(MODE_COLORS).map(([label, color]) => (
                    <span key={label} className="pf-legend-chip">
                      <span className="pf-swatch" style={{ background: color }} />
                      {label}
                    </span>
                  ))}
                </div>
              </div>

              <svg
                className="pf-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${SOC_HEIGHT}`}
                onPointerMove={handleSinglePointerMove}
                onPointerLeave={() => setHoverIndex(null)}
                role="img"
                aria-label="Battery state of charge and ERS deploy mode over lap distance"
              >
                {[0, 25, 50, 75, 100].map((pct) => {
                  const y = yForSoc(pct);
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
                        {pct}%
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
                        y1={SOC_PAD_TOP}
                        x2={x}
                        y2={SOC_PAD_TOP + SOC_PLOT_H}
                        stroke={
                          d === 0 && includeOutLap
                            ? 'rgba(255,255,255,0.28)'
                            : 'rgba(255,255,255,0.04)'
                        }
                        strokeDasharray={d === 0 && includeOutLap ? '3 3' : undefined}
                      />
                      <text
                        x={x}
                        y={SOC_HEIGHT - 6}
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

                {socAreaD && <path d={socAreaD} fill="rgba(0, 176, 255, 0.14)" />}
                {socPoints && (
                  <polyline
                    fill="none"
                    stroke={COLOR_A}
                    strokeWidth="2.4"
                    strokeLinejoin="round"
                    points={socPoints}
                  />
                )}

                <g aria-label="ERS deploy mode timeline">
                  {modeSegments.map((seg, idx) => (
                    <rect
                      key={idx}
                      x={seg.x}
                      y={SOC_PAD_TOP + SOC_PLOT_H + 5}
                      width={seg.w}
                      height={7}
                      fill={MODE_COLORS[seg.mode] ?? MODE_COLORS.None}
                      opacity={seg.mode === 'None' ? 0.45 : 0.9}
                    />
                  ))}
                </g>

                {activePoint && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={SOC_PAD_TOP}
                      x2={activeX}
                      y2={SOC_PAD_TOP + SOC_PLOT_H + 12}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    {activePoint.ers_store_pct !== null && (
                      <circle
                        cx={activeX}
                        cy={yForSoc(activePoint.ers_store_pct)}
                        r="4.5"
                        fill={COLOR_A}
                        stroke="#0a0a0f"
                        strokeWidth="2"
                      />
                    )}
                  </g>
                )}
              </svg>
            </div>

            {/* Single-Lap ERS Deployed vs Harvested (kJ) */}
            <div className="pf-chart-box">
              <div className="pf-chart-header">
                <h3>ERS Deployed vs. Harvested (kJ)</h3>
                <div className="pf-mode-legend">
                  <span className="pf-legend-chip">
                    <span className="pf-swatch" style={{ background: '#f59e0b' }} />
                    Deployed
                  </span>
                  <span className="pf-legend-chip">
                    <span className="pf-swatch" style={{ background: '#00ff87' }} />
                    Harvested (MGU-K)
                  </span>
                </div>
              </div>

              <svg
                className="pf-svg-chart"
                viewBox={`0 0 ${CHART_WIDTH} ${ENERGY_HEIGHT}`}
                onPointerMove={handleSinglePointerMove}
                onPointerLeave={() => setHoverIndex(null)}
                role="img"
                aria-label="Cumulative ERS deployed and MGU-K harvested energy over lap distance"
              >
                {energyTicks.map((kj) => {
                  const y = yForEnergy(kj);
                  return (
                    <g key={kj}>
                      <line
                        x1={PAD_LEFT}
                        y1={y}
                        x2={CHART_WIDTH - PAD_RIGHT}
                        y2={y}
                        stroke={kj === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                        strokeDasharray={kj === 0 ? undefined : '4 4'}
                      />
                      <text
                        x={PAD_LEFT - 8}
                        y={y + 3.5}
                        textAnchor="end"
                        fill="#9ca3af"
                        fontSize="10"
                        fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                      >
                        {kj === 0 ? '0' : `${(kj / 1000).toFixed(0)}k`}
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
                        y1={ENERGY_PAD_TOP}
                        x2={x}
                        y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                        stroke={
                          d === 0 && includeOutLap
                            ? 'rgba(255,255,255,0.28)'
                            : 'rgba(255,255,255,0.04)'
                        }
                        strokeDasharray={d === 0 && includeOutLap ? '3 3' : undefined}
                      />
                      <text
                        x={x}
                        y={ENERGY_HEIGHT - 8}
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

                {depPoints && (
                  <polyline
                    fill="none"
                    stroke="#f59e0b"
                    strokeWidth="2.3"
                    strokeLinejoin="round"
                    points={depPoints}
                  />
                )}
                {harvPoints && (
                  <polyline
                    fill="none"
                    stroke="#00ff87"
                    strokeWidth="2.3"
                    strokeLinejoin="round"
                    points={harvPoints}
                  />
                )}

                {activePoint && activeX !== null && (
                  <g pointerEvents="none">
                    <line
                      x1={activeX}
                      y1={ENERGY_PAD_TOP}
                      x2={activeX}
                      y2={ENERGY_PAD_TOP + ENERGY_PLOT_H}
                      stroke="rgba(255, 255, 255, 0.78)"
                      strokeWidth="1.25"
                      strokeDasharray="3 3"
                    />
                    {activePoint.ers_deployed_kj !== null && (
                      <circle
                        cx={activeX}
                        cy={yForEnergy(activePoint.ers_deployed_kj)}
                        r="4.25"
                        fill="#f59e0b"
                        stroke="#0a0a0f"
                        strokeWidth="1.8"
                      />
                    )}
                    {activePoint.ers_harvested_mguk_kj !== null && (
                      <circle
                        cx={activeX}
                        cy={yForEnergy(activePoint.ers_harvested_mguk_kj)}
                        r="4.25"
                        fill="#00ff87"
                        stroke="#0a0a0f"
                        strokeWidth="1.8"
                      />
                    )}
                  </g>
                )}
              </svg>
            </div>
          </div>
        )}
      </section>

      {/* 3. Session Fuel Load & Burn Chart + Lap-by-Lap Breakdown Table */}
      <section className="pf-panel-card">
        <div className="pf-chart-header">
          <h3>Fuel Load &amp; Burn by Lap</h3>
          <div className="pf-mode-legend">
            <span className="pf-legend-chip">
              <span className="pf-swatch" style={{ background: COLOR_A }} />
              Fuel Load (kg)
            </span>
            <span className="pf-legend-chip">
              <span className="pf-swatch" style={{ background: 'rgba(245, 158, 11, 0.7)' }} />
              Burn / Lap (kg)
            </span>
          </div>
        </div>

        {fuelLaps.length > 0 && (
          <svg
            className="pf-svg-chart pf-fuel-svg"
            viewBox={`0 0 ${FUEL_CHART_WIDTH} ${FUEL_HEIGHT}`}
            role="img"
            aria-label="Fuel remaining and fuel burned per lap across session"
          >
            <text
              x={FUEL_PAD_LEFT}
              y={13}
              fill={COLOR_A}
              fontSize="9.5"
              fontWeight="700"
              letterSpacing="0.06em"
            >
              FUEL LOAD (KG)
            </text>
            <text
              x={FUEL_CHART_WIDTH - FUEL_PAD_RIGHT}
              y={13}
              textAnchor="end"
              fill="#f59e0b"
              fontSize="9.5"
              fontWeight="700"
              letterSpacing="0.06em"
            >
              BURN / LAP (KG)
            </text>

            {[0, 0.5, 1].map((frac) => {
              const fuelTickVal = fuelAxisMax * frac;
              const burnTickVal = burnAxisMax * frac;
              const y = FUEL_PAD_TOP + (1 - frac) * FUEL_PLOT_H;
              return (
                <g key={frac}>
                  <line
                    x1={FUEL_PAD_LEFT}
                    y1={y}
                    x2={FUEL_CHART_WIDTH - FUEL_PAD_RIGHT}
                    y2={y}
                    stroke={frac === 0 ? 'rgba(255,255,255,0.14)' : 'rgba(255,255,255,0.06)'}
                    strokeDasharray={frac === 0 ? undefined : '4 4'}
                  />
                  <text
                    x={FUEL_PAD_LEFT - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="#9ca3af"
                    fontSize="10"
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                  >
                    {fuelTickVal.toFixed(1)}
                  </text>
                  <text
                    x={FUEL_CHART_WIDTH - FUEL_PAD_RIGHT + 8}
                    y={y + 3.5}
                    textAnchor="start"
                    fill="#f59e0b"
                    fontSize="10"
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                  >
                    {burnTickVal.toFixed(1)}
                  </text>
                </g>
              );
            })}

            {fuelLaps.map((l, idx) => {
              const cx = xForFuelIdx(idx);
              const burn = l.fuel_used_kg ?? 0;
              const yTop = yForBurnKg(burn);
              const barH = Math.max(0, FUEL_PAD_TOP + FUEL_PLOT_H - yTop);
              const isSelected = l.lap_id === activeLapId || l.lap_id === compareLapId;
              return (
                <g
                  key={l.lap_id}
                  className="pf-fuel-lap-group"
                  onClick={() => handleChooseLap(l.lap_id)}
                >
                  <rect
                    x={cx - fuelBarW / 2}
                    y={yTop}
                    width={fuelBarW}
                    height={barH}
                    rx="4"
                    fill={isSelected ? 'rgba(245, 158, 11, 0.55)' : 'rgba(245, 158, 11, 0.28)'}
                    stroke={isSelected ? '#f59e0b' : 'rgba(245, 158, 11, 0.5)'}
                    strokeWidth="1"
                  />
                  {burn > 0 && (
                    <text
                      x={cx}
                      y={Math.max(FUEL_PAD_TOP + 10, yTop - 4)}
                      textAnchor="middle"
                      fill="#fbbf24"
                      fontSize="9.5"
                      fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                    >
                      -{burn.toFixed(2)}
                    </text>
                  )}
                  <text
                    x={cx}
                    y={FUEL_HEIGHT - 9}
                    textAnchor="middle"
                    fill={isSelected ? '#f3f4f6' : '#9ca3af'}
                    fontWeight={isSelected ? '700' : '500'}
                    fontSize="10.5"
                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                  >
                    L{l.lap_num}
                  </text>
                </g>
              );
            })}

            {fuelLaps.length >= 2 && (
              <polyline
                fill="none"
                stroke={COLOR_A}
                strokeWidth="2.4"
                strokeLinejoin="round"
                points={fuelLinePoints}
              />
            )}

            {fuelLaps.map((l, idx) => {
              const cx = xForFuelIdx(idx);
              const cy = yForFuelKg(l.fuel_end_kg as number);
              const isSelected = l.lap_id === activeLapId || l.lap_id === compareLapId;
              return (
                <circle
                  key={`pt-${l.lap_id}`}
                  cx={cx}
                  cy={cy}
                  r={isSelected ? 5 : 3.75}
                  fill={l.lap_id === compareLapId ? COLOR_B : COLOR_A}
                  stroke={isSelected ? '#ffffff' : '#0a0a0f'}
                  strokeWidth="1.75"
                  style={{ cursor: 'pointer' }}
                  onClick={() => handleChooseLap(l.lap_id)}
                />
              );
            })}
          </svg>
        )}

        {/* Lap-by-Lap ERS & Fuel Breakdown Table (with Lap Times) */}
        <div className="table-wrapper pf-table-wrap">
          <table className="f1-table">
            <thead>
              <tr>
                <th>LAP</th>
                <th>LAP TIME</th>
                <th>BATTERY (START → END)</th>
                <th>DEPLOYED</th>
                <th>HARVESTED</th>
                <th>NET ERS</th>
                <th>FUEL (START → END)</th>
                <th>BURN</th>
                <th>MIX</th>
                <th>STATUS</th>
              </tr>
            </thead>
            <tbody>
              {lapSummaries.map((row) => {
                const isA = row.lap_id === activeLapId;
                const isB = row.lap_id === compareLapId;
                const netPos = (row.ers_net_kj ?? 0) >= 0;
                const isFastest = row.lap_id === fastestLapId;
                return (
                  <tr
                    key={row.lap_id}
                    className={`table-row-clickable ${isA ? 'row-selected' : ''} ${isB ? 'pf-row-b' : ''}`}
                    onClick={() => handleChooseLap(row.lap_id)}
                  >
                    <td className="cell-lap-num">
                      L{row.lap_num}
                      {isComparing && isA && <span className="pf-ab-tag a">A</span>}
                      {isComparing && isB && <span className="pf-ab-tag b">B</span>}
                    </td>
                    <td className="cell-time">
                      <span className={`time-badge ${isFastest ? 'purple' : ''}`}>
                        {formatLapTime(row.lap_time_ms)}
                      </span>
                    </td>
                    <td className="pf-mono">
                      {row.ers_start_pct !== null && row.ers_end_pct !== null ? (
                        <>
                          {row.ers_start_pct.toFixed(0)}% →{' '}
                          <strong>{row.ers_end_pct.toFixed(0)}%</strong>
                          {row.ers_delta_pct !== null && (
                            <span
                              className={`pf-delta-pill ${row.ers_delta_pct >= 0 ? 'pos' : 'neg'}`}
                            >
                              {row.ers_delta_pct >= 0 ? '+' : ''}
                              {row.ers_delta_pct.toFixed(1)}%
                            </span>
                          )}
                        </>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="pf-mono deploy">{formatKj(row.ers_deployed_kj)}</td>
                    <td className="pf-mono harvest">{formatKj(row.ers_harvested_kj)}</td>
                    <td className={`pf-mono ${netPos ? 'harvest' : 'neg'}`}>
                      {formatKj(row.ers_net_kj, true)}
                    </td>
                    <td className="pf-mono">
                      {row.fuel_start_kg !== null && row.fuel_end_kg !== null
                        ? `${row.fuel_start_kg.toFixed(2)} → ${row.fuel_end_kg.toFixed(2)} kg`
                        : '—'}
                    </td>
                    <td className="pf-mono deploy">
                      {row.fuel_used_kg !== null ? `-${row.fuel_used_kg.toFixed(2)} kg` : '—'}
                    </td>
                    <td>{row.dominant_fuel_mix ?? '—'}</td>
                    <td>
                      {row.lap_status === 'active' ? (
                        <span className="badge-active">ACTIVE</span>
                      ) : row.is_valid ? (
                        <span className="badge-valid">VALID</span>
                      ) : (
                        <span className="badge-invalid">INVALID</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
