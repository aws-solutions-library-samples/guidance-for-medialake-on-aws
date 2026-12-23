/**
 * The primary-count rule (EXPERIENCE → Jump-chip bar), sourced ENTIRELY from the
 * context summary.
 *
 * "Counts render immediately … before any list body loads" is only true if the
 * counts do not come from the section reads. So nothing here fetches: every
 * number is read off `ContextSummary` (`counts.relationships[]`, `counts.assets`,
 * `ancestry[]`), which is one of the three page-open reads. Adding a section query
 * to compute a chip badge would invert the rule this module exists to satisfy.
 *
 * ## `null` means COUNTLESS. `0` means zero.
 *
 * The distinction is the whole point and it is load-bearing:
 *
 * - a metadata table, a map, a graph launcher, a help block and (in this story) a
 *   timeline are **countless** — they contribute nothing and render **no badge**;
 * - a relationship section with genuinely zero rows renders **`0`**. Episode's
 *   "Events 0" chip is deliberate honesty (EXPERIENCE UJ-2: "a gap, not a hidden
 *   section"), so a real zero must never be suppressed as if it were countless.
 *
 * A group's chip count is the sum of its members' primary counts; a group whose
 * members are ALL countless renders no badge at all.
 *
 * ## Why the timeline is countless here
 *
 * Its primary count is the marker count, and markers are section-query-borne
 * (ARCHITECTURE-SPINE → section reads) — they arrive with the timeline's own
 * query, not with the summary. So the timeline is exempt from counts-precede-lists
 * and contributes 0 with no badge. Revisit it if the
 * summary ever carries marker counts.
 *
 * ## The badge counts the DIRECTION the section renders
 *
 * This was recorded as a finding and left here: `relationshipProfile`
 * carries no `direction` field, but the summary's rows are keyed
 * `(relationshipType, direction)` and the section read *requires* one, so
 * a type-only profile could not name a direction and every row matching the type
 * was summed — both halves.
 *
 * That disagrees with the rendered section whenever a type has edges both ways: a
 * Cast section reading `incoming` would sit under a chip that had counted the
 * outgoing edges too. So the badge now goes through the SAME resolver the section
 * does ({@link resolveDirection}) and counts one half.
 *
 * Two rules survive that change exactly: `null` is countless and renders **no**
 * badge; `0` is a real zero and **must** render (`Events 0` is "a gap, not a hidden
 * section"). The `sequence-strip` arm still sums BOTH directions on purpose — the
 * strip's whole model is one type read once per direction (prev is the incoming
 * edge, next is the outgoing one), so its neighbour count is the pair, capped at 2.
 */

import type { ContextSummary, RelationshipTypeOption } from '../api';
import type { SectionBand } from './layout';
import {
  counterpartTypeSlugs,
  relationshipProfileOf,
  resolveDirection,
  type EdgeDirection,
} from './relationships/relationshipSectionModel';
import type { ViewSectionDefinition } from './types';

/** `null` = countless (no badge). A number = a real count, including `0`. */
export type PrimaryCount = number | null;

/**
 * Sum the `(relationshipType, direction)` rows matching a type.
 *
 * `direction` omitted sums both halves — which is what the sequence strip wants and
 * what a single-direction section must NOT do.
 *
 * The summary arrives with this session's unlinks already taken off (`useContextSummary`
 * caps it through `capLinkCount`), and this is the one place the page's relationship
 * numbers are read from it: the card's count line, the band, the jump bar chip and
 * `bandEchoedCounts` all come through here, so they move together.
 */
function relationshipTotal(
  summary: ContextSummary,
  relationshipType: string,
  direction?: EdgeDirection
): number {
  return summary.counts.relationships
    .filter(
      (row) =>
        row.relationshipType === relationshipType &&
        (direction === undefined || row.direction === direction)
    )
    .reduce((total, row) => total + (Number.isFinite(row.count) ? row.count : 0), 0);
}

/**
 * One section's primary count, or `null` when the component is countless or the
 * definition does not say enough to count it honestly.
 *
 * The second case matters: a relationship section with no `relationshipProfile`
 * has no type to sum, so it is countless rather than `0`. Reporting `0` there
 * would be a fabricated fact, and `0` is a claim this UI makes on purpose.
 *
 * @param summary - absent (still in flight) means every count is unknown, which
 *   is countless, which is no badge. Badges appear when the summary lands.
 * @param relationshipTypes - the relationship-type catalog, when it has landed. It
 *   is what lets a single-direction section's badge count the half the section will
 *   actually render; without it the derivation falls back to `outgoing`, which is
 *   the same answer the section itself will use, so the two still agree.
 */
