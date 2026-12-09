import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { formatLapTime, getTyreBadgeClass } from '../../../types';
import type { CornerFloatMap, LiveSnapshot } from '../../../hooks/useLiveTelemetry';
import {
  usePitWallStints,
  type PitWallPayload,
  type PitWallStint,
  type PitWallStintLap,
} from '../../../hooks/usePitWallStints';
import { SAMPLE_PREVIEW_PITWALL } from '../samplePreviewData';
import './LapTimeVsWearWidget.css';

interface LapTimeVsWearWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

interface PlottedLapPoint {
  key: string;
  stintNumber: number;
  compound: string;
  actualCompound: string | null;
  compoundClass: string;
  color: string;
  lapNum: number;
  lapTimeMs: number;
  wearPct: number;
  wearDeltaPct: number | null;
  isValid: boolean;
  isPitIn: boolean;
  isPitOut: boolean;
  isSlowOutlier: boolean;
  isBest: boolean;
  fuelKg: number | null;
  raw: PitWallStintLap;
}

interface StintSeries {
  stintNumber: number;
  compound: string;
  actualCompound: string | null;
  compoundClass: string;
  color: string;
  dashArray?: string;
  isCurrent: boolean;
  points: PlottedLapPoint[];
  trend: TrendFit | null;
}

interface TrendFit {
  slopeMsPerPct: number;
  interceptMs: number;
  slopeSecPer10Pct: number;
  minWear: number;
  maxWear: number;
}

const COMPOUND_COLORS: Record<string, string> = {
  soft: '#ff3b30',
  medium: '#facc15',
  hard: '#e5e7eb',
  inter: '#22c55e',
  wet: '#38bdf8',
};

const REPEAT_DASHES: (string | undefined)[] = [undefined, '6 3', '2 3', '8 3 2 3'];

const OUTLIER_RATIO = 1.12;

function getCompoundColor(compoundClass: string): string {
  return COMPOUND_COLORS[compoundClass] ?? '#ff3b30';
}

function getShortCompound(compound: string): string {
  const cls = getTyreBadgeClass(compound);
  if (cls === 'soft') return 'S';
  if (cls === 'medium') return 'M';
  if (cls === 'hard') return 'H';
  if (cls === 'inter') return 'I';
  if (cls === 'wet') return 'W';
  return compound.slice(0, 1).toUpperCase();
}

function resolveWearValue(
  wear: CornerFloatMap | null | undefined,
  fallbackMax: number,
  metric: 'max' | 'avg',
): number {
  if (metric === 'avg' && wear) {
    const avg = (wear.fl + wear.fr + wear.rl + wear.rr) / 4;
    if (Number.isFinite(avg) && avg >= 0) {
      return Number(avg.toFixed(1));
    }
  }
  return Number(Math.max(0, fallbackMax).toFixed(1));
}

function formatAxisLapMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return '—';
  const totalSec = ms / 1000;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  const secStr = secs.toFixed(1).padStart(4, '0');
  return mins > 0 ? `${mins}:${secStr}` : `${secs.toFixed(1)}s`;
}

function formatDeltaMs(deltaMs: number): string {
  if (Math.abs(deltaMs) < 1) return '0.000s';
  const sign = deltaMs > 0 ? '+' : '-';
  return `${sign}${(Math.abs(deltaMs) / 1000).toFixed(3)}s`;
}

function formatSlopePer10(slopeSecPer10: number): string {
  const sign = slopeSecPer10 > 0 ? '+' : '';
  return `${sign}${slopeSecPer10.toFixed(2)}s / 10%`;
}

function computeLinearTrend(points: PlottedLapPoint[]): TrendFit | null {
  // Fit trend across clean non-pit laps when at least 3 distinct wear values exist
  const clean = points.filter((p) => !p.isPitIn && !p.isPitOut && !p.isSlowOutlier);
  const pool = clean.length >= 3 ? clean : points;
  if (pool.length < 3) return null;

  let minWear = Infinity;
  let maxWear = -Infinity;
  let sumX = 0;
  let sumY = 0;
  for (const p of pool) {
    if (p.wearPct < minWear) minWear = p.wearPct;
    if (p.wearPct > maxWear) maxWear = p.wearPct;
    sumX += p.wearPct;
    sumY += p.lapTimeMs;
  }
  if (maxWear - minWear < 0.8) return null;

  const n = pool.length;
  const meanX = sumX / n;
  const meanY = sumY / n;
  let ssXX = 0;
  let ssXY = 0;
  for (const p of pool) {
    const dx = p.wearPct - meanX;
    ssXX += dx * dx;
    ssXY += dx * (p.lapTimeMs - meanY);
  }
  if (ssXX < 1e-6) return null;

  const slopeMsPerPct = ssXY / ssXX;
  const interceptMs = meanY - slopeMsPerPct * meanX;
  return {
    slopeMsPerPct,
    interceptMs,
    slopeSecPer10Pct: (slopeMsPerPct * 10) / 1000,
    minWear,
    maxWear,
  };
}

