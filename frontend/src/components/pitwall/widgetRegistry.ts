import type { PitWallWidgetPlacement, PitWallWidgetType } from '../../types';

export type WidgetCategory = 'car' | 'strategy' | 'track' | 'diagnostics';

export interface WidgetConfigField {
  key: string;
  label: string;
  kind: 'select' | 'boolean' | 'number';
  options?: { value: string | number; label: string }[];
  min?: number;
  max?: number;
  step?: number;
  placeholder?: string;
}

export interface WidgetDefinition {
  type: PitWallWidgetType;
  title: string;
  shortTitle: string;
  category: WidgetCategory;
  description: string;
  defaultW: number;
  defaultH: number;
  minW: number;
  minH: number;
  defaultConfig: Record<string, unknown>;
  configFields: WidgetConfigField[];
}

export const WIDGET_CATEGORY_LABELS: Record<WidgetCategory, string> = {
  car: 'Car & Driving HUD',
  strategy: 'Race Strategy & Pace',
  track: 'Track & Weather',
  diagnostics: 'Setup & Diagnostics',
};

export const WIDGET_REGISTRY: Record<PitWallWidgetType, WidgetDefinition> = {
  'track-map': {
    type: 'track-map',
    title: '2D Track Map & Pit-Exit Ghost',
    shortTitle: 'Track Map',
    category: 'track',
    description: 'Live 22/24-car circuit radar, yellow marshal zones, and exact pit-exit rejoin projection.',
    defaultW: 4,
    defaultH: 5,
    minW: 3,
    minH: 3,
    defaultConfig: { labels: 'around', showPitGhost: true, showMarshalZones: true },
    configFields: [
      {
        key: 'labels',
        label: 'Driver Labels',
        kind: 'select',
        options: [
          { value: 'none', label: 'None (dots only)' },
          { value: 'around', label: 'Around You (±2 + P1)' },
          { value: 'all', label: 'All Cars' },
        ],
      },
      { key: 'showPitGhost', label: 'Show Pit-Exit Ghost Marker', kind: 'boolean' },
      { key: 'showMarshalZones', label: 'Highlight Yellow Flag Zones', kind: 'boolean' },
    ],
  },
  'weather-forecast': {
    type: 'weather-forecast',
    title: 'Weather Forecast & Evolution',
    shortTitle: 'Weather',
    category: 'track',
    description: 'Rain % forecast timeline (+5m to +60m), track/air temp trends, and Inter/Wet crossover callouts.',
    defaultW: 4,
    defaultH: 2,
    minW: 3,
    minH: 2,
    defaultConfig: { horizonMin: 30 },
    configFields: [
      {
        key: 'horizonMin',
        label: 'Forecast Horizon',
        kind: 'select',
        options: [
          { value: 15, label: 'Next 15 min' },
          { value: 30, label: 'Next 30 min' },
          { value: 60, label: 'Next 60 min' },
        ],
      },
    ],
  },
  'battle-pace': {
    type: 'battle-pace',
    title: 'Battle & Pace Intelligence',
    shortTitle: 'Battles & Pace',
    category: 'strategy',
    description: 'Closing rate (s/lap) to cars ahead & behind, laps to DRS/catch, undercut threat, and live PB delta.',
    defaultW: 4,
    defaultH: 3,
    minW: 3,
    minH: 2,
    defaultConfig: { pbReference: 'session_best' },
    configFields: [
      {
        key: 'pbReference',
        label: 'Live Delta Reference',
        kind: 'select',
        options: [
          { value: 'session_best', label: 'Session Best' },
          { value: 'last_lap', label: 'Previous Lap' },
          { value: 'track_pb', label: 'All-Time Track PB' },
        ],
      },
    ],
  },
  'fuel-ers': {
    type: 'fuel-ers',
    title: 'Fuel & ERS Strategy Console',
    shortTitle: 'Fuel & ERS',
    category: 'strategy',
    description: 'Live +/- fuel margin, burn kg/lap, ERS battery & deploy mode, lap quotas, and F1 26 Active Aero / Overtake.',
    defaultW: 4,
    defaultH: 3,
    minW: 3,
    minH: 2,
    defaultConfig: { showQuotas: true },
    configFields: [
      { key: 'showQuotas', label: 'Show Per-Lap Deploy/Harvest Bars', kind: 'boolean' },
    ],
  },
  'strategy-advisor': {
    type: 'strategy-advisor',
    title: 'Live Strategy Advisor & Pit Window',
    shortTitle: 'Strategy Advisor',
    category: 'strategy',
    description: 'Fuel-corrected pit call (BOX NOW / STAY OUT / SC STOP), optimal pit window, top 3 remaining plans, and undercut/overcut threats.',
    defaultW: 6,
    defaultH: 3,
    minW: 4,
    minH: 2,
    defaultConfig: { pitLossOverride: null, showUndercut: true },
    configFields: [
      {
        key: 'pitLossOverride',
        label: 'Manual Pit Loss Override (sec, blank = Auto)',
        kind: 'number',
        min: 10,
        max: 40,
        step: 0.5,
        placeholder: 'Auto track default',
      },
      { key: 'showUndercut', label: 'Show Undercut / Overcut Chips', kind: 'boolean' },
    ],
  },
  'speed-hud': {
    type: 'speed-hud',
    title: 'Speed, Gear, RPM & DRS',
    shortTitle: 'Speed HUD',
    category: 'car',
    description: 'High-contrast rev LEDs, speed readout, gear box, RPM, and DRS / Active Aero status.',
    defaultW: 4,
    defaultH: 2,
    minW: 2,
    minH: 2,
    defaultConfig: { units: 'kph' },
    configFields: [
      {
        key: 'units',
        label: 'Speed Units',
        kind: 'select',
        options: [
          { value: 'kph', label: 'KM/H' },
          { value: 'mph', label: 'MPH' },
        ],
      },
    ],
  },
  'pedals-trace': {
    type: 'pedals-trace',
    title: 'Pedals & Rolling Trace',
    shortTitle: 'Pedals & Trace',
    category: 'car',
    description: 'Live throttle, brake, steering bars and a rolling 6-second SVG telemetry trace.',
    defaultW: 6,
    defaultH: 4,
    minW: 3,
    minH: 2,
    defaultConfig: { showSpeed: true, showThrottle: true, showBrake: true },
    configFields: [
      { key: 'showSpeed', label: 'Plot Speed Line', kind: 'boolean' },
      { key: 'showThrottle', label: 'Plot Throttle Line', kind: 'boolean' },
      { key: 'showBrake', label: 'Plot Brake Line', kind: 'boolean' },
    ],
  },
  'lap-sectors': {
    type: 'lap-sectors',
    title: 'Lap Clock, PB Delta & Sectors',
    shortTitle: 'Lap & Sectors',
    category: 'car',
    description: 'Live lap clock, distance-interpolated delta vs PB, purple/green/yellow sectors, and top speed.',
    defaultW: 5,
    defaultH: 3,
    minW: 3,
    minH: 2,
    defaultConfig: { pbReference: 'session_best' },
    configFields: [
      {
        key: 'pbReference',
        label: 'Delta Reference',
        kind: 'select',
        options: [
          { value: 'session_best', label: 'Session Best' },
          { value: 'last_lap', label: 'Previous Lap' },
          { value: 'track_pb', label: 'All-Time Track PB' },
        ],
      },
    ],
  },
  'tyre-corners': {
    type: 'tyre-corners',
    title: '4-Corner Tyre Wear & Temps',
    shortTitle: 'Tyres',
    category: 'car',
    description: 'Live FL/FR/RL/RR wear percentages, surface & carcass temperatures, PSI, and compound age.',
    defaultW: 4,
    defaultH: 3,
    minW: 3,
    minH: 2,
    defaultConfig: { wearTarget: 70, showTemps: true, showPsi: false },
    configFields: [
      {
        key: 'wearTarget',
        label: 'Wear Alert Threshold',
        kind: 'select',
        options: [
          { value: 60, label: '60% (Aggressive)' },
          { value: 70, label: '70% (Standard)' },
          { value: 80, label: '80% (Maximum)' },
        ],
      },
      { key: 'showTemps', label: 'Show Surface / Inner Temps', kind: 'boolean' },
      { key: 'showPsi', label: 'Show Tyre Pressures (PSI)', kind: 'boolean' },
    ],
  },
  'timing-tower': {
    type: 'timing-tower',
    title: 'Live Timing Tower',
    shortTitle: 'Timing Tower',
    category: 'strategy',
    description: 'Live leaderboard with intervals, tyre compounds/ages, pit counts, penalties, and inline Pit-Exit marker.',
    defaultW: 4,
    defaultH: 4,
    minW: 3,
    minH: 3,
    defaultConfig: { scope: 'around', gapMode: 'interval', showPitMarker: true },
    configFields: [
      {
        key: 'scope',
        label: 'Grid Scope',
        kind: 'select',
        options: [
          { value: 'around', label: 'Around You (±4 + P1)' },
          { value: 'top10', label: 'Top 10' },
          { value: 'all', label: 'Full Grid' },
        ],
      },
      {
        key: 'gapMode',
        label: 'Gap Column',
        kind: 'select',
        options: [
          { value: 'interval', label: 'Interval (Ahead)' },
          { value: 'leader', label: 'To Leader' },
        ],
      },
      { key: 'showPitMarker', label: 'Show Inline Pit-Exit Marker', kind: 'boolean' },
    ],
  },
  'pit-exit': {
    type: 'pit-exit',
    title: 'Pit-Exit Rejoin Estimator',
    shortTitle: 'Pit Rejoin',
    category: 'strategy',
    description: 'Projected pit rejoin position, clear-air vs traffic verdict, SC/VSC discount, and pit-loss override.',
    defaultW: 4,
    defaultH: 2,
    minW: 3,
    minH: 2,
    defaultConfig: { pitLossOverride: null },
    configFields: [
      {
        key: 'pitLossOverride',
        label: 'Manual Pit Loss Override (sec, blank = Auto)',
        kind: 'number',
        min: 10,
        max: 40,
        step: 0.5,
        placeholder: 'Auto track default',
      },
    ],
  },
  'lap-time-wear': {
    type: 'lap-time-wear',
    title: 'Lap Time vs. Tyre Wear',
    shortTitle: 'Pace vs Wear',
    category: 'strategy',
    description: 'Completed lap times plotted against tyre wear % per stint, with OLS degradation slope, outlier filter, and live wear cursor.',
    defaultW: 7,
    defaultH: 3,
    minW: 4,
    minH: 2,
    defaultConfig: { scope: 'all', cleanOnly: true, wearMetric: 'max', showTrend: true },
    configFields: [
      {
        key: 'scope',
        label: 'Stint Scope',
        kind: 'select',
        options: [
          { value: 'all', label: 'All Stints' },
          { value: 'current', label: 'Current Stint Only' },
        ],
      },
      {
        key: 'wearMetric',
        label: 'Tyre Wear Axis',
        kind: 'select',
        options: [
          { value: 'max', label: 'Peak Corner Wear (%)' },
          { value: 'avg', label: '4-Corner Average (%)' },
        ],
      },
      { key: 'cleanOnly', label: 'Hide Pit & Slow Outlier Laps', kind: 'boolean' },
      { key: 'showTrend', label: 'Show Linear Degradation Trend', kind: 'boolean' },
    ],
  },
  'stint-strategy': {
    type: 'stint-strategy',
    title: 'Personal Tyre Stints & Lap Table',
    shortTitle: 'Stint Table',
    category: 'strategy',
    description: 'Stint wear rates, estimated laps remaining to target wear, stint sequence bar, and lap-by-lap wear table.',
    defaultW: 12,
    defaultH: 6,
    minW: 6,
    minH: 4,
    defaultConfig: { wearTarget: 70 },
    configFields: [
      {
        key: 'wearTarget',
        label: 'Wear Limit Target',
        kind: 'select',
        options: [
          { value: 60, label: '60%' },
          { value: 70, label: '70%' },
          { value: 80, label: '80%' },
        ],
      },
    ],
  },
  'car-setup': {
    type: 'car-setup',
    title: 'Active Car Setup Strip',
    shortTitle: 'Car Setup',
    category: 'diagnostics',
    description: 'Live active setup readout (wings, differential, brake pressure/bias, and tyre pressures).',
    defaultW: 12,
    defaultH: 2,
    minW: 4,
    minH: 2,
    defaultConfig: {},
    configFields: [],
  },
  'udp-diagnostics': {
    type: 'udp-diagnostics',
    title: 'UDP Ingestion Inspector',
    shortTitle: 'UDP Health',
    category: 'diagnostics',
    description: 'Live UDP port, F1 packet format, packet rate, parse/DB error counters, and per-packet activity chips.',
    defaultW: 12,
    defaultH: 4,
    minW: 4,
    minH: 3,
    defaultConfig: { showAllPackets: false },
    configFields: [
      { key: 'showAllPackets', label: 'Show All 16 F1 Packet Types', kind: 'boolean' },
    ],
  },
};

