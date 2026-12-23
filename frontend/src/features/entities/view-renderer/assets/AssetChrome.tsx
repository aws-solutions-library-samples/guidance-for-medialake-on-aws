/**
 * The frame chrome both asset sections share — the count line, the filter-chip row,
 * the overflow footer, the four non-list states, and the tile/row anchor.
 *
 * Role two of the split (model → chrome → thin key components). It
 * is here rather than duplicated twice because these are the parts a reviewer has to
 * be able to check ONCE: which state a reader sees, whether a tile is a real anchor,
 * and whether the numbers on screen agree.
 *
 * `ViewSection.tsx` already owns the `<section>` frame, the focusable `<h2>`, the
 * `aria-label`, per-section telemetry and the `FeatureErrorBoundary`. **Nothing in
 * this file renders a second `<section>` or `<h2>`.**
 *
 * ## Four states, and the reader must be able to tell them apart
 *
 * - {@link AssetPending} — the read is in flight. Not a claim, so it may never be
 *   drawn as one of the two empties.
 * - {@link AssetEmpty} — zero assets, NO filter: the designed empty state.
 *   **CTA-less on purpose** — see its doc.
 * - {@link AssetFilteredEmpty} — zero assets UNDER AN ACTIVE FILTER. This is what
 *   "empty filters render honestly" means, and it is a genuinely different fact: the
 *   reader has to be able to tell "this entity has no assets" from "this entity has no
 *   *videos*". Different testid, copy that NAMES the active filter, and a working
 *   clear-filter that returns to `all`.
 * - `SectionErrorState` from `../ViewSection` — a query error is not a thrown error,
 *   so it never reaches the boundary and the component renders it.
 *
 * There is deliberately **no UNBOUND state**: every asset filter is optional, so an
 * asset section with no bindings at all still issues a legal read. Inventing one would
 * be an authoring-gap message for a section that has no gap.
 *
 * Only components are exported, so this file spends none of the zero-headroom
 * `react-refresh/only-export-components` budget.
 */

import { clsx } from 'clsx';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { ChevronRight, RotateCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Skeleton, Toolbar } from '@/shared/components/ui/primitives';
import { useCardPlayerIsPlayingForItem } from '@/shared/components/cards';
import type { AssetSectionRow, ContextSummary } from '../../api';
import { useCountRepeatsBand } from '../bandCounts';
import { DESIGNED_EMPTY_CLASS } from '../emptyBlocks';
import { sectionSkeletonItemsHeight } from '../sectionSkeletons';
import { trackAssetNavigation } from '../telemetry';
import type { ViewSectionDefinition } from '../types';
import {
  ASSET_TYPE_CHIPS,
  assetChipCount,
  assetLinkSearch,
  countsAppearances,
  isAssetTombstone,
  selectionLabel,
  type AssetSavedFilterChip,
  type AssetTypeChip,
  type OverflowFooter,
} from './assetSectionModel';
import type { AssetSectionState } from './useAssetSection';

/**
 * A fixed chip's label.
 *
 * Five LITERAL `t()` calls, not `t(LABEL_KEYS[chip])`: a computed key is invisible to
 * `check-i18n-keys.mjs`, so a missing translation would ship unnoticed. Module-
 * private, so this `.tsx` file exports only components.
 */
function useTypeChipLabel(): (chip: AssetTypeChip) => string {
  const { t } = useI18n('entities');
  return (chip) => {
    switch (chip) {
      case 'all':
        return t('VIEW_RENDERER.ASSET_CHIP_ALL');
      case 'video':
        return t('VIEW_RENDERER.ASSET_CHIP_VIDEO');
      case 'audio':
        return t('VIEW_RENDERER.ASSET_CHIP_AUDIO');
      case 'image':
        return t('VIEW_RENDERER.ASSET_CHIP_IMAGE');
      case 'document':
        return t('VIEW_RENDERER.ASSET_CHIP_DOCUMENT');
      default: {
        // `chip` is `never` here, so adding a member to ASSET_TYPE_CHIPS without a
        // label is a TYPE error rather than a chip that renders its own key.
        const exhaustive: never = chip;
        return exhaustive;
      }
    }
  };
}

