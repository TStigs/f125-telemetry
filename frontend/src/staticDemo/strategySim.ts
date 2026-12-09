/**
 * Client-side mirror of `backend/app/strategy.py` simulation and ranking math
 * used exclusively when `VITE_STATIC_DEMO=1` so the What-If Strategy Simulator
 * stays 100% interactive with zero backend server.
 */

const DEFAULT_FUEL_EFFECT_S_PER_KG = 0.033;
const SC_PIT_LOSS_FACTOR = 0.56;
const VSC_PIT_LOSS_FACTOR = 0.7;

const DRY_COMPOUNDS = ['Soft', 'Medium', 'Hard'] as const;
const ALL_COMPOUNDS = ['Soft', 'Medium', 'Hard', 'Inter', 'Wet'] as const;
type Compound = (typeof ALL_COMPOUNDS)[number];

export interface CompoundModel {
  compound: string;
  base_zero_fuel_ms: number;
  deg_ms_per_pct: number;
  deg_ms_per_lap: number;
  wear_pct_per_lap: number;
  cliff_wear_pct: number;
  cliff_quad_ms: number;
  source: string;
  confidence: string;
  clean_laps: number;
  formula_note: string;
}

export interface StopInput {
  lap: number;
  compound: string;
}

export interface RainWindowInput {
  enabled?: boolean;
  start_lap?: number;
  end_lap?: number;
  peak_rain_pct?: number;
}

export interface StrategySimulateRequest {
  starting_compound?: string | null;
  stops?: StopInput[];
  pit_loss_override_s?: number | null;
  fuel_effect_s_per_kg?: number;
  sc_lap?: number | null;
  sc_type?: string | null;
  rain_window?: RainWindowInput | null;
}

export interface StrategyContext {
  rival_cum_by_lap: Record<string, number[]>;
  base_rain: Record<string, number>;
  base_sc: Record<string, string>;
}

interface SimulatedLap {
  lap_num: number;
  compound: Compound;
  lap_time_ms: number;
  cumulative_ms: number;
  wear_end_pct: number;
  fuel_end_kg: number;
  rain_pct: number;
  sc_mode: string;
  is_pit_lap: boolean;
  pit_to_compound: Compound | null;
  pit_loss_ms: number;
  over_cliff: boolean;
}

interface StintPeak {
  compound: Compound;
  start_lap: number;
  end_lap: number;
  laps: number;
  peak_wear_pct: number;
  cliff_wear_pct: number;
}

interface StopRejoin {
  lap: number;
  compound: Compound | null;
  rejoin_position: number | null;
  in_traffic: boolean;
  gap_to_car_ahead_ms?: number | null;
}

interface SimulatedPlan {
  label: string;
  sequence: Compound[];
  stops: Array<{ lap: number; compound: Compound }>;
  num_stops: number;
  total_time_ms: number;
  total_pit_loss_ms: number;
  max_wear_pct: number;
  is_legal_compounds: boolean;
  stints: StintPeak[];
  laps: SimulatedLap[];
  rejoins?: StopRejoin[];
  recorded_total_time_ms?: number | null;
  delta_vs_actual_ms?: number | null;
  delta_vs_optimal_ms?: number | null;
}

interface CompactPlan {
  rank: number;
  label: string;
  sequence: Compound[];
  stops: Array<{ lap: number; compound: Compound }>;
  num_stops: number;
  total_time_ms: number;
  delta_to_best_ms: number;
  total_pit_loss_ms: number;
  max_wear_pct: number;
  is_legal_compounds: boolean;
  stints: StintPeak[];
}

