import { useCallback, useEffect, useRef, useState } from 'react';
import {
  API_BASE,
  type PitWallLayoutData,
  type PitWallWidgetPlacement,
} from '../types';

const STORAGE_CACHE_KEY = 'f1_pitwall_layouts_cache_v1';
const DEMO_STORAGE_KEY = 'f1_pitwall_demo_layouts_v1';

export interface CreatePitWallLayoutInput {
  name: string;
  slug?: string | null;
  description?: string | null;
  fit_mode?: 'fit' | 'scroll';
  auto_switch_rule?: 'race' | 'quali' | 'practice' | 'time_trial' | null;
  grid_cols?: number;
  grid_rows?: number;
  sort_order?: number | null;
  widgets?: PitWallWidgetPlacement[];
}

export interface UpdatePitWallLayoutInput {
  name?: string;
  description?: string | null;
  fit_mode?: 'fit' | 'scroll';
  auto_switch_rule?: 'race' | 'quali' | 'practice' | 'time_trial' | null;
  clear_auto_switch_rule?: boolean;
  grid_cols?: number;
  grid_rows?: number;
  sort_order?: number;
  widgets?: PitWallWidgetPlacement[];
}

function readCachedLayouts(key = STORAGE_CACHE_KEY): PitWallLayoutData[] {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function writeCachedLayouts(layouts: PitWallLayoutData[], key = STORAGE_CACHE_KEY): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(layouts));
  } catch {
    // Ignore storage quota or private-mode errors
  }
}

function applyLocalUpdate(
  prev: PitWallLayoutData[],
  layoutId: number,
  input: UpdatePitWallLayoutInput,
): PitWallLayoutData[] {
  return prev.map((item) => {
    if (item.id !== layoutId) {
      if (input.auto_switch_rule && item.auto_switch_rule === input.auto_switch_rule) {
        return { ...item, auto_switch_rule: null };
      }
      return item;
    }
    return {
      ...item,
      name: input.name !== undefined ? input.name : item.name,
      description: input.description !== undefined ? input.description : item.description,
      fit_mode: input.fit_mode !== undefined ? input.fit_mode : item.fit_mode,
      grid_cols: input.grid_cols !== undefined ? input.grid_cols : item.grid_cols,
      grid_rows: input.grid_rows !== undefined ? input.grid_rows : item.grid_rows,
      sort_order: input.sort_order !== undefined ? input.sort_order : item.sort_order,
      auto_switch_rule: input.clear_auto_switch_rule
        ? null
        : input.auto_switch_rule !== undefined
          ? input.auto_switch_rule
          : item.auto_switch_rule,
      widgets: input.widgets !== undefined ? input.widgets : item.widgets,
    };
  });
}

