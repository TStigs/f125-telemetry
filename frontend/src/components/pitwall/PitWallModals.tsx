import { useEffect, useId, useRef, useState } from 'react';
import type { PitWallLayoutData, PitWallWidgetPlacement, PitWallWidgetType } from '../../types';
import type { CreatePitWallLayoutInput, UpdatePitWallLayoutInput } from '../../hooks/usePitWallLayouts';
import {
  WIDGET_CATEGORY_LABELS,
  WIDGET_LIST,
  WIDGET_REGISTRY,
  type WidgetCategory,
} from './widgetRegistry';
import './PitWallModals.css';

/** Attach Safari light-dismiss fallback for native <dialog closedby="any">. */
function useNativeModalDialog(open: boolean, onClose: () => void) {
  const dialogRef = useRef<HTMLDialogElement | null>(null);

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;

    if (open) {
      if (!el.open) {
        try {
          el.showModal();
        } catch {
          // Ignore if already open
        }
      }
    } else if (el.open) {
      el.close();
    }
  }, [open]);

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;

    const handleClose = () => {
      el.returnValue = '';
      onClose();
    };
    el.addEventListener('close', handleClose);

    // Mandatory fallback where <dialog closedby="any"> is unsupported (e.g. Safari)
    const supportsClosedBy = typeof HTMLDialogElement !== 'undefined' && 'closedBy' in HTMLDialogElement.prototype;
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const handlePointerDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const handlePointerUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e) && el.open) {
        el.close();
      }
      pressedOutside = false;
    };

    if (!supportsClosedBy) {
      el.addEventListener('pointerdown', handlePointerDown);
      el.addEventListener('pointerup', handlePointerUp);
    }

    return () => {
      el.removeEventListener('close', handleClose);
      if (!supportsClosedBy) {
        el.removeEventListener('pointerdown', handlePointerDown);
        el.removeEventListener('pointerup', handlePointerUp);
      }
    };
  }, [onClose]);

  return dialogRef;
}

/* -------------------------------------------------------------------------- */
/* 1. Add Widget Dialog                                                       */
/* -------------------------------------------------------------------------- */

interface AddWidgetDialogProps {
  open: boolean;
  existingTypes: Set<PitWallWidgetType>;
  onAdd: (type: PitWallWidgetType) => void;
  onClose: () => void;
}

const CATEGORIES_ORDER: WidgetCategory[] = ['track', 'strategy', 'car', 'diagnostics'];