export interface StrategyForecastBase {
  session_id: number;
  track_name: string;
  session_type: string;
  is_race: boolean;
  available: boolean;
  reason?: string;
  evaluated_laps?: number;
  observed_laps?: number;
  total_laps: number;
  starting_compound?: string;
  starting_fuel_kg?: number;
  fuel_burn_kg_per_lap?: number;
  pit_loss_s: number;
  default_pit_loss_s: number;
  fuel_effect_s_per_kg: number;
  confidence?: string;
  compound_models: Record<string, CompoundModel>;
  actual_stops?: Array<{ lap: number; compound: string }>;
  actual_plan: (SimulatedPlan & { recorded_total_time_ms?: number | null }) | null;
  optimal_plan: SimulatedPlan | null;
  ranked_plans: CompactPlan[];
  one_stop_curve: Array<{ lap: number; total_time_ms: number; delta_ms: number }>;
  pit_window: {
    earliest_lap: number;
    ideal_lap: number;
    latest_lap: number;
    target_compound: Compound;
  } | null;
  game_pit_window: {
    ideal_lap: number | null;
    latest_lap: number | null;
  };
  rain_crossover?: {
    peak_rain_pct: number;
    inter_lap: number | null;
    wet_lap: number | null;
    slick_return_lap: number | null;
  } | null;
  verdict: {
    headline: string;
    tone: string;
    delta_vs_optimal_ms: number;
    actual_label: string;
    optimal_label: string;
    is_partial_race: boolean;
  } | null;
  formula_notes: string[];
}

function roundTo(val: number, digits: number): number {
  const factor = 10 ** digits;
  return Math.round(val * factor) / factor;
}

function normalizeCompound(raw: string | null | undefined): Compound {
  const c = (raw ?? '').trim().toLowerCase();
  if (c.includes('inter')) return 'Inter';
  if (c.includes('wet')) return 'Wet';
  if (c.includes('soft') || c === 's' || c === 'c4' || c === 'c5' || c === 'c6') return 'Soft';
  if (c.includes('hard') || c === 'h' || c === 'c1' || c === 'c2') return 'Hard';
  if (c.includes('med') || c === 'm' || c === 'c3') return 'Medium';
  return 'Medium';
}

function isDry(c: Compound): boolean {
  return c === 'Soft' || c === 'Medium' || c === 'Hard';
}

function rainPenaltyAndWearMult(compound: string, rainPct: number): [number, number] {
  const comp = normalizeCompound(compound);
  const r = Math.max(0, Math.min(100, Number(rainPct || 0)));

  if (isDry(comp)) {
    if (r <= 8) return [0, 1];
    if (r <= 20) return [(r - 8) * 175, 0.98];
    if (r <= 30) return [2100 + (r - 20) * 520, 0.95];
    if (r <= 55) return [7300 + (r - 30) * 520, 0.92];
    return [20300 + (r - 55) * 620, 0.9];
  }

  if (comp === 'Inter') {
    if (r < 12) return [5800 + (12 - r) * 190, 1.7];
    if (r < 24) return [4100 + (24 - r) * 140, 1.25];
    if (r <= 60) return [4100 + (r - 24) * 65, 1];
    if (r <= 75) return [6440 + (r - 60) * 440, 0.96];
    return [13040 + (r - 75) * 520, 0.92];
  }

  if (r < 25) return [11800 + (25 - r) * 180, 1.9];
  if (r < 60) return [8200 + (60 - r) * 100, 1.3];
  if (r <= 85) return [8200 + (r - 60) * 55, 1];
  return [9575 + (r - 85) * 80, 0.96];
}

function applySyntheticOverrides(
  baseRain: Record<string, number>,
  baseSc: Record<string, string>,
  totalLaps: number,
  scLap: number | null | undefined,
  scType: string | null | undefined,
  rainWindow: RainWindowInput | null | undefined,
): { rainMap: Map<number, number>; scMap: Map<number, string> } {
  const rainMap = new Map<number, number>();
  for (const [k, v] of Object.entries(baseRain)) {
    rainMap.set(Number(k), Number(v));
  }
  const scMap = new Map<number, string>();
  for (const [k, v] of Object.entries(baseSc)) {
    scMap.set(Number(k), String(v));
  }

  if (scLap !== null && scLap !== undefined) {
    const lapInt = Math.trunc(scLap);
    if (lapInt >= 1 && lapInt <= totalLaps) {
      const kind = String(scType ?? 'sc').toLowerCase() === 'sc' ? 'sc' : 'vsc';
      scMap.set(lapInt, kind);
      if (kind === 'sc' && lapInt + 1 <= totalLaps && !scMap.has(lapInt + 1)) {
        scMap.set(lapInt + 1, 'sc');
      }
    }
  }

  if (rainWindow && rainWindow.enabled !== false) {
    const rStart = Math.max(1, Math.trunc(rainWindow.start_lap ?? 1));
    const rEnd = Math.min(totalLaps, Math.trunc(rainWindow.end_lap ?? totalLaps));
    const peak = Math.max(0, Math.min(100, Number(rainWindow.peak_rain_pct ?? 55)));
    if (rStart <= rEnd && peak > 0) {
      const span = Math.max(1, rEnd - rStart);
      for (let lp = rStart; lp <= rEnd; lp += 1) {
        let val: number;
        if (span <= 2) {
          val = peak;
        } else {
          const pos = (lp - rStart) / span;
          const env = Math.sin(Math.PI * pos);
          val = peak * (0.45 + 0.55 * env);
        }
        rainMap.set(lp, Math.max(rainMap.get(lp) ?? 0, roundTo(val, 1)));
      }
    }
  }

  return { rainMap, scMap };
}

