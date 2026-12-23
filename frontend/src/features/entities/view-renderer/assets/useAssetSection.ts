/**
 * `useAssetSection` — the ONE place an asset section turns a definition plus a chip
 * selection into a request.
 *
 * Both 1.14 components go through this, so the two cannot drift apart on the three
 * things that are easy to get individually wrong:
 *
 * - **the preview size**, capped on both sides ({@link assetPreviewSize}) so an
 *   authored `previewSize: 500` cannot become a `pageSize=500` and a 400 on page open;
 * - **the active filter**, which is a SINGLE selection across both chip rows and
 *   becomes request params in exactly one place ({@link activeFilterParams});
 * - **`isEmpty`**, which is `isSuccess && rows.length === 0` and never `!isPending`.
 *
 * ## Three disciplines carried over from `useRelationshipSection`, verbatim
 *
 * 1. **`isEmpty` is settled-with-nothing, not not-pending.** A disabled or held React
 *    Query v5 query sits at `status: 'pending'` / `fetchStatus: 'idle'` forever, so
 *    "not pending" and "answered with zero rows" are different facts and only the
 *    second may draw an empty state.
 * 2. **`pageSize = expanded ? assetPageSize(section) : previewSize`**, and "View all ›"
 *    expands IN PLACE — there is no asset-section route to navigate to.
 * 3. **The route's own docstring asks for `pageSize=<previewSize>` on a preview**, so
 *    the preview size IS the request's page size. That is also why its cap is not
 *    cosmetic.
 *
 * ## What has NO analogue here
 *
 * The relationship hook's **hold** (`enabled: decided`). Assets have no direction and
 * the chips are local state, so nothing an asset section puts in its query key is
 * derived from another query — it can fire on first render. `useSectionAssets` gained
 * an `enabled` option for symmetry and this hook deliberately does not pass one:
 * importing a wait it does not need would add a state (`pending` forever) with no
 * condition that could ever clear it.
 *
 * ## Why a single active filter across BOTH chip rows
 *
 * Not an arbitrary simplification — it is what the CONTRACT models. A `savedFilters`
 * item carries its OWN optional `assetType`, i.e. the author expresses "Photos that are
 * approved" as one chip rather than as an intersection the reader assembles. Rejected
 * alternative: independent type + saved-filter selections, ANDed. That would produce
 * combinations whose count nothing can produce (`counts.assets` is exactly `total` +
 * `byType`, and there is no per-predicate aggregation anywhere), so the count line
 * would have to go blank for most of the states the UI could reach.
 *
 * `.ts`, not `.tsx`: a hook, no JSX.
 */

import { useCallback, useMemo, useState } from 'react';
import { useSectionAssets, type AssetSectionRow, type ContextSummary } from '../../api';
import { useReportSectionEmpty } from '../SectionVisibilityContext';
import type { ViewSectionDefinition } from '../types';
import {
  activeFilterParams,
  assetChipCount,
  assetKindOf,
  assetPageSize,
  assetPreviewSize,
  entityHasNoAssets,
  initialAssetTypeChip,
  isFilteredActive,
  overflowFooter,
  savedFilterChips,
  type ActiveAssetFilter,
  type AssetSavedFilterChip,
  type AssetSectionKind,
  type AssetTypeChip,
  type DroppedSavedFilter,
  type OverflowFooter,
} from './assetSectionModel';

/** What an asset section needs to render, plus its two affordances. */
export interface AssetSectionState {
  kind: AssetSectionKind;
  /** Tiles/rows in the collapsed preview — the same number that fed the skeleton. */
  previewSize: number;
  expanded: boolean;
  expand: () => void;
  /** The active fixed chip. `all` unless `bindings.assetType` pins a named type. */
  typeChip: AssetTypeChip;
  /** Selecting a type chip CLEARS any active saved filter (single-active). */
  setTypeChip: (chip: AssetTypeChip) => void;
  /** The renderable saved-filter chips, in authored order. */
  savedFilters: AssetSavedFilterChip[];
  /** The refused ones, so a caller can say what the author lost if it wants to. */
  droppedSavedFilters: DroppedSavedFilter[];
  /** The AUTHORED index of the active saved filter, or `null`. */
  activeSavedFilter: number | null;
  /** Selecting a saved filter RESETS the type row to `all` (single-active). */
  setSavedFilter: (index: number | null) => void;
  /** Whether anything other than `all` + no saved filter is active. */
  isFiltered: boolean;
  /**
   * Whether the ENTITY has no assets at all (summary-borne), regardless of the chip.
   *
   * The switch between the two empty states, together with {@link isFiltered}: a filtered
   * section on an assetless entity must draw the DESIGNED empty state, not "this entity
   * has assets, but none match Video". See `entityHasNoAssets`.
   */
  hasNoAssets: boolean;
  /** Back to `all` + no saved filter — the empty-under-filter escape. */
  clearFilters: () => void;
  /**
   * The count the section's own count LINE renders.
   *
   * Summary-borne, so it is on screen while the section read is still in flight.
   * `null` = countless and renders nothing, which is both the pre-summary state and
   * the state under a saved filter (there is no per-predicate aggregation, and
   * `groupCounts` forbids a fetch to produce a count). `0` is a real zero and renders.
   */
  activeCount: number | null;
  rows: AssetSectionRow[];
  /** `meta.summary.total` — the section query's own `hits.total` (count = list). */
  total: number;
  isPending: boolean;
  /** The read ANSWERED, and answered with nothing — the ONLY empty-state gate. */
  isEmpty: boolean;
  isError: boolean;
  refetch: () => void;
  footer: OverflowFooter;
}

