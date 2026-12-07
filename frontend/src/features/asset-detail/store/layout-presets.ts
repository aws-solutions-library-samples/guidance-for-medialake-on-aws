/**
 * Asset-detail layout presets — named column geometries for the detail page.
 *
 * The detail page is three columns: a Files/Pipelines panel, the player, and the
 * metadata panel. Which split is *right* depends entirely on the task, and the
 * three tasks are distinct enough that dragging two dividers every time you
 * switch is real friction:
 *
 * - **Balanced** — browsing. Both panels at a readable default; the player takes
 *   whatever is left.
 * - **Metadata** — cataloguing and QC, where the fields are the work. The Files
 *   panel collapses to its rail and the metadata panel takes a full third, so
 *   high-density namespaces get room to breathe instead of wrapping every value.
 * - **Theater** — watching. Both panels collapse and the media takes the page.
 *
 * `custom` is not selectable: it is what you land on by dragging a divider, and
 * exists so the switcher can stop claiming a preset is active when the geometry
 * no longer matches it.
 *
 * This module is deliberately pure — the fractions are resolved against a
 * measured row width by the caller, so the same function serves the live layout
 * and its tests without a DOM.
 */

/** Selectable layout presets, plus the `custom` state a manual drag lands on. */
export type AssetLayoutPreset = 'balanced' | 'metadata' | 'theater' | 'custom';

/** The presets a user can pick, in the order they appear in the switcher. */
export const SELECTABLE_LAYOUT_PRESETS = ['balanced', 'metadata', 'theater'] as const;

export type SelectableLayoutPreset = (typeof SELECTABLE_LAYOUT_PRESETS)[number];

/** Width of a collapsed panel's rail, mirroring `SidePanel`'s own constant. */
export const COLLAPSED_RAIL_WIDTH = 32;

/** The panel gutter (`gap-[18px]` on the layout row). */
export const PANEL_GUTTER = 18;

/**
 * Share of the row the metadata preset gives the metadata panel.
 *
 * A third, which is what makes it worth having: at that width the namespace
 * cards stop wrapping their values onto a second line, which is the whole point
 * of the preset.
 */
export const METADATA_PRESET_FRACTION = 1 / 3;

/**
 * Hard ceiling on any panel's share of the row.
 *
 * The fraction is resolved against a live measurement, so on a narrow window a
 * literal third could leave the player narrower than the panel beside it. The
 * player is still the subject of the page even in a metadata-first layout.
 */
export const MAX_PANEL_FRACTION = 0.45;

/** The LIVE geometry of the row: every value is known. */
export interface PanelGeometry {
  leftPanelOpen: boolean;
  rightPanelOpen: boolean;
  leftPanelWidth: number;
  rightPanelWidth: number;
}

/**
 * What a preset ASKS FOR, which is not the same shape as the live geometry.
 *
 * Widths are optional because not every preset has an opinion about them:
 * theater only closes the panels, and writing a width there would overwrite what
 * the reader had dragged, so reopening snapped to the default instead of
 * restoring their size. An absent width means "leave this one alone".
 */
export interface PresetGeometry {
  leftPanelOpen: boolean;
  rightPanelOpen: boolean;
  leftPanelWidth?: number;
  rightPanelWidth?: number;
}

export interface ResolvePresetOptions {
  /** Measured width of the layout row, in CSS px. */
  rowWidth: number;
  /** Lower bound from the store's clamp. */
  minWidth: number;
  /** Upper bound from the store's clamp. */
  maxWidth: number;
  /** Width to use where a preset has no opinion (e.g. the left panel default). */
  defaultWidth: number;
}

/**
 * Space a panel can occupy once the rails and gutters are paid for.
 *
 * Exported because the switcher's tooltip quotes the resulting width, and
 * recomputing it there would be a second implementation of the same arithmetic.
 */
export function availableRowWidth(rowWidth: number, collapsedPanels: number): number {
  // Two gutters always: the row is panel | gutter | player | gutter | panel, and
  // a collapsed panel still occupies its rail plus its gutter.
  const gutters = PANEL_GUTTER * 2;
  const rails = COLLAPSED_RAIL_WIDTH * collapsedPanels;
  return Math.max(0, rowWidth - gutters - rails);
}

/**
 * Resolve a preset into concrete panel geometry for a given row width.
 *
 * Returns `null` for `custom` — there is nothing to resolve, because custom
 * means "whatever the user dragged it to". A caller treats null as "leave the
 * current widths alone".
 *
 * `rowWidth` of 0 (before the first measurement) also yields `null` rather than
 * a guess: writing a width derived from an unmeasured row would briefly persist
 * a nonsense value.
 */
