/**
 * `useRelationshipSection` — the ONE place a relationship section turns a
 * Relationship Profile into a request.
 *
 * Every one of the four 1.13 components goes through this (the sequence strip
 * twice, once per direction), so the four cannot drift apart on the three things
 * that are easy to get individually wrong:
 *
 * - **the direction**, derived rather than guessed ({@link decideDirection});
 * - **`pageSize = previewSize` for a preview**, which the route's own docstring
 *   asks for ("previews call with `pageSize=<previewSize>`") — and
 *   `profile.pageSize ?? 25` once "View all ›" has expanded the section;
 * - **the sort**, validated against the route's whitelist so a legal definition
 *   cannot 400 its own section.
 *
 * ## The read is HELD until the direction is a decision
 *
 * `direction` rides in the query key. Deriving it needs the relationship-type
 * catalog, which on a cold cache has definitely not answered when the section first
 * renders — so firing on the `outgoing` fallback issued the wrong half, changed the
 * key when the catalog landed, and issued a second request. Worse than the wasted
 * request: on the canonical shape (a Cast section over a Title, `performedIn` with
 * source Person / target Title) the wrong half is the EMPTY one, so between the two
 * requests the reader saw "0 links", the designed empty state and a capability-gated
 * **Link something** button — a section with three rows in it presenting itself as a
 * section with none.
 *
 * So {@link RelationshipSectionState.isDirectionDecided} is `false` until either an
 * authored `bindings.direction` decides it outright or the catalog query SETTLES
 * (success or error), and the section read is `enabled: false` until then. The
 * components render their pending branch in that window — never the empty state,
 * never the unbound state, both of which are claims.
 *
 * ## Why "View all ›" expands rather than navigates
 *
 * There is no relationship-list route to navigate to. EXPERIENCE says "View all ›
 * opens the full paginated list at pageSize", so expanding re-issues the same read
 * with `pageSize = profile.pageSize ?? 25`. Beyond that one page there is **no
 * infinite-query hook** for this endpoint, so a further "load more" is out of
 * scope and recorded as a residual — the footer stops at one expansion.
 *
 * ## The catalog read is shared, not new
 *
 * `useRelationshipTypes()` is the same 5-minute-cached
 * `entityKeys.custom('relationship-types')` query `ContentRegion` reads for the
 * jump-chip badges and `LinkRelationshipDialog` reads for its picker. Several
 * sections on one page share one request, and it is never `enabled`-gated on
 * another query's data.
 *
 * `.ts`, not `.tsx`: a hook, no JSX.
 */

import { useState } from 'react';
import {
  useRelationshipTypes,
  useSectionRelationships,
  type ContextSummary,
  type RelationshipSectionRow,
} from '../../api';
import type { Entity } from '../../types';
import { isSectionPublished } from '../compositionShape';
import { useReportSectionEmpty } from '../SectionVisibilityContext';
import { useRemovedRelationshipIds, withoutRemoved } from './removedRelationships';
import type { ViewRelationshipProfile, ViewSectionDefinition } from '../types';
import {
  decideDirection,
  overflowFooter,
  relationshipProfileOf,
  resolveSort,
  type EdgeDirection,
  type OverflowFooter,
} from './relationshipSectionModel';

/** The default page size — the route's own default, restated for the expand. */
export const RELATIONSHIP_PAGE_SIZE = 25;

/** What a relationship section needs to render, plus the expand affordance. */
export interface RelationshipSectionState {
  /** `null` = the section is UNBOUND, which is an authoring gap, not an empty list. */
  profile: ViewRelationshipProfile | null;
  direction: EdgeDirection;
  /**
   * Whether {@link direction} is a decision or a placeholder.
   *
   * `false` while the relationship-type catalog has not answered and nothing
   * authored short-circuited it. The read is HELD, so the section must render its
   * pending branch — see the module doc.
   */
  isDirectionDecided: boolean;
  /** Rows in the collapsed preview — the same number that fed the skeleton height. */
  previewSize: number;
  /** True once "View all ›" has been used. */
  expanded: boolean;
  expand: () => void;
  rows: RelationshipSectionRow[];
  /** `meta.summary.total` — the section query's own `hits.total`. */
  total: number;
  isPending: boolean;
  /**
   * The read ANSWERED, and answered with nothing — the ONLY designed-empty gate.
   *
   * Never `!isPending`: a held or disabled query sits at `status: 'pending'` /
   * `fetchStatus: 'idle'` forever in React Query v5, so "not pending" and "settled
   * with zero rows" are different facts and the empty state needs the second one.
   */
  isEmpty: boolean;
  isError: boolean;
  /**
   * The relationship-type catalog was READ and does not publish the bound type (or the
   * `via` hop's). Nothing is read and nothing could be linked: a platform page binding a
   * package's contract on a tenant without the package. The reader leaves such a section
   * out of the page entirely (`visibleSectionsOf`); the builder's preview draws the
   * authoring gap that says why.
   */
  isUnpublished: boolean;
  refetch: () => void;
  footer: OverflowFooter;
}

