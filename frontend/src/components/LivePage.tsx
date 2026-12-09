import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLiveTelemetry } from '../hooks/useLiveTelemetry';
import { usePitWallLayouts } from '../hooks/usePitWallLayouts';
import { LiveSafetyCarBanner } from './LiveRaceStrategy';
import { PitWallTopBar } from './pitwall/PitWallTopBar';
import { PitWallGrid } from './pitwall/PitWallGrid';
import { PitWallWidgetRenderer } from './pitwall/PitWallAtomicWidgets';
import {
  AddWidgetDialog,
  PageSettingsDialog,
  WidgetSettingsDialog,
} from './pitwall/PitWallModals';
import {
  SAMPLE_PREVIEW_SNAPSHOT,
  SAMPLE_PREVIEW_TRACE,
} from './pitwall/samplePreviewData';
import { WIDGET_REGISTRY, findOpenGridSlot } from './pitwall/widgetRegistry';
import type {
  PitWallWidgetPlacement,
  PitWallWidgetType,
  SessionData,
} from '../types';
import './LivePage.css';

interface LivePageProps {
  selectedLapId: number | null;
  latestSession: SessionData | null;
  demoMode?: boolean;
  fullBleed: boolean;
  onToggleFullBleed: () => void;
  onOpenConnectionSettings: () => void;
}

const ACTIVE_PAGE_STORAGE_KEY = 'f1_pitwall_active_page_slug_v1';