/** The chip row's shared box — a real `<button>`, so `Toolbar` gives it roving focus. */
const CHIP_BASE = clsx(
  'shrink-0 whitespace-nowrap rounded-full border px-2.5 py-1 text-micro-1 font-bold transition-colors',
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
);
const CHIP_ON = 'border-[var(--color-primary)] bg-[var(--color-primary)]/12 text-primary';
const CHIP_OFF =
  'border-[var(--surface-border)] bg-[var(--surface-bg)] text-ev-micro-muted hover:text-text';

/**
 * The filter-chip row — the five fixed type chips, then the authored saved-filter chips.
 *
 * **All five type chips render, always, in `ASSET_TYPE_CHIPS` order**, each carrying its
 * SUMMARY-borne count. A type with no `byType` row renders `0` and **stays enabled**:
 * clicking it gives the honest empty state, and a disabled control is a dead end that
 * tells the reader nothing about why.
 *
 * ## One single-select group, so `aria-current` — not five `aria-pressed` toggles
 *
 * The row is a single-select BY CONSTRUCTION: `setTypeChip` clears the saved filter and
 * `setSavedFilter` resets the type to `all`, so exactly one of the 5 + N chips is ever
 * active. `aria-pressed` modelled that as independent toggle buttons, which was wrong three
 * ways: a reader was told these are five independent pressable states when pressing one
 * RELEASES the others; the two halves of the row behaved differently under the same role (a
 * saved chip toggled off, a type chip did not); and while a saved filter was active every
 * type chip reported `aria-pressed="false"` including `all`, so the group reported no state
 * at all rather than its actual one. `JumpBar` is the in-repo precedent for one-active-in-a-
 * group and uses `aria-current`, which sidesteps all three.
 *
 * **And the un-press is gone from BOTH halves**, which is the consistency the old row
 * lacked. Clicking the active chip re-selects it and is a no-op, exactly as it always was
 * for a type chip. The group's release is the `all` chip — always on screen, because the spec
 * requires all five fixed chips to render — so a per-chip toggle-off was a second,
 * differently-shaped way to do the one thing `all` already does, available to only some
 * members of the group.
 *
 * **Saved-filter chips render COUNTLESS.** There is no per-predicate aggregation
 * anywhere (`counts.assets` is exactly `total` + `byType`), and `groupCounts.ts` forbids
 * a fetch to produce a count. That is a **forced deviation** from the composition clause,
 * not compliance with it: the mock the AC points at draws a count on every authored chip
 * (`key-entity-page-location.html:277` — `All 24 · Photos 18 · Floorplans 4 · Docs 2`).
 * Closing it needs per-predicate buckets in `context_summary.py`; a fetch HERE would break
 * `groupCounts`' rule, so please do not "fix" it in the frontend.
 *
 * One row, not two: the design system's Location reference draws a single chip row, and one row is
 * also what the skeleton's chip-row addend reserves.
 */
