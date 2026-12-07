/**
 * The search URL is the source of truth for what was searched.
 *
 * Before this module only `q` and `semantic` lived in the address. Facet selections,
 * ranges, sort and the chosen profile lived in the zustand store, which meant a filtered
 * search was not shareable, browser back did not undo a facet click, and two features that
 * persist filters could not replay them:
 *
 * - a **saved search** stores `{query, profileId, filters}` server-side and
 *   `SaveSearchButton` sends all three, but the replay link carried only `q`, so the
 *   filters were dropped;
 * - a **history entry** stores the same, and its link set `profileId`, which the route
 *   schema did not accept — so the router stripped it.
 *
 * ## Why facets travel as ONE json param per kind, not as pretty per-field params
 *
 * `?fld-system-asset-tags=live,concert` reads better than
 * `?f=%7B%22fld-system-asset-tags%22%3A%5B%22live%22%5D%7D`, and it was the first design.
 * Three properties of the real data ruled it out:
 *
 * 1. **Field ids are opaque minted ids** — `fld-system-asset-video-codec`,
 *    `fld-tenant-shoot-day`. Human labels are resolved separately (`facet-labels.ts`), so
 *    no encoding makes the address legible. The legibility argument that motivated the
 *    flat form does not survive contact with the ids.
 * 2. **Facet values are arbitrary corpus strings** — tags, titles, speaker names. Any
 *    delimiter scheme therefore needs an escaping rule, and a tag containing a comma
 *    silently splitting into two filters is a data-dependent bug that shows up in
 *    production and not in tests. JSON escapes correctly for free, and the router's
 *    default serializer round-trips it — verified for `#`, spaces and commas.
 * 3. **A field id may contain `.`** (see `facetLabelKey`, which exists because dotted ids
 *    reach the client), so neither `f.{fieldId}=` nor a bare top-level `{fieldId}=` is a
 *    safe key shape. Top-level would additionally let a tenant's facet collide with a
 *    reserved param: a facet whose id were `sort` would overwrite the sort.
 *
 * So: `f` carries values, `r` carries ranges, both namespaced, both records keyed by field
 * id. The split mirrors the request body's `filters.values` / `filters.ranges`, so there is
 * one shape to reason about from address bar to query DSL.
 *
 * ## Ordering is canonical on write, because the serializer does not do it
 *
 * `defaultStringifySearch` preserves key insertion order: `{a, b}` and `{b, a}` are the
 * same logical filter at two different addresses. That is not merely untidy — the URL feeds
 * `useContentSearch`'s react-query key, so ticking two facets in the other order would miss
 * the cache and refetch identical data, and two users would paste each other links that
 * look different for the same search. {@link canonicalizeFacetValues} and
 * {@link canonicalizeFacetRanges} sort field ids and values so one state has one address.
 *
 * ## `pageSize` is deliberately absent
 *
 * It is a view preference, persisted per user in the store, not part of what was searched.
 * Putting it in the address would make a shared link impose the sender's page size on the
 * recipient. Sort and profile DO belong there — both change which results are seen first,
 * or which corpus is searched at all.
 *
 * ## Reading is permissive on purpose
 *
 * A profile revision can retire a field that an old bookmark still names. Every entry is
 * validated and dropped individually rather than failing the route: a stale bookmark must
 * still load the search it can express. The backend independently reports a selection it
 * cannot bind as a `fieldNotExposedByProfile` / `projectionBindingMissing` degradation, so
 * a dropped filter is still accounted for — by the side that knows the bindings.
 */

import { z } from 'zod';
import { submittedScope } from './lens/resolveScope';
import type { FacetPresenceMode, SearchSort } from './types';

/**
 * Router `state` updater a history/saved-search replay navigates with, so the search box
 * re-hydrates over a draft (`useCommittedSearchKey` reads `searchReplay`).
 */
export const markSearchReplay = <T extends object>(prev: T): T => ({
  ...prev,
  searchReplay: true,
});