function buildWearTicks(minWear: number, maxWear: number, maxTickCount: number): number[] {
  const span = Math.max(1, maxWear - minWear);
  const candidates = [2, 5, 10, 15, 20, 25];
  let step = candidates[candidates.length - 1];
  for (const c of candidates) {
    if (span / c <= maxTickCount - 1) {
      step = c;
      break;
    }
  }
  const ticks: number[] = [];
  const first = Math.ceil(minWear / step) * step;
  for (let v = first; v <= maxWear + 0.001; v += step) {
    ticks.push(Math.round(v));
  }
  if (ticks.length === 0 || ticks[0] > minWear) {
    ticks.unshift(Math.round(minWear));
  }
  if (ticks[ticks.length - 1] < maxWear) {
    ticks.push(Math.round(maxWear));
  }
  return ticks;
}

export function LapTimeVsWearWidget({ live, config }: LapTimeVsWearWidgetProps) {
  const clipId = useId();
  const isPreview = live?.session?.session_uid === 'preview-session';

  const configScope: 'all' | 'current' = config.scope === 'current' ? 'current' : 'all';
  const configCleanOnly: boolean = config.cleanOnly !== false;
  const wearMetric: 'max' | 'avg' = config.wearMetric === 'avg' ? 'avg' : 'max';
  const showTrend: boolean = config.showTrend !== false;

  const [cleanOverride, setCleanOverride] = useState<boolean | null>(null);
  const [selectedStintNum, setSelectedStintNum] = useState<number | null>(null);
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);

  // Sync local quick-toggle overrides when widget settings dialog updates config
  useEffect(() => {
    setCleanOverride(null);
  }, [configCleanOnly]);

  useEffect(() => {
    setSelectedStintNum(null);
  }, [configScope]);

  const cleanOnly = cleanOverride ?? configCleanOnly;

  const { pitwall: fetchedPitwall, loading } = usePitWallStints(live, {
    enabled: !isPreview,
    pollMs: 2500,
  });

  const pitwall: PitWallPayload | null = isPreview ? SAMPLE_PREVIEW_PITWALL : fetchedPitwall;

  // Measure chart area so SVG circles and monospace axis labels never stretch
  const chartWrapRef = useRef<HTMLDivElement | null>(null);
  const [boxSize, setBoxSize] = useState<{ width: number; height: number }>({
    width: 560,
    height: 168,
  });

  useEffect(() => {
    const el = chartWrapRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.max(220, Math.round(rect.width));
      const h = Math.max(88, Math.round(rect.height));
      setBoxSize((prev) =>
        Math.abs(prev.width - w) >= 2 || Math.abs(prev.height - h) >= 2
          ? { width: w, height: h }
          : prev,
      );
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const stints: PitWallStint[] = useMemo(() => pitwall?.stints ?? [], [pitwall?.stints]);

  const currentStint = useMemo(
    () => stints.find((s) => s.is_current) ?? stints[stints.length - 1] ?? null,
    [stints],
  );

  // Determine effective stint filter
  const activeScopeStintNum: number | null = useMemo(() => {
    if (selectedStintNum !== null && stints.some((s) => s.stint_number === selectedStintNum)) {
      return selectedStintNum;
    }
    if (configScope === 'current' && currentStint) {
      return currentStint.stint_number;
    }
    return null;
  }, [selectedStintNum, stints, configScope, currentStint]);

  // Assign distinct dash patterns when multiple stints share the same tyre compound
  const compoundDashByStint = useMemo(() => {
    const seenCounts: Record<string, number> = {};
    const map = new Map<number, string | undefined>();
    for (const st of stints) {
      const cls = getTyreBadgeClass(st.visual_compound);
      const count = seenCounts[cls] ?? 0;
      seenCounts[cls] = count + 1;
      map.set(st.stint_number, REPEAT_DASHES[count % REPEAT_DASHES.length]);
    }
    return map;
  }, [stints]);

  const isStreamingLive = live?.source === 'ps5' || live?.source === 'replay';

  const liveWearPct = useMemo<number | null>(() => {
    if (!isStreamingLive || !live?.tyres?.wear) return null;
    const w = live.tyres.wear;
    const peak = Math.max(w.fl, w.fr, w.rl, w.rr);
    if (peak <= 0) return null;
    return resolveWearValue(w, peak, wearMetric);
  }, [isStreamingLive, live, wearMetric]);

  // Build completed lap pool, outlier flags, and per-stint series
  const {
    series,
    allPoints,
    totalCompletedCount,
    hiddenCount,
    filterFallback,
    bestLapMs,
    zeroWearOnly,
    primarySlope,
    stintCompletedCounts,
  } = useMemo(() => {
    const counts = new Map<number, number>();
    const rawPool: {
      stint: PitWallStint;
      lap: PitWallStintLap;
      lapTimeMs: number;
      wearPct: number;
    }[] = [];

    for (const st of stints) {
      let stintDone = 0;
      for (const lap of st.laps) {
        if (lap.lap_status === 'active') continue;
        if (!lap.lap_time_ms || lap.lap_time_ms <= 10000) continue;
        stintDone += 1;
        if (activeScopeStintNum !== null && st.stint_number !== activeScopeStintNum) continue;
        rawPool.push({
          stint: st,
          lap,
          lapTimeMs: lap.lap_time_ms,
          wearPct: resolveWearValue(lap.wear, lap.max_wear_pct, wearMetric),
        });
      }
      counts.set(st.stint_number, stintDone);
    }

    const totalDone = rawPool.length;
    if (totalDone === 0) {
      return {
        series: [] as StintSeries[],
        allPoints: [] as PlottedLapPoint[],
        totalCompletedCount: 0,
        hiddenCount: 0,
        filterFallback: false,
        bestLapMs: null as number | null,
        zeroWearOnly: false,
        primarySlope: null as { value: number; stintNumber: number } | null,
        stintCompletedCounts: counts,
      };
    }

    const nonPitTimes = rawPool
      .filter((r) => !r.lap.is_pit_in_lap && !r.lap.is_pit_out_lap)
      .map((r) => r.lapTimeMs);
    const refBestMs =
      nonPitTimes.length > 0
        ? Math.min(...nonPitTimes)
        : Math.min(...rawPool.map((r) => r.lapTimeMs));
    const outlierCeiling = refBestMs * OUTLIER_RATIO;

    const annotated = rawPool.map((r) => {
      const isSlow = r.lapTimeMs > outlierCeiling;
      const isPit = r.lap.is_pit_in_lap || r.lap.is_pit_out_lap;
      return { ...r, isSlow, isExcluded: isPit || isSlow };
    });

    const cleanPool = annotated.filter((r) => !r.isExcluded);
    const fallback = cleanOnly && cleanPool.length === 0;
    const chosen = cleanOnly && !fallback ? cleanPool : annotated;
    const hidden = cleanOnly && !fallback ? annotated.length - cleanPool.length : 0;

    const validTimes = chosen.filter((r) => r.lap.is_valid).map((r) => r.lapTimeMs);
    const allTimes = chosen.map((r) => r.lapTimeMs);
    const bestMs =
      validTimes.length > 0
        ? Math.min(...validTimes)
        : allTimes.length > 0
          ? Math.min(...allTimes)
          : null;

    const byStint = new Map<number, PlottedLapPoint[]>();
    const flatPoints: PlottedLapPoint[] = [];

    for (const r of chosen) {
      const cls = getTyreBadgeClass(r.stint.visual_compound);
      const pt: PlottedLapPoint = {
        key: `${r.stint.stint_number}-${r.lap.lap_num}-${r.lap.lap_id}`,
        stintNumber: r.stint.stint_number,
        compound: r.stint.visual_compound,
        actualCompound: r.stint.actual_compound,
        compoundClass: cls,
        color: getCompoundColor(cls),
        lapNum: r.lap.lap_num,
        lapTimeMs: r.lapTimeMs,
        wearPct: r.wearPct,
        wearDeltaPct: r.lap.wear_delta_pct,
        isValid: r.lap.is_valid,
        isPitIn: r.lap.is_pit_in_lap,
        isPitOut: r.lap.is_pit_out_lap,
        isSlowOutlier: r.isSlow,
        isBest: bestMs !== null && r.lapTimeMs === bestMs && (validTimes.length === 0 || r.lap.is_valid),
        fuelKg: r.lap.fuel_remaining_kg,
        raw: r.lap,
      };
      const list = byStint.get(r.stint.stint_number) ?? [];
      list.push(pt);
      byStint.set(r.stint.stint_number, list);
      flatPoints.push(pt);
    }

    const builtSeries: StintSeries[] = [];
    for (const st of stints) {
      const pts = byStint.get(st.stint_number);
      if (!pts || pts.length === 0) continue;
      pts.sort((a, b) => a.lapNum - b.lapNum);
      const cls = getTyreBadgeClass(st.visual_compound);
      builtSeries.push({
        stintNumber: st.stint_number,
        compound: st.visual_compound,
        actualCompound: st.actual_compound,
        compoundClass: cls,
        color: getCompoundColor(cls),
        dashArray: compoundDashByStint.get(st.stint_number),
        isCurrent: st.is_current,
        points: pts,
        trend: computeLinearTrend(pts),
      });
    }

    // Prefer focused/current stint slope for the top-right pill, else latest stint with a valid fit
    let slopePick: { value: number; stintNumber: number } | null = null;
    for (let i = builtSeries.length - 1; i >= 0; i--) {
      const s = builtSeries[i];
      if (s.trend) {
        slopePick = { value: s.trend.slopeSecPer10Pct, stintNumber: s.stintNumber };
        break;
      }
    }

    const allZeroWear = flatPoints.length > 0 && flatPoints.every((p) => p.wearPct <= 0);

    return {
      series: builtSeries,
      allPoints: flatPoints,
      totalCompletedCount: totalDone,
      hiddenCount: hidden,
      filterFallback: fallback,
      bestLapMs: bestMs,
      zeroWearOnly: allZeroWear,
      primarySlope: slopePick,
      stintCompletedCounts: counts,
    };
  }, [stints, activeScopeStintNum, wearMetric, cleanOnly, compoundDashByStint]);

  const showLiveCursor = Boolean(
    liveWearPct !== null &&
      currentStint &&
      (activeScopeStintNum === null || activeScopeStintNum === currentStint.stint_number),
  );

  // Active readout point: hovered/focused point, or latest completed lap by default
  const activePoint: PlottedLapPoint | null = useMemo(() => {
    if (allPoints.length === 0) return null;
    if (hoveredKey) {
      const match = allPoints.find((p) => p.key === hoveredKey);
      if (match) return match;
    }
    return allPoints[allPoints.length - 1];
  }, [allPoints, hoveredKey]);

  const isHovering = Boolean(hoveredKey && activePoint?.key === hoveredKey);

  // Compute SVG layout & coordinate mapping
  const chart = useMemo(() => {
    if (allPoints.length === 0) return null;
    const { width, height } = boxSize;
    const compactH = height < 125;
    const compactW = width < 360;

    const padLeft = compactW ? 44 : 52;
    const padRight = 14;
    const padTop = compactH ? 10 : 14;
    const padBottom = compactH ? 20 : 26;
    const plotW = Math.max(80, width - padLeft - padRight);
    const plotH = Math.max(40, height - padTop - padBottom);

    let rawMinMs = Infinity;
    let rawMaxMs = -Infinity;
    let rawMinWear = Infinity;
    let rawMaxWear = -Infinity;

    for (const p of allPoints) {
      if (p.lapTimeMs < rawMinMs) rawMinMs = p.lapTimeMs;
      if (p.lapTimeMs > rawMaxMs) rawMaxMs = p.lapTimeMs;
      if (p.wearPct < rawMinWear) rawMinWear = p.wearPct;
      if (p.wearPct > rawMaxWear) rawMaxWear = p.wearPct;
    }

    if (showLiveCursor && liveWearPct !== null) {
      rawMaxWear = Math.max(rawMaxWear, liveWearPct);
    }

    let axisMinMs: number;
    let axisMaxMs: number;
    if (rawMaxMs - rawMinMs < 50) {
      axisMinMs = Math.max(0, rawMinMs - 1000);
      axisMaxMs = rawMaxMs + 1000;
    } else {
      const span = Math.max(800, rawMaxMs - rawMinMs);
      const pad = span * 0.16;
      axisMinMs = Math.max(0, rawMinMs - pad);
      axisMaxMs = rawMaxMs + pad;
    }

    const axisMinWear = rawMinWear > 18 ? Math.floor((rawMinWear - 4) / 5) * 5 : 0;
    const wearSpanRaw = Math.max(1, rawMaxWear - axisMinWear);
    const wearStep = wearSpanRaw <= 16 ? 5 : 10;
    const paddedMaxWear = rawMaxWear + Math.max(1.5, wearSpanRaw * 0.1);
    let axisMaxWear = Math.max(axisMinWear + 10, Math.ceil(paddedMaxWear / wearStep) * wearStep);
    if (rawMaxWear <= 100) axisMaxWear = Math.min(100, axisMaxWear);

    const xOf = (wearPct: number) =>
      padLeft + ((wearPct - axisMinWear) / Math.max(1, axisMaxWear - axisMinWear)) * plotW;
    // Faster lap times sit lower on Y-axis so degradation slopes upward (matches TyreStrategyTimeline)
    const yOf = (lapTimeMs: number) =>
      padTop + plotH - ((lapTimeMs - axisMinMs) / Math.max(1, axisMaxMs - axisMinMs)) * plotH;

    const yTickFracs = compactH ? [0, 0.5, 1] : [0, 1 / 3, 2 / 3, 1];
    const yTicks = yTickFracs.map((f) => {
      const ms = axisMinMs + (axisMaxMs - axisMinMs) * f;
      return { ms, y: yOf(ms), isBase: f === 0 };
    });

    const xTicks = buildWearTicks(axisMinWear, axisMaxWear, compactW ? 4 : 6).map((w) => ({
      wear: w,
      x: xOf(w),
    }));

    return {
      width,
      height,
      padLeft,
      padRight,
      padTop,
      padBottom,
      plotW,
      plotH,
      compactH,
      xOf,
      yOf,
      yTicks,
      xTicks,
    };
  }, [allPoints, boxSize, showLiveCursor, liveWearPct]);

  const stintsWithCompletedLaps = useMemo(
    () => stints.filter((s) => (stintCompletedCounts.get(s.stint_number) ?? 0) > 0),
    [stints, stintCompletedCounts],
  );

  const showPointLabels = allPoints.length <= 14;
  const activeDeltaMs =
    activePoint && bestLapMs !== null ? activePoint.lapTimeMs - bestLapMs : null;

  const slopeToneClass =
    primarySlope === null
      ? 'muted'
      : primarySlope.value >= 0.35
        ? 'amber'
        : primarySlope.value <= -0.1
          ? 'green'
          : 'blue';

  const contextLabel = isPreview
    ? 'PREVIEW · IMOLA'
    : pitwall?.track_name
      ? `${pitwall.track_name}${pitwall.session_type ? ` · ${pitwall.session_type}` : ''}`
      : null;

  return (
    <div className="pw-card pw-ltw-card">
      <div className="pw-card-head">
        <div className="pw-ltw-head-left">
          <span className="pw-card-label">
            LAP TIME VS. TYRE WEAR
            {wearMetric === 'avg' ? ' (AVG)' : ''}
          </span>
          {contextLabel && <span className="pw-ltw-context">{contextLabel}</span>}
        </div>

        <div className="pw-ltw-head-actions">
          {showTrend && primarySlope !== null && (
            <span
              className={`pw-pill ${slopeToneClass}`}
              title={`Linear pace slope on Stint #${primarySlope.stintNumber}: ${formatSlopePer10(primarySlope.value)} of ${wearMetric === 'avg' ? 'average' : 'peak'} tyre wear`}
            >
              {stintsWithCompletedLaps.length > 1 && activeScopeStintNum === null
                ? `S${primarySlope.stintNumber} `
                : ''}
              {formatSlopePer10(primarySlope.value)}
            </span>
          )}

          {totalCompletedCount > 0 && (
            <button
              type="button"
              className={`pw-ltw-toggle ${cleanOnly && !filterFallback ? 'active' : ''}`}
              aria-pressed={cleanOnly}
              onClick={() => setCleanOverride((prev) => !(prev ?? configCleanOnly))}
              title={
                cleanOnly
                  ? hiddenCount > 0
                    ? `Hiding ${hiddenCount} pit / slow outlier ${hiddenCount === 1 ? 'lap' : 'laps'} (>112% of best). Click to show all.`
                    : 'Filtering out pit in/out & slow outlier laps (>112% of best). Click to show all.'
                  : 'Showing all completed laps including pit & SC laps. Click for clean laps only.'
              }
            >
              {cleanOnly
                ? hiddenCount > 0
                  ? `Clean (-${hiddenCount})`
                  : 'Clean'
                : 'All Laps'}
            </button>
          )}
        </div>
      </div>

      {/* Single-line interactive readout + clickable stint legend */}
      {allPoints.length > 0 && (
        <div className="pw-ltw-subbar">
          <div className="pw-ltw-readout" aria-live="polite">
            {activePoint && (
              <>
                <span
                  className="pw-ltw-dot"
                  style={{ backgroundColor: activePoint.color }}
                  aria-hidden="true"
                />
                <strong className="pw-ltw-lap">
                  L{activePoint.lapNum}
                </strong>
                <span className="pw-ltw-muted">
                  S{activePoint.stintNumber} {getShortCompound(activePoint.compound)}
                  {activePoint.actualCompound ? ` ${activePoint.actualCompound}` : ''}
                </span>
                <span className="pw-ltw-sep" aria-hidden="true">·</span>
                <strong className="pw-ltw-time">{formatLapTime(activePoint.lapTimeMs)}</strong>
                {activePoint.isBest ? (
                  <span className="pw-ltw-tag best">BEST</span>
                ) : activeDeltaMs !== null && activeDeltaMs > 0 ? (
                  <span className="pw-ltw-delta">{formatDeltaMs(activeDeltaMs)}</span>
                ) : null}
                <span className="pw-ltw-sep" aria-hidden="true">·</span>
                <strong className="pw-ltw-wear">{activePoint.wearPct.toFixed(1)}%</strong>
                {activePoint.wearDeltaPct !== null && activePoint.wearDeltaPct > 0 && (
                  <span className="pw-ltw-muted">(+{activePoint.wearDeltaPct.toFixed(1)}%)</span>
                )}
                {!activePoint.isValid && <span className="pw-ltw-tag invalid">INV</span>}
                {activePoint.isPitIn && <span className="pw-ltw-tag pit">IN</span>}
                {activePoint.isPitOut && <span className="pw-ltw-tag pit">OUT</span>}
                {!isHovering && <span className="pw-ltw-latest-hint">latest</span>}
              </>
            )}
          </div>

          {stintsWithCompletedLaps.length > 1 && (
            <div className="pw-ltw-legend" role="group" aria-label="Filter by tyre stint">
              {stintsWithCompletedLaps.map((st) => {
                const cls = getTyreBadgeClass(st.visual_compound);
                const color = getCompoundColor(cls);
                const dash = compoundDashByStint.get(st.stint_number);
                const isSelected = activeScopeStintNum === st.stint_number;
                const isDimmed = activeScopeStintNum !== null && !isSelected;
                const lapCount = stintCompletedCounts.get(st.stint_number) ?? 0;
                return (
                  <button
                    key={st.stint_number}
                    type="button"
                    className={`pw-ltw-chip ${isSelected ? 'selected' : ''} ${isDimmed ? 'dimmed' : ''}`}
                    aria-pressed={isSelected}
                    onClick={() =>
                      setSelectedStintNum((prev) =>
                        prev === st.stint_number ? null : st.stint_number,
                      )
                    }
                    title={`Stint #${st.stint_number} · ${st.visual_compound}${st.actual_compound ? ` (${st.actual_compound})` : ''} · ${lapCount} completed ${lapCount === 1 ? 'lap' : 'laps'}. Click to solo/unsolo.`}
                  >
                    <svg width="14" height="6" viewBox="0 0 14 6" aria-hidden="true">
                      <line
                        x1="1"
                        y1="3"
                        x2="13"
                        y2="3"
                        stroke={color}
                        strokeWidth="2.2"
                        strokeDasharray={dash}
                        strokeLinecap="round"
                      />
                    </svg>
                    <span>
                      S{st.stint_number} {getShortCompound(st.visual_compound)}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Main SVG Plot */}
      <div className="pw-ltw-chart-wrap" ref={chartWrapRef}>
        {loading && !pitwall ? (
          <div className="pw-muted-empty">Loading lap time vs. tyre wear…</div>
        ) : !chart ? (
          <div className="pw-muted-empty pw-ltw-empty">
            <span>
              {isStreamingLive
                ? `Complete a flying lap to plot pace vs. tyre wear${liveWearPct !== null ? ` (current wear ${liveWearPct.toFixed(1)}%)` : ''}.`
                : 'No completed timed laps yet. Run a few laps or start a capture replay to populate degradation.'}
            </span>
          </div>
        ) : (
          <svg
            width={chart.width}
            height={chart.height}
            viewBox={`0 0 ${chart.width} ${chart.height}`}
            className="pw-ltw-svg"
            role="img"
            aria-label={`Lap time versus ${wearMetric === 'avg' ? 'average' : 'peak'} tyre wear chart across ${allPoints.length} completed ${allPoints.length === 1 ? 'lap' : 'laps'}`}
          >
            <defs>
              <clipPath id={clipId}>
                <rect
                  x={chart.padLeft}
                  y={chart.padTop - 2}
                  width={chart.plotW}
                  height={chart.plotH + 4}
                />
              </clipPath>
            </defs>

            {/* Horizontal grid lines + Y-axis (Lap Time, faster at bottom) */}
            {chart.yTicks.map((t, i) => (
              <g key={`y-${i}`}>
                <line
                  x1={chart.padLeft}
                  y1={t.y}
                  x2={chart.padLeft + chart.plotW}
                  y2={t.y}
                  className={t.isBase ? 'pw-ltw-axis' : 'pw-ltw-grid'}
                />
                <text
                  x={chart.padLeft - 6}
                  y={t.y + 3}
                  textAnchor="end"
                  className="pw-ltw-tick"
                >
                  {formatAxisLapMs(t.ms)}
                </text>
              </g>
            ))}

            {/* Left Y-axis spine */}
            <line
              x1={chart.padLeft}
              y1={chart.padTop}
              x2={chart.padLeft}
              y2={chart.padTop + chart.plotH}
              className="pw-ltw-axis"
            />

            {/* Vertical grid lines + X-axis (Tyre Wear %) */}
            {chart.xTicks.map((t) => (
              <g key={`x-${t.wear}`}>
                <line
                  x1={t.x}
                  y1={chart.padTop}
                  x2={t.x}
                  y2={chart.padTop + chart.plotH}
                  className="pw-ltw-grid v"
                />
                <text
                  x={t.x}
                  y={chart.padTop + chart.plotH + 12}
                  textAnchor="middle"
                  className="pw-ltw-tick"
                >
                  {t.wear}%
                </text>
              </g>
            ))}

            {/* Axis caption */}
            {!chart.compactH && (
              <text
                x={chart.padLeft + chart.plotW / 2}
                y={chart.height - 3}
                textAnchor="middle"
                className="pw-ltw-axis-lbl"
              >
                {wearMetric === 'avg' ? 'AVG 4-CORNER TYRE WEAR (%)' : 'MAX TYRE WEAR (%)'}
              </text>
            )}

            {/* Best lap horizontal reference */}
            {bestLapMs !== null && allPoints.length >= 2 && (
              <g clipPath={`url(#${clipId})`}>
                <line
                  x1={chart.padLeft}
                  y1={chart.yOf(bestLapMs)}
                  x2={chart.padLeft + chart.plotW}
                  y2={chart.yOf(bestLapMs)}
                  className="pw-ltw-best-line"
                />
              </g>
            )}

            {/* Live current tyre wear cursor */}
            {showLiveCursor && liveWearPct !== null && (() => {
              const liveX = chart.xOf(liveWearPct);
              const flipRight = liveX < chart.padLeft + 62;
              return (
                <g>
                  <line
                    x1={liveX}
                    y1={chart.padTop}
                    x2={liveX}
                    y2={chart.padTop + chart.plotH}
                    className="pw-ltw-live-line"
                  />
                  <text
                    x={flipRight ? liveX + 4 : liveX - 4}
                    y={chart.padTop + 9}
                    textAnchor={flipRight ? 'start' : 'end'}
                    className="pw-ltw-live-lbl"
                  >
                    NOW {liveWearPct.toFixed(1)}%
                  </text>
                </g>
              );
            })()}

            {/* Hover / Focus crosshair */}
            {isHovering && activePoint && (
              <g className="pw-ltw-crosshair">
                <line
                  x1={chart.xOf(activePoint.wearPct)}
                  y1={chart.padTop}
                  x2={chart.xOf(activePoint.wearPct)}
                  y2={chart.padTop + chart.plotH}
                />
                <line
                  x1={chart.padLeft}
                  y1={chart.yOf(activePoint.lapTimeMs)}
                  x2={chart.padLeft + chart.plotW}
                  y2={chart.yOf(activePoint.lapTimeMs)}
                />
              </g>
            )}

            {/* Linear OLS degradation trendlines */}
            {showTrend && (
              <g clipPath={`url(#${clipId})`}>
                {series.map((s) => {
                  if (!s.trend) return null;
                  const x1 = chart.xOf(s.trend.minWear);
                  const y1 = chart.yOf(s.trend.interceptMs + s.trend.slopeMsPerPct * s.trend.minWear);
                  const x2 = chart.xOf(s.trend.maxWear);
                  const y2 = chart.yOf(s.trend.interceptMs + s.trend.slopeMsPerPct * s.trend.maxWear);
                  return (
                    <line
                      key={`trend-${s.stintNumber}`}
                      x1={x1}
                      y1={y1}
                      x2={x2}
                      y2={y2}
                      stroke={s.color}
                      className="pw-ltw-trend"
                    />
                  );
                })}
              </g>
            )}

            {/* Connected stint trajectories (ordered by lap number) */}
            <g clipPath={`url(#${clipId})`}>
              {series.map((s) => {
                if (s.points.length < 2) return null;
                const polylinePts = s.points
                  .map((p) => `${chart.xOf(p.wearPct).toFixed(1)},${chart.yOf(p.lapTimeMs).toFixed(1)}`)
                  .join(' ');
                return (
                  <polyline
                    key={`line-${s.stintNumber}`}
                    fill="none"
                    stroke={s.color}
                    strokeWidth="2"
                    strokeDasharray={s.dashArray}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    opacity="0.82"
                    points={polylinePts}
                  />
                );
              })}
            </g>

            {/* Interactive lap points */}
            {allPoints.map((p) => {
              const cx = chart.xOf(p.wearPct);
              const cy = chart.yOf(p.lapTimeMs);
              const isSelected = activePoint?.key === p.key && isHovering;
              const isPitLap = p.isPitIn || p.isPitOut;
              const labelY = cy < chart.padTop + 16 ? cy + 13 : cy - 8;
              const showLabel = isSelected || p.isBest || showPointLabels;
              const pointDesc = `Lap ${p.lapNum}, Stint ${p.stintNumber} ${p.compound}, ${formatLapTime(p.lapTimeMs)}, ${p.wearPct.toFixed(1)}% tyre wear${p.isBest ? ', best lap' : ''}${!p.isValid ? ', invalid' : ''}${isPitLap ? ', pit lap' : ''}`;

              return (
                <g
                  key={p.key}
                  className={`pw-ltw-pt ${isSelected ? 'is-active' : ''}`}
                  tabIndex={0}
                  role="button"
                  aria-label={pointDesc}
                  onMouseEnter={() => setHoveredKey(p.key)}
                  onMouseLeave={() => setHoveredKey((cur) => (cur === p.key ? null : cur))}
                  onFocus={() => setHoveredKey(p.key)}
                  onBlur={() => setHoveredKey((cur) => (cur === p.key ? null : cur))}
                >
                  <circle cx={cx} cy={cy} r={12} fill="transparent" />
                  {p.isBest && (
                    <circle
                      cx={cx}
                      cy={cy}
                      r={isSelected ? 8.5 : 7}
                      fill="none"
                      stroke="#c084fc"
                      strokeWidth="1.6"
                      opacity="0.85"
                    />
                  )}
                  {isPitLap ? (
                    <rect
                      x={cx - (isSelected ? 4.5 : 3.6)}
                      y={cy - (isSelected ? 4.5 : 3.6)}
                      width={(isSelected ? 4.5 : 3.6) * 2}
                      height={(isSelected ? 4.5 : 3.6) * 2}
                      transform={`rotate(45 ${cx} ${cy})`}
                      fill={p.isValid ? p.color : '#0a0a0f'}
                      stroke={p.isValid ? '#0a0a0f' : '#ff3b30'}
                      strokeWidth="1.6"
                    />
                  ) : (
                    <circle
                      cx={cx}
                      cy={cy}
                      r={isSelected ? 5.6 : p.isBest ? 4.6 : 3.8}
                      fill={p.isValid ? p.color : '#0a0a0f'}
                      stroke={p.isValid ? '#0a0a0f' : '#ff3b30'}
                      strokeWidth={p.isValid ? 1.4 : 2}
                    />
                  )}
                  {showLabel && (
                    <text
                      x={cx}
                      y={labelY}
                      textAnchor="middle"
                      className={`pw-ltw-pt-lbl ${isSelected ? 'active' : p.isBest ? 'best' : ''}`}
                    >
                      L{p.lapNum}
                    </text>
                  )}
                </g>
              );
            })}

            {/* Helpful inline footer notes for sparse / zero-wear states */}
            {allPoints.length === 1 && (
              <text
                x={chart.padLeft + chart.plotW - 6}
                y={chart.padTop + chart.plotH - 6}
                textAnchor="end"
                className="pw-ltw-hint"
              >
                Complete 1 more lap to connect curve
              </text>
            )}
            {allPoints.length >= 2 && zeroWearOnly && (
              <text
                x={chart.padLeft + chart.plotW - 6}
                y={chart.padTop + chart.plotH - 6}
                textAnchor="end"
                className="pw-ltw-hint"
              >
                0% wear recorded across laps
              </text>
            )}
          </svg>
        )}
      </div>
    </div>
  );
}