export function LivePage({
  selectedLapId,
  latestSession,
  demoMode = false,
  fullBleed,
  onToggleFullBleed,
  onOpenConnectionSettings,
}: LivePageProps) {
  const { live, streamState, trace, resetTrace } = useLiveTelemetry();
  const {
    layouts,
    loading: layoutsLoading,
    saving,
    error: layoutsError,
    createLayout,
    updateLayout,
    deleteLayout,
    importLayouts,
    resetDefaults,
  } = usePitWallLayouts(demoMode);

  const [activeLayoutId, setActiveLayoutId] = useState<number | null>(null);
  const [editMode, setEditMode] = useState<boolean>(false);
  const [previewEnabled, setPreviewEnabled] = useState<boolean>(false);
  const [pageDialogMode, setPageDialogMode] = useState<'create' | 'edit' | null>(null);
  const [addWidgetOpen, setAddWidgetOpen] = useState<boolean>(false);
  const [editingWidget, setEditingWidget] = useState<PitWallWidgetPlacement | null>(null);

  const lastAutoSwitchedKeyRef = useRef<string | null>(null);

  // Pick initial active layout (restoring last viewed page slug if still present)
  useEffect(() => {
    if (layouts.length === 0) return;
    if (activeLayoutId !== null && layouts.some((l) => l.id === activeLayoutId)) return;
    let savedSlug: string | null = null;
    try {
      savedSlug = window.localStorage.getItem(ACTIVE_PAGE_STORAGE_KEY);
    } catch {
      savedSlug = null;
    }
    const matched = savedSlug ? layouts.find((l) => l.slug === savedSlug) : null;
    setActiveLayoutId((matched ?? layouts[0]).id);
  }, [layouts, activeLayoutId]);

  const activeLayout = useMemo(
    () => layouts.find((l) => l.id === activeLayoutId) ?? layouts[0] ?? null,
    [layouts, activeLayoutId],
  );

  // Persist user's active tab selection across refreshes
  const handleSelectLayout = useCallback(
    (layoutId: number) => {
      setActiveLayoutId(layoutId);
      const target = layouts.find((l) => l.id === layoutId);
      if (target) {
        try {
          window.localStorage.setItem(ACTIVE_PAGE_STORAGE_KEY, target.slug);
        } catch {
          // ignore
        }
      }
    },
    [layouts],
  );

  // Optional Session-Type Auto-Switch (triggers once per new session UID + category when not editing)
  useEffect(() => {
    if (editMode || !live || live.source === 'idle' || layouts.length === 0) return;
    const category = live.session?.session_category;
    const sessionUid = live.session?.session_uid || live.session?.track_name;
    if (!category || !sessionUid) return;

    const switchKey = `${sessionUid}:${category}`;
    if (lastAutoSwitchedKeyRef.current === switchKey) return;

    const matchingPage = layouts.find((l) => l.auto_switch_rule === category);
    if (matchingPage) {
      lastAutoSwitchedKeyRef.current = switchKey;
      setActiveLayoutId(matchingPage.id);
    }
  }, [live, layouts, editMode]);

  // Turn off sample preview automatically when leaving Edit mode or when real telemetry arrives
  useEffect(() => {
    if (!editMode || (live && live.source !== 'idle')) {
      setPreviewEnabled(false);
    }
  }, [editMode, live]);

  const effectiveLive =
    previewEnabled && (!live || live.source === 'idle') ? SAMPLE_PREVIEW_SNAPSHOT : live;
  const effectiveTrace =
    previewEnabled && (!live || live.source === 'idle') ? SAMPLE_PREVIEW_TRACE : trace;

  const inspectSessionId = live?.session?.session_db_id ?? latestSession?.id ?? null;
  const inspectSessionLabel =
    live?.session?.track_name && live.source !== 'idle'
      ? live.session.track_name
      : latestSession
        ? latestSession.custom_name || latestSession.track_name
        : null;

  const handleWidgetsChange = useCallback(
    (nextWidgets: PitWallWidgetPlacement[]) => {
      if (!activeLayout) return;
      void updateLayout(activeLayout.id, { widgets: nextWidgets }, { debounceMs: 250 });
    },
    [activeLayout, updateLayout],
  );

  const handleAddWidget = useCallback(
    (type: PitWallWidgetType) => {
      if (!activeLayout) return;
      const def = WIDGET_REGISTRY[type];
      const slot = findOpenGridSlot(
        activeLayout.widgets,
        def.defaultW,
        def.defaultH,
        activeLayout.grid_cols,
        activeLayout.fit_mode,
        activeLayout.grid_rows,
      );
      const nextWidget: PitWallWidgetPlacement = {
        id: `${type}-${Date.now().toString(36)}`,
        type,
        x: slot.x,
        y: slot.y,
        w: slot.w,
        h: slot.h,
        config: { ...def.defaultConfig },
      };
      void updateLayout(activeLayout.id, {
        widgets: [...activeLayout.widgets, nextWidget],
      });
    },
    [activeLayout, updateLayout],
  );

  const handleSaveWidgetSettings = useCallback(
    (widgetId: string, patch: { w: number; h: number; config: Record<string, unknown> }) => {
      if (!activeLayout) return;
      const next = activeLayout.widgets.map((w) =>
        w.id === widgetId ? { ...w, w: patch.w, h: patch.h, config: patch.config } : w,
      );
      void updateLayout(activeLayout.id, { widgets: next });
    },
    [activeLayout, updateLayout],
  );

  const handleRemoveWidget = useCallback(
    (widgetId: string) => {
      if (!activeLayout) return;
      const next = activeLayout.widgets.filter((w) => w.id !== widgetId);
      void updateLayout(activeLayout.id, { widgets: next });
    },
    [activeLayout, updateLayout],
  );

  const handleToggleFitMode = useCallback(() => {
    if (!activeLayout) return;
    const nextFit: 'fit' | 'scroll' = activeLayout.fit_mode === 'fit' ? 'scroll' : 'fit';
    void updateLayout(activeLayout.id, { fit_mode: nextFit });
  }, [activeLayout, updateLayout]);

  const existingWidgetTypes = useMemo(
    () => new Set((activeLayout?.widgets ?? []).map((w) => w.type)),
    [activeLayout],
  );

  const isFitMode = (activeLayout?.fit_mode ?? 'fit') === 'fit';

  return (
    <div
      className={`live-pitwall-shell ${isFitMode ? 'shell-fit-viewport' : 'shell-scroll-viewport'} ${
        fullBleed ? 'is-full-bleed' : ''
      }`}
    >
      <PitWallTopBar
        live={live}
        streamState={streamState}
        layouts={layouts}
        activeLayout={activeLayout}
        editMode={editMode}
        fullBleed={fullBleed}
        previewEnabled={previewEnabled}
        demoMode={demoMode}
        saving={saving}
        selectedLapId={selectedLapId}
        inspectSessionId={inspectSessionId}
        inspectSessionLabel={inspectSessionLabel}
        onSelectLayout={handleSelectLayout}
        onOpenNewPage={() => setPageDialogMode('create')}
        onOpenPageSettings={() => setPageDialogMode('edit')}
        onOpenAddWidget={() => setAddWidgetOpen(true)}
        onToggleEditMode={() => setEditMode((v) => !v)}
        onToggleFitMode={handleToggleFitMode}
        onToggleFullBleed={onToggleFullBleed}
        onTogglePreview={() => setPreviewEnabled((v) => !v)}
        onOpenConnectionSettings={onOpenConnectionSettings}
        onResetTrace={resetTrace}
      />

      {layoutsError && (
        <div className="pw-inline-error" role="status">
          Layout sync notice: {layoutsError}
        </div>
      )}

      {/* Calm high-priority Safety Car / VSC / Formation / Yellow Flag alert strip */}
      <LiveSafetyCarBanner live={effectiveLive} />

      {/* Freeform Grid Canvas */}
      {layoutsLoading && !activeLayout ? (
        <div className="empty-state-panel">
          <h2>Loading Pit Wall Layouts…</h2>
        </div>
      ) : activeLayout ? (
        <PitWallGrid
          widgets={activeLayout.widgets}
          gridCols={activeLayout.grid_cols}
          gridRows={activeLayout.grid_rows}
          fitMode={activeLayout.fit_mode}
          editMode={editMode}
          onWidgetsChange={handleWidgetsChange}
          onOpenWidgetSettings={(w) => setEditingWidget(w)}
          onRemoveWidget={handleRemoveWidget}
          onRequestAddWidget={() => {
            setEditMode(true);
            setAddWidgetOpen(true);
          }}
          renderWidget={(widget) => (
            <PitWallWidgetRenderer
              widget={widget}
              live={effectiveLive}
              trace={effectiveTrace}
            />
          )}
        />
      ) : null}

      {/* Native <dialog> Modals */}
      <AddWidgetDialog
        open={addWidgetOpen}
        existingTypes={existingWidgetTypes}
        onAdd={handleAddWidget}
        onClose={() => setAddWidgetOpen(false)}
      />

      <WidgetSettingsDialog
        widget={editingWidget}
        gridCols={activeLayout?.grid_cols ?? 12}
        gridRows={activeLayout?.grid_rows ?? 8}
        fitMode={activeLayout?.fit_mode ?? 'fit'}
        onSave={handleSaveWidgetSettings}
        onRemove={handleRemoveWidget}
        onClose={() => setEditingWidget(null)}
      />

      <PageSettingsDialog
        mode={pageDialogMode}
        activeLayout={activeLayout}
        allLayouts={layouts}
        onCreate={async (input) => {
          const created = await createLayout(input);
          if (created) {
            handleSelectLayout(created.id);
            setEditMode(true);
          }
        }}
        onUpdate={async (id, input) => {
          await updateLayout(id, input);
        }}
        onDelete={async (id) => {
          const ok = await deleteLayout(id);
          if (ok) setActiveLayoutId(null);
        }}
        onImport={async (items, overwrite) => {
          const res = await importLayouts(items, overwrite);
          if (res?.layouts?.[0]) {
            handleSelectLayout(res.layouts[0].id);
          }
        }}
        onResetDefaults={async () => {
          const next = await resetDefaults(false);
          if (next?.[0]) handleSelectLayout(next[0].id);
        }}
        onClose={() => setPageDialogMode(null)}
      />
    </div>
  );
}
