/**
 * SearchFacetPanel — dynamic facet controls.
 *
 * Renders whatever facets the flag-driven backend returns, keyed by facet
 * field, with a type-aware control per the facet's ``control`` kind:
 *
 * - ``multiselect`` → a checkbox list of value buckets (value + count), collapsed to the
 *   top {@link VISIBLE_FACET_VALUES} with an expand toggle;
 * - ``range`` → min/max numeric inputs bounded by the aggregation's range.
 *
 * There is NO hardcoded facet list: the component maps over the response facet
 * map. Selections are stored generically in the search store.
 */

import { memo, useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Checkbox } from '@/shared/components/ui/primitives';
import { useEntityNames } from '../entityNames';
import { useSelectedEntityNames } from '../hooks/useSelectedEntityNames';
import type { FacetPresenceMode, SearchFacet, SearchFacets } from '../types';
import { facetLabel, facetValueLabel, fieldLabel } from './facet-labels';

/**
 * Facets whose values are entity ids. Their buckets are shown by name: an id such as
 * `entity-193d050c-…` is what the filter sends, but it tells a reader nothing.
 */
export const ENTITY_ID_FACETS: ReadonlySet<string> = new Set(['asset.entities', 'entity.id']);

/**
 * How many value buckets a multiselect facet shows before collapsing.
 *
 * The server returns up to 50. Rendering all of them turns one high-cardinality facet — tags,
 * speaker, codec — into a scroll that buries every facet below it, so the panel stops being
 * scannable exactly where it matters most. Buckets arrive ordered by document count, so the
 * visible slice is the most-used values rather than an arbitrary prefix.
 */
export const VISIBLE_FACET_VALUES = 8;

export interface SearchFacetPanelProps {
  facets: SearchFacets | undefined;
  facetValues: Record<string, string[]>;
  facetRanges: Record<string, { min?: string; max?: string }>;
  /** Presence filters (`exists` / `missing`), keyed by facet field id. */
  facetPresence?: Record<string, FacetPresenceMode>;
  onToggleValue: (field: string, value: string) => void;
  onSetRange: (field: string, range: { min?: string; max?: string }) => void;
  /**
   * Set or clear a field's presence filter. Absent hides the control entirely.
   *
   * Optional so a caller that has not wired the URL param does not render a control that
   * appears to work and changes nothing — the failure mode the removed Asset/Clip pill had.
   */
  onSetPresence?: (field: string, mode: FacetPresenceMode | null) => void;
  /**
   * A field whose control should be scrolled to and highlighted — how a slash-command
   * selection lands (plan C.4a). A command names FIELDS, not values, so the only honest
   * response to choosing one is to reveal the control that can filter it.
   */
  focusedFieldId?: string | null;
  className?: string;
}

/**
 * Resolves names for entity ids the cache has not seen, through `GET /entities/{id}`.
 *
 * A component rather than a hook call in the facet, so only an entity facet reaches React
 * Query: every other facet renders with no query client involved.
 */
function EntityNameLookup({ ids }: { ids: string[] }) {
  useSelectedEntityNames(ids);
  return null;
}