export function resolvePreset(
  preset: AssetLayoutPreset,
  { rowWidth, minWidth, maxWidth, defaultWidth }: ResolvePresetOptions
): PresetGeometry | null {
  if (preset === 'custom') return null;

  if (preset === 'theater') {
    // Open flags ONLY. Theater is "hide both panels"; it has no opinion about how
    // wide they were, and returning defaultWidth here silently discarded a
    // dragged width, so reopening snapped to 320 instead of restoring it.
    return { leftPanelOpen: false, rightPanelOpen: false };
  }

  if (preset === 'balanced') {
    return {
      leftPanelOpen: true,
      rightPanelOpen: true,
      leftPanelWidth: defaultWidth,
      rightPanelWidth: defaultWidth,
    };
  }

  // metadata — left collapsed to its rail, right takes a third of what remains.
  if (rowWidth <= 0) return null;

  const available = availableRowWidth(rowWidth, 1);
  const byFraction = available * METADATA_PRESET_FRACTION;
  const ceiling = Math.min(maxWidth, rowWidth * MAX_PANEL_FRACTION);
  // Floor first, then let the ceiling clamp it — NOT max(min, ...), which
  // returned `minWidth` whenever minWidth > ceiling and so exceeded the cap. At
  // rowWidth 600 the ceiling is 270 but PANEL_MIN_WIDTH is 280, which put the
  // metadata panel at 47% of the row. On a row that narrow a third is all it can
  // honestly have, even if that is below the usual minimum.
  const rightPanelWidth = Math.round(Math.min(ceiling, Math.max(minWidth, byFraction)));

  return {
    leftPanelOpen: false,
    rightPanelOpen: true,
    leftPanelWidth: defaultWidth,
    rightPanelWidth,
  };
}

/**
 * Which preset, if any, the given geometry represents.
 *
 * Used to keep the switcher honest after a drag: rather than trusting a stored
 * label, the active preset is derived from the geometry actually on screen, so
 * nudging a divider by a pixel stops highlighting "Metadata".
 *
 * The metadata match has a tolerance because the resolved width is rounded and
 * the row is measured as a float.
 */
export function matchPreset(
  geometry: PanelGeometry,
  options: ResolvePresetOptions,
  tolerancePx = 2
): AssetLayoutPreset {
  for (const candidate of SELECTABLE_LAYOUT_PRESETS) {
    const resolved = resolvePreset(candidate, options);
    if (!resolved) continue;
    if (resolved.leftPanelOpen !== geometry.leftPanelOpen) continue;
    if (resolved.rightPanelOpen !== geometry.rightPanelOpen) continue;
    // Only the widths of OPEN panels are visible, so a collapsed panel's
    // retained width must not decide the match.
    if (resolved.rightPanelOpen && resolved.rightPanelWidth != null) {
      if (Math.abs(resolved.rightPanelWidth - geometry.rightPanelWidth) > tolerancePx) continue;
    }
    if (resolved.leftPanelOpen && resolved.leftPanelWidth != null) {
      if (Math.abs(resolved.leftPanelWidth - geometry.leftPanelWidth) > tolerancePx) continue;
    }
    return candidate;
  }
  return 'custom';
}

/** Coerce a persisted value onto the union, so a stale string cannot leak in. */
export function normalizeLayoutPreset(value: unknown): AssetLayoutPreset {
  return value === 'balanced' || value === 'metadata' || value === 'theater' || value === 'custom'
    ? value
    : 'balanced';
}

/**
 * Which preset a REHYDRATED store should report.
 *
 * Three cases, and they are not the same:
 *
 *  - no persisted record at all (first visit) -> the store's own default
 *  - a record that names a preset -> that preset, normalized
 *  - a record with panel widths but NO preset -> `custom`
 *
 * The last one is the interesting one. Those records were written before presets
 * existed; their widths are real but no preset was ever chosen. Normalizing the
 * absence through {@link normalizeLayoutPreset} returned 'balanced', so the store
 * claimed a preset whose geometry it did not actually have.
 *
 * Pure and exported so it can be tested without reaching for the raw store,
 * which the panel-store convention keeps private behind selector hooks.
 */
export function resolvePersistedLayoutPreset(
  persisted: unknown,
  currentDefault: AssetLayoutPreset
): AssetLayoutPreset {
  if (persisted == null || typeof persisted !== 'object') return currentDefault;
  return Object.prototype.hasOwnProperty.call(persisted, 'layoutPreset')
    ? normalizeLayoutPreset((persisted as { layoutPreset?: unknown }).layoutPreset)
    : 'custom';
}