export function sectionPrimaryCount(
  section: ViewSectionDefinition,
  summary: ContextSummary | undefined,
  relationshipTypes?: readonly RelationshipTypeOption[]
): PrimaryCount {
  if (!summary) return null;
  const relationshipType = section.relationshipProfile?.relationshipType;

  switch (section.component) {
    case 'relationship-list':
    case 'relationship-table': {
      // A second hop shows a different set of entities from the one the summary counts
      // (it counts the FIRST hop's edges), so it is countless.
      if (section.relationshipProfile?.via?.relationshipType) return null;
      if (!relationshipType) return null;
      // The SAME resolver the section read uses, fed the same inputs — the page
      // entity's type comes off the summary this function already has.
      const direction = resolveDirection({
        section,
        entityTypeId: summary.entityType,
        relationshipTypes,
      });
      // A `counterpartTypes` filter makes the section show a SUBSET of the edges of its
      // type (e.g. `mentions` restricted to people). The summary counts the relationship
      // per (type, direction) with no counterpart-type breakdown, so the number here
      // would be larger than the rows and the footer's own total — a count/list
      // contradiction on the very section the filter exists for. Countless, then —
      // UNLESS the filter admits every type the contract can put on the far side of
      // this page's edges (its endpoint pairs for the page's type, else the raw endpoint
      // list). Such a filter selects every edge the summary counts, so the count is
      // exact; treating it as a subset made "Appears in scenes" (filtered to the only
      // type `features-object` admits) vanish from its group's badge, which then
      // undercounted the group. A filter the catalog cannot judge — an unconstrained
      // endpoint, or the catalog not landed yet — stays countless.
      const filter = section.relationshipProfile?.counterpartTypes ?? [];
      if (filter.length > 0) {
        const possible = counterpartTypeSlugs(relationshipType, direction, relationshipTypes, {
          pageTypeId: summary.entityType,
        });
        if (possible.length === 0 || !possible.every((slug) => filter.includes(slug))) {
          return null;
        }
      }
      return relationshipTotal(summary, relationshipType, direction);
    }

    case 'sequence-strip': {
      // Prev / current / next: the strip renders at most two neighbours, and it
      // reads BOTH directions to find them (incoming = prev, outgoing = next), so
      // this is the one relationship arm that still sums the pair.
      if (!relationshipType) return null;
      return Math.min(relationshipTotal(summary, relationshipType), 2);
    }

    case 'hierarchy-cards': {
      // Rendered ancestor-card count = the summary's (already depth-capped) chain.
      if (!relationshipType) return null;
      const chain = summary.ancestry.find((entry) => entry.relationshipType === relationshipType);
      return chain ? chain.chain.length : 0;
    }

    /*
      The asset badge counts what the section can REACH, not what it opens on.

      It used to read `bindings.assetType` as a pin. That field was written
      when both asset components were stubs — a guess at how an asset section would be
      scoped, made before the component with the chip row existed. Building that component
      found out, and the answer is that the section reaches every type: the spec requires all
      five fixed chips to render, so the reader always has an escape, and the section's own
      clear-filter affordance is what takes them. Read as a pin, the badge counted videos
      while the section showed everything — permanently, and not in any meaningful sense
      reader-initiated.

      `counts.assets.total` is definition-INVARIANT, so it cannot go stale when the reader
      moves. The two original rules survive exactly: this arm never returns `null` for a
      configured asset section (there is always a total), and a real `0` renders.
    */
    case 'asset-gallery':
    case 'asset-table':
      return Number.isFinite(summary.counts.assets.total) ? summary.counts.assets.total : 0;

    // Countless by rule: no badge, contributes 0.
    //
    // `entity-graph` is countless for a DIFFERENT reason from its neighbours here: the
    // neighbourhood does have a size, but the summary carries no number for it — the
    // summary counts relationships per type, while that section counts distinct NODES at
    // a reader-chosen depth. A badge fed from the per-type totals would print a different
    // number from the one the panel renders.
    case 'timeline':
    case 'metadata-table':
    case 'field-group':
    case 'facts-strip':
    case 'segment-bar':
    case 'map':
    case 'graph-launcher':
    case 'entity-graph':
    case 'help-block':
      return null;

    // A component this build does not know cannot be counted.
    default:
      return null;
  }
}