function MultiselectFacet({
  field,
  facet,
  selected,
  onToggleValue,
}: {
  field: string;
  facet: SearchFacet;
  selected: string[];
  onToggleValue: (field: string, value: string) => void;
}) {
  // `entities` and `assets` for the closed-vocabulary value labels (`facetValueLabel`).
  const { t } = useI18n(['search', 'entities', 'assets']);
  const values = facet.values ?? [];
  const [expanded, setExpanded] = useState(false);
  /**
   * A long facet is collapsed to its top values, with a count of what is hidden.
   *
   * The server returns up to 50 buckets and the panel rendered all of them, which turns one
   * high-cardinality facet — tags, speaker, codec — into a scroll that buries every facet below
   * it. Buckets arrive ordered by document count, so the visible slice is the most-used values
   * rather than an arbitrary prefix.
   *
   * **A selected value is always visible**, even past the cut. Hiding a filter the user has
   * already applied would leave the results narrowed with no on-screen cause — the failure the
   * active-filter chips exist to prevent, reintroduced in the panel.
   */
  const overflow = values.length - VISIBLE_FACET_VALUES;
  const visible =
    expanded || overflow <= 0
      ? values
      : values.filter(
          (bucket, index) => index < VISIBLE_FACET_VALUES || selected.includes(String(bucket.value))
        );

  // Names for the entity ids on screen. Only the visible buckets are resolved, so a
  // collapsed facet costs at most VISIBLE_FACET_VALUES lookups; an id that does not
  // resolve (deleted, not readable) keeps showing the id.
  const isEntityFacet = ENTITY_ID_FACETS.has(field);
  const entityNames = useEntityNames();
  const valueLabel = (value: string) =>
    isEntityFacet ? (entityNames[value] ?? value) : facetValueLabel(field, value, t);

  if (values.length === 0) {
    return <p className="text-[11px] text-text-tertiary">{t('FILTERS.NO_VALUES')}</p>;
  }

  return (
    <div className="flex flex-col gap-1.5" role="group" aria-label={fieldLabel(field)}>
      {isEntityFacet && <EntityNameLookup ids={visible.map((bucket) => String(bucket.value))} />}
      {visible.map((bucket) => (
        <Checkbox
          key={String(bucket.value)}
          isSelected={selected.includes(String(bucket.value))}
          onChange={() => onToggleValue(field, String(bucket.value))}
        >
          <span className="flex w-full items-center gap-2 text-[12px]">
            <span className="min-w-0 truncate" title={String(bucket.value)}>
              {isEntityFacet
                ? valueLabel(String(bucket.value))
                : facetValueLabel(field, String(bucket.value), t)}
            </span>
            <span className="ml-auto text-[10px] text-text-tertiary">{bucket.count}</span>
          </span>
        </Checkbox>
      ))}
      {overflow > 0 && (
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="self-start rounded text-[11px] text-primary underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          data-testid={`search-facet-toggle-${field}`}
        >
          {expanded ? t('FILTERS.SHOW_LESS') : t('FILTERS.SHOW_MORE', { count: overflow })}
        </button>
      )}
    </div>
  );
}

/**
 * "Has any value" / "Has no value" for one facet (plan item 12).
 *
 * **Why this cannot be a value in the list above.** A `terms` aggregation only ever returns
 * buckets for documents that HAVE the field, so "untagged" is not a bucket and no combination
 * of value selections can express it. It is the complement of the whole facet, which is why it
 * sits beside the list rather than in it.
 *
 * **No count.** Every value above has one and this deliberately does not: a count here needs an
 * extra aggregation per facet on the most expensive read in the product, and "show me what is
 * missing metadata" does not depend on knowing the number before clicking. The asymmetry is
 * visible, which is better than a number that cost a second query.
 *
 * **Mutually exclusive, and each is a toggle.** Selecting one clears the other because a field
 * cannot both have and lack a value; clicking the active one clears it, so the filter is
 * undoable in place rather than only from the chip.
 */
function PresenceFacet({
  field,
  mode,
  onSetPresence,
}: {
  field: string;
  mode: FacetPresenceMode | undefined;
  onSetPresence: (field: string, next: FacetPresenceMode | null) => void;
}) {
  const { t } = useI18n(['search']);
  return (
    <div
      className="flex flex-wrap gap-1.5"
      role="group"
      aria-label={t('FILTERS.PRESENCE.LABEL', { field: fieldLabel(field) })}
    >
      {(['exists', 'missing'] as const).map((candidate) => {
        const active = mode === candidate;
        return (
          <button
            key={candidate}
            type="button"
            // `aria-pressed`, not `aria-checked`: this is a toggle button, and a radio would
            // promise a group where exactly one option is always chosen — here neither is the
            // normal state.
            aria-pressed={active}
            onClick={() => onSetPresence(field, active ? null : candidate)}
            data-testid={`facet-presence-${field}-${candidate}`}
            className={clsx(
              'rounded-full border px-2 py-0.5 text-[11px] transition-colors',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
              active
                ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10 text-[var(--color-text)]'
                : 'border-border text-text-tertiary hover:text-text'
            )}
          >
            {t(candidate === 'exists' ? 'FILTERS.PRESENCE.ANY' : 'FILTERS.PRESENCE.NONE')}
          </button>
        );
      })}
    </div>
  );
}