/**
 * Router `state` updater tagging HOW a search was reached (`new`, `edit`, `profile-change`),
 * read back by telemetry. It replaces any previous tag rather than merging, so a refinement
 * after a tagged search is not mis-recorded as the same kind of transition.
 */
export const withTransition =
  (origin: SearchTransitionOrigin) =>
  <T extends object>(prev: T): T => {
    const rest = { ...prev } as T & { searchReplay?: unknown };
    delete rest.searchReplay;
    return { ...rest, searchTransition: origin };
  };

/** Facet selections as they travel in the URL and in the request body. */
export type FacetValues = Record<string, string[]>;

/** Facet ranges as they travel in the URL: the CLIENT's `min`/`max` vocabulary, matching
 * `SearchFilters.facetRanges` and the bounds the facet aggregation reports.
 *
 * Not the query's `gte`/`lte`. `buildContentSearchBody` already owns that translation and
 * is tested on it; carrying the query vocabulary here would mean translating URL → filters
 * and then filters → body, and two translations of one value is one more place to invert a
 * bound. The only place the two vocabularies meet is {@link buildSearchHref}, which reads
 * persisted filters that were stored in the body's shape.
 */
export type FacetRanges = Record<string, { min?: string; max?: string }>;

/**
 * Presence filters as they travel in the URL: `{fieldId: 'exists' | 'missing'}`.
 *
 * Same vocabulary end to end — URL, store, request body, chip label — because unlike ranges
 * there is nothing to translate, and inventing a second spelling would create the translation
 * this type exists without.
 */
export type FacetPresence = Record<string, FacetPresenceMode>;

/**
 * Sort keys every profile answers without a binding, mirroring the backend's rule: these
 * three need no profile binding, any other field id is refused unless the profile binds it
 * (`content_search.py`). The schema therefore cannot enumerate valid sorts — it accepts any
 * non-empty string and lets the server be the authority.
 */
export const INTRINSIC_SORT_KEYS = ['relevance', 'createdAt', 'updatedAt'] as const;

/**
 * A URL flag that must also accept its string form.
 *
 * The existing `semantic` param established this: a schema accepting only a boolean
 * silently dropped the flag on a pasted or reloaded link, turning a shared semantic search
 * into a keyword one with no sign it happened.
 */
const urlBoolean = z
  .union([z.boolean(), z.literal('true'), z.literal('false')])
  .optional()
  .default(false)
  .transform((value) => value === true || value === 'true');

/** A non-empty string, or `undefined` — never an empty string in the address. */
const presentString = z.string().trim().min(1).optional().catch(undefined);

/**
 * Facet values: `{fieldId: [value, ...]}`, dropping anything unusable.
 *
 * Per-entry `catch` rather than a whole-object one: a single malformed entry in a long
 * bookmark should cost that entry, not every filter beside it.
 */
const facetValuesSchema = z
  .record(z.string().min(1), z.array(z.string()).catch([]))
  .optional()
  .catch(undefined)
  .transform((raw) => (raw ? canonicalizeFacetValues(raw) : undefined));

/**
 * Presence filters: `{fieldId: 'exists' | 'missing'}`, dropping anything else.
 *
 * The mode is validated here rather than passed through, unlike a field id: a field id is a
 * per-tenant question the server answers, but the operator vocabulary is fixed by this
 * contract, so an unknown mode in a bookmark is a stale URL and the entry is the only thing
 * that should be lost.
 */
const facetPresenceSchema = z
  .record(z.string().min(1), z.enum(['exists', 'missing']).catch('exists' as const))
  .optional()
  .catch(undefined)
  .transform((raw) => (raw ? canonicalizeFacetPresence(raw) : undefined));

/** Facet ranges: `{fieldId: {min?, max?}}`, dropping bounds that express nothing. */
const facetRangesSchema = z
  .record(
    z.string().min(1),
    z.object({ min: z.string().optional(), max: z.string().optional() }).catch({})
  )
  .optional()
  .catch(undefined)
  .transform((raw) => (raw ? canonicalizeFacetRanges(raw) : undefined));

