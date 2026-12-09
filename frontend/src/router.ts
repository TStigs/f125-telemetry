import { useEffect, useState } from 'react';

export type SessionTab = 'laps' | 'results' | 'strategy' | 'telemetry' | 'power-fuel' | 'setups';

export type AppRoute =
  | { page: 'sessions' }
  | { page: 'session-detail'; sessionId: number; tab: SessionTab; view?: string }
  | { page: 'tracks' }
  | { page: 'track-detail'; trackId: number }
  | { page: 'live' }
  | { page: 'seasons' };

const VALID_TABS: readonly SessionTab[] = [
  'laps',
  'results',
  'strategy',
  'telemetry',
  'power-fuel',
  'setups',
];

export function parseHashRoute(rawHash: string): AppRoute {
  const withoutHash = rawHash.replace(/^#\/?/, '');
  const [pathPart, queryPart] = withoutHash.split('?', 2);
  const cleaned = pathPart.replace(/\/+$/, '');
  const params = new URLSearchParams(queryPart ?? '');
  const viewParam = params.get('view') || undefined;

  if (!cleaned || cleaned === 'sessions') {
    return { page: 'sessions' };
  }

  const parts = cleaned.split('/').filter(Boolean);
  if (parts[0] === 'live') {
    return { page: 'live' };
  }
  if (parts[0] === 'seasons') {
    return { page: 'seasons' };
  }
  if (parts[0] === 'tracks') {
    if (parts[1]) {
      const id = Number.parseInt(parts[1], 10);
      if (Number.isFinite(id) && id > 0) {
        return { page: 'track-detail', trackId: id };
      }
    }
    return { page: 'tracks' };
  }
  if (parts[0] === 'sessions' && parts[1]) {
    const id = Number.parseInt(parts[1], 10);
    if (Number.isFinite(id) && id > 0) {
      const candidateTab = parts[2] as SessionTab | undefined;
      const tab: SessionTab =
        candidateTab && VALID_TABS.includes(candidateTab) ? candidateTab : 'laps';
      return viewParam
        ? { page: 'session-detail', sessionId: id, tab, view: viewParam }
        : { page: 'session-detail', sessionId: id, tab };
    }
  }

  return { page: 'sessions' };
}

export function buildHash(route: AppRoute): string {
  switch (route.page) {
    case 'sessions':
      return '#/sessions';
    case 'live':
      return '#/live';
    case 'seasons':
      return '#/seasons';
    case 'tracks':
      return '#/tracks';
    case 'track-detail':
      return `#/tracks/${route.trackId}`;
    case 'session-detail': {
      const base =
        route.tab === 'laps'
          ? `#/sessions/${route.sessionId}`
          : `#/sessions/${route.sessionId}/${route.tab}`;
      return route.view ? `${base}?view=${encodeURIComponent(route.view)}` : base;
    }
  }
}

export function navigateTo(route: AppRoute): void {
  const targetHash = buildHash(route);
  if (window.location.hash !== targetHash) {
    window.location.hash = targetHash;
  }
}

export function useHashRoute(): [AppRoute, (route: AppRoute) => void] {
  const [route, setRoute] = useState<AppRoute>(() => parseHashRoute(window.location.hash));

  useEffect(() => {
    const onHashChange = () => {
      setRoute(parseHashRoute(window.location.hash));
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  return [route, navigateTo];
}