export function AssetFilterChips({
  sectionId,
  summary,
  typeChip,
  onSelectType,
  savedFilters,
  activeSavedFilter,
  onSelectSavedFilter,
}: {
  sectionId: string;
  summary: Parameters<typeof assetChipCount>[1];
  typeChip: AssetTypeChip;
  onSelectType: (chip: AssetTypeChip) => void;
  savedFilters: readonly AssetSavedFilterChip[];
  activeSavedFilter: number | null;
  onSelectSavedFilter: (index: number | null) => void;
}) {
  const { t } = useI18n('entities');
  const labelOf = useTypeChipLabel();
  const filtersLabel = t('VIEW_RENDERER.ASSET_FILTERS_LABEL');

  return (
    <Toolbar
      aria-label={filtersLabel}
      data-testid={`asset-filters-${sectionId}`}
      // Horizontal scroll rather than wrap, so the row is ALWAYS one chip tall — which
      // is what the skeleton's chip-row addend reserves. A wrapping row would make the
      // reserved height a function of how many chips the author wrote.
      //
      // The cost is concrete, not hypothetical: on the design system's own Location page this is five
      // fixed chips plus three authored ones, where DESIGN drew four — so at narrow widths
      // the chips past the fold are the authored ones, which are the only ones the AC's
      // composition clause names. Recorded as residual 17.
      className="scrollbar-thin gap-1.5 overflow-x-auto"
      // `gap-1.5` is a real override now. It used to be an inline
      // `style={{ gap: '6px' }}`, because the primitive composed with `clsx`: both gap
      // classes reached the element and Tailwind's scale ordering let `gap-2` win, so
      // the class looked applied and did nothing. `primitives/Toolbar` composes with
      // `cn` (tailwind-merge) now, which is the shared-primitive debt this call site
      // and `JumpBar` were both recording.
    >
      {ASSET_TYPE_CHIPS.map((chip) => {
        const isActive = activeSavedFilter === null && chip.key === typeChip;
        const count = assetChipCount(chip.key, summary);
        return (
          <button
            key={chip.key}
            type="button"
            // `'true'`, not `'page'` — in-section filter state, not a link to the current
            // page. The same value and the same reason as `JumpBar`'s chips.
            aria-current={isActive ? 'true' : undefined}
            data-testid={`asset-chip-${sectionId}-${chip.key}`}
            onClick={() => onSelectType(chip.key)}
            className={clsx(CHIP_BASE, isActive ? CHIP_ON : CHIP_OFF)}
          >
            {labelOf(chip.key)}
            {count === null ? null : (
              <span
                data-testid={`asset-chip-count-${sectionId}-${chip.key}`}
                className="ml-1 font-mono"
              >
                {count}
              </span>
            )}
          </button>
        );
      })}
      {savedFilters.length > 0 ? (
        <span
          aria-hidden="true"
          className="mx-0.5 h-4 w-px shrink-0 bg-[var(--surface-border)]"
          data-testid={`asset-filters-divider-${sectionId}`}
        />
      ) : null}
      {savedFilters.map((filter) => {
        const isActive = activeSavedFilter === filter.index;
        return (
          <button
            key={filter.index}
            type="button"
            aria-current={isActive ? 'true' : undefined}
            data-testid={`asset-saved-filter-${sectionId}-${filter.index}`}
            // No un-press: the group's release is the `all` chip, which is always on
            // screen. See the component doc.
            onClick={() => onSelectSavedFilter(filter.index)}
            className={clsx(CHIP_BASE, isActive ? CHIP_ON : CHIP_OFF)}
          >
            {/* Author-entered, so plain text children — escaped at the component
                boundary, as entered. And COUNTLESS, see the doc. */}
            {filter.label}
          </button>
        );
      })}
    </Toolbar>
  );
}

function assetCountText(
  t: (key: string, options: { count: number }) => string,
  chip: AssetTypeChip,
  count: number,
  appearances: boolean
): string {
  switch (chip) {
    case 'video':
      return t('VIEW_RENDERER.ASSET_COUNT_VIDEO', { count });
    case 'audio':
      return t('VIEW_RENDERER.ASSET_COUNT_AUDIO', { count });
    case 'image':
      return t('VIEW_RENDERER.ASSET_COUNT_IMAGE', { count });
    case 'document':
      return t('VIEW_RENDERER.ASSET_COUNT_DOCUMENT', { count });
    default:
      return appearances
        ? t('VIEW_RENDERER.ASSET_APPEARANCE_COUNT', { count })
        : t('VIEW_RENDERER.ASSET_COUNT', { count });
  }
}

/**
 * The SUMMARY-borne count line, rendered above the tiles.
 *
 * "Counts render before lists" is only true if the number does not come from the
 * section read — so this renders from `assetChipCount`, which is summary-only, and is
 * therefore on screen while the section query is still pending.
 *
 * It follows the **ACTIVE** chip, while the jump-chip badge reads
 * `groupCounts.sectionPrimaryCount`, whose asset arm is `counts.assets.total` — what the
 * section can REACH. So a reader who narrows to `video` sees a smaller number here than in
 * the badge, and **that is correct**: the badge and its section agree
 * because a relationship section's direction is a property of the DEFINITION, whereas a chip
 * is transient USER state and page chrome does not track a section's transient UI. The badge
 * deliberately does NOT read `bindings.assetType` — that field is the opening chip, i.e. the
 * initial value of transient state, and a badge tracking it went stale the moment the reader
 * moved. Said out loud here because the difference otherwise reads as a bug.
 *
 * `null` = countless, which renders nothing (no summary yet, or a saved filter is
 * active). `0` is a REAL zero and renders — the same rule the badge keeps.
 */