/** Everything the hook needs. `entity` / `summary` may not have landed. */
export interface RelationshipSectionOptions {
  section: ViewSectionDefinition;
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  /** Preview rows for this renderer, from `relationshipPreviewSize`. */
  previewSize: number;
  /** Overrides the derived direction — the sequence strip's two fixed reads. */
  direction?: EdgeDirection;
  /** Test seam for the per-section abort budget (see `sectionTimeoutSignal`). */
  timeoutMs?: number;
  /**
   * `false` keeps the hook entirely QUIET: no catalog read, no direction derivation (and
   * so no "could not derive" warning), no section read. Defaults to `true`, so every
   * relationship component is unchanged.
   *
   * For a component whose relationship source is OPTIONAL — a `map` or a `timeline` reads
   * a profile when one is authored and otherwise draws the
   * page entity's own fields with zero requests. The hook still has to be CALLED either
   * way (hook order cannot depend on the definition), and without this a profile-less
   * map would add `entities/relationship-types` to the page-open read set.
   */
  enabled?: boolean;
  /**
   * Tell the page when this section has nothing to show, so `hideWhenEmpty` can take it
   * off. Opt-in: a map or timeline reads this hook as ONE of its sources and draws
   * something with no rows, so it must not report.
   */
  reportEmpty?: boolean;
  /**
   * Fields of each counterpart to carry on its row (`counterpart.fields`). Only the table
   * passes any: they are what its `target` and `length` columns read. Part of the query
   * key, so pass the same names in the same order on every render.
   */
  targetFields?: readonly string[];
}

export function useRelationshipSection(
  options: RelationshipSectionOptions
): RelationshipSectionState {
  const {
    section,
    entityId,
    entity,
    summary,
    previewSize,
    direction: forced,
    timeoutMs,
    enabled = true,
    reportEmpty = false,
    targetFields,
  } = options;
  const [expanded, setExpanded] = useState(false);
  const catalog = useRelationshipTypes({ enabled });

  const profile = relationshipProfileOf(section);
  // Read and found wanting — never "not read yet" and never "the read failed", both of
  // which keep today's derive-or-fall-back behaviour.
  const isUnpublished =
    enabled &&
    profile !== null &&
    catalog.isSuccess &&
    !isSectionPublished(
      section,
      new Set(catalog.data.map((option) => option.id.trim().toLowerCase()))
    );
  const decision =
    !enabled || isUnpublished
      ? // Quiet: nothing is read, so nothing is decided — and nothing is reported.
        { direction: 'outgoing' as const, decided: false }
      : forced === undefined
        ? decideDirection({
            section,
            // Either page-open read teaches the type and neither is a dependency of
            // the other.
            entityTypeId: entity?.entityTypeId || summary?.entityType || null,
            relationshipTypes: catalog.data,
            // `!isPending` covers success and error; `fetchStatus === 'idle'` covers
            // the never-going-to-fetch observer. Both mean "the catalog has said
            // everything it is going to say", which is when a fallback becomes honest.
            catalogSettled: !catalog.isPending || catalog.fetchStatus === 'idle',
          })
        : // The sequence strip forces both halves, so it needs no derivation and must
          // never wait for one.
          { direction: forced, decided: true };
  const { direction, decided } = decision;
  const sort = resolveSort(profile, section.id);
  const pageSize = expanded ? (profile?.pageSize ?? RELATIONSHIP_PAGE_SIZE) : previewSize;

  const query = useSectionRelationships(
    entityId,
    {
      // An unbound section passes the empty type, which DISABLES the query — the
      // hook is still called so hook order never depends on the definition.
      relationshipType: profile?.relationshipType ?? '',
      direction,
      // The profile's counterpart filter, when it names any. `mentions` on an
      // interview reaches people AND places; the People section wants the former.
      ...(profile?.counterpartTypes && profile.counterpartTypes.length > 0
        ? { counterpartTypes: profile.counterpartTypes }
        : {}),
      // The second hop, when the profile authors one: the rows become its edges, read
      // from each counterpart of the first hop (server-side, one bounded query).
      ...(profile?.via?.relationshipType
        ? {
            via: {
              relationshipType: profile.via.relationshipType,
              direction: profile.via.direction,
            },
          }
        : {}),
      // The counterpart fields a table's columns read. Left off the key entirely when
      // none are asked for, so every other renderer's read is unchanged.
      ...(targetFields && targetFields.length > 0 ? { targetFields } : {}),
      pageSize,
      ...sort,
    },
    // The HOLD. `direction` is part of the query key, so firing on an undecided
    // direction is not a harmless extra request: on a Cast section over a Title the
    // `outgoing` half is EMPTY, so the section would render the designed empty state
    // and its write CTA, then swap in three rows when the catalog landed and the key
    // changed. Holding one tick costs nothing on a warm 5-minute cache and removes
    // both the wasted request and the false state.
    { enabled: decided, ...(timeoutMs === undefined ? {} : { timeoutMs }) }
  );

  // A link the reader just removed is still in the read plane's answer for a few
  // seconds. It is left out here, so it leaves every renderer of this section at once.
  const removedIds = useRemovedRelationshipIds();
  const served = query.data?.items ?? [];
  const { rows, total } = withoutRemoved(served, query.data?.total ?? 0, removedIds);

  // `isEmpty` is only true once the server answered, so a pending or failed read never hides.
  useReportSectionEmpty(
    section,
    reportEmpty &&
      profile !== null &&
      decided &&
      !isUnpublished &&
      query.isSuccess &&
      rows.length === 0
  );

  return {
    profile,
    direction,
    isDirectionDecided: decided,
    previewSize,
    expanded,
    expand: () => setExpanded(true),
    rows,
    total,
    // A disabled query sits at `pending` forever in React Query v5, so an unbound
    // section must not report itself as loading. A section whose direction is still
    // being decided IS loading — it just has nothing to show yet. An unpublished one is
    // not: nothing will ever be read for it.
    isPending: profile !== null && !isUnpublished && query.isPending,
    // `isSuccess` is the only signal that means "the server answered". It is false
    // while the read is held and false while it is in flight, which is exactly when
    // "there is nothing linked here" would be a lie.
    isEmpty: profile !== null && decided && query.isSuccess && rows.length === 0,
    isError: query.isError,
    isUnpublished,
    refetch: () => void query.refetch(),
    footer: overflowFooter(rows.length, total, previewSize),
  };
}
