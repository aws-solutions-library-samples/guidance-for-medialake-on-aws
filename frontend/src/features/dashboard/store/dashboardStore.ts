/**
 * Dashboard Store - Zustand State Management (Slimmed)
 *
 * Post-refactor: TanStack Query owns server state (active dashboard, list,
 * definitions). This store manages ONLY edit-session state: edit mode toggle,
 * dirty layout draft, save status, expanded widget, and widget selector.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import { useShallow } from 'zustand/react/shallow';
import { logger } from '@/utils/logger';
import type {
  DashboardLayout,
  WidgetType,
  WidgetInstance,
  LayoutItem,
  WidgetDefinition,
} from '../types';

// Constants

const SNAPSHOT_KEY = 'dashboard-snapshot';

export type SaveStatus = 'idle' | 'saved' | 'saving' | 'error';

/**
 * Widget definitions with size constraints (used as client-side fallback
 * until the server catalog loads).
 *
 * Heights mirror `infra/custom_resources/seed_dashboard/definitions.json` —
 * the server catalog is the source of truth and this must not disagree with it.
 * Widgets whose content is 144px compact cards (favorites, recent-assets,
 * my-recent-assets) or the workflow table default to `h: 5`, not 4: at 4 rows
 * (368px) the content box is 253px, and WidgetContentGrid needs 332px to lay
 * out two card rows, so a 4-row widget showed one row over ~115px of dead space.
 */