export function AssetCount({
  sectionId,
  count,
  appearances = false,
  chip = 'all',
}: {
  sectionId: string;
  count: number | null;
  /**
   * The active type chip. A chip is a filter, not a change in the total, so under one the
   * line names the kind ("6 videos") and cannot be read as a second total next to the band.
   */
  chip?: AssetTypeChip;
  /** The count is of timed edges (one per appearance), not of distinct assets. */
  appearances?: boolean;
}) {
  const { t } = useI18n('entities');
  const repeatsBand = useCountRepeatsBand(sectionId, count);
  if (count === null || repeatsBand) return null;
  return (
    <p
      data-testid={`asset-count-${sectionId}`}
      className="text-micro-1 font-bold text-ev-micro-muted"
    >
      {assetCountText(t, chip, count, appearances)}
    </p>
  );
}

/**
 * "N of M · View all ›" — rendered iff `M > previewSize`.
 *
 * An in-section EXPAND, not a navigation: there is no asset-section route. Once
 * expanded the button is gone and the numbers stand as the record of what is loaded —
 * there is no infinite-query hook for this endpoint, so there is no honest second page
 * to offer.
 */
export function AssetFooter({
  sectionId,
  footer,
  expanded,
  onExpand,
}: {
  sectionId: string;
  footer: OverflowFooter;
  expanded: boolean;
  onExpand: () => void;
}) {
  const { t } = useI18n('entities');
  if (!footer.show) return null;
  return (
    <div
      data-testid={`asset-footer-${sectionId}`}
      className="mt-2 flex items-center gap-1.5 border-t border-[var(--surface-border)] pt-1.5 text-micro-1 text-ev-micro-muted"
    >
      <span data-testid={`asset-footer-count-${sectionId}`}>
        {t('VIEW_RENDERER.ASSET_SHOWING', { shown: footer.shown, total: footer.total })}
      </span>
      {expanded ? null : (
        <Button
          variant="unstyled"
          onPress={onExpand}
          data-testid={`asset-view-all-${sectionId}`}
          className="inline-flex items-center gap-0.5 rounded text-primary hover:underline"
        >
          {t('VIEW_RENDERER.ASSET_VIEW_ALL')}
          <ChevronRight aria-hidden="true" className="size-3" />
        </Button>
      )}
    </div>
  );
}

/**
 * The section is configured but nothing on screen is an answer yet.
 *
 * **The ITEM BLOCK only — `sectionSkeletonItemsHeight`, never `sectionSkeletonHeight`.**
 * This lives in the `body` slot, UNDER the real count line and the real chip row, so a
 * placeholder at the full reserved height paints the chrome addend a second time: a default
 * gallery reserved 267px (200 items + 67 chrome) as a lazy placeholder, then occupied 321px
 * while mounted-pending (14 + 8 + 24 + 8 + 267) and 254px once the tiles landed — two
 * shifts on one lazy arrival. That is the reserved ≠ rendered defect (the
 * page moves), produced by mis-applying the fix for that same defect.
 *
 * The items-only height is a FUNCTION of the skeleton module rather than
 * `height - (spec.chrome ?? 0)` here, so no component has to reach into a `SkeletonSpec`
 * to work out what its own chrome was — and the two asset components, `AssetFooter`'s
 * conditional and the addend stay in one place.
 *
 * Rejected: hoisting the pending branch to an early return above the chrome, which is what
 * `RelationshipListSection` does for its direction-undecided window. A chip change is what
 * produces most pending states after the first, and dropping the chip row mid-load would
 * take away the control the reader just used.
 *
 * Deliberately NOT `CardGridSkeleton`, which needs a `CardConfigProvider`, measures its
 * columns at runtime, and whose `asset` variant is a 160px block against this story's 200px
 * budget.
 */
export function AssetPending({ section }: { section: ViewSectionDefinition }) {
  return (
    <div data-testid={`asset-pending-${section.id}`}>
      <Skeleton variant="rectangular" height={`${sectionSkeletonItemsHeight(section)}px`} />
    </div>
  );
}