function simulateRacePlan(opts: {
  startLap: number;
  totalLaps: number;
  startingCompound: string;
  startingWearPct: number;
  startingFuelKg: number;
  fuelBurnKgPerLap: number;
  stops: StopInput[];
  compoundModels: Record<string, CompoundModel>;
  pitLossS: number;
  fuelEffectSPerKg: number;
  alreadyUsedCompounds?: string[];
  rainByLap: Map<number, number>;
  scByLap: Map<number, string>;
}): SimulatedPlan {
  const stopMap = new Map<number, Compound>();
  const cleanStops = opts.stops
    .map((st) => ({ lap: Math.trunc(st.lap), compound: normalizeCompound(st.compound) }))
    .filter((st) => st.lap >= opts.startLap && st.lap < opts.totalLaps)
    .sort((a, b) => a.lap - b.lap);
  for (const st of cleanStops) {
    stopMap.set(st.lap, st.compound);
  }

  let curComp = normalizeCompound(opts.startingCompound);
  let curWear = Math.max(0, Math.min(100, opts.startingWearPct || 0));
  let fuelKg = Math.max(0, opts.startingFuelKg || 0);
  const fuelMsPerKg = opts.fuelEffectSPerKg * 1000;

  const usedCompounds = new Set<Compound>(
    (opts.alreadyUsedCompounds ?? []).filter(Boolean).map((c) => normalizeCompound(c)),
  );
  usedCompounds.add(curComp);

  let cumulativeMs = 0;
  const lapSeries: SimulatedLap[] = [];
  const stintPeaks: StintPeak[] = [];
  let stintStartLap = opts.startLap;
  let stintPeakWear = curWear;
  let totalPitLossMs = 0;
  const stintSequence: Compound[] = [curComp];

  for (let lapNum = opts.startLap; lapNum <= opts.totalLaps; lapNum += 1) {
    const m = opts.compoundModels[curComp];
    const rainPct = opts.rainByLap.get(lapNum) ?? 0;
    const scMode = (opts.scByLap.get(lapNum) ?? 'none').toLowerCase();

    const [rainPenMs, rainWearMult] = rainPenaltyAndWearMult(curComp, rainPct);
    const scWearMult = scMode === 'sc' ? 0.55 : scMode === 'vsc' ? 0.78 : 1;
    const scLapAddMs = scMode === 'sc' ? 24000 : scMode === 'vsc' ? 11000 : 0;

    const wearDelta = m.wear_pct_per_lap * rainWearMult * scWearMult;
    const midWear = Math.min(100, curWear + 0.5 * wearDelta);
    const endWear = Math.min(100, curWear + wearDelta);
    stintPeakWear = Math.max(stintPeakWear, endWear);

    const midFuel = Math.max(0, fuelKg - 0.5 * opts.fuelBurnKgPerLap);
    fuelKg = Math.max(0, fuelKg - opts.fuelBurnKgPerLap);

    const degMs = m.deg_ms_per_pct * midWear;
    const cliffOver = Math.max(0, midWear - m.cliff_wear_pct);
    const cliffMs = m.cliff_quad_ms * cliffOver * cliffOver;

    let lapMs =
      m.base_zero_fuel_ms + midFuel * fuelMsPerKg + degMs + cliffMs + rainPenMs + scLapAddMs;

    const nextComp = stopMap.get(lapNum) ?? null;
    const isPitLap = nextComp !== null;
    let pitAddMs = 0;
    if (isPitLap) {
      const factor = scMode === 'sc' ? SC_PIT_LOSS_FACTOR : scMode === 'vsc' ? VSC_PIT_LOSS_FACTOR : 1;
      pitAddMs = opts.pitLossS * 1000 * factor;
      totalPitLossMs += pitAddMs;
      lapMs += pitAddMs;
    }

    cumulativeMs += lapMs;
    lapSeries.push({
      lap_num: lapNum,
      compound: curComp,
      lap_time_ms: Math.round(lapMs),
      cumulative_ms: Math.round(cumulativeMs),
      wear_end_pct: roundTo(endWear, 1),
      fuel_end_kg: roundTo(fuelKg, 2),
      rain_pct: roundTo(rainPct, 1),
      sc_mode: scMode,
      is_pit_lap: isPitLap,
      pit_to_compound: nextComp,
      pit_loss_ms: isPitLap ? Math.round(pitAddMs) : 0,
      over_cliff: endWear >= m.cliff_wear_pct,
    });

    if (isPitLap && nextComp !== null) {
      stintPeaks.push({
        compound: curComp,
        start_lap: stintStartLap,
        end_lap: lapNum,
        laps: lapNum - stintStartLap + 1,
        peak_wear_pct: roundTo(stintPeakWear, 1),
        cliff_wear_pct: m.cliff_wear_pct,
      });
      curComp = nextComp;
      curWear = 0;
      stintStartLap = lapNum + 1;
      stintPeakWear = 0;
      usedCompounds.add(curComp);
      stintSequence.push(curComp);
    } else {
      curWear = endWear;
    }
  }

  if (opts.startLap <= opts.totalLaps) {
    stintPeaks.push({
      compound: curComp,
      start_lap: stintStartLap,
      end_lap: opts.totalLaps,
      laps: opts.totalLaps - stintStartLap + 1,
      peak_wear_pct: roundTo(stintPeakWear, 1),
      cliff_wear_pct: opts.compoundModels[curComp].cliff_wear_pct,
    });
  }

  const usedWet = usedCompounds.has('Inter') || usedCompounds.has('Wet');
  let usedDryCount = 0;
  for (const c of DRY_COMPOUNDS) {
    if (usedCompounds.has(c)) usedDryCount += 1;
  }
  const isLegalCompounds = usedWet || usedDryCount >= 2;
  const maxWearAny = stintPeaks.reduce((mx, s) => Math.max(mx, s.peak_wear_pct), 0);

  const sortedStopLaps = Array.from(stopMap.keys()).sort((a, b) => a - b);
  const labelParts = stintSequence.map((c) => c[0]);
  const stopLapsStr = sortedStopLaps.map((lap) => `L${lap}`).join(', ');
  const label =
    labelParts.join(' → ') + (stopLapsStr ? ` (Pit ${stopLapsStr})` : ' (No further stops)');

  return {
    label,
    sequence: stintSequence,
    stops: sortedStopLaps.map((lap) => ({ lap, compound: stopMap.get(lap)! })),
    num_stops: sortedStopLaps.length,
    total_time_ms: Math.round(cumulativeMs),
    total_pit_loss_ms: Math.round(totalPitLossMs),
    max_wear_pct: roundTo(maxWearAny, 1),
    is_legal_compounds: isLegalCompounds,
    stints: stintPeaks,
    laps: lapSeries,
  };
}

