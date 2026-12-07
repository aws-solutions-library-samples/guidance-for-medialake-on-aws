/**
 * Canonical page-size values for list requests.
 *
 * One source of truth so every list — infinite-scroll grids, paged tables, and
 * any future page-size picker — offers and requests the same sizes instead of
 * each feature inventing its own (`20` here, `24` there).
 *
 * Chosen to line up with the API contract: the assets list handler caps
 * `pageSize` at 100 (`backend/src/assets/api/routes/list_assets.py`), so 100 is
 * the largest value worth offering — asking for more is silently clamped.
 */

/** Selectable page sizes, ascending. */
export const PAGE_SIZE_OPTIONS = [25, 50, 75, 100] as const;

/** A page size the UI is allowed to request. */
export type PageSizeOption = (typeof PAGE_SIZE_OPTIONS)[number];

/**
 * Default page size for infinite-scroll lists.
 *
 * 50 is a deliberate middle option: large enough that a typical viewport fills
 * in one or two requests (a grid shows roughly 20–40 cards per screen), small
 * enough to keep the first paint fast and to avoid over-fetching for users who
 * never scroll. Subsequent pages use the same size.
 */
export const DEFAULT_INFINITE_PAGE_SIZE: PageSizeOption = 50;

/** Largest page size the API will honor; requests above this are clamped. */
export const MAX_PAGE_SIZE: PageSizeOption = 100;

/** Type guard for a selectable page size (e.g. validating a persisted value). */
export function isPageSizeOption(value: unknown): value is PageSizeOption {
  return typeof value === 'number' && (PAGE_SIZE_OPTIONS as readonly number[]).includes(value);
}

/**
 * Coerce an arbitrary value to the nearest valid page size, falling back to
 * {@link DEFAULT_INFINITE_PAGE_SIZE}. Use when reading a persisted or
 * user-supplied value that may predate/exceed the current option set.
 */
export function coercePageSize(value: unknown): PageSizeOption {
  if (isPageSizeOption(value)) return value;
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) {
    return DEFAULT_INFINITE_PAGE_SIZE;
  }
  // Snap to the closest option; ties resolve to the smaller size.
  return PAGE_SIZE_OPTIONS.reduce<PageSizeOption>((closest, option) => {
    return Math.abs(option - value) < Math.abs(closest - value) ? option : closest;
  }, DEFAULT_INFINITE_PAGE_SIZE);
}