/** Everything the hook needs. `summary` may not have landed yet. */
export interface AssetSectionOptions {
  section: ViewSectionDefinition;
  entityId: string;
  summary?: ContextSummary;
  /** Test seam for the per-section abort budget (see `sectionTimeoutSignal`). */
  timeoutMs?: number;
}

export function useAssetSection(options: AssetSectionOptions): AssetSectionState {
  const { section, entityId, summary, timeoutMs } = options;
  const kind = assetKindOf(section);
  const previewSize = assetPreviewSize(section, kind);

  const { chips: savedFilters, dropped } = useMemo(() => savedFilterChips(section), [section]);

  const [expanded, setExpanded] = useState(false);
  // ONE piece of state for BOTH rows, which is what makes single-active a property of
  // the state shape rather than a rule two setters have to remember.
  const [active, setActive] = useState<ActiveAssetFilter>(() => ({
    type: initialAssetTypeChip(section),
    savedFilter: null,
  }));

  /*
    A filter change RESETS the expand.

    `expanded` is only ever set true, so without this one "View all ›" made every later
    chip click read at `assetPageSize` — 25 by default, up to 100 — unasked, and the AC's
    "gallery previews default to 4" held for the first filter only. The reflow is the
    sharper half: a chip change goes through `AssetPending`, which is sized from the
    DEFINITION's preview size, while up to 25 tiles arrive into it.

    Rejected: treating `expanded` as a section-level preference the reader set once. It is
    scoped to a LIST, and the list changes underneath it — "show me all of them" was asked
    about the videos, not about the documents.
  */
  const setTypeChip = useCallback((chip: AssetTypeChip) => {
    setExpanded(false);
    setActive({ type: chip, savedFilter: null });
  }, []);

  // The active chip OBJECT goes into state, not just its index — deliberately. Its
  // `predicates` object then rides the query key as one stable reference for as long as
  // the chip is active, and `isPageSizeOnlyKeyChange` compares nested param values by
  // IDENTITY: rebuilding the predicate map per render would make every "View all ›"
  // under a saved filter look like a filter change, drop the placeholder, and blank the
  // section — the vanishing-footer defect by another route.
  const setSavedFilter = useCallback(
    (index: number | null) => {
      const chip =
        index === null ? null : (savedFilters.find((entry) => entry.index === index) ?? null);
      setExpanded(false);
      // Selecting a saved filter resets the type row to `all`: the chip carries its own
      // `assetType`, so an ANDed type chip would either be redundant or contradict it.
      setActive(
        chip === null ? { type: 'all', savedFilter: null } : { type: 'all', savedFilter: chip }
      );
    },
    [savedFilters]
  );

  const clearFilters = useCallback(() => {
    setExpanded(false);
    setActive({ type: 'all', savedFilter: null });
  }, []);

  const filterParams = useMemo(() => activeFilterParams(active), [active]);
  const pageSize = expanded ? assetPageSize(section) : previewSize;

  const query = useSectionAssets(
    entityId,
    { ...filterParams, pageSize },
    timeoutMs === undefined ? undefined : { timeoutMs }
  );

  const rows = query.data?.items ?? [];
  const total = query.data?.total ?? 0;

  // Empty only counts when no filter narrowed the read: "no videos" under a chip is not
  // "this section has nothing".
  useReportSectionEmpty(section, query.isSuccess && rows.length === 0 && !isFilteredActive(active));

  return {
    kind,
    previewSize,
    expanded,
    expand: () => setExpanded(true),
    typeChip: active.type,
    setTypeChip,
    savedFilters,
    droppedSavedFilters: dropped,
    activeSavedFilter: active.savedFilter?.index ?? null,
    setSavedFilter,
    isFiltered: isFilteredActive(active),
    hasNoAssets: entityHasNoAssets(summary),
    clearFilters,
    // A saved filter is COUNTLESS because nothing can produce the number: `counts.assets`
    // is exactly `total` + `byType`, so no summary-borne value describes a predicate, and
    // fetching one would violate `groupCounts`' no-fetch-for-a-count rule.
    //
    // This is a FORCED DEVIATION, not compliance. The mock the AC's composition clause
    // names (`key-entity-page-location.html:277`) draws a count on every authored chip —
    // `All 24 · Photos 18 · Floorplans 4 · Docs 2` — so the ship deviates from its own
    // reference page, and it deviates because the backend leaves no alternative. Closing it
    // needs per-predicate buckets in `context_summary.py`, not a frontend change (residual 6).
    activeCount: active.savedFilter !== null ? null : assetChipCount(active.type, summary),
    rows,
    total,
    isPending: query.isPending,
    // `isSuccess` is the only signal that means "the server answered". False while the
    // read is in flight, which is exactly when "there is nothing here" would be a lie.
    isEmpty: query.isSuccess && rows.length === 0,
    isError: query.isError,
    refetch: () => void query.refetch(),
    footer: overflowFooter(rows.length, total, previewSize),
  };
}