export const WIDGET_LIST: WidgetDefinition[] = Object.values(WIDGET_REGISTRY);

export function rectsOverlap(
  a: { x: number; y: number; w: number; h: number },
  b: { x: number; y: number; w: number; h: number },
): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

/** Find the first free grid slot (x, y) for a widget of size (w, h) inside gridCols x maxRows. */
export function findOpenGridSlot(
  existing: PitWallWidgetPlacement[],
  w: number,
  h: number,
  gridCols: number,
  fitMode: 'fit' | 'scroll',
  gridRows: number,
): { x: number; y: number; w: number; h: number } {
  const clampedW = Math.min(w, gridCols);
  const clampedH = fitMode === 'fit' ? Math.min(h, gridRows) : h;
  const maxSearchRows = fitMode === 'fit' ? Math.max(0, gridRows - clampedH) : 60;

  for (let y = 0; y <= maxSearchRows; y++) {
    for (let x = 0; x <= gridCols - clampedW; x++) {
      const candidate = { x, y, w: clampedW, h: clampedH };
      if (!existing.some((item) => rectsOverlap(candidate, item))) {
        return candidate;
      }
    }
  }

  // In fit mode if grid is completely full, try placing in bottom-left; in scroll mode append below lowest widget
  if (fitMode === 'scroll') {
    const maxY = existing.reduce((acc, item) => Math.max(acc, item.y + item.h), 0);
    return { x: 0, y: maxY, w: clampedW, h: clampedH };
  }
  return { x: 0, y: Math.max(0, gridRows - clampedH), w: clampedW, h: clampedH };
}