/**
 * Zero assets, NO filter — the designed empty state.
 *
 * **CTA-less, deliberately.** `ViewSurface`'s only asset-shaped opener is
 * `openAssetPicker({namespace, field})`, which is the metadata KEY-ART write seam:
 * using it here would write an asset's thumbnail path into a metadata field, which is
 * an error class this code has made before. And the requirement does not ask for a CTA —
 * its clause is "empty filters render honestly"; the capability-gated dashed CTA block
 * belongs to the story that has a correct opener for it.
 *
 * Two things a CTA needs, recorded: a `ViewSurface` opener that creates an
 * entity→asset LINK (not a metadata write), and a server-evaluated action key for it
 * (`summary.actions` carries `update`/`link`/`delete`/`manageViews`, and `link` today
 * means the relationship dialog).
 */
export function AssetEmpty({ sectionId }: { sectionId: string }) {
  const { t } = useI18n('entities');
  return (
    <div className={DESIGNED_EMPTY_CLASS} data-testid={`asset-empty-${sectionId}`}>
      <p className="text-[11.5px] font-extrabold text-text-secondary">
        {t('VIEW_RENDERER.ASSET_EMPTY')}
      </p>
      <p className="mt-1 text-[11px] text-ev-micro-muted">{t('VIEW_RENDERER.ASSET_EMPTY_DESC')}</p>
    </div>
  );
}

/**
 * Zero assets UNDER AN ACTIVE FILTER — a different state from {@link AssetEmpty}.
 *
 * This is the AC's "empty filters render honestly". A section that drew one message for
 * both would tell a reader looking for videos that the entity has no assets, which is
 * the defect the clause exists to prevent. So: its own testid, copy that NAMES the
 * active filter, and a clear-filter affordance that returns to `all` and re-issues an
 * unfiltered read.
 */
export function AssetFilteredEmpty({
  sectionId,
  typeChip,
  savedFilterLabel,
  onClear,
}: {
  sectionId: string;
  /** The active fixed chip, used when no saved filter is active. */
  typeChip: AssetTypeChip;
  /** The active saved filter's authored label, or `null`. Wins when present. */
  savedFilterLabel: string | null;
  onClear: () => void;
}) {
  /*
    `ASSET_FILTERED_EMPTY_DESC` no longer asserts a population.

    It read "This entity has assets, but none match {{filter}}" — a claim about the entity
    that this state has NOT checked, and that is false whenever `bindings.assetType` pins a
    type on an entity with `counts.assets.total: 0`. The copy now describes only what is
    known here (this filter matched nothing) and points at the escape. The assetless case is
    routed to `AssetEmpty` by {@link AssetSectionEmptyState}, so the two facts are told apart
    by the caller rather than by a sentence that guesses.
  */
  const { t } = useI18n('entities');
  const labelOf = useTypeChipLabel();
  // The label resolution lives here so the five literal `t()` keys stay in ONE place.
  const filterLabel = savedFilterLabel ?? labelOf(typeChip);
  return (
    <div className={DESIGNED_EMPTY_CLASS} data-testid={`asset-filtered-empty-${sectionId}`}>
      <p className="text-[11.5px] font-extrabold text-text-secondary">
        {t('VIEW_RENDERER.ASSET_FILTERED_EMPTY', { filter: filterLabel })}
      </p>
      <p className="mt-1 text-[11px] text-ev-micro-muted">
        {t('VIEW_RENDERER.ASSET_FILTERED_EMPTY_DESC', { filter: filterLabel })}
      </p>
      <Button
        variant="ghost"
        size="sm"
        onPress={onClear}
        data-testid={`asset-clear-filter-${sectionId}`}
        className="mt-2 h-7 min-w-0 px-2 text-micro-1"
      >
        <RotateCcw aria-hidden="true" className="size-3" />
        {t('VIEW_RENDERER.ASSET_CLEAR_FILTER')}
      </Button>
    </div>
  );
}

/**
 * The count line plus the chip row — the chrome BOTH asset components render, unchanged
 * between them.
 *
 * Extracted because it was a byte-identical ~15-line fragment in `AssetGallerySection` and
 * `AssetTableSection`, which meant the invariant "the count line comes before the chips and
 * both come before the body" lived twice. One component, two thin callers.
 */
