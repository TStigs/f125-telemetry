import { useCallback, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import type { PitWallWidgetPlacement } from '../../types';
import { WIDGET_REGISTRY, rectsOverlap } from './widgetRegistry';
import './PitWallGrid.css';

interface PitWallGridProps {
  widgets: PitWallWidgetPlacement[];
  gridCols: number;
  gridRows: number;
  fitMode: 'fit' | 'scroll';
  editMode: boolean;
  onWidgetsChange: (nextWidgets: PitWallWidgetPlacement[]) => void;
  onOpenWidgetSettings: (widget: PitWallWidgetPlacement) => void;
  onRemoveWidget: (widgetId: string) => void;
  onRequestAddWidget: () => void;
  renderWidget: (widget: PitWallWidgetPlacement) => ReactNode;
}

interface ActiveGesture {
  mode: 'move' | 'resize';
  widgetId: string;
  pointerId: number;
  startClientX: number;
  startClientY: number;
  origX: number;
  origY: number;
  origW: number;
  origH: number;
  colStep: number;
  rowStep: number;
  targetX: number;
  targetY: number;
  targetW: number;
  targetH: number;
  valid: boolean;
}

const GRID_GAP_PX = 10;
const SCROLL_ROW_PX = 82;

function resolveScrollCollisions(
  widgets: PitWallWidgetPlacement[],
  movedId: string,
): PitWallWidgetPlacement[] {
  const result = widgets.map((w) => ({ ...w }));
  // Iteratively push colliding non-moved items downward until no overlaps remain
  let changed = true;
  let guard = 0;
  while (changed && guard < 40) {
    changed = false;
    guard++;
    const sorted = [...result].sort((a, b) => a.y - b.y || a.x - b.x);
    for (let i = 0; i < sorted.length; i++) {
      const a = sorted[i];
      for (let j = i + 1; j < sorted.length; j++) {
        const b = sorted[j];
        if (!rectsOverlap(a, b)) continue;
        // Prefer keeping the actively dragged/resized widget fixed
        if (b.id === movedId && a.id !== movedId) {
          a.y = b.y + b.h;
        } else {
          b.y = a.y + a.h;
        }
        changed = true;
      }
    }
  }
  return result;
}

export function PitWallGrid({
  widgets,
  gridCols,
  gridRows,
  fitMode,
  editMode,
  onWidgetsChange,
  onOpenWidgetSettings,
  onRemoveWidget,
  onRequestAddWidget,
  renderWidget,
}: PitWallGridProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [gesture, setGesture] = useState<ActiveGesture | null>(null);

  const visibleScrollRows = useMemo(() => {
    const maxWidgetBottom = widgets.reduce((acc, w) => Math.max(acc, w.y + w.h), 0);
    const gestureBottom = gesture ? gesture.targetY + gesture.targetH : 0;
    return Math.max(gridRows, maxWidgetBottom + (editMode ? 2 : 0), gestureBottom + 1);
  }, [widgets, gridRows, editMode, gesture]);

  const checkPlacementValid = useCallback(
    (
      widgetId: string,
      cand: { x: number; y: number; w: number; h: number },
      mode: 'move' | 'resize',
    ): boolean => {
      if (cand.x < 0 || cand.y < 0 || cand.x + cand.w > gridCols) return false;
      if (fitMode === 'fit' && cand.y + cand.h > gridRows) return false;
      if (fitMode === 'scroll') return true; // Scroll mode cascades overlaps down cleanly

      const overlapping = widgets.filter((w) => w.id !== widgetId && rectsOverlap(cand, w));
      if (overlapping.length === 0) return true;
      // In fit mode, allow clean 1-to-1 swap on drag move if swapped widget fits in original spot
      if (mode === 'move' && overlapping.length === 1) {
        const moving = widgets.find((w) => w.id === widgetId);
        const other = overlapping[0];
        if (moving) {
          const swappedOther = { x: moving.x, y: moving.y, w: other.w, h: other.h };
          if (swappedOther.x + swappedOther.w <= gridCols && swappedOther.y + swappedOther.h <= gridRows) {
            const otherCollides = widgets.some(
              (w) =>
                w.id !== widgetId &&
                w.id !== other.id &&
                rectsOverlap(swappedOther, w),
            );
            if (!otherCollides && !rectsOverlap(cand, swappedOther)) {
              return true;
            }
          }
        }
      }
      return false;
    },
    [widgets, gridCols, gridRows, fitMode],
  );

  const startGesture = (
    e: PointerEvent<HTMLElement>,
    widget: PitWallWidgetPlacement,
    mode: 'move' | 'resize',
  ) => {
    if (!editMode) return;
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    const gridEl = containerRef.current;
    if (!gridEl) return;

    e.preventDefault();
    e.stopPropagation();
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // Fallback if capture unsupported
    }

    const rect = gridEl.getBoundingClientRect();
    const colStep = (rect.width + GRID_GAP_PX) / gridCols;
    const rowStep =
      fitMode === 'fit' ? (rect.height + GRID_GAP_PX) / gridRows : SCROLL_ROW_PX + GRID_GAP_PX;

    setGesture({
      mode,
      widgetId: widget.id,
      pointerId: e.pointerId,
      startClientX: e.clientX,
      startClientY: e.clientY,
      origX: widget.x,
      origY: widget.y,
      origW: widget.w,
      origH: widget.h,
      colStep: Math.max(24, colStep),
      rowStep: Math.max(24, rowStep),
      targetX: widget.x,
      targetY: widget.y,
      targetW: widget.w,
      targetH: widget.h,
      valid: true,
    });
  };

  const handlePointerMove = (e: PointerEvent<HTMLElement>) => {
    if (!gesture || e.pointerId !== gesture.pointerId) return;
    const dx = e.clientX - gesture.startClientX;
    const dy = e.clientY - gesture.startClientY;
    const dCols = Math.round(dx / gesture.colStep);
    const dRows = Math.round(dy / gesture.rowStep);

    const widget = widgets.find((w) => w.id === gesture.widgetId);
    if (!widget) return;
    const def = WIDGET_REGISTRY[widget.type];
    const minW = def?.minW ?? 2;
    const minH = def?.minH ?? 2;

    let nextX = gesture.origX;
    let nextY = gesture.origY;
    let nextW = gesture.origW;
    let nextH = gesture.origH;

    if (gesture.mode === 'move') {
      nextX = Math.max(0, Math.min(gridCols - gesture.origW, gesture.origX + dCols));
      const maxY = fitMode === 'fit' ? Math.max(0, gridRows - gesture.origH) : 60;
      nextY = Math.max(0, Math.min(maxY, gesture.origY + dRows));
    } else {
      nextW = Math.max(minW, Math.min(gridCols - gesture.origX, gesture.origW + dCols));
      const maxH = fitMode === 'fit' ? Math.max(minH, gridRows - gesture.origY) : 24;
      nextH = Math.max(minH, Math.min(maxH, gesture.origH + dRows));
    }

    if (
      nextX === gesture.targetX &&
      nextY === gesture.targetY &&
      nextW === gesture.targetW &&
      nextH === gesture.targetH
    ) {
      return;
    }

    const valid = checkPlacementValid(
      gesture.widgetId,
      { x: nextX, y: nextY, w: nextW, h: nextH },
      gesture.mode,
    );

    setGesture((prev) =>
      prev
        ? {
            ...prev,
            targetX: nextX,
            targetY: nextY,
            targetW: nextW,
            targetH: nextH,
            valid,
          }
        : null,
    );
  };

  const finishGesture = (e: PointerEvent<HTMLElement>) => {
    if (!gesture || e.pointerId !== gesture.pointerId) return;
    const g = gesture;
    setGesture(null);

    if (
      !g.valid ||
      (g.targetX === g.origX &&
        g.targetY === g.origY &&
        g.targetW === g.origW &&
        g.targetH === g.origH)
    ) {
      return;
    }

    const cand = { x: g.targetX, y: g.targetY, w: g.targetW, h: g.targetH };

    if (fitMode === 'fit' && g.mode === 'move') {
      const overlapping = widgets.filter((w) => w.id !== g.widgetId && rectsOverlap(cand, w));
      if (overlapping.length === 1) {
        const swapTarget = overlapping[0];
        const next = widgets.map((w) => {
          if (w.id === g.widgetId) return { ...w, x: cand.x, y: cand.y };
          if (w.id === swapTarget.id) return { ...w, x: g.origX, y: g.origY };
          return w;
        });
        onWidgetsChange(next);
        return;
      }
    }

    const updated = widgets.map((w) =>
      w.id === g.widgetId
        ? { ...w, x: cand.x, y: cand.y, w: cand.w, h: cand.h }
        : w,
    );
    const resolved =
      fitMode === 'scroll' ? resolveScrollCollisions(updated, g.widgetId) : updated;
    onWidgetsChange(resolved);
  };

  const gridStyle = {
    gridTemplateColumns: `repeat(${gridCols}, minmax(0, 1fr))`,
    ...(fitMode === 'fit'
      ? { gridTemplateRows: `repeat(${gridRows}, minmax(0, 1fr))` }
      : { gridAutoRows: `${SCROLL_ROW_PX}px` }),
  };

  const totalBgCells = editMode
    ? gridCols * (fitMode === 'fit' ? gridRows : visibleScrollRows)
    : 0;

  return (
    <div
      ref={containerRef}
      className={`pw-grid ${fitMode === 'fit' ? 'mode-fit' : 'mode-scroll'} ${
        editMode ? 'is-editing' : ''
      } ${gesture ? 'is-gesturing' : ''}`}
      style={gridStyle}
    >
      {/* Subtle snap-cell blueprint overlay in Edit mode */}
      {editMode && totalBgCells > 0 && (
        <div
          className="pw-grid-blueprint"
          aria-hidden="true"
          style={{
            gridTemplateColumns: `repeat(${gridCols}, minmax(0, 1fr))`,
            ...(fitMode === 'fit'
              ? { gridTemplateRows: `repeat(${gridRows}, minmax(0, 1fr))` }
              : { gridAutoRows: `${SCROLL_ROW_PX}px` }),
          }}
        >
          {Array.from({ length: totalBgCells }, (_, idx) => (
            <div key={idx} className="pw-grid-blueprint-cell" />
          ))}
        </div>
      )}

      {/* Drop / Resize target ghost */}
      {gesture && (
        <div
          className={`pw-grid-ghost ${gesture.valid ? 'valid' : 'invalid'}`}
          style={{
            gridColumn: `${gesture.targetX + 1} / span ${gesture.targetW}`,
            gridRow: `${gesture.targetY + 1} / span ${gesture.targetH}`,
          }}
        >
          <span className="pw-ghost-badge">
            {gesture.targetW} × {gesture.targetH}
            {!gesture.valid ? ' · Blocked' : ''}
          </span>
        </div>
      )}

      {/* Placed Widgets */}
      {widgets.map((widget) => {
        const def = WIDGET_REGISTRY[widget.type];
        const isActive = gesture?.widgetId === widget.id;
        return (
          <article
            key={widget.id}
            className={`pw-widget-shell ${fitMode === 'fit' ? 'shell-fit' : 'shell-scroll'} ${
              editMode ? 'shell-editing' : ''
            } ${isActive ? 'shell-dragging' : ''}`}
            style={{
              gridColumn: `${widget.x + 1} / span ${widget.w}`,
              gridRow: `${widget.y + 1} / span ${widget.h}`,
            }}
          >
            {editMode && (
              <div
                className="pw-widget-edit-bar"
                onPointerDown={(e) => startGesture(e, widget, 'move')}
                onPointerMove={handlePointerMove}
                onPointerUp={finishGesture}
                onPointerCancel={finishGesture}
                title="Drag to move widget"
              >
                <span className="pw-drag-grip" aria-hidden="true">
                  ⋮⋮
                </span>
                <span className="pw-edit-title">{def?.shortTitle ?? widget.type}</span>
                <span className="pw-edit-dims">
                  {widget.w}×{widget.h}
                </span>
                <div
                  className="pw-edit-actions"
                  onPointerDown={(e) => e.stopPropagation()}
                >
                  <button
                    type="button"
                    className="pw-edit-btn"
                    onClick={() => onOpenWidgetSettings(widget)}
                    aria-label={`Configure ${def?.title ?? widget.type}`}
                    title="Widget Settings"
                  >
                    ⚙
                  </button>
                  <button
                    type="button"
                    className="pw-edit-btn danger"
                    onClick={() => onRemoveWidget(widget.id)}
                    aria-label={`Remove ${def?.title ?? widget.type}`}
                    title="Remove Widget"
                  >
                    ×
                  </button>
                </div>
              </div>
            )}

            <div className="pw-widget-body">{renderWidget(widget)}</div>

            {editMode && (
              <button
                type="button"
                className="pw-resize-handle"
                onPointerDown={(e) => startGesture(e, widget, 'resize')}
                onPointerMove={handlePointerMove}
                onPointerUp={finishGesture}
                onPointerCancel={finishGesture}
                aria-label={`Resize ${def?.shortTitle ?? widget.type}`}
                title="Drag corner to resize"
              >
                <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
                  <path
                    d="M11 3L3 11M11 7L7 11"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinecap="round"
                  />
                </svg>
              </button>
            )}
          </article>
        );
      })}

      {/* Empty Canvas Prompt */}
      {widgets.length === 0 && (
        <div
          className="pw-grid-empty"
          style={{ gridColumn: `1 / span ${gridCols}`, gridRow: '1 / span 4' }}
        >
          <p>This Pit Wall page has no widgets yet.</p>
          <button type="button" className="pw-btn-primary" onClick={onRequestAddWidget}>
            + Add Your First Widget
          </button>
        </div>
      )}
    </div>
  );
}