/**
 * Whether ANY band section's primary count depends on the relationship-type catalog.
 *
 * The badge path is the only reason `ContentRegion` reads that catalog, and only two
 * components' counts consult it: `relationship-list` and `relationship-table`, whose
 * direction is derived. `sequence-strip` sums both halves, `hierarchy-cards` reads
 * the ancestry chain, the asset arms read the asset counts and everything else is
 * countless — none of them touches it. So a page whose bands are all metadata
 * sections was issuing `entities/relationship-types` for nothing.
 *
 * A section with no bound `relationshipType` is countless (`sectionPrimaryCount`
 * returns `null` before it ever derives a direction), so it does not count either.
 */
export function needsRelationshipCatalog(bands: readonly SectionBand[]): boolean {
  return bands.some((band) =>
    band.sections.some(
      (section) =>
        (section.component === 'relationship-list' || section.component === 'relationship-table') &&
        relationshipProfileOf(section) !== null
    )
  );
}

/**
 * A group chip's count: the sum of its members' primary counts, or `null` when
 * every member is countless.
 *
 * The Person reference pins the arithmetic (DESIGN → Person page): the *Related*
 * group holds three relationship-card sections (4 · 3 · 2) plus a countless graph
 * launcher, and its chip reads 9.
 */
export function groupChipCount(
  sections: readonly ViewSectionDefinition[],
  summary: ContextSummary | undefined,
  relationshipTypes?: readonly RelationshipTypeOption[]
): PrimaryCount {
  let total = 0;
  let counted = false;
  for (const section of sections) {
    const count = sectionPrimaryCount(section, summary, relationshipTypes);
    if (count === null) continue;
    total += count;
    counted = true;
  }
  return counted ? total : null;
}

/** Chip counts for every band, keyed by group id. */
export function bandChipCounts(
  bands: readonly SectionBand[],
  summary: ContextSummary | undefined,
  relationshipTypes?: readonly RelationshipTypeOption[]
): Map<string, PrimaryCount> {
  const counts = new Map<string, PrimaryCount>();
  for (const band of bands) {
    counts.set(band.group.id, groupChipCount(band.sections, summary, relationshipTypes));
  }
  return counts;
}

/**
 * For every band whose NUMBER is on the page and is carried by exactly one visible member,
 * `sectionId → band count`.
 *
 * The card's own count line repeats that number (see `bandCounts.ts`). The number is on the
 * page in two places: the band's own heading, drawn when the band has two or more visible
 * members, and the band's chip in the jump bar, drawn whenever the bar is. So a band that
 * collapsed to one visible card still echoes when the bar is up ("Appearances 5" in the tab
 * row, "5 items" under the card), and echoes nothing when neither is drawn.
 *
 * "Carried by one member": the visible members with a count above zero. A sibling that is
 * hidden, uncounted, or counts zero adds nothing to the sum, so the one that remains IS the
 * band's number. With no member above zero, a lone counted member carries the zero.
 *
 * @param isHidden - whether a section has taken itself off the page.
 * @param chipDrawn - whether the jump bar, which shows every live band's count, is drawn.
 */
export function bandEchoedCounts(
  bands: readonly SectionBand[],
  summary: ContextSummary | undefined,
  relationshipTypes: readonly RelationshipTypeOption[] | undefined,
  isHidden: (sectionId: string) => boolean,
  chipDrawn = false
): Map<string, number> {
  const echoed = new Map<string, number>();
  for (const band of bands) {
    const visible = band.sections.filter((section) => !isHidden(section.id));
    if (visible.length === 0) continue;
    const headingDrawn = band.sections.length >= 2 && visible.length >= 2;
    if (!headingDrawn && !chipDrawn) continue;
    const bandCount = groupChipCount(band.sections, summary, relationshipTypes);
    if (bandCount === null) continue;
    const counted = visible.filter(
      (section) => sectionPrimaryCount(section, summary, relationshipTypes) !== null
    );
    const aboveZero = counted.filter(
      (section) => (sectionPrimaryCount(section, summary, relationshipTypes) ?? 0) > 0
    );
    const carriers = aboveZero.length > 0 ? aboveZero : counted;
    if (carriers.length === 1) echoed.set(carriers[0].id, bandCount);
  }
  return echoed;
}
