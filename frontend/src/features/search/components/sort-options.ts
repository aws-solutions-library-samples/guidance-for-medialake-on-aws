/**
 * Sort-option model for the flag-driven search UI.
 *
 * The sort menu offers the intrinsic platform sorts (always available) plus the
 * API's sortable-field allow-list. A field NOT in the allow-list is not offered
 * (and would be ignored server-side). Pure — no React.
 */

/** i18n label key for an intrinsic or field-driven sort option. */
export interface SortOption {
  /** Sort field sent to the API (``sort=`` param). */
  field: string;
  /** i18n key (search namespace) for the option label. */
  labelKey: string;
  /** Order applied when this option is chosen. */
  order: 'asc' | 'desc';
  /** Stable key for React lists (field+order). */
  id: string;
}

/**
 * The intrinsic sorts always available whatever the profile exposes — exactly the
 * three the query builder honours unconditionally. Relevance only makes sense with a
 * query but is always listed; the backend degrades it to newest-first on an empty one.
 *
 * ``name`` is deliberately NOT here. The blended list ranks assets alongside timeline
 * moments, and a moment has no name to sort by — offering it would silently return
 * relevance order (the server's ``sortNotExposedByProfile`` degradation) while the menu
 * claimed A→Z. A profile that wants title ordering exposes a sortable field, which
 * arrives through the allow-list below.
 */
export const INTRINSIC_SORT_OPTIONS: SortOption[] = [
  { field: 'relevance', order: 'desc', labelKey: 'SORT.RELEVANCE', id: 'relevance-desc' },
  { field: 'updatedAt', order: 'desc', labelKey: 'SORT.DATE_NEWEST', id: 'updatedAt-desc' },
  { field: 'createdAt', order: 'asc', labelKey: 'SORT.DATE_OLDEST', id: 'createdAt-asc' },
];

/** Fields already covered by the intrinsic options (never duplicated). */
const INTRINSIC_FIELDS = new Set(['relevance', 'updatedAt', 'createdAt']);

/**
 * Build the sort menu options: intrinsic sorts + one ascending/descending pair
 * per API-provided sortable field not already intrinsic. The label for a
 * field-driven sort is a generic "field (A→Z / Z→A)" rendered by the caller via
 * the ``SORT.FIELD_ASC`` / ``SORT.FIELD_DESC`` interpolated keys.
 */
export function buildSortOptions(sortable: string[] | undefined): SortOption[] {
  const options = [...INTRINSIC_SORT_OPTIONS];
  for (const field of sortable ?? []) {
    if (INTRINSIC_FIELDS.has(field)) continue;
    options.push(
      { field, order: 'asc', labelKey: 'SORT.FIELD_ASC', id: `${field}-asc` },
      { field, order: 'desc', labelKey: 'SORT.FIELD_DESC', id: `${field}-desc` }
    );
  }
  return options;
}

/** Whether a sort field+order is offered by the current allow-list. */
export function isSortAllowed(
  field: string,
  order: 'asc' | 'desc',
  sortable: string[] | undefined
): boolean {
  return buildSortOptions(sortable).some((o) => o.field === field && o.order === order);
}