export function usePitWallLayouts(demoMode = false) {
  const storageKey = demoMode ? DEMO_STORAGE_KEY : STORAGE_CACHE_KEY;
  const [layouts, setLayouts] = useState<PitWallLayoutData[]>(() => readCachedLayouts(storageKey));
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const saveTimerRef = useRef<number | null>(null);

  const persistCache = useCallback(
    (next: PitWallLayoutData[]) => {
      setLayouts(next);
      writeCachedLayouts(next, storageKey);
    },
    [storageKey],
  );

  const refreshLayouts = useCallback(async (forceServer = false) => {
    if (demoMode && !forceServer) {
      const localDemo = readCachedLayouts(DEMO_STORAGE_KEY);
      if (localDemo.length > 0) {
        setLayouts(localDemo);
        setLoading(false);
        return;
      }
    }
    try {
      const res = await fetch(`${API_BASE}/api/pitwall/layouts`);
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      const data: PitWallLayoutData[] = await res.json();
      if (Array.isArray(data)) {
        persistCache(data);
        setError(null);
      }
    } catch (err) {
      setError((err as Error)?.message || 'Failed to load Pit Wall layouts');
    } finally {
      setLoading(false);
    }
  }, [demoMode, persistCache]);

  useEffect(() => {
    void refreshLayouts();
    return () => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current);
      }
    };
  }, [refreshLayouts]);

  const createLayout = useCallback(
    async (input: CreatePitWallLayoutInput): Promise<PitWallLayoutData | null> => {
      if (demoMode) {
        const nowIso = new Date().toISOString();
        let created: PitWallLayoutData | null = null;
        setLayouts((prev) => {
          const nextId = Math.max(1000, ...prev.map((l) => l.id)) + 1;
          const slugBase = (input.slug || input.name || `page-${nextId}`)
            .toLowerCase()
            .replace(/[^a-z0-9]+/g, '-')
            .replace(/^-|-$/g, '') || `page-${nextId}`;
          created = {
            id: nextId,
            slug: `${slugBase}-${nextId}`,
            name: input.name,
            description: input.description ?? null,
            fit_mode: input.fit_mode ?? 'fit',
            auto_switch_rule: input.auto_switch_rule ?? null,
            grid_cols: input.grid_cols ?? 12,
            grid_rows: input.grid_rows ?? 8,
            sort_order: input.sort_order ?? prev.length,
            is_builtin: false,
            widgets: input.widgets ?? [],
            created_at: nowIso,
            updated_at: nowIso,
          };
          const next = [...prev, created];
          writeCachedLayouts(next, DEMO_STORAGE_KEY);
          return next;
        });
        setError(null);
        return created;
      }

      setSaving(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/pitwall/layouts`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(input),
        });
        if (!res.ok) {
          const msg = await res.text();
          throw new Error(msg || `HTTP ${res.status}`);
        }
        const created: PitWallLayoutData = await res.json();
        await refreshLayouts();
        return created;
      } catch (err) {
        setError((err as Error)?.message || 'Failed to create layout');
        return null;
      } finally {
        setSaving(false);
      }
    },
    [demoMode, refreshLayouts],
  );

  const updateLayout = useCallback(
    async (
      layoutId: number,
      input: UpdatePitWallLayoutInput,
      options?: { debounceMs?: number },
    ): Promise<PitWallLayoutData | null> => {
      let localResult: PitWallLayoutData | null = null;
      setLayouts((prev) => {
        const next = applyLocalUpdate(prev, layoutId, input);
        writeCachedLayouts(next, storageKey);
        localResult = next.find((l) => l.id === layoutId) ?? null;
        return next;
      });

      if (demoMode) {
        setError(null);
        return localResult;
      }

      const doCommit = async (): Promise<PitWallLayoutData | null> => {
        setSaving(true);
        setError(null);
        try {
          const res = await fetch(`${API_BASE}/api/pitwall/layouts/${layoutId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(input),
          });
          if (!res.ok) {
            const msg = await res.text();
            throw new Error(msg || `HTTP ${res.status}`);
          }
          const updated: PitWallLayoutData = await res.json();
          setLayouts((prev) => {
            const next = prev.map((item) => {
              if (item.id === updated.id) return updated;
              if (updated.auto_switch_rule && item.auto_switch_rule === updated.auto_switch_rule) {
                return { ...item, auto_switch_rule: null };
              }
              return item;
            });
            writeCachedLayouts(next, storageKey);
            return next;
          });
          return updated;
        } catch (err) {
          setError((err as Error)?.message || 'Failed to save layout');
          return null;
        } finally {
          setSaving(false);
        }
      };

      const debounceMs = options?.debounceMs ?? 0;
      if (debounceMs > 0) {
        if (saveTimerRef.current !== null) {
          window.clearTimeout(saveTimerRef.current);
        }
        saveTimerRef.current = window.setTimeout(() => {
          saveTimerRef.current = null;
          void doCommit();
        }, debounceMs);
        return null;
      }
      return doCommit();
    },
    [demoMode, storageKey],
  );

  const deleteLayout = useCallback(
    async (layoutId: number): Promise<boolean> => {
      if (demoMode) {
        let removed = false;
        setLayouts((prev) => {
          if (prev.length <= 1) return prev;
          const next = prev.filter((l) => l.id !== layoutId);
          removed = next.length < prev.length;
          writeCachedLayouts(next, DEMO_STORAGE_KEY);
          return next;
        });
        return removed;
      }

      setSaving(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/pitwall/layouts/${layoutId}`, {
          method: 'DELETE',
        });
        if (!res.ok) {
          const msg = await res.text();
          throw new Error(msg || `HTTP ${res.status}`);
        }
        await refreshLayouts();
        return true;
      } catch (err) {
        setError((err as Error)?.message || 'Failed to delete layout');
        return false;
      } finally {
        setSaving(false);
      }
    },
    [demoMode, refreshLayouts],
  );

  const reorderLayouts = useCallback(
    async (layoutIds: number[]): Promise<void> => {
      if (demoMode) {
        setLayouts((prev) => {
          const byId = new Map(prev.map((l) => [l.id, l]));
          const next = layoutIds
            .map((id, idx) => {
              const item = byId.get(id);
              return item ? { ...item, sort_order: idx } : null;
            })
            .filter((x): x is PitWallLayoutData => x !== null);
          writeCachedLayouts(next, DEMO_STORAGE_KEY);
          return next;
        });
        return;
      }

      setSaving(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/pitwall/layouts/reorder`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ layout_ids: layoutIds }),
        });
        if (res.ok) {
          const ordered: PitWallLayoutData[] = await res.json();
          persistCache(ordered);
        }
      } catch (err) {
        setError((err as Error)?.message || 'Failed to reorder layouts');
      } finally {
        setSaving(false);
      }
    },
    [demoMode, persistCache],
  );

  const importLayouts = useCallback(
    async (
      items: CreatePitWallLayoutInput[],
      overwrite = false,
    ): Promise<{ imported_count: number; layouts: PitWallLayoutData[] } | null> => {
      if (demoMode) {
        const nowIso = new Date().toISOString();
        let nextAll: PitWallLayoutData[] = [];
        setLayouts((prev) => {
          let nextId = Math.max(1000, ...prev.map((l) => l.id)) + 1;
          const added: PitWallLayoutData[] = items.map((it, idx) => ({
            id: nextId++,
            slug: it.slug || `imported-${nextId}`,
            name: it.name,
            description: it.description ?? null,
            fit_mode: it.fit_mode ?? 'fit',
            auto_switch_rule: it.auto_switch_rule ?? null,
            grid_cols: it.grid_cols ?? 12,
            grid_rows: it.grid_rows ?? 8,
            sort_order: prev.length + idx,
            is_builtin: false,
            widgets: it.widgets ?? [],
            created_at: nowIso,
            updated_at: nowIso,
          }));
          nextAll = overwrite ? added : [...prev, ...added];
          writeCachedLayouts(nextAll, DEMO_STORAGE_KEY);
          return nextAll;
        });
        return { imported_count: items.length, layouts: nextAll };
      }

      setSaving(true);
      setError(null);
      try {
        const res = await fetch(`${API_BASE}/api/pitwall/layouts/import`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ layouts: items, overwrite }),
        });
        if (!res.ok) {
          const msg = await res.text();
          throw new Error(msg || `HTTP ${res.status}`);
        }
        const data = await res.json();
        await refreshLayouts();
        return data;
      } catch (err) {
        setError((err as Error)?.message || 'Failed to import layouts');
        return null;
      } finally {
        setSaving(false);
      }
    },
    [demoMode, refreshLayouts],
  );

  const resetDefaults = useCallback(
    async (wipeCustom = false): Promise<PitWallLayoutData[] | null> => {
      if (demoMode) {
        try {
          window.localStorage.removeItem(DEMO_STORAGE_KEY);
        } catch {
          // ignore
        }
        await refreshLayouts(true);
        return readCachedLayouts(DEMO_STORAGE_KEY);
      }

      setSaving(true);
      setError(null);
      try {
        const res = await fetch(
          `${API_BASE}/api/pitwall/layouts/reset-defaults?wipe_custom=${wipeCustom ? 'true' : 'false'}`,
          { method: 'POST' },
        );
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const next: PitWallLayoutData[] = await res.json();
        persistCache(next);
        return next;
      } catch (err) {
        setError((err as Error)?.message || 'Failed to reset built-in layouts');
        return null;
      } finally {
        setSaving(false);
      }
    },
    [demoMode, persistCache, refreshLayouts],
  );

  return {
    layouts,
    loading,
    saving,
    error,
    refreshLayouts,
    createLayout,
    updateLayout,
    deleteLayout,
    reorderLayouts,
    importLayouts,
    resetDefaults,
  };
}
