/**
 * Browser-only fetch + EventSource interceptor activated strictly when
 * `import.meta.env.VITE_STATIC_DEMO === '1'`.
 *
 * Serves pre-exported static JSON/CSV assets from `${BASE_URL}demo-data/`,
 * replays the looping Silverstone telemetry stream completely inside the
 * visitor's tab (zero server bandwidth after initial load, auto-paused while
 * the tab is hidden), and evaluates What-If strategy simulations + 2-lap
 * comparisons locally at 0 ms network latency.
 */

import {
  compareTwoLapsClient,
  type ExportedCarStateSample,
  type ExportedTelemetryFrame,
  type LapCompareMeta,
} from './lapCompare';
import {
  simulateCustomStrategyClient,
  type StrategyContext,
  type StrategyForecastBase,
  type StrategySimulateRequest,
} from './strategySim';

const DEL_SENTINEL = '__DEL__';
const READONLY_DETAIL = 'Read-only demo mode — edits, uploads, and capture downloads are disabled.';

interface DemoMeta {
  featured_session_id: number | null;
  featured_track_id: number | null;
  broadcast_capture: string;
  game_track_id_to_id: Record<string, number>;
}

interface LiveStreamBundle {
  version: number;
  hz: number;
  playback_speed: number;
  duration_sec: number;
  frame_count: number;
  strategy_every: number;
  filename: string;
  session_db_id: number | null;
  track_db_id: number | null;
  base: Record<string, unknown>;
  frames: unknown[];
  strategies: Record<string, unknown>[];
}

const SESSION_STATIC_ENDPOINTS: Record<string, string> = {
  participants: 'participants.json',
  setups: 'setups.json',
  stints: 'stints.json',
  laps: 'laps.json',
  results: 'results.json',
  positions: 'positions.json',
  events: 'events.json',
  metrics: 'metrics.json',
  'power-fuel': 'power-fuel.json',
  'pace-analysis': 'pace-analysis.json',
  'tyre-thermal': 'tyre-thermal.json',
  'strategy/forecast': 'strategy-forecast.json',
};

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function deepClone<T>(val: T): T {
  if (typeof structuredClone === 'function') {
    return structuredClone(val);
  }
  return JSON.parse(JSON.stringify(val)) as T;
}

function applyPatch(prev: unknown, patch: unknown): unknown {
  if (isPlainObject(patch) && '__arr' in patch && Array.isArray(prev)) {
    const next = prev.slice();
    const edits = patch.__arr;
    if (isPlainObject(edits)) {
      for (const [idxStr, sub] of Object.entries(edits)) {
        const idx = Number(idxStr);
        if (Number.isInteger(idx) && idx >= 0 && idx < next.length) {
          next[idx] = applyPatch(next[idx], sub);
        }
      }
    }
    return next;
  }
  if (isPlainObject(prev) && isPlainObject(patch)) {
    const next: Record<string, unknown> = { ...prev };
    for (const [k, v] of Object.entries(patch)) {
      if (v === DEL_SENTINEL) {
        delete next[k];
      } else if (k in next) {
        next[k] = applyPatch(next[k], v);
      } else {
        next[k] = v;
      }
    }
    return next;
  }
  return patch;
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}

function withAbort<T>(promise: Promise<T>, signal?: AbortSignal | null): Promise<T> {
  if (!signal) return promise;
  if (signal.aborted) {
    return Promise.reject(new DOMException('The operation was aborted.', 'AbortError'));
  }
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      reject(new DOMException('The operation was aborted.', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
    promise.then(
      (val) => {
        signal.removeEventListener('abort', onAbort);
        resolve(val);
      },
      (err) => {
        signal.removeEventListener('abort', onAbort);
        reject(err);
      },
    );
  });
}

function resolveDataBaseUrl(): string {
  const base = import.meta.env.BASE_URL || './';
  const resolved = new URL(base, window.location.href);
  if (!resolved.pathname.endsWith('/')) {
    resolved.pathname += '/';
  }
  return `${resolved.href}demo-data/`;
}