function RangeFacet({
  field,
  facet,
  range,
  onSetRange,
}: {
  field: string;
  facet: SearchFacet;
  range: { min?: string; max?: string };
  onSetRange: (field: string, range: { min?: string; max?: string }) => void;
}) {
  const { t } = useI18n(['search']);
  const bounds = facet.range;
  const inputClass = clsx(
    'w-full rounded-lg border border-border bg-surface px-2 py-1 text-[12px] text-text',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
  );
  return (
    <div className="flex items-center gap-2">
      <input
        type="number"
        value={range.min ?? ''}
        placeholder={bounds?.min != null ? String(bounds.min) : t('FILTERS.MIN')}
        aria-label={t('FILTERS.RANGE_MIN', { field: fieldLabel(field) })}
        onChange={(e) => onSetRange(field, { ...range, min: e.target.value })}
        className={inputClass}
      />
      <span className="text-[11px] text-text-tertiary">–</span>
      <input
        type="number"
        value={range.max ?? ''}
        placeholder={bounds?.max != null ? String(bounds.max) : t('FILTERS.MAX')}
        aria-label={t('FILTERS.RANGE_MAX', { field: fieldLabel(field) })}
        onChange={(e) => onSetRange(field, { ...range, max: e.target.value })}
        className={inputClass}
      />
    </div>
  );
}

export const SearchFacetPanel = memo(function SearchFacetPanel({
  facets,
  facetValues,
  facetRanges,
  facetPresence,
  onToggleValue,
  onSetRange,
  onSetPresence,
  focusedFieldId,
  className,
}: SearchFacetPanelProps) {
  const { t } = useI18n(['search']);
  const entries = facets ? Object.entries(facets) : [];
  const focusedRef = useRef<HTMLElement | null>(null);

  // Scroll the requested group into view once it exists. Keyed on the id so choosing
  // the same command twice does not re-scroll, and `block: 'nearest'` so a group already
  // on screen does not jump.
  useEffect(() => {
    if (!focusedFieldId) return;
    focusedRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }, [focusedFieldId]);

  if (entries.length === 0) {
    return null; // no facets in the response (unbound profile) → render nothing
  }

  return (
    <aside
      className={clsx('flex flex-col gap-4', className)}
      aria-label={t('FILTERS.TITLE')}
      data-testid="search-facets"
      data-onboarding="search-facets"
    >
      <h2 className="text-sm font-bold text-text">{t('FILTERS.TITLE')}</h2>
      {entries.map(([field, facet]) => (
        <section
          key={field}
          ref={field === focusedFieldId ? focusedRef : undefined}
          className={clsx(
            'flex flex-col gap-2',
            // A ring rather than a colour change: the group keeps its own semantics and
            // the highlight reads as "this is the one you asked for".
            field === focusedFieldId && 'rounded-lg ring-1 ring-[var(--color-primary)]/40 p-2 -m-2'
          )}
          data-testid={`facet-${field}`}
        >
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-text-tertiary">
            {/* Resolution order: a translation keyed on the FIELD ID, then the
                backend's friendly label (the binding's logical name), then the
                humanized field id.

                The backend label is not translatable — it is stored once per
                tenant in whatever language the author typed, which is why the
                French UI used to show English facet headings. Translating by
                field id is what makes a facet localizable; the backend label
                remains the fallback so a facet the UI has never heard of still
                gets the most specific name available.

                `||` inside `facetLabel`, not `??`: a blank logical name arrives
                as `""`, which `??` keeps, rendering an EMPTY heading above a
                working facet. */}
            {facetLabel(field, facet.label, t)}
          </h3>
          {facet.control === 'range' ? (
            <RangeFacet
              field={field}
              facet={facet}
              range={facetRanges[field] ?? {}}
              onSetRange={onSetRange}
            />
          ) : (
            <MultiselectFacet
              field={field}
              facet={facet}
              selected={facetValues[field] ?? []}
              onToggleValue={onToggleValue}
            />
          )}
          {onSetPresence && (
            <PresenceFacet
              field={field}
              mode={facetPresence?.[field]}
              onSetPresence={onSetPresence}
            />
          )}
        </section>
      ))}
    </aside>
  );
});