export function AddWidgetDialog({
  open,
  existingTypes,
  onAdd,
  onClose,
}: AddWidgetDialogProps) {
  const titleId = useId();
  const dialogRef = useNativeModalDialog(open, onClose);
  const [filterCat, setFilterCat] = useState<'all' | WidgetCategory>('all');

  const filtered = WIDGET_LIST.filter((w) => filterCat === 'all' || w.category === filterCat);

  return (
    <dialog
      ref={dialogRef}
      className="pw-modal pw-modal-wide"
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="pw-modal-header">
        <h1 id={titleId} className="pw-modal-title">
          Add Widget to Page
        </h1>
        <button
          type="button"
          className="pw-modal-close"
          onClick={onClose}
          aria-label="Close widget library"
        >
          ×
        </button>
      </div>

      <div className="pw-modal-tabs" role="group" aria-label="Filter widget categories">
        <button
          type="button"
          className={`pw-chip-btn ${filterCat === 'all' ? 'active' : ''}`}
          onClick={() => setFilterCat('all')}
        >
          All ({WIDGET_LIST.length})
        </button>
        {CATEGORIES_ORDER.map((cat) => (
          <button
            key={cat}
            type="button"
            className={`pw-chip-btn ${filterCat === cat ? 'active' : ''}`}
            onClick={() => setFilterCat(cat)}
          >
            {WIDGET_CATEGORY_LABELS[cat]}
          </button>
        ))}
      </div>

      <div className="pw-widget-catalog">
        {filtered.map((def) => {
          const alreadyPlaced = existingTypes.has(def.type);
          return (
            <div key={def.type} className="pw-catalog-card">
              <div className="pw-catalog-top">
                <strong className="pw-catalog-name">{def.title}</strong>
                <span className="pw-catalog-size">
                  {def.defaultW}×{def.defaultH}
                </span>
              </div>
              <p className="pw-catalog-desc">{def.description}</p>
              <div className="pw-catalog-footer">
                <span className="pw-catalog-cat">{WIDGET_CATEGORY_LABELS[def.category]}</span>
                <button
                  type="button"
                  className={`pw-btn-sm ${alreadyPlaced ? 'secondary' : 'primary'}`}
                  onClick={() => {
                    onAdd(def.type);
                    onClose();
                  }}
                >
                  {alreadyPlaced ? '+ Add Another' : '+ Add Widget'}
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* 2. Widget Settings Dialog                                                  */
/* -------------------------------------------------------------------------- */

interface WidgetSettingsDialogProps {
  widget: PitWallWidgetPlacement | null;
  gridCols: number;
  gridRows: number;
  fitMode: 'fit' | 'scroll';
  onSave: (widgetId: string, patch: { w: number; h: number; config: Record<string, unknown> }) => void;
  onRemove: (widgetId: string) => void;
  onClose: () => void;
}

export function WidgetSettingsDialog({
  widget,
  gridCols,
  gridRows,
  fitMode,
  onSave,
  onRemove,
  onClose,
}: WidgetSettingsDialogProps) {
  const titleId = useId();
  const dialogRef = useNativeModalDialog(Boolean(widget), onClose);
  const [draftConfig, setDraftConfig] = useState<Record<string, unknown>>({});
  const [draftW, setDraftW] = useState<number>(4);
  const [draftH, setDraftH] = useState<number>(3);

  useEffect(() => {
    if (!widget) return;
    const def = WIDGET_REGISTRY[widget.type];
    setDraftConfig({ ...(def?.defaultConfig ?? {}), ...(widget.config ?? {}) });
    setDraftW(widget.w);
    setDraftH(widget.h);
  }, [widget]);

  const def = widget ? WIDGET_REGISTRY[widget.type] : null;
  const maxW = widget ? Math.max(def?.minW ?? 2, gridCols - widget.x) : gridCols;
  const maxH = widget
    ? fitMode === 'fit'
      ? Math.max(def?.minH ?? 2, gridRows - widget.y)
      : 20
    : gridRows;

  return (
    <dialog
      ref={dialogRef}
      className="pw-modal"
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      {widget && def && (
        <>
          <div className="pw-modal-header">
            <h1 id={titleId} className="pw-modal-title">
              {def.title}
            </h1>
            <button
              type="button"
              className="pw-modal-close"
              onClick={onClose}
              aria-label="Close widget settings"
            >
              ×
            </button>
          </div>

          <div className="pw-modal-body">
            <p className="pw-modal-hint">{def.description}</p>

            <div className="pw-field-row two-col">
              <label className="pw-field">
                <span>Width (cols)</span>
                <input
                  type="number"
                  min={def.minW}
                  max={maxW}
                  value={draftW}
                  onChange={(e) =>
                    setDraftW(Math.max(def.minW, Math.min(maxW, Number(e.target.value) || def.minW)))
                  }
                />
              </label>
              <label className="pw-field">
                <span>Height (rows)</span>
                <input
                  type="number"
                  min={def.minH}
                  max={maxH}
                  value={draftH}
                  onChange={(e) =>
                    setDraftH(Math.max(def.minH, Math.min(maxH, Number(e.target.value) || def.minH)))
                  }
                />
              </label>
            </div>

            {def.configFields.length > 0 && (
              <div className="pw-config-section">
                <div className="pw-config-heading">Widget Options</div>
                {def.configFields.map((field) => {
                  const val = draftConfig[field.key];
                  if (field.kind === 'boolean') {
                    return (
                      <label key={field.key} className="pw-checkbox-field">
                        <input
                          type="checkbox"
                          checked={Boolean(val)}
                          onChange={(e) =>
                            setDraftConfig((prev) => ({ ...prev, [field.key]: e.target.checked }))
                          }
                        />
                        <span>{field.label}</span>
                      </label>
                    );
                  }
                  if (field.kind === 'select' && field.options) {
                    return (
                      <label key={field.key} className="pw-field">
                        <span>{field.label}</span>
                        <select
                          value={String(val ?? field.options[0].value)}
                          onChange={(e) => {
                            const raw = e.target.value;
                            const isNum = typeof field.options?.[0]?.value === 'number';
                            setDraftConfig((prev) => ({
                              ...prev,
                              [field.key]: isNum ? Number(raw) : raw,
                            }));
                          }}
                        >
                          {field.options.map((opt) => (
                            <option key={String(opt.value)} value={String(opt.value)}>
                              {opt.label}
                            </option>
                          ))}
                        </select>
                      </label>
                    );
                  }
                  return (
                    <label key={field.key} className="pw-field">
                      <span>{field.label}</span>
                      <input
                        type="number"
                        min={field.min}
                        max={field.max}
                        step={field.step ?? 1}
                        placeholder={field.placeholder}
                        value={val === null || val === undefined ? '' : String(val)}
                        onChange={(e) => {
                          const raw = e.target.value.trim();
                          setDraftConfig((prev) => ({
                            ...prev,
                            [field.key]: raw === '' ? null : Number(raw),
                          }));
                        }}
                      />
                    </label>
                  );
                })}
              </div>
            )}
          </div>

          <div className="pw-modal-footer">
            <button
              type="button"
              className="pw-btn-danger"
              onClick={() => {
                onRemove(widget.id);
                onClose();
              }}
            >
              Remove Widget
            </button>
            <div className="pw-modal-footer-right">
              <button type="button" className="pw-btn-secondary" onClick={onClose}>
                Cancel
              </button>
              <button
                type="button"
                className="pw-btn-primary"
                onClick={() => {
                  onSave(widget.id, { w: draftW, h: draftH, config: draftConfig });
                  onClose();
                }}
              >
                Apply
              </button>
            </div>
          </div>
        </>
      )}
    </dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* 3. Page Settings / Create / Import-Export Dialog                           */
/* -------------------------------------------------------------------------- */

interface PageSettingsDialogProps {
  mode: 'create' | 'edit' | null;
  activeLayout: PitWallLayoutData | null;
  allLayouts: PitWallLayoutData[];
  onCreate: (input: CreatePitWallLayoutInput) => Promise<void>;
  onUpdate: (layoutId: number, input: UpdatePitWallLayoutInput) => Promise<void>;
  onDelete: (layoutId: number) => Promise<void>;
  onImport: (items: CreatePitWallLayoutInput[], overwrite: boolean) => Promise<void>;
  onResetDefaults: () => Promise<void>;
  onClose: () => void;
}

const GRID_PRESETS = [
  { label: 'Desktop Standard (12 × 8)', cols: 12, rows: 8 },
  { label: 'Desktop Dense (12 × 10)', cols: 12, rows: 10 },
  { label: 'iPad Landscape (12 × 6)', cols: 12, rows: 6 },
  { label: 'iPad Compact (8 × 6)', cols: 8, rows: 6 },
];

export function PageSettingsDialog({
  mode,
  activeLayout,
  allLayouts,
  onCreate,
  onUpdate,
  onDelete,
  onImport,
  onResetDefaults,
  onClose,
}: PageSettingsDialogProps) {
  const titleId = useId();
  const dialogRef = useNativeModalDialog(mode !== null, onClose);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [fitMode, setFitMode] = useState<'fit' | 'scroll'>('fit');
  const [autoSwitchRule, setAutoSwitchRule] = useState<string>('');
  const [gridCols, setGridCols] = useState(12);
  const [gridRows, setGridRows] = useState(8);
  const [cloneCurrent, setCloneCurrent] = useState(false);
  const [showJsonTools, setShowJsonTools] = useState(false);
  const [importText, setImportText] = useState('');
  const [importError, setImportError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!mode) return;
    setConfirmDelete(false);
    setShowJsonTools(false);
    setImportText('');
    setImportError(null);
    if (mode === 'edit' && activeLayout) {
      setName(activeLayout.name);
      setDescription(activeLayout.description ?? '');
      setFitMode(activeLayout.fit_mode);
      setAutoSwitchRule(activeLayout.auto_switch_rule ?? '');
      setGridCols(activeLayout.grid_cols);
      setGridRows(activeLayout.grid_rows);
      setCloneCurrent(false);
    } else {
      setName('');
      setDescription('');
      setFitMode('fit');
      setAutoSwitchRule('');
      setGridCols(12);
      setGridRows(8);
      setCloneCurrent(false);
    }
  }, [mode, activeLayout]);

  const handleSubmit = async () => {
    const trimmed = name.trim();
    if (!trimmed) return;
    setBusy(true);
    try {
      const ruleVal =
        autoSwitchRule === ''
          ? null
          : (autoSwitchRule as 'race' | 'quali' | 'practice' | 'time_trial');
      if (mode === 'create') {
        const clonedWidgets =
          cloneCurrent && activeLayout
            ? activeLayout.widgets.map((w, idx) => ({
                ...w,
                id: `${w.type}-${Date.now()}-${idx}`,
                config: { ...(w.config ?? {}) },
              }))
            : [];
        await onCreate({
          name: trimmed,
          description: description.trim() || null,
          fit_mode: fitMode,
          auto_switch_rule: ruleVal,
          grid_cols: gridCols,
          grid_rows: gridRows,
          widgets: clonedWidgets,
        });
      } else if (mode === 'edit' && activeLayout) {
        await onUpdate(activeLayout.id, {
          name: trimmed,
          description: description.trim() || null,
          fit_mode: fitMode,
          auto_switch_rule: ruleVal,
          clear_auto_switch_rule: ruleVal === null,
          grid_cols: gridCols,
          grid_rows: gridRows,
        });
      }
      onClose();
    } finally {
      setBusy(false);
    }
  };

  const handleExportJson = () => {
    const payload = allLayouts.map((l) => ({
      name: l.name,
      slug: l.slug,
      description: l.description,
      fit_mode: l.fit_mode,
      auto_switch_rule: l.auto_switch_rule,
      grid_cols: l.grid_cols,
      grid_rows: l.grid_rows,
      widgets: l.widgets,
    }));
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'f1-pitwall-layouts.json';
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleImportJson = async () => {
    setImportError(null);
    try {
      const parsed = JSON.parse(importText);
      const list = Array.isArray(parsed) ? parsed : [parsed];
      if (!list.length || !list[0]?.name) {
        throw new Error('Expected a layout object or array of layouts with a "name" field.');
      }
      setBusy(true);
      await onImport(list, false);
      onClose();
    } catch (err) {
      setImportError((err as Error)?.message || 'Invalid JSON');
    } finally {
      setBusy(false);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      className="pw-modal"
      aria-labelledby={titleId}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      {mode && (
        <>
          <div className="pw-modal-header">
            <h1 id={titleId} className="pw-modal-title">
              {mode === 'create' ? 'New Pit Wall Page' : `Page Settings — ${activeLayout?.name ?? ''}`}
            </h1>
            <button
              type="button"
              className="pw-modal-close"
              onClick={onClose}
              aria-label="Close page settings"
            >
              ×
            </button>
          </div>

          <div className="pw-modal-body">
            <label className="pw-field">
              <span>Page Name</span>
              <input
                type="text"
                placeholder="e.g. iPad Race Screen"
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoFocus
              />
            </label>

            <label className="pw-field">
              <span>Description (optional)</span>
              <input
                type="text"
                placeholder="Short note for this view"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
            </label>

            <div className="pw-field-row two-col">
              <label className="pw-field">
                <span>Viewport Behavior</span>
                <select
                  value={fitMode}
                  onChange={(e) => setFitMode(e.target.value as 'fit' | 'scroll')}
                >
                  <option value="fit">Fit to Screen (Zero-Scroll)</option>
                  <option value="scroll">Scrollable Canvas</option>
                </select>
              </label>

              <label className="pw-field">
                <span>Session Auto-Switch</span>
                <select
                  value={autoSwitchRule}
                  onChange={(e) => setAutoSwitchRule(e.target.value)}
                >
                  <option value="">Manual Only</option>
                  <option value="race">Auto on Race / Sprint</option>
                  <option value="quali">Auto on Qualifying</option>
                  <option value="practice">Auto on Practice</option>
                  <option value="time_trial">Auto on Time Trial</option>
                </select>
              </label>
            </div>

            <div className="pw-field">
              <span>Grid Size Preset</span>
              <div className="pw-preset-chips">
                {GRID_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    className={`pw-chip-btn ${gridCols === p.cols && gridRows === p.rows ? 'active' : ''}`}
                    onClick={() => {
                      setGridCols(p.cols);
                      setGridRows(p.rows);
                    }}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>

            {mode === 'create' && activeLayout && (
              <label className="pw-checkbox-field">
                <input
                  type="checkbox"
                  checked={cloneCurrent}
                  onChange={(e) => setCloneCurrent(e.target.checked)}
                />
                <span>Clone widgets from "{activeLayout.name}" as a starting point</span>
              </label>
            )}

            {mode === 'edit' && (
              <div className="pw-json-tools-box">
                <button
                  type="button"
                  className="pw-link-toggle"
                  onClick={() => setShowJsonTools((v) => !v)}
                >
                  {showJsonTools ? '▾ Hide Backup, Import & Reset Tools' : '▸ Backup, Import JSON & Reset Defaults'}
                </button>
                {showJsonTools && (
                  <div className="pw-json-tools-body">
                    <div className="pw-json-actions-row">
                      <button type="button" className="pw-btn-secondary" onClick={handleExportJson}>
                        Export All Pages (JSON)
                      </button>
                      <button
                        type="button"
                        className="pw-btn-secondary"
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true);
                          try {
                            await onResetDefaults();
                            onClose();
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        Restore 4 Built-In Defaults
                      </button>
                    </div>
                    <label className="pw-field">
                      <span>Import Layout JSON</span>
                      <textarea
                        rows={4}
                        placeholder='Paste exported JSON array or single layout object...'
                        value={importText}
                        onChange={(e) => setImportText(e.target.value)}
                      />
                    </label>
                    {importError && <div className="pw-form-error">{importError}</div>}
                    <button
                      type="button"
                      className="pw-btn-sm primary"
                      disabled={!importText.trim() || busy}
                      onClick={handleImportJson}
                    >
                      Import JSON Layouts
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="pw-modal-footer">
            {mode === 'edit' && activeLayout && allLayouts.length > 1 ? (
              confirmDelete ? (
                <div className="pw-confirm-delete-row">
                  <button
                    type="button"
                    className="pw-btn-danger"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      try {
                        await onDelete(activeLayout.id);
                        onClose();
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    Confirm Delete
                  </button>
                  <button
                    type="button"
                    className="pw-btn-secondary"
                    onClick={() => setConfirmDelete(false)}
                  >
                    Keep
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  className="pw-btn-danger"
                  onClick={() => setConfirmDelete(true)}
                >
                  Delete Page
                </button>
              )
            ) : (
              <span />
            )}

            <div className="pw-modal-footer-right">
              <button type="button" className="pw-btn-secondary" onClick={onClose}>
                Cancel
              </button>
              <button
                type="button"
                className="pw-btn-primary"
                disabled={!name.trim() || busy}
                onClick={handleSubmit}
              >
                {mode === 'create' ? 'Create Page' : 'Save Changes'}
              </button>
            </div>
          </div>
        </>
      )}
    </dialog>
  );
}