export function AssetSectionChrome({
  sectionId,
  summary,
  state,
}: {
  sectionId: string;
  summary: ContextSummary | undefined;
  state: AssetSectionState;
}) {
  return (
    <>
      {/* The summary counts EDGES. A person who appears four times in one programme has
          four timed edges to it, so the number is appearances, and calling it "assets"
          contradicted a grid that shows the same asset four times. */}
      <AssetCount
        sectionId={sectionId}
        count={state.activeCount}
        appearances={countsAppearances(state.rows)}
        chip={state.typeChip}
      />
      <AssetFilterChips
        sectionId={sectionId}
        summary={summary}
        typeChip={state.typeChip}
        onSelectType={state.setTypeChip}
        savedFilters={state.savedFilters}
        activeSavedFilter={state.activeSavedFilter}
        onSelectSavedFilter={state.setSavedFilter}
      />
    </>
  );
}

/**
 * WHICH empty state a settled-with-nothing asset section draws — decided once, for both
 * components.
 *
 * Two conditions, and the order matters:
 *
 * 1. **The entity has no assets at all** (`state.hasNoAssets`, summary-borne) → the
 *    DESIGNED empty state, whatever the active chip. `bindings.assetType` is a default, so
 *    a pinned section is `isFiltered` from its first paint; keying on `isFiltered` alone made
 *    `AssetEmpty` unreachable for every pinned section and told an assetless entity it had
 *    assets. A filtered section on an assetless entity saying "This entity has assets, but
 *    none match Video" is simply false.
 * 2. **A filter is active and the entity does have assets** → the filtered state, naming the
 *    active chip or the authored saved-filter label, with a clear-filter that returns to
 *    `all`. This is the AC's "empty filters render honestly": the reader has to be able to
 *    tell "no videos here" from "nothing here".
 *
 * The `savedFilters.find(...)` label lookup was the second byte-identical duplicate across
 * the two components and now happens here.
 */
export function AssetSectionEmptyState({
  sectionId,
  state,
}: {
  sectionId: string;
  state: AssetSectionState;
}) {
  if (state.isFiltered && !state.hasNoAssets) {
    return (
      <AssetFilteredEmpty
        sectionId={sectionId}
        typeChip={state.typeChip}
        savedFilterLabel={
          state.savedFilters.find((filter) => filter.index === state.activeSavedFilter)?.label ??
          null
        }
        onClear={state.clearFilters}
      />
    );
  }
  return <AssetEmpty sectionId={sectionId} />;
}

/**
 * The asset anchor — the ONE navigation element every tile and row goes through.
 *
 * **A real `Link`, never a `<div onClick={navigate}>`.** Middle-click, cmd-click,
 * copy-link, focus order and the status-bar href all come free from an anchor and are
 * silently lost by a handler. `to="/assets/$assetId"` is the literal nine other call
 * sites already hardcode; no helper exists and inventing one for a tenth is not this
 * story's business. The `onClick` emits telemetry ONLY — navigation is the `Link`'s job.
 *
 * **A tombstoned row is NOT a link.** A plain `<span>`, `data-tombstone="true"`,
 * `italic opacity-70` — the same treatment `CounterpartLink` gives a dead counterpart,
 * and not cosmetic: `/assets/$assetId` has a loader that `ensureQueryData`s the asset
 * and an `errorComponent: DefaultNotFoundComponent`, so a link to a deleted asset lands
 * the reader on a not-found screen. The flag is read in exactly one place
 * ({@link isAssetTombstone}), and it is at `display.tombstone` — NOT
 * `counterpart.tombstone`, so the relationship `isTombstone` cannot be reused.
 *
 * The marking is also TEXT (`sr-only`), because neither a class nor a `data-`
 * attribute reaches a screen reader: without it the only perceivable difference
 * from a live row was the ABSENCE of a link, and an absence is not a signal. The
 * key is shared with the graph list, the relationship table and the breadcrumb so
 * the phrasing cannot drift between surfaces.
 */
