/**
 * Grid configuration for the catalog list.
 *
 * A `.ts` module rather than constants beside the column definitions, mirroring
 * `pipelineListConfig.ts`: `catalogColumns.tsx` is a `.tsx` file, and exporting
 * plain values from it alongside JSX trips `react-refresh/only-export-components`
 * — the rule is right, since a constant changing should not force a component
 * remount in dev.
 */

/**
 * Starting row height for the virtualizer, in px.
 *
 * An estimate, not a constraint: rows are measured once rendered, so this only has
 * to be close enough that the initial scrollbar is not wildly wrong. Slightly
 * taller than the 45px the users and teams grids use, because the name cell carries
 * a description sub-line.
 */
export const CATALOG_ROW_ESTIMATE = 52;

/**
 * Columns that ship hidden, reachable from the column manager.
 *
 * The listing carries more than a readable default view can hold, so the fields
 * that answer a specific question — how big is this package, what did we import and
 * when, where did it land — are available but out of the way.
 *
 * `integrations` is hidden rather than deleted. It answers a real question ("will
 * this work without wiring something up first"), and it remains a facet in the
 * filter bar, so the axis stays fully usable with the column put away: filtering by
 * integration is the common need, reading it per row is the rare one.
 *
 * Only honoured for columns the user has never toggled — `useDataGrid` merges this
 * map UNDER the persisted visibility, so an explicit choice always wins.
 */
export const CATALOG_INITIAL_COLUMN_VISIBILITY = {
  integrations: false,
  // Shipped hidden like `integrations`, for the same reason: it is empty for most
  // entries, and a column of em-dashes costs more grid width than it returns. It is a
  // column rather than a badge so a user comparing suites can turn it on and see which
  // ones will stop and ask them for values.
  configuration: false,
  resources: false,
  liveResources: false,
  importedVersion: false,
  lastImported: false,
  destinations: false,
} as const;