let installed = false;

export function installStaticDemo(): void {
  if (installed) return;
  installed = true;

  const nativeFetch = window.fetch.bind(window);
  const NativeEventSource = window.EventSource;
  const dataBase = resolveDataBaseUrl();
  const jsonCache = new Map<string, Promise<unknown>>();

  const loadJson = <T = unknown>(relPath: string, signal?: AbortSignal | null): Promise<T> => {
    let entry = jsonCache.get(relPath);
    if (!entry) {
      entry = nativeFetch(`${dataBase}${relPath}`).then((res) => {
        if (!res.ok) {
          jsonCache.delete(relPath);
          const err = new Error(`Missing demo asset ${relPath} (HTTP ${res.status})`) as Error & {
            status?: number;
          };
          err.status = res.status;
          throw err;
        }
        return res.json();
      });
      jsonCache.set(relPath, entry);
    }
    return withAbort(entry as Promise<T>, signal);
  };

  // Shared in-browser replay state across active EventSource listeners and /api/live/* polling
  let streamBundle: LiveStreamBundle | null = null;
  let cursorIdx = 0;
  let currentSnap: Record<string, unknown> | null = null;
  let replayTimer: number | null = null;
  const subscribers = new Set<(serialized: string) => void>();

  const emitCurrent = () => {
    if (!currentSnap || subscribers.size === 0) return;
    const serialized = JSON.stringify(currentSnap);
    for (const cb of subscribers) {
      cb(serialized);
    }
  };

  const advanceReplay = () => {
    if (!streamBundle || streamBundle.frames.length === 0) return;
    if (document.visibilityState === 'hidden') return;
    const nextIdx = (cursorIdx + 1) % streamBundle.frames.length;
    if (nextIdx === 0 || !currentSnap) {
      currentSnap = deepClone(streamBundle.base);
      cursorIdx = 0;
    } else {
      currentSnap = applyPatch(currentSnap, streamBundle.frames[nextIdx]) as Record<string, unknown>;
      cursorIdx = nextIdx;
    }
    emitCurrent();
  };

  const stopReplayTimer = () => {
    if (replayTimer !== null) {
      window.clearInterval(replayTimer);
      replayTimer = null;
    }
  };

  const ensureReplayTimer = () => {
    if (replayTimer !== null || subscribers.size === 0 || !streamBundle) return;
    if (document.visibilityState === 'hidden') return;
    const effectiveHz = Math.max(1, streamBundle.hz * (streamBundle.playback_speed || 1));
    replayTimer = window.setInterval(advanceReplay, Math.round(1000 / effectiveHz));
  };

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      stopReplayTimer();
    } else if (subscribers.size > 0 && streamBundle) {
      emitCurrent();
      ensureReplayTimer();
    }
  });

  const ensureStreamLoaded = async (signal?: AbortSignal | null): Promise<LiveStreamBundle> => {
    const bundle = await loadJson<LiveStreamBundle>('live/stream.json', signal);
    if (!streamBundle) {
      streamBundle = bundle;
      cursorIdx = 0;
      currentSnap = deepClone(bundle.base);
    }
    return bundle;
  };

  const getCurrentStrategy = async (signal?: AbortSignal | null) => {
    const bundle = await ensureStreamLoaded(signal);
    if (!bundle.strategies || bundle.strategies.length === 0) {
      return { active: false, is_race: false };
    }
    const step = Math.max(1, bundle.strategy_every || 1);
    const sIdx = Math.min(bundle.strategies.length - 1, Math.floor(cursorIdx / step));
    return bundle.strategies[sIdx];
  };

  async function handleApiRequest(
    apiPath: string,
    search: URLSearchParams,
    method: string,
    bodyText: string | null,
    signal?: AbortSignal | null,
  ): Promise<Response> {
    try {
      // Allow stateless client-side What-If simulation
      const simMatch = /^\/api\/sessions\/(\d+)\/strategy\/simulate$/.exec(apiPath);
      if (simMatch && method === 'POST') {
        const sid = simMatch[1];
        const payload: StrategySimulateRequest = bodyText ? JSON.parse(bodyText) : {};
        const [base, ctx] = await Promise.all([
          loadJson<StrategyForecastBase>(`sessions/${sid}/strategy-forecast.json`, signal),
          loadJson<StrategyContext>(`sessions/${sid}/strategy-context.json`, signal),
        ]);
        return jsonResponse(simulateCustomStrategyClient(base, ctx, payload));
      }

      // Lock all other mutating routes and capture archive downloads
      if (method !== 'GET' && method !== 'HEAD') {
        return jsonResponse({ detail: READONLY_DETAIL }, 403);
      }
      if (/^\/api\/captures\/.+\/download$/.test(apiPath)) {
        return jsonResponse({ detail: READONLY_DETAIL }, 403);
      }

      if (apiPath === '/api/health') {
        return jsonResponse(await loadJson('health.json', signal));
      }
      if (apiPath === '/api/status') {
        const baseStatus = deepClone(
          await loadJson<Record<string, unknown>>('status.json', signal),
        );
        if (currentSnap && isPlainObject(baseStatus.replay) && isPlainObject(currentSnap.replay)) {
          baseStatus.replay = { ...baseStatus.replay, ...currentSnap.replay };
        }
        return jsonResponse(baseStatus);
      }
      if (apiPath === '/api/listener/settings') {
        return jsonResponse(await loadJson('listener-settings.json', signal));
      }
      if (apiPath === '/api/captures') {
        return jsonResponse(await loadJson('captures.json', signal));
      }
      if (apiPath === '/api/pitwall/layouts') {
        return jsonResponse(await loadJson('pitwall-layouts.json', signal));
      }
      if (apiPath === '/api/seasons') {
        return jsonResponse(await loadJson('seasons.json', signal));
      }
      if (apiPath === '/api/tracks') {
        return jsonResponse(await loadJson('tracks.json', signal));
      }
      if (apiPath === '/api/sessions') {
        return jsonResponse(await loadJson('sessions.json', signal));
      }
      if (apiPath === '/api/live/replay/captures') {
        return jsonResponse(await loadJson('live/replay-captures.json', signal));
      }
      if (apiPath === '/api/live/replay/laps') {
        return jsonResponse(await loadJson('live/replay-laps.json', signal));
      }
      if (apiPath === '/api/live') {
        await ensureStreamLoaded(signal);
        return jsonResponse(currentSnap ?? { source: 'idle' });
      }
      if (apiPath === '/api/live/strategy') {
        return jsonResponse(await getCurrentStrategy(signal));
      }
      if (apiPath === '/api/live/pitwall') {
        const meta = await loadJson<DemoMeta>('meta.json', signal);
        const sid = search.get('session_id') ?? String(meta.featured_session_id ?? '');
        if (!sid) return jsonResponse({ detail: 'No session available' }, 404);
        return jsonResponse(await loadJson(`sessions/${sid}/live-pitwall.json`, signal));
      }
      if (apiPath === '/api/live/track-outline') {
        const meta = await loadJson<DemoMeta>('meta.json', signal);
        const trackIdParam = search.get('track_id');
        const gameTrackParam = search.get('game_track_id');
        const resolvedId =
          trackIdParam ?? (gameTrackParam ? String(meta.game_track_id_to_id[gameTrackParam] ?? '') : '');
        if (resolvedId) {
          return jsonResponse(await loadJson(`tracks/${resolvedId}/outline.json`, signal));
        }
        return jsonResponse(await loadJson('live/track-outline.json', signal));
      }

      const trackOutlineMatch = /^\/api\/tracks\/(\d+)\/outline$/.exec(apiPath);
      if (trackOutlineMatch) {
        return jsonResponse(await loadJson(`tracks/${trackOutlineMatch[1]}/outline.json`, signal));
      }

      const trackMatch = /^\/api\/tracks\/(\d+)$/.exec(apiPath);
      if (trackMatch) {
        return jsonResponse(await loadJson(`tracks/${trackMatch[1]}.json`, signal));
      }

      const boostMatch = /^\/api\/sessions\/(\d+)\/boost-analysis$/.exec(apiPath);
      if (boostMatch) {
        const sid = boostMatch[1];
        const mode = search.get('mode') === 'attack' ? 'attack' : 'lap_time';
        const budget = search.get('budget') === 'push' ? 'push' : 'neutral';
        const lapId = search.get('lap_id');
        const baseBoost = await loadJson<Record<string, unknown>>(
          `sessions/${sid}/boost-${mode}-${budget}.json`,
          signal,
        );
        if (lapId) {
          try {
            const overrides = await loadJson<Record<string, Record<string, unknown>>>(
              `sessions/${sid}/boost-lap-overrides.json`,
              signal,
            );
            const patch = overrides[`${mode}|${budget}|${lapId}`];
            if (patch) {
              return jsonResponse({ ...baseBoost, ...patch });
            }
          } catch {
            // Fall back cleanly to aggregate session boost report
          }
        }
        return jsonResponse(baseBoost);
      }

      const exportMatch = /^\/api\/sessions\/(\d+)\/export$/.exec(apiPath);
      if (exportMatch) {
        return nativeFetch(`${dataBase}sessions/${exportMatch[1]}/export.csv`, { signal });
      }

      const sessSubMatch = /^\/api\/sessions\/(\d+)\/(.+)$/.exec(apiPath);
      if (sessSubMatch) {
        const [, sid, sub] = sessSubMatch;
        const fname = SESSION_STATIC_ENDPOINTS[sub];
        if (fname) {
          return jsonResponse(await loadJson(`sessions/${sid}/${fname}`, signal));
        }
      }

      if (apiPath === '/api/laps/compare') {
        const lapA = search.get('lap_a');
        const lapB = search.get('lap_b');
        if (!lapA || !lapB) {
          return jsonResponse({ detail: 'lap_a and lap_b are required' }, 400);
        }
        const stepM = Number(search.get('step_m') ?? '10');
        const includeCarState = search.get('include_car_state') === 'true';
        const lapMeta = await loadJson<Record<string, LapCompareMeta>>('laps/meta.json', signal);
        const metaA = lapMeta[lapA];
        const metaB = lapMeta[lapB];
        if (!metaA || !metaB) {
          return jsonResponse({ detail: 'One or both laps were not found' }, 404);
        }
        const [rawFramesA, rawFramesB, rawCarStateA, rawCarStateB] = await Promise.all([
          loadJson<ExportedTelemetryFrame[]>(`laps/${lapA}/telemetry.json`, signal),
          loadJson<ExportedTelemetryFrame[]>(`laps/${lapB}/telemetry.json`, signal),
          includeCarState
            ? loadJson<ExportedCarStateSample[]>(`laps/${lapA}/car-state.json`, signal)
            : Promise.resolve([]),
          includeCarState
            ? loadJson<ExportedCarStateSample[]>(`laps/${lapB}/car-state.json`, signal)
            : Promise.resolve([]),
        ]);
        const result = compareTwoLapsClient({
          metaA,
          metaB,
          rawFramesA,
          rawFramesB,
          rawCarStateA,
          rawCarStateB,
          stepM,
          includeCarState,
        });
        if ('error' in result) {
          return jsonResponse({ detail: result.error }, result.status);
        }
        return jsonResponse(result.data);
      }

      const lapTelemMatch = /^\/api\/laps\/(\d+)\/telemetry$/.exec(apiPath);
      if (lapTelemMatch) {
        return jsonResponse(await loadJson(`laps/${lapTelemMatch[1]}/telemetry.json`, signal));
      }

      const lapCsMatch = /^\/api\/laps\/(\d+)\/car-state$/.exec(apiPath);
      if (lapCsMatch) {
        return jsonResponse(await loadJson(`laps/${lapCsMatch[1]}/car-state.json`, signal));
      }

      return jsonResponse({ detail: `Not available in static demo: ${apiPath}` }, 404);
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') {
        throw err;
      }
      const status = (err as { status?: number })?.status ?? 500;
      return jsonResponse(
        { detail: err instanceof Error ? err.message : 'Static demo request failed' },
        status,
      );
    }
  }

  window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl =
      typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const parsed = new URL(rawUrl, window.location.href);
    const apiIdx = parsed.pathname.indexOf('/api/');
    if (apiIdx === -1) {
      return nativeFetch(input, init);
    }
    const apiPath = parsed.pathname.slice(apiIdx);
    const method = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase();
    const signal = init?.signal ?? (input instanceof Request ? input.signal : undefined);

    let bodyText: string | null = null;
    if (init?.body !== undefined && init.body !== null) {
      bodyText = typeof init.body === 'string' ? init.body : String(init.body);
    } else if (input instanceof Request && method !== 'GET' && method !== 'HEAD') {
      bodyText = await input.clone().text();
    }

    return handleApiRequest(apiPath, parsed.searchParams, method, bodyText, signal);
  };

  class StaticDemoEventSource extends EventTarget {
    static readonly CONNECTING = 0 as const;
    static readonly OPEN = 1 as const;
    static readonly CLOSED = 2 as const;
    readonly CONNECTING = 0 as const;
    readonly OPEN = 1 as const;
    readonly CLOSED = 2 as const;

    readonly url: string;
    readonly withCredentials = false;
    readyState: number = StaticDemoEventSource.CONNECTING;
    onopen: ((this: EventSource, ev: Event) => unknown) | null = null;
    onmessage: ((this: EventSource, ev: MessageEvent) => unknown) | null = null;
    onerror: ((this: EventSource, ev: Event) => unknown) | null = null;

    private readonly listener: (serialized: string) => void;
    private closed = false;

    constructor(url: string | URL) {
      super();
      this.url = typeof url === 'string' ? url : url.href;
      const self = this as unknown as EventSource;
      this.listener = (serialized: string) => {
        if (this.closed) return;
        const ev = new MessageEvent('message', { data: serialized });
        this.onmessage?.call(self, ev);
        this.dispatchEvent(ev);
      };

      void ensureStreamLoaded()
        .then(() => {
          if (this.closed) return;
          this.readyState = StaticDemoEventSource.OPEN;
          const openEv = new Event('open');
          this.onopen?.call(self, openEv);
          this.dispatchEvent(openEv);
          subscribers.add(this.listener);
          if (currentSnap) {
            this.listener(JSON.stringify(currentSnap));
          }
          ensureReplayTimer();
        })
        .catch(() => {
          if (this.closed) return;
          const errEv = new Event('error');
          this.onerror?.call(self, errEv);
          this.dispatchEvent(errEv);
        });
    }

    close(): void {
      if (this.closed) return;
      this.closed = true;
      this.readyState = StaticDemoEventSource.CLOSED;
      subscribers.delete(this.listener);
      if (subscribers.size === 0) {
        stopReplayTimer();
      }
    }
  }

  const ProxiedEventSource = function (
    url: string | URL,
    eventSourceInitDict?: EventSourceInit,
  ): EventSource {
    const parsed = new URL(typeof url === 'string' ? url : url.href, window.location.href);
    if (parsed.pathname.includes('/api/live/stream')) {
      return new StaticDemoEventSource(url) as unknown as EventSource;
    }
    return new NativeEventSource(url, eventSourceInitDict);
  } as unknown as typeof EventSource;

  Object.assign(ProxiedEventSource, {
    CONNECTING: 0,
    OPEN: 1,
    CLOSED: 2,
    prototype: NativeEventSource.prototype,
  });

  window.EventSource = ProxiedEventSource;
}