export function AssetLink({
  entityId,
  row,
  via,
  className,
  testId,
  children,
}: {
  /** The PAGE entity id — the navigation telemetry's `from`. */
  entityId: string;
  row: AssetSectionRow;
  /** What was clicked: `asset-card` or `asset-row`. */
  via: string;
  className?: string;
  testId: string;
  children: React.ReactNode;
}) {
  const { t } = useI18n('entities');
  const assetId = row.assetId;
  // Always called (Rules of Hooks) — a tombstoned/id-less row is never playing, so
  // this is inert there. `assetId ?? ''` keeps the hook's key stable rather than
  // conditional on a value this same render may not have.
  const playerIsPlaying = useCardPlayerIsPlayingForItem(assetId ?? '');
  if (isAssetTombstone(row) || !assetId) {
    return (
      <span
        data-testid={testId}
        data-tombstone="true"
        className={clsx(className, 'italic opacity-70')}
      >
        {children}
        <span className="sr-only">{t('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT')}</span>
      </span>
    );
  }
  // The APPEARANCE's own offset, turned into the asset route's deep link.
  //
  // Emitted here rather than per component so the gallery tile and the table row cannot
  // drift about where a row points, and so this stays a real `<Link>` — middle-click, copy
  // link address and back all keep working, which an onClick-based seek would break.
  //
  // `te` rides along only with a `t`: the route ignores an out point that is not above the
  // in point, so sending one alone would be a parameter that silently does nothing. An
  // interview also carries its `parts`, so the asset page marks it in its scrubber.
  // `undefined` (not `{}`) when there is no offset, so an untimed row's URL is byte-identical
  // to what it was before this existed.
  const linkSearch = assetLinkSearch(row);
  const search = linkSearch.t === undefined ? undefined : linkSearch;

  return (
    <Link
      to="/assets/$assetId"
      params={{ assetId }}
      search={search}
      data-testid={testId}
      className={className}
      // EXPLICIT accessible name, so the anchor's name no longer depends on the
      // concatenation of whatever its children happen to render.
      //
      // It used to depend on exactly that, and the dependency was fragile: the tile's
      // thumbnail had to be `alt=""` or the link announced the filename twice
      // ("STAGE_A_WIDE_001, STAGE_A_WIDE_001, Has photo"). The tile now composes the
      // SHARED asset card, whose `ImageRenderer` sets `alt={filename}` for the assets
      // grid — correct there, where the image is the only name — which would have
      // reintroduced the duplicate here.
      //
      // `aria-label` on an `<a>` is reliably exposed (unlike on a generic element), so
      // naming the link once at this boundary makes the inner markup free to change.
      // The role rides the name because it is the one thing distinguishing two links to
      // the same asset under different relationships — which is exactly what
      // `selectionLabel` already builds for the checkbox, so the two affordances for one
      // row cannot describe it differently.
      aria-label={selectionLabel(row, t('VIEW_RENDERER.UNTITLED_ENTITY'))}
      onClick={(e) => {
        /*
          While this asset's card player is PLAYING, a plain click must not navigate.

          `VideoRenderer`/`AudioRenderer` already `stopPropagation()` on their own
          pointer/click events, which is enough to stop `CardRoot`'s OWN `onPress`
          (react-aria press handling, dispatched from the SAME element the stop runs
          on). It is NOT enough here: this tile has no `onPress` at all — the tile is
          nested INSIDE this anchor (see the module doc), and the anchor's `onClick`
          is a react-router listener on an ANCESTOR element. `stopPropagation` on a
          descendant halts React's synthetic bubble through THAT tree, but the anchor
          sits above the player in the DOM and is a second, independent listener the
          player's stop was never reaching — hitting play on a linked-asset tile
          navigated to the asset detail page instead of just playing (live report).

          `AssetCard.handlePress` (the full `/assets` card, which has no such
          ancestor) applies the exact same "playing suppresses a PLAIN press" rule
          through `useCardPlayerIsPlayingForItem`; this mirrors it at the ANCHOR
          instead, which is this component's actual click owner. Only a plain click
          is suppressed — a modifier click (open in new tab, copy link) still
          navigates, because that intent has nothing to do with playback.
        */
        if (playerIsPlaying && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
          e.preventDefault();
          return;
        }
        trackAssetNavigation({
          fromEntityId: entityId,
          assetId,
          via,
          // The role the asset plays relative to this entity — without it the metric
          // cannot say which kind of link people actually traverse.
          relationshipType: row.relationshipType,
        });
      }}
    >
      {children}
    </Link>
  );
}