function rankStrategyPlans(opts: {
  startLap: number;
  totalLaps: number;
  startingCompound: string;
  startingWearPct: number;
  startingFuelKg: number;
  fuelBurnKgPerLap: number;
  compoundModels: Record<string, CompoundModel>;
  pitLossS: number;
  fuelEffectSPerKg: number;
  rainByLap: Map<number, number>;
  scByLap: Map<number, string>;
  requireTwoCompounds: boolean;
  maxResults: number;
}): {
  plans: CompactPlan[];
  best_plan: SimulatedPlan | null;
  pit_window: StrategyForecastBase['pit_window'];
  one_stop_curve: Array<{ lap: number; total_time_ms: number; delta_ms: number }>;
} {
  const remLaps = Math.max(0, opts.totalLaps - opts.startLap + 1);
  if (remLaps <= 0) {
    return { plans: [], best_plan: null, pit_window: null, one_stop_curve: [] };
  }

  const curComp = normalizeCompound(opts.startingCompound);
  const usedBefore = new Set<Compound>([curComp]);

  let peakRain = 0;
  for (const v of opts.rainByLap.values()) {
    if (v > peakRain) peakRain = v;
  }
  const hasRain = peakRain >= 20;
  const candidateCompounds: readonly Compound[] = !hasRain
    ? DRY_COMPOUNDS
    : peakRain < 58
      ? (['Soft', 'Medium', 'Hard', 'Inter'] as const)
      : ALL_COMPOUNDS;

  const bestBySeq = new Map<string, SimulatedPlan>();
  const oneStopCurve = new Map<number, number>();

  const consider = (stopsList: StopInput[]) => {
    const res = simulateRacePlan({
      startLap: opts.startLap,
      totalLaps: opts.totalLaps,
      startingCompound: curComp,
      startingWearPct: opts.startingWearPct,
      startingFuelKg: opts.startingFuelKg,
      fuelBurnKgPerLap: opts.fuelBurnKgPerLap,
      stops: stopsList,
      compoundModels: opts.compoundModels,
      pitLossS: opts.pitLossS,
      fuelEffectSPerKg: opts.fuelEffectSPerKg,
      alreadyUsedCompounds: Array.from(usedBefore),
      rainByLap: opts.rainByLap,
      scByLap: opts.scByLap,
    });
    if (opts.requireTwoCompounds && !res.is_legal_compounds) return;
    const key = res.sequence.join('|');
    const prev = bestBySeq.get(key);
    if (!prev || res.total_time_ms < prev.total_time_ms) {
      bestBySeq.set(key, res);
    }
    if (stopsList.length === 1) {
      const pLap = Math.trunc(stopsList[0].lap);
      const prev1 = oneStopCurve.get(pLap);
      if (prev1 === undefined || res.total_time_ms < prev1) {
        oneStopCurve.set(pLap, res.total_time_ms);
      }
    }
  };

  consider([]);

  const minStint = opts.totalLaps >= 8 ? 2 : 1;
  const firstPitMin =
    opts.startLap > 1 ? opts.startLap : Math.min(opts.totalLaps - 1, Math.max(1, minStint));
  const lastPitMax = Math.max(firstPitMin, opts.totalLaps - minStint);

  if (remLaps >= 2) {
    const step1 = remLaps <= 40 ? 1 : 2;
    for (let pitL = firstPitMin; pitL <= lastPitMax; pitL += step1) {
      for (const cNext of candidateCompounds) {
        consider([{ lap: pitL, compound: cNext }]);
      }
    }
  }

  if (remLaps >= 7) {
    const step2 = remLaps <= 16 ? 1 : remLaps <= 32 ? 2 : 4;
    for (let p1 = firstPitMin; p1 < opts.totalLaps - 3; p1 += step2) {
      for (let p2 = p1 + Math.max(2, step2); p2 < opts.totalLaps - 1; p2 += step2) {
        for (const c1 of candidateCompounds) {
          for (const c2 of candidateCompounds) {
            if (opts.requireTwoCompounds && !hasRain) {
              const s = new Set<Compound>([...usedBefore, c1, c2]);
              if (s.size < 2) continue;
            }
            consider([
              { lap: p1, compound: c1 },
              { lap: p2, compound: c2 },
            ]);
          }
        }
      }
    }
  }

  const ranked = Array.from(bestBySeq.values()).sort((a, b) => a.total_time_ms - b.total_time_ms);
  if (ranked.length === 0 && opts.requireTwoCompounds) {
    return rankStrategyPlans({ ...opts, requireTwoCompounds: false });
  }

  const best = ranked[0] ?? null;
  const bestMs = best ? best.total_time_ms : 0;
  const compactPlans: CompactPlan[] = ranked.slice(0, opts.maxResults).map((p, idx) => ({
    rank: idx + 1,
    label: p.label,
    sequence: p.sequence,
    stops: p.stops,
    num_stops: p.num_stops,
    total_time_ms: p.total_time_ms,
    delta_to_best_ms: p.total_time_ms - bestMs,
    total_pit_loss_ms: p.total_pit_loss_ms,
    max_wear_pct: p.max_wear_pct,
    is_legal_compounds: p.is_legal_compounds,
    stints: p.stints,
  }));

  const curveEntries = Array.from(oneStopCurve.entries()).sort((a, b) => a[0] - b[0]);
  const min1s =
    curveEntries.length > 0 ? Math.min(...curveEntries.map(([, t]) => t)) : Number.POSITIVE_INFINITY;

  let pitWindow: StrategyForecastBase['pit_window'] = null;
  if (best && best.stops.length > 0) {
    const ideal = best.stops[0].lap;
    let earliest = Math.max(opts.startLap, ideal - 2);
    let latest = Math.min(opts.totalLaps - 1, ideal + 2);
    if (curveEntries.length > 0 && best.num_stops === 1) {
      const near = curveEntries.filter(([, t]) => t <= min1s + 1500).map(([lp]) => lp);
      if (near.length > 0) {
        earliest = near[0];
        latest = near[near.length - 1];
      }
    }
    pitWindow = {
      earliest_lap: earliest,
      ideal_lap: ideal,
      latest_lap: latest,
      target_compound: best.stops[0].compound,
    };
  }

  return {
    plans: compactPlans,
    best_plan: best,
    pit_window: pitWindow,
    one_stop_curve: curveEntries.map(([lap, total_time_ms]) => ({
      lap,
      total_time_ms,
      delta_ms: total_time_ms - min1s,
    })),
  };
}