/**
 * The full search address.
 *
 * `q` and `semantic` keep their existing names and semantics — deep links already in the
 * wild must keep working.
 */
export const searchUrlSchema = z.object({
  q: z.string().optional().default(''),
  semantic: urlBoolean,
  /** The chosen search profile, or absent to follow the tenant default. */
  profileId: presentString,
  /**
   * What the search covers: `all` (entities first, then assets, as two sections), `assets`
   * only, or `entities` only. PRESENT means the reader chose it in the scope pill — `all`
   * included, written as `scope=all`. ABSENT means "derive it": a query that is only `#` tokens
   * is entities, anything else follows the profile. Keeping the explicit choice distinguishable
   * from the derived one is what lets a derived scope be withdrawn when the query changes.
   * In the URL so a shared link searches the same thing.
   */
  scope: z.enum(['all', 'assets', 'entities']).optional().catch(undefined),
  /** `relevance` | `createdAt` | `updatedAt` | any field id the profile binds. */
  sort: presentString,
  order: z.enum(['asc', 'desc']).optional().catch(undefined),
  /** Facet selections, keyed by logical field id. */
  f: facetValuesSchema,
  /** Facet ranges, keyed by logical field id. */
  r: facetRangesSchema,
  /** Presence filters (`exists` / `missing`), keyed by logical field id. */
  p: facetPresenceSchema,
  /**
   * Relevance gate position, 0 (show everything) to 1 (top result only).
   *
   * In the address so a shared or reloaded link reproduces the list the sender was
   * actually looking at. A gate held only in memory would make a pasted URL show a
   * different, longer result set than the one being discussed.
   *
   * `catch` rather than a strict parse, for the same reason `semantic` has one: a
   * hand-edited or truncated value should fall back to the default, not blank the page.
   * Absent means the default, so the common case stays out of the URL entirely.
   */
  rel: z.coerce.number().min(0).max(1).optional().catch(undefined),
});

/** The parsed search address. */
export type SearchUrlState = z.infer<typeof searchUrlSchema>;

/**
 * Drop empty selections and sort field ids and values, so one filter state has one address.
 *
 * An empty array expresses no constraint, so keeping it would put a filter in the address
 * that narrows nothing — and it would make "no selection" and "selection cleared" two
 * different URLs for the same result set.
 */
export function canonicalizeFacetValues(raw: FacetValues): FacetValues | undefined {
  const entries = Object.entries(raw)
    .map(([fieldId, values]) => {
      const unique = [...new Set(values.filter((v) => v !== ''))].sort();
      return [fieldId, unique] as const;
    })
    .filter(([, values]) => values.length > 0)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  if (entries.length === 0) return undefined;
  return Object.fromEntries(entries);
}