export const WIDGET_DEFINITIONS: Record<WidgetType, WidgetDefinition> = {
  favorites: {
    type: 'favorites',
    title: 'Favorites',
    description: 'Quick access to your favorited assets and collections',
    icon: 'heroicons:heart',
    defaultSize: { w: 6, h: 5 },
    minSize: { w: 3, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
  'shared-collections': {
    type: 'shared-collections',
    title: 'Shared with Me',
    description: 'Collections that others have shared with you',
    icon: 'heroicons:user-group',
    defaultSize: { w: 6, h: 4 },
    minSize: { w: 3, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
  'my-collections': {
    type: 'my-collections',
    title: 'My Collections',
    description: 'Your personal collections',
    icon: 'heroicons:folder',
    defaultSize: { w: 6, h: 4 },
    minSize: { w: 3, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
  'recent-assets': {
    type: 'recent-assets',
    title: 'Recently Ingested',
    description: 'Assets recently ingested into your tenant',
    icon: 'heroicons:clock',
    defaultSize: { w: 12, h: 5 },
    minSize: { w: 4, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
  'my-recent-assets': {
    type: 'my-recent-assets',
    title: 'My Recent Assets',
    description: 'Assets you recently viewed or interacted with',
    icon: 'heroicons:eye',
    defaultSize: { w: 6, h: 5 },
    minSize: { w: 3, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
  'workflow-status': {
    type: 'workflow-status',
    title: 'Workflow Status',
    description: 'Active and recent pipeline executions',
    icon: 'heroicons:activity',
    defaultSize: { w: 6, h: 5 },
    minSize: { w: 4, h: 2 },
    maxSize: { w: 12, h: 6 },
  },
  'my-reviews': {
    type: 'my-reviews',
    title: 'My Reviews',
    description: 'Reviews assigned to you that are awaiting your decision',
    icon: 'clipboard-check',
    defaultSize: { w: 6, h: 4 },
    minSize: { w: 4, h: 2 },
    maxSize: { w: 12, h: 8 },
  },
};

// localStorage Snapshot Cache (thin — for instant first paint only)

const SNAPSHOT_VERSION = 1;
const WIDGET_TYPES = new Set<WidgetType>([
  'favorites',
  'shared-collections',
  'my-collections',
  'recent-assets',
  'my-recent-assets',
  'workflow-status',
  'my-reviews',
]);

export interface DashboardSnapshotScope {
  userId: string;
  tenantId: string;
}

export interface DashboardSnapshot {
  dashboardId: string;
  widgets: WidgetInstance[];
  layouts: DashboardLayout['layouts'];
}

interface StoredDashboardSnapshot {
  version: typeof SNAPSHOT_VERSION;
  scope: DashboardSnapshotScope;
  snapshot: DashboardSnapshot;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isNonEmptyString = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0;

const isBoundedInteger = (value: unknown, minimum: number, maximum: number): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= minimum && value <= maximum;

const optionalBoundedInteger = (
  value: unknown,
  minimum: number,
  maximum: number
): number | undefined | null =>
  value === undefined ? undefined : isBoundedInteger(value, minimum, maximum) ? value : null;

function hasSafeFilterValues(value: Record<string, unknown>): boolean {
  if (value.maxItems !== undefined && !isBoundedInteger(value.maxItems, 1, 10_000)) {
    return false;
  }
  for (const key of ['status', 'assetType'] as const) {
    if (
      value[key] !== undefined &&
      (!Array.isArray(value[key]) || !value[key].every((entry) => typeof entry === 'string'))
    ) {
      return false;
    }
  }
  return true;
}

function isWidgetConfig(value: unknown): value is Record<string, unknown> {
  if (!isRecord(value) || !hasSafeFilterValues(value)) return false;
  return (
    value.filters === undefined || (isRecord(value.filters) && hasSafeFilterValues(value.filters))
  );
}

function isLayoutItem(value: unknown): value is LayoutItem {
  if (!isRecord(value) || !isNonEmptyString(value.i)) return false;
  if (!isBoundedInteger(value.x, 0, 10_000) || !isBoundedInteger(value.y, 0, 10_000)) {
    return false;
  }
  if (!isBoundedInteger(value.w, 1, 1_000) || !isBoundedInteger(value.h, 1, 1_000)) {
    return false;
  }

  const minW = optionalBoundedInteger(value.minW, 1, 1_000);
  const minH = optionalBoundedInteger(value.minH, 1, 1_000);
  const maxW = optionalBoundedInteger(value.maxW, 1, 1_000);
  const maxH = optionalBoundedInteger(value.maxH, 1, 1_000);
  if (minW === null || minH === null || maxW === null || maxH === null) return false;
  if (minW !== undefined && maxW !== undefined && minW > maxW) return false;
  if (minH !== undefined && maxH !== undefined && minH > maxH) return false;
  if (minW !== undefined && value.w < minW) return false;
  if (maxW !== undefined && value.w > maxW) return false;
  if (minH !== undefined && value.h < minH) return false;
  if (maxH !== undefined && value.h > maxH) return false;

  for (const key of ['static', 'isDraggable', 'isResizable'] as const) {
    if (value[key] !== undefined && typeof value[key] !== 'boolean') return false;
  }
  return true;
}

function isDashboardSnapshot(value: unknown): value is DashboardSnapshot {
  if (!isRecord(value) || !isNonEmptyString(value.dashboardId)) return false;
  if (!Array.isArray(value.widgets) || !isRecord(value.layouts)) return false;
  const layouts = value.layouts;
  const widgetIds = new Set<string>();

  const widgetsValid = value.widgets.every((widget) => {
    if (
      !isRecord(widget) ||
      !isNonEmptyString(widget.id) ||
      widgetIds.has(widget.id) ||
      typeof widget.type !== 'string' ||
      !WIDGET_TYPES.has(widget.type as WidgetType) ||
      (widget.config !== undefined && !isWidgetConfig(widget.config))
    ) {
      return false;
    }
    widgetIds.add(widget.id);
    return true;
  });
  if (!widgetsValid) return false;

  return (['lg', 'md', 'sm'] as const).every((breakpoint) => {
    const items = layouts[breakpoint];
    if (!Array.isArray(items) || items.length !== widgetIds.size || !items.every(isLayoutItem)) {
      return false;
    }
    const layoutIds = new Set(items.map((item) => item.i));
    return layoutIds.size === items.length && items.every((item) => widgetIds.has(item.i));
  });
}

function normalizeSnapshotScope(
  scope: DashboardSnapshotScope | null
): DashboardSnapshotScope | null {
  const userId = scope?.userId.trim();
  const tenantId = scope?.tenantId.trim();
  return userId && tenantId ? { userId, tenantId } : null;
}

function discardSnapshot(): void {
  try {
    localStorage.removeItem(SNAPSHOT_KEY);
  } catch {
    logger.warn('[DashboardStore] Failed to discard dashboard snapshot');
  }
}

export function saveSnapshot(
  snapshot: DashboardSnapshot,
  scope: DashboardSnapshotScope | null
): void {
  const normalizedScope = normalizeSnapshotScope(scope);
  if (!normalizedScope || !isDashboardSnapshot(snapshot)) {
    discardSnapshot();
    return;
  }

  try {
    const stored: StoredDashboardSnapshot = {
      version: SNAPSHOT_VERSION,
      scope: normalizedScope,
      snapshot,
    };
    localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(stored));
  } catch {
    logger.warn('[DashboardStore] Failed to save snapshot to localStorage');
  }
}

export function loadSnapshot(scope: DashboardSnapshotScope | null): DashboardSnapshot | null {
  const normalizedScope = normalizeSnapshotScope(scope);
  if (!normalizedScope) {
    discardSnapshot();
    return null;
  }

  try {
    const stored = localStorage.getItem(SNAPSHOT_KEY);
    if (!stored) return null;
    const parsed: unknown = JSON.parse(stored);
    if (
      !isRecord(parsed) ||
      parsed.version !== SNAPSHOT_VERSION ||
      !isRecord(parsed.scope) ||
      parsed.scope.userId !== normalizedScope.userId ||
      parsed.scope.tenantId !== normalizedScope.tenantId ||
      !isDashboardSnapshot(parsed.snapshot)
    ) {
      discardSnapshot();
      return null;
    }
    return parsed.snapshot;
  } catch {
    logger.warn('[DashboardStore] Failed to load snapshot from localStorage');
    discardSnapshot();
    return null;
  }
}

export function clearSnapshot(): void {
  discardSnapshot();
}

const LAYOUT_STORAGE_KEY = 'dashboard-layout';
const CURRENT_VERSION = 1;

/**
 * @deprecated Legacy layout persistence — retained only for property tests.
 * Use saveSnapshot/loadSnapshot instead for instant-first-paint caching.
 * These functions do NOT persist to the server; the server response always wins.
 */
export const saveLayoutToStorage = (layout: DashboardLayout): boolean => {
  try {
    localStorage.setItem(
      LAYOUT_STORAGE_KEY,
      JSON.stringify({ ...layout, version: CURRENT_VERSION })
    );
    return true;
  } catch {
    logger.warn('[DashboardStore] Failed to save dashboard layout to localStorage');
    return false;
  }
};

/** @deprecated See saveLayoutToStorage. */
export const loadLayoutFromStorage = (): DashboardLayout | null => {
  try {
    const stored = localStorage.getItem(LAYOUT_STORAGE_KEY);
    if (!stored) return null;
    const parsed = JSON.parse(stored) as DashboardLayout;
    if (parsed.version !== CURRENT_VERSION) {
      return null;
    }
    return parsed;
  } catch {
    logger.warn('[DashboardStore] Failed to load dashboard layout from localStorage');
    return null;
  }
};

/** @deprecated See saveLayoutToStorage. */
export const clearLayoutStorage = (): void => {
  try {
    localStorage.removeItem(LAYOUT_STORAGE_KEY);
  } catch {
    logger.warn('[DashboardStore] Failed to clear dashboard layout from localStorage');
  }
};

// Store Types

/** Size constraints applied when adding a widget (server definition or local fallback). */
export type WidgetSizeConstraints = Pick<WidgetDefinition, 'defaultSize' | 'minSize' | 'maxSize'>;

export interface EditDraft {
  dashboardId: string;
  widgets: WidgetInstance[];
  layouts: DashboardLayout['layouts'];
  version: number;
}

export interface DashboardEditState {
  isEditMode: boolean;
  draft: EditDraft | null;
  isDirty: boolean;
  saveStatus: SaveStatus;
  expandedWidgetId: string | null;
  isWidgetSelectorOpen: boolean;
  widgetFilters: Record<string, Record<string, unknown>>;
}

export interface DashboardEditActions {
  enterEditMode: (draft: EditDraft) => void;
  exitEditMode: () => void;
  markDirty: () => void;
  setSaveStatus: (status: SaveStatus) => void;
  updateDraftWidgets: (widgets: WidgetInstance[]) => void;
  updateDraftLayouts: (layouts: DashboardLayout['layouts']) => void;
  addWidgetToDraft: (
    widget: WidgetInstance,
    layoutItems: { lg: LayoutItem; md: LayoutItem; sm: LayoutItem }
  ) => void;
  removeWidgetFromDraft: (widgetId: string) => void;
  /** Alias for updateDraftLayouts (backward-compatible name). */
  updateLayouts: (layouts: DashboardLayout['layouts']) => void;
  /** Alias for removeWidgetFromDraft (backward-compatible name). */
  removeWidget: (widgetId: string) => void;
  /**
   * Create a new widget instance of the given type and add it to the draft.
   * When `sizes` is provided (e.g. from the server widget catalog) it takes
   * precedence over the local WIDGET_DEFINITIONS fallback.
   */
  addWidget: (type: WidgetType, sizes?: WidgetSizeConstraints) => void;
  /** Replace the draft with the default layout (no-op outside edit mode). */
  resetToDefault: () => void;
  replaceDraft: (draft: EditDraft) => void;
  setExpandedWidget: (widgetId: string | null) => void;
  toggleWidgetSelector: () => void;
  closeWidgetSelector: () => void;
  setWidgetFilter: (widgetId: string, filterKey: string, value: unknown) => void;
  clearWidgetFilters: () => void;
}

type DashboardStore = DashboardEditState & { actions: DashboardEditActions };

// Store Implementation

/**
 * Bottom edge (max y + h) of a layout — used to append new widgets below
 * existing ones.
 */
const layoutBottom = (items: LayoutItem[]): number =>
  items.reduce((max, item) => Math.max(max, item.y + item.h), 0);

const useDashboardStoreInternal = create<DashboardStore>()(
  subscribeWithSelector((set, get) => ({
    isEditMode: false,
    draft: null,
    isDirty: false,
    saveStatus: 'idle' as SaveStatus,
    expandedWidgetId: null,
    isWidgetSelectorOpen: false,
    widgetFilters: {},

    actions: {
      enterEditMode: (draft) => {
        set({ isEditMode: true, draft, isDirty: false, saveStatus: 'idle' });
      },

      exitEditMode: () => {
        set({
          isEditMode: false,
          draft: null,
          isDirty: false,
          saveStatus: 'idle',
          isWidgetSelectorOpen: false,
        });
      },

      markDirty: () => {
        set({ isDirty: true });
      },

      setSaveStatus: (status) => {
        set({ saveStatus: status });
      },

      updateDraftWidgets: (widgets) => {
        set((state) => {
          if (!state.draft) return state;
          return { draft: { ...state.draft, widgets }, isDirty: true };
        });
      },

      updateDraftLayouts: (layouts) => {
        set((state) => {
          if (!state.draft) return state;
          return { draft: { ...state.draft, layouts }, isDirty: true };
        });
      },

      addWidgetToDraft: (widget, layoutItems) => {
        set((state) => {
          if (!state.draft) return state;
          return {
            isDirty: true,
            draft: {
              ...state.draft,
              widgets: [...state.draft.widgets, widget],
              layouts: {
                lg: [...state.draft.layouts.lg, layoutItems.lg],
                md: [...state.draft.layouts.md, layoutItems.md],
                sm: [...state.draft.layouts.sm, layoutItems.sm],
              },
            },
            isWidgetSelectorOpen: false,
          };
        });
      },

      removeWidgetFromDraft: (widgetId) => {
        set((state) => {
          if (!state.draft) return state;
          return {
            isDirty: true,
            draft: {
              ...state.draft,
              widgets: state.draft.widgets.filter((w) => w.id !== widgetId),
              layouts: {
                lg: state.draft.layouts.lg.filter((l) => l.i !== widgetId),
                md: state.draft.layouts.md.filter((l) => l.i !== widgetId),
                sm: state.draft.layouts.sm.filter((l) => l.i !== widgetId),
              },
            },
          };
        });
      },

      updateLayouts: (layouts) => {
        set((state) => {
          if (!state.draft) return state;
          return { draft: { ...state.draft, layouts }, isDirty: true };
        });
      },

      removeWidget: (widgetId) => {
        get().actions.removeWidgetFromDraft(widgetId);
      },

      addWidget: (type, sizes) => {
        const definition = sizes ?? WIDGET_DEFINITIONS[type];
        if (!definition) {
          logger.warn('[DashboardStore] Unknown widget type — cannot add', { type });
          return;
        }

        const draft = get().draft;
        if (!draft) return;

        const widget: WidgetInstance = {
          id: crypto.randomUUID(),
          type,
        };

        const { defaultSize, minSize, maxSize } = definition;
        const makeItem = (items: LayoutItem[], cols: number): LayoutItem => ({
          i: widget.id,
          x: 0,
          y: layoutBottom(items),
          w: Math.min(defaultSize.w, cols),
          h: defaultSize.h,
          minW: Math.min(minSize.w, cols),
          minH: minSize.h,
          maxW: Math.min(maxSize.w, cols),
          maxH: maxSize.h,
        });

        get().actions.addWidgetToDraft(widget, {
          lg: makeItem(draft.layouts.lg, 12),
          md: makeItem(draft.layouts.md, 6),
          sm: makeItem(draft.layouts.sm, 1),
        });
      },

      resetToDefault: () => {
        set((state) => {
          if (!state.isEditMode || !state.draft) return state;
          return {
            isDirty: true,
            draft: {
              ...state.draft,
              widgets: DEFAULT_LAYOUT.widgets.map((w) => ({ ...w })),
              layouts: {
                lg: DEFAULT_LAYOUT.layouts.lg.map((item) => ({ ...item })),
                md: DEFAULT_LAYOUT.layouts.md.map((item) => ({ ...item })),
                sm: DEFAULT_LAYOUT.layouts.sm.map((item) => ({ ...item })),
              },
            },
          };
        });
      },

      replaceDraft: (draft) => {
        set({ draft });
      },

      setExpandedWidget: (widgetId) => {
        set({ expandedWidgetId: widgetId });
      },

      toggleWidgetSelector: () => {
        set((state) => ({ isWidgetSelectorOpen: !state.isWidgetSelectorOpen }));
      },

      closeWidgetSelector: () => {
        set({ isWidgetSelectorOpen: false });
      },

      setWidgetFilter: (widgetId, filterKey, value) => {
        set((state) => ({
          widgetFilters: {
            ...state.widgetFilters,
            [widgetId]: {
              ...(state.widgetFilters[widgetId] ?? {}),
              [filterKey]: value,
            },
          },
        }));
      },

      clearWidgetFilters: () => {
        set({ widgetFilters: {} });
      },
    },
  }))
);

// Public API — Atomic Selectors

/**
 * Default layout configuration (kept for backward compatibility with property tests).
 */
export const DEFAULT_LAYOUT: DashboardLayout = {
  version: 1,
  widgets: [
    { id: 'favorites-default', type: 'favorites' },
    { id: 'shared-collections-default', type: 'shared-collections' },
    { id: 'my-collections-default', type: 'my-collections' },
    { id: 'recent-assets-default', type: 'recent-assets' },
  ],
  layouts: {
    lg: [
      { i: 'favorites-default', x: 0, y: 0, w: 6, h: 4, minW: 3, minH: 2, maxW: 12, maxH: 8 },
      {
        i: 'shared-collections-default',
        x: 6,
        y: 0,
        w: 6,
        h: 4,
        minW: 3,
        minH: 2,
        maxW: 12,
        maxH: 8,
      },
      { i: 'my-collections-default', x: 0, y: 4, w: 6, h: 4, minW: 3, minH: 2, maxW: 12, maxH: 8 },
      { i: 'recent-assets-default', x: 6, y: 4, w: 6, h: 4, minW: 4, minH: 2, maxW: 12, maxH: 8 },
    ],
    md: [
      { i: 'favorites-default', x: 0, y: 0, w: 3, h: 4, minW: 3, minH: 2, maxW: 6, maxH: 8 },
      {
        i: 'shared-collections-default',
        x: 3,
        y: 0,
        w: 3,
        h: 4,
        minW: 3,
        minH: 2,
        maxW: 6,
        maxH: 8,
      },
      { i: 'my-collections-default', x: 0, y: 4, w: 3, h: 4, minW: 3, minH: 2, maxW: 6, maxH: 8 },
      { i: 'recent-assets-default', x: 3, y: 4, w: 3, h: 4, minW: 3, minH: 2, maxW: 6, maxH: 8 },
    ],
    sm: [
      { i: 'favorites-default', x: 0, y: 0, w: 1, h: 4, minW: 1, minH: 2, maxW: 1, maxH: 8 },
      {
        i: 'shared-collections-default',
        x: 0,
        y: 4,
        w: 1,
        h: 4,
        minW: 1,
        minH: 2,
        maxW: 1,
        maxH: 8,
      },
      { i: 'my-collections-default', x: 0, y: 8, w: 1, h: 4, minW: 1, minH: 2, maxW: 1, maxH: 8 },
      { i: 'recent-assets-default', x: 0, y: 12, w: 1, h: 4, minW: 1, minH: 2, maxW: 1, maxH: 8 },
    ],
  },
};

export const useDashboardStore = useDashboardStoreInternal;

// Stable references for the no-draft ("empty") layout. Returning fresh object
// literals from the selector below would hand useSyncExternalStore a brand-new
// snapshot on every render — Zustand v5 compares snapshots with Object.is — and
// that triggers an infinite update loop (React error #185). Keep the empty
// widgets/layouts referentially stable and wrap the composite result in
// useShallow so the top-level object identity is stable too.
const EMPTY_WIDGETS: WidgetInstance[] = [];
const EMPTY_LAYOUTS: DashboardLayout['layouts'] = { lg: [], md: [], sm: [] };

/**
 * @deprecated Use useDraft() for edit-session layout, or useActiveDashboard() for
 * server state. This selector returns the draft layout when editing, or an empty
 * placeholder otherwise (for backward compatibility with DashboardGrid).
 */
export const useDashboardLayout = () =>
  useDashboardStoreInternal(
    useShallow((state) =>
      state.draft
        ? { version: 1, widgets: state.draft.widgets, layouts: state.draft.layouts }
        : { version: 1, widgets: EMPTY_WIDGETS, layouts: EMPTY_LAYOUTS }
    )
  );
export const useIsEditMode = () => useDashboardStoreInternal((state) => state.isEditMode);
export const useIsDirty = () => useDashboardStoreInternal((state) => state.isDirty);
export const useDraft = () => useDashboardStoreInternal((state) => state.draft);
export const useSaveStatus = () => useDashboardStoreInternal((state) => state.saveStatus);
export const useExpandedWidgetId = () =>
  useDashboardStoreInternal((state) => state.expandedWidgetId);
export const useIsWidgetSelectorOpen = () =>
  useDashboardStoreInternal((state) => state.isWidgetSelectorOpen);
export const useWidgetFilters = () => useDashboardStoreInternal((state) => state.widgetFilters);
export const useDashboardActions = () => useDashboardStoreInternal((state) => state.actions);