function estimateStopRejoins(
  planLaps: SimulatedLap[],
  rivalCumByLap: Record<string, number[]>,
): StopRejoin[] {
  const rejoins: StopRejoin[] = [];
  for (const lp of planLaps) {
    if (!lp.is_pit_lap) continue;
    const rivals = rivalCumByLap[String(lp.lap_num)] ?? [];
    if (rivals.length === 0) {
      rejoins.push({
        lap: lp.lap_num,
        compound: lp.pit_to_compound,
        rejoin_position: null,
        in_traffic: false,
      });
      continue;
    }
    let aheadCount = 0;
    let closestGap: number | null = null;
    for (const rCum of rivals) {
      if (rCum < lp.cumulative_ms) {
        aheadCount += 1;
        const gap = lp.cumulative_ms - rCum;
        if (closestGap === null || gap < closestGap) {
          closestGap = gap;
        }
      }
    }
    rejoins.push({
      lap: lp.lap_num,
      compound: lp.pit_to_compound,
      rejoin_position: aheadCount + 1,
      in_traffic: closestGap !== null && closestGap < 2200,
      gap_to_car_ahead_ms: closestGap,
    });
  }
  return rejoins;
}

export function simulateCustomStrategyClient(
  base: StrategyForecastBase,
  ctx: StrategyContext,
  payload: StrategySimulateRequest,
) {
  if (!base.available || !base.evaluated_laps || !base.starting_compound) {
    return { ...base, custom_plan: null, lap_deltas: [] };
  }

  const evalLaps = base.evaluated_laps;
  const observedLaps = base.observed_laps ?? evalLaps;
  const pitLossS =
    payload.pit_loss_override_s !== null && payload.pit_loss_override_s !== undefined
      ? Number(payload.pit_loss_override_s)
      : base.default_pit_loss_s;
  const fuelEffect =
    payload.fuel_effect_s_per_kg !== null && payload.fuel_effect_s_per_kg !== undefined
      ? Number(payload.fuel_effect_s_per_kg)
      : DEFAULT_FUEL_EFFECT_S_PER_KG;

  const { rainMap, scMap } = applySyntheticOverrides(
    ctx.base_rain,
    ctx.base_sc,
    evalLaps,
    payload.sc_lap,
    payload.sc_type,
    payload.rain_window,
  );

  // Shift compound zero-fuel anchors gently if user adjusts fuel sensitivity away from exported default
  const startFuelKg = base.starting_fuel_kg ?? 0;
  const burnPerLap = base.fuel_burn_kg_per_lap ?? 1.45;
  const avgMidFuel = Math.max(0, startFuelKg - 0.5 * evalLaps * burnPerLap);
  const fuelDeltaMs = (fuelEffect - base.fuel_effect_s_per_kg) * 1000 * avgMidFuel;
  const compModels: Record<string, CompoundModel> = {};
  for (const [k, m] of Object.entries(base.compound_models)) {
    compModels[k] =
      Math.abs(fuelDeltaMs) > 0.05
        ? { ...m, base_zero_fuel_ms: roundTo(m.base_zero_fuel_ms - fuelDeltaMs, 1) }
        : m;
  }

  const actualStops = base.actual_stops ?? [];
  const requireTwo = base.is_race && evalLaps >= 6;

  const actualModeled = simulateRacePlan({
    startLap: 1,
    totalLaps: evalLaps,
    startingCompound: base.starting_compound,
    startingWearPct: 0,
    startingFuelKg: startFuelKg,
    fuelBurnKgPerLap: burnPerLap,
    stops: actualStops.filter((s) => s.lap >= 1 && s.lap < evalLaps),
    compoundModels: compModels,
    pitLossS,
    fuelEffectSPerKg: fuelEffect,
    rainByLap: rainMap,
    scByLap: scMap,
  });
  actualModeled.rejoins = estimateStopRejoins(actualModeled.laps, ctx.rival_cum_by_lap);
  actualModeled.recorded_total_time_ms = base.actual_plan?.recorded_total_time_ms ?? null;

  const ranking = rankStrategyPlans({
    startLap: 1,
    totalLaps: evalLaps,
    startingCompound: base.starting_compound,
    startingWearPct: 0,
    startingFuelKg: startFuelKg,
    fuelBurnKgPerLap: burnPerLap,
    compoundModels: compModels,
    pitLossS,
    fuelEffectSPerKg: fuelEffect,
    rainByLap: rainMap,
    scByLap: scMap,
    requireTwoCompounds: requireTwo,
    maxResults: 6,
  });
  const bestPlan = ranking.best_plan;
  if (bestPlan) {
    bestPlan.rejoins = estimateStopRejoins(bestPlan.laps, ctx.rival_cum_by_lap);
  }

  let verdict: StrategyForecastBase['verdict'] = null;
  if (bestPlan) {
    const deltaMs = actualModeled.total_time_ms - bestPlan.total_time_ms;
    let headline: string;
    let tone: string;
    if (actualStops.length === 0 && bestPlan.stops.length > 0) {
      headline = `Optimal required ${bestPlan.num_stops} stop(s)`;
      tone = 'warn';
    } else if (deltaMs <= 600) {
      headline = 'Optimal Strategy Executed';
      tone = 'good';
    } else if (
      actualModeled.num_stops === bestPlan.num_stops &&
      actualStops.length > 0 &&
      bestPlan.stops.length > 0
    ) {
      const lapDiff = actualStops[0].lap - bestPlan.stops[0].lap;
      if (lapDiff < 0) {
        headline = `Pitted ${Math.abs(lapDiff)}L Early vs. Optimal`;
      } else if (lapDiff > 0) {
        headline = `Pitted ${lapDiff}L Late vs. Optimal`;
      } else {
        headline = `Alternate Compound Faster (${bestPlan.sequence.map((c) => c[0]).join('→')})`;
      }
      tone = deltaMs <= 2000 ? 'ok' : 'warn';
    } else {
      headline = `${bestPlan.num_stops}-Stop Faster by ${(deltaMs / 1000).toFixed(2)}s`;
      tone = 'warn';
    }
    verdict = {
      headline,
      tone,
      delta_vs_optimal_ms: Math.trunc(deltaMs),
      actual_label: actualModeled.label,
      optimal_label: bestPlan.label,
      is_partial_race: observedLaps < base.total_laps,
    };
  }

  const rainEntries = Array.from(rainMap.entries()).sort((a, b) => a[0] - b[0]);
  const peakRain = rainEntries.reduce((mx, [, v]) => Math.max(mx, v), 0);
  let rainCrossover: StrategyForecastBase['rain_crossover'] = null;
  if (peakRain >= 22) {
    const firstInter = rainEntries.find(([, v]) => v >= 24)?.[0] ?? null;
    const firstWet = rainEntries.find(([, v]) => v >= 62)?.[0] ?? null;
    const dryAgain =
      firstInter !== null
        ? (rainEntries.find(([lp, v]) => lp > firstInter && v <= 18)?.[0] ?? null)
        : null;
    rainCrossover = {
      peak_rain_pct: roundTo(peakRain, 1),
      inter_lap: firstInter,
      wet_lap: firstWet,
      slick_return_lap: dryAgain,
    };
  }

  const formulaNotes = [
    `Fuel-corrected pace: zero-fuel lap = lap_time − fuel_mid_kg × ${fuelEffect.toFixed(3)} s/kg (est. burn ${burnPerLap.toFixed(2)} kg/L from ${startFuelKg.toFixed(1)} kg).`,
    `Pit lane net loss: ${pitLossS.toFixed(1)}s green flag (${(pitLossS * VSC_PIT_LOSS_FACTOR).toFixed(1)}s VSC, ${(pitLossS * SC_PIT_LOSS_FACTOR).toFixed(1)}s SC).`,
    `Dry two-compound rule: ${requireTwo ? 'enforced' : 'relaxed (short/non-race session)'}; quadratic tyre cliff triggers above 62% (S) / 68% (M) / 75% (H).`,
  ];
  if (observedLaps < base.total_laps) {
    formulaNotes.push(
      `Note: recorded ${observedLaps} of ${base.total_laps} scheduled laps; evaluated over ${evalLaps} laps.`,
    );
  }

  const custom = simulateRacePlan({
    startLap: 1,
    totalLaps: evalLaps,
    startingCompound: normalizeCompound(payload.starting_compound ?? base.starting_compound),
    startingWearPct: 0,
    startingFuelKg: startFuelKg,
    fuelBurnKgPerLap: burnPerLap,
    stops: payload.stops ?? [],
    compoundModels: compModels,
    pitLossS,
    fuelEffectSPerKg: fuelEffect,
    rainByLap: rainMap,
    scByLap: scMap,
  });
  custom.rejoins = estimateStopRejoins(custom.laps, ctx.rival_cum_by_lap);
  custom.delta_vs_actual_ms = custom.total_time_ms - actualModeled.total_time_ms;
  custom.delta_vs_optimal_ms = bestPlan ? custom.total_time_ms - bestPlan.total_time_ms : null;

  const actByLap = new Map(actualModeled.laps.map((l) => [l.lap_num, l]));
  const optByLap = new Map((bestPlan?.laps ?? []).map((l) => [l.lap_num, l]));
  const lapDeltas = custom.laps.map((cl) => {
    const al = actByLap.get(cl.lap_num);
    const ol = optByLap.get(cl.lap_num);
    return {
      lap_num: cl.lap_num,
      custom_vs_actual_ms: al ? cl.cumulative_ms - al.cumulative_ms : 0,
      optimal_vs_actual_ms: ol && al ? ol.cumulative_ms - al.cumulative_ms : 0,
      custom_wear_pct: cl.wear_end_pct,
      actual_wear_pct: al ? al.wear_end_pct : 0,
      custom_compound: cl.compound,
      actual_compound: al ? al.compound : null,
      rain_pct: cl.rain_pct,
      sc_mode: cl.sc_mode,
      custom_pit: cl.is_pit_lap,
      actual_pit: al ? al.is_pit_lap : false,
    };
  });

  return {
    ...base,
    pit_loss_s: roundTo(pitLossS, 1),
    fuel_effect_s_per_kg: roundTo(fuelEffect, 4),
    compound_models: compModels,
    actual_plan: actualModeled,
    optimal_plan: bestPlan,
    ranked_plans: ranking.plans,
    one_stop_curve: ranking.one_stop_curve,
    pit_window: ranking.pit_window,
    rain_crossover: rainCrossover,
    verdict,
    formula_notes: formulaNotes,
    custom_plan: custom,
    lap_deltas: lapDeltas,
  };
}