/** Drop unbounded ranges and sort field ids, for the same reason as the values above. */
export function canonicalizeFacetRanges(raw: FacetRanges): FacetRanges | undefined {
  const entries = Object.entries(raw)
    .map(([fieldId, bound]) => {
      const spec: { min?: string; max?: string } = {};
      // `min` before `max` in insertion order too, so two equal ranges serialize alike.
      if (bound.min !== undefined && bound.min !== '') spec.min = bound.min;
      if (bound.max !== undefined && bound.max !== '') spec.max = bound.max;
      return [fieldId, spec] as const;
    })
    .filter(([, spec]) => spec.min !== undefined || spec.max !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  if (entries.length === 0) return undefined;
  return Object.fromEntries(entries);
}

/** Sort field ids so one presence state has one address, for the same reason as values. */
export function canonicalizeFacetPresence(raw: FacetPresence): FacetPresence | undefined {
  const entries = Object.entries(raw)
    .filter(([, mode]) => mode === 'exists' || mode === 'missing')
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  if (entries.length === 0) return undefined;
  return Object.fromEntries(entries);
}

/**
 * Set or clear one field's presence filter, returning the next canonical map.
 *
 * Passing the mode already set CLEARS it, so the control is a toggle rather than a
 * one-way switch — the same behaviour {@link toggleFacetValueInUrl} gives a value, and the
 * reason a user can undo "Untagged" by clicking it again.
 */
export function setFacetPresenceInUrl(
  current: FacetPresence | undefined,
  fieldId: string,
  mode: FacetPresenceMode | null
): FacetPresence | undefined {
  const next = { ...current };
  if (mode === null || next[fieldId] === mode) {
    delete next[fieldId];
  } else {
    next[fieldId] = mode;
  }
  return canonicalizeFacetPresence(next);
}

/**
 * Toggle one value of one facet, returning the next canonical values (or `undefined`).
 *
 * Pure, so the route can hand the result straight to `navigate` — the URL is the state, and
 * a reducer that mutated a store would put the two out of step.
 */
export function toggleFacetValueInUrl(
  current: FacetValues | undefined,
  fieldId: string,
  value: string
): FacetValues | undefined {
  const existing = current?.[fieldId] ?? [];
  const next = existing.includes(value)
    ? existing.filter((v) => v !== value)
    : [...existing, value];
  return canonicalizeFacetValues({ ...current, [fieldId]: next });
}

/** Set or clear one facet's range, returning the next canonical ranges. */
export function setFacetRangeInUrl(
  current: FacetRanges | undefined,
  fieldId: string,
  bound: { min?: string; max?: string }
): FacetRanges | undefined {
  return canonicalizeFacetRanges({ ...current, [fieldId]: bound });
}

/** Remove one facet's range entirely. */
export function clearFacetRangeInUrl(
  current: FacetRanges | undefined,
  fieldId: string
): FacetRanges | undefined {
  if (!current) return undefined;
  const next = { ...current };
  delete next[fieldId];
  return canonicalizeFacetRanges(next);
}

/**
 * Where a change to the search address came from.
 *
 * The address is the state, so every entry point has to agree on what a new search inherits
 * from the one before it. Before this existed each caller decided ad hoc: the bar carried the
 * scope and profile but dropped filters, the profile picker carried everything, and nothing
 * was written down — which is how a reader who once chose Entities stayed on an empty entity
 * page for every unrelated query afterwards.
 *
 * - `new`            — a query submitted from the bar that is NOT an edit of the query on
 *                      screen (typed on another page, or into an empty box). Net-new: keeps
 *                      only the profile and the semantic preference.
 * - `edit`           — the bar held the committed query and the reader changed it. Keeps the
 *                      refinements (filters, sort, explicit scope) the reader built up.
 * - `profile-change` — a different profile. Keeps only the query text: every other param is
 *                      profile-specific (field ids, sorts, scope availability, semantic policy).
 */
export type SearchTransitionOrigin = 'new' | 'edit' | 'profile-change';

/** What a transition submits. */
export interface SearchSubmission {
  query?: string;
  semantic?: boolean;
  /** `@` facet values compiled from the bar. Merged into `f`, never replacing it on `edit`. */
  facetValues?: FacetValues;
  /** The profile, for `profile-change` (`null`/`undefined` = tenant default). */
  profileId?: string | null;
}

/**
 * The next search address, given where the change came from.
 *
 * Pure, so the carry-forward policy is one tested table instead of a decision spread across
 * the top bar, the route and the profile picker. Every result is canonical (absent rather than
 * empty), so two paths to the same search produce the same address — and therefore the same
 * react-query key.
 */
export function nextSearchAddress(
  previous: Partial<SearchUrlState>,
  submission: SearchSubmission,
  origin: SearchTransitionOrigin
): Partial<SearchUrlState> {
  const next: Partial<SearchUrlState> = {};
  const set = <K extends keyof SearchUrlState>(key: K, value: SearchUrlState[K] | undefined) => {
    if (value !== undefined && value !== '' && value !== false) next[key] = value;
  };

  if (origin === 'profile-change') {
    set('q', previous.q);
    set('profileId', submission.profileId ?? undefined);
    return next;
  }

  set('q', submission.query?.trim() ?? previous.q);
  set('profileId', previous.profileId);
  set('semantic', submission.semantic ?? previous.semantic);

  if (origin === 'new') {
    set('f', submission.facetValues ? canonicalizeFacetValues(submission.facetValues) : undefined);
    set(
      'scope',
      submittedScope({ query: next.q, facetValues: submission.facetValues, chosen: undefined })
    );
    return next;
  }

  // `edit`: the refinements survive; the relevance gate does not, because it was a threshold
  // over the PREVIOUS query's score distribution and means nothing for the new one.
  set(
    'scope',
    submittedScope({ query: next.q, facetValues: submission.facetValues, chosen: previous.scope })
  );
  set('sort', previous.sort);
  set('order', previous.order);
  const merged: FacetValues = { ...(previous.f ?? {}) };
  for (const [fieldId, values] of Object.entries(submission.facetValues ?? {})) {
    merged[fieldId] = [...(merged[fieldId] ?? []), ...values];
  }
  set('f', canonicalizeFacetValues(merged));
  set('r', previous.r);
  set('p', previous.p);
  return next;
}

/**
 * The sort the request builder should use, from the address.
 *
 * Defaults to relevance/desc — the same default the store carried — so an address with no
 * sort behaves exactly as before this module existed.
 */
export function sortFromUrl(state: Pick<SearchUrlState, 'sort' | 'order'>): SearchSort {
  return {
    field: state.sort ?? 'relevance',
    order: state.order ?? 'desc',
  };
}

/**
 * Build a `/search` address from persisted search state (a saved search or a history entry).
 *
 * The one function both replay paths use, so a saved search and a history row cannot
 * disagree about what "open this again" means.
 *
 * **This is the single place the two range vocabularies meet.** Persisted `filters` hold
 * whatever was sent to the API, so their ranges are in the query's `gte`/`lte`; the address
 * carries the client's `min`/`max`. Translating here — once, at the boundary — is why
 * neither the route nor the facet panel has to know the query's spelling.
 */
export function buildSearchHref(entry: {
  query: string;
  profileId?: string | null;
  filters?: {
    values?: FacetValues;
    ranges?: Record<string, { gte?: string; lte?: string; min?: string; max?: string }>;
    presence?: Record<string, string>;
  } | null;
}): {
  to: '/search';
  search: Record<string, unknown>;
  state: typeof markSearchReplay;
} {
  const values = entry.filters?.values ? canonicalizeFacetValues(entry.filters.values) : undefined;
  const ranges = entry.filters?.ranges
    ? canonicalizeFacetRanges(
        Object.fromEntries(
          Object.entries(entry.filters.ranges).map(([fieldId, bound]) => [
            fieldId,
            // `min`/`max` win if both spellings are present: a client that wrote the
            // address vocabulary meant it.
            { min: bound.min ?? bound.gte, max: bound.max ?? bound.lte },
          ])
        )
      )
    : undefined;
  // Presence needs no translation: the same two mode strings are used in the body, the
  // address and the chip. It is still validated, because a saved search may predate a
  // profile revision that retired the field or, in an older record, carry nothing at all.
  const presence = entry.filters?.presence
    ? canonicalizeFacetPresence(entry.filters.presence as FacetPresence)
    : undefined;
  const search: Record<string, unknown> = {};
  if (entry.query) search.q = entry.query;
  if (entry.profileId) search.profileId = entry.profileId;
  if (values) search.f = values;
  if (ranges) search.r = ranges;
  if (presence) search.p = presence;
  // Marked as a REPLAY so the search box shows this search's text even if the reader had typed
  // something else — see `useCommittedSearchKey`.
  return { to: '/search', search, state: markSearchReplay };
}
