/**
 * The layout algebra — everything structural about where a section lands,
 * expressed as pure functions so it is table-testable without rendering.
 *
 * `.ts`, not `.tsx`: a module that exports non-components trips
 * `react-refresh/only-export-components` once per export (the same reason 1.9
 * shipped `registry.ts`).
 *
 * ## The wire vocabulary is `rail` / `stacked`
 *
 * Every planning document says "Arrangement A / Arrangement B". The contract
 * does not: `view-definition.schema.json` pins
 * `arrangement: {enum: ["rail","stacked"], default: "rail"}`, and `types.ts`
 * already mirrors it as `ViewArrangement`. Code uses the wire names; A/B appears
 * only in comments. The schema's `default` is a JSON-Schema *annotation* — no
 * validator in this stack applies it — so the renderer defaults it itself, which
 * is what {@link resolveArrangement} is for.
 *
 * ## Downstream of `visibleSections()`, never a second copy of it
 *
 * `visibleSections()` in `EntityViewRoute.tsx` stays the single upstream
 * normalizer: it applies the `visible !== false` filter and the `id` dedupe.
 * Everything here PARTITIONS that already-normalized list. There is deliberately
 * no visibility filter and no dedupe in this module — two copies of either would
 * be two things to keep in step.
 *
 * A consequence worth naming: the rule "an all-hidden group drops its chrome" needs
 * no code at all. `visibleSections()` has already removed the hidden members, so
 * the group arrives here with zero members and {@link partitionSections} emits no
 * band and no chip for it.
 *
 * ## The one thing this renderer may not do is drop configured content
 *
 * Two malformed-but-accepted shapes exist, because neither the JSON Schema nor
 * `definition_gate.py` enforces them:
 *
 * - a `placement.group` naming a group absent from `groups[]` (the schema calls
 *   all-or-nothing grouping "a semantic rule", so referential integrity is not
 *   structural);
 * - a `{rail: true}` placement in a `stacked` view, which is *inert but
 *   persisted* by design (EXPERIENCE → the grouping model: rail assignments
 *   persist in the definition, inert in B, symmetric with zone persistence).
 *
 * Both render, both log. A dangling reference lands in the TRAILING `ungrouped`
 * flow so a semantically-invalid leftover never pushes the authored composition
 * down the page; an inert rail placement lands in `leading`, because in a stacked
 * view it is the content the author put first.
 */

import { logger } from '@/utils/logger';
import type {
  ViewArrangement,
  ViewDefinitionBody,
  ViewGroup,
  ViewGroupPlacement,
  ViewPlacement,
  ViewSectionDefinition,
} from './types';

/** One group and its visible members, in definition order. */
export interface SectionBand {
  group: ViewGroup;
  sections: ViewSectionDefinition[];
}

/**
 * Where every visible section landed.
 *
 * Four buckets, not the three the design sketch named: `leading` exists because
 * an inert `{rail: true}` placement in a `stacked` view has to render as a
 * LEADING content block while a dangling group reference has to render as a
 * TRAILING one. One `ungrouped` array cannot be both.
 *
 * Document order is `leading → bands → ungrouped`, and it is also chip order for
 * the bands, by construction (see {@link partitionSections}).
 */
export interface LayoutPartition {
  /** Identity-rail sections. Always empty in a `stacked` view. */
  rail: ViewSectionDefinition[];
  /** Inert rail placements in a `stacked` view — content-region, first. */
  leading: ViewSectionDefinition[];
  /** One band per `groups[]` entry that has visible members, in `groups[]` order. */
  bands: SectionBand[];
  /** Placement-less and dangling-group sections — content-region, last. */
  ungrouped: ViewSectionDefinition[];
}

/** A row of a stacked band's zone grid. See {@link zoneRows}. */
export type ZoneRow =
  | { kind: 'full'; sections: ViewSectionDefinition[] }
  | { kind: 'zones'; a: ViewSectionDefinition[]; b: ViewSectionDefinition[] };

/**
 * The arrangement to render, defaulted here.
 *
 * `default: "rail"` in the contract is an annotation, not behaviour — a body that
 * omits `arrangement` arrives with it `undefined`.
 */
export function resolveArrangement(body: ViewDefinitionBody | null | undefined): ViewArrangement {
  return body?.arrangement ?? 'rail';
}

/**
 * A copy of `partition` with every section of `component` removed from all four buckets,
 * dropping any band that becomes empty.
 *
 * The `stacked` arrangement promotes the location map into its header
 * ({@link StackedHeader}) as a full interactive map, so leaving the same `map` section in
 * the content region below would mount a SECOND live basemap for the same coordinate —
 * doubling the Amazon Location / proxy tile cost and reading as a duplicate. This filters
 * it from the content-region partition only; the shared `partitionSections` output and the
 * `rail` arrangement are untouched, so a rail-placed map still renders in its column.
 *
 * Pure and definition-order preserving — the header's map is derived from the same
 * `entity.metadata` coordinate, so nothing about the map is lost, only the redundant
 * second render.
 */
export function partitionWithoutComponent(
  partition: LayoutPartition,
  component: string
): LayoutPartition {
  return partitionWithout(partition, (section) => section.component === component);
}

/**
 * {@link partitionWithoutComponent} with an arbitrary DROP predicate — same purity, same
 * order preservation, and an emptied band is dropped rather than drawn headerless.
 *
 * Exists because "the header already shows this map" stopped being true of every `map`
 * section: the stacked header plots the page entity's OWN
 * point, so a map that reads a RELATIONSHIP draws places the header never shows and must
 * stay in the content region.
 */
export function partitionWithout(
  partition: LayoutPartition,
  drop: (section: ViewSectionDefinition) => boolean
): LayoutPartition {
  const keep = (section: ViewSectionDefinition) => !drop(section);
  return {
    rail: partition.rail.filter(keep),
    leading: partition.leading.filter(keep),
    ungrouped: partition.ungrouped.filter(keep),
    bands: partition.bands
      .map((band) => ({ ...band, sections: band.sections.filter(keep) }))
      .filter((band) => band.sections.length > 0),
  };
}

/** Whether a placement targets the identity rail. */
export function isRailPlacement(placement: ViewPlacement | undefined): boolean {
  return placement != null && 'rail' in placement;
}

/**
 * A placement's group id, or `null` when it names none.
 *
 * `null` now covers two authored shapes, not one: a `{rail}` placement, and a
 * content-region placement that states a `zone`/`span` without a group (and what the groupless page-level zone grid is selected by). Both are
 * "ungrouped" to every caller here, which is why the coalesce is enough and no new
 * branch is needed.
 */
export function groupOf(section: ViewSectionDefinition): string | null {
  const placement = section.placement;
  if (placement == null || !('group' in placement)) return null;
  return placement.group ?? null;
}

/**
 * The zone a section sits in. Zone `a` is the default — the left column, which is
 * also where the builder's A→B migration parks everything on first switch.
 *
 * Meaningful only in `stacked`; in `rail` a band stacks its members full-width.
 */
export function zoneOf(section: ViewSectionDefinition): 'a' | 'b' {
  const placement = section.placement as ViewGroupPlacement | undefined;
  return placement?.zone ?? 'a';
}

/**
 * A section's column span.
 *
 * **`placement.span` wins over `style.span`.** Both exist in the contract, and
 * the inspector puts the control in both its Layout group and its Style tab, so a
 * definition CAN carry two different answers. Placement is the layout channel and
 * the schema's `oneOf` binds `span` to the very zone it spans, so placement is
 * the more specific statement. The builder should author exactly one (placement)
 * so the tiebreak never matters in practice — recorded rather than assumed.
 */
export function spanOf(section: ViewSectionDefinition): 1 | 2 {
  const placement = section.placement as ViewGroupPlacement | undefined;
  return placement?.span ?? section.style?.span ?? 1;
}

/**
 * Partition already-normalized visible sections into rail / bands / flows.
 *
 * @param sections - the output of `visibleSections()`, nothing else.
 * @param groups - `body.groups`, treated as ORDERED (the schema says so, and the
 *   builder owns the order). Band order == document order == chip order.
 * @param arrangement - resolved via {@link resolveArrangement}.
 * @param context - identity for the two tolerance warnings; omit to stay quiet.
 */
export function partitionSections(
  sections: readonly ViewSectionDefinition[],
  groups: readonly ViewGroup[] | undefined,
  arrangement: ViewArrangement,
  context?: { entityId?: string; entityType?: string | null; version?: number | null }
): LayoutPartition {
  const rail: ViewSectionDefinition[] = [];
  const leading: ViewSectionDefinition[] = [];
  const ungrouped: ViewSectionDefinition[] = [];
  const dangling: string[] = [];
  const inertRail: string[] = [];

  // One bucket per declared group, keyed by id, filled in definition order.
  const members = new Map<string, ViewSectionDefinition[]>();
  const declared: ViewGroup[] = [];
  for (const group of groups ?? []) {
    // A duplicate group id would otherwise silently merge two bands; first wins,
    // matching the section-id dedupe upstream.
    if (members.has(group.id)) continue;
    members.set(group.id, []);
    declared.push(group);
  }

  for (const section of sections) {
    if (isRailPlacement(section.placement)) {
      if (arrangement === 'rail') {
        rail.push(section);
      } else {
        // Inert, but persisted and therefore still configured content.
        inertRail.push(section.id);
        leading.push(section);
      }
      continue;
    }

    const groupId = groupOf(section);
    if (groupId === null) {
      ungrouped.push(section);
      continue;
    }

    const bucket = members.get(groupId);
    if (bucket === undefined) {
      dangling.push(section.id);
      ungrouped.push(section);
      continue;
    }
    bucket.push(section);
  }

  // A group with zero visible members renders nothing — no band, no chip.
  const bands: SectionBand[] = declared
    .map((group) => ({ group, sections: members.get(group.id) ?? [] }))
    .filter((band) => band.sections.length > 0);

  if (dangling.length > 0) {
    logger.warn('[EntityView] section placement names an undeclared group', {
      ...context,
      sectionIds: dangling,
      declaredGroupIds: declared.map((group) => group.id),
    });
  }
  if (inertRail.length > 0) {
    logger.warn(
      '[EntityView] rail placement in a stacked view is inert — rendered in the content region',
      {
        ...context,
        sectionIds: inertRail,
      }
    );
  }

  return { rail, leading, bands, ungrouped };
}

/**
 * Whether the jump bar renders: iff ≥2 groups have visible members.
 *
 * Stated as a function rather than inlined so the "≥2" threshold has exactly one
 * home; the bar, the band chrome and the tests all read it from here.
 */
export function shouldRenderJumpBar(bands: readonly SectionBand[]): boolean {
  return bands.length >= 2;
}

/**
 * Split a stacked flow into grid rows, honouring `span`.
 *
 * A two-column zone grid cannot contain a card that spans both columns without
 * either coupling the two columns' row heights or reordering the composition. So
 * the flow is segmented instead: consecutive span-1 sections form a `zones` row
 * (their own two-column grid), and a span-2 section breaks the flow into a
 * `full` row. Definition order survives across the segmentation, which is the
 * property that actually matters.
 *
 * A `zones` row whose `b` column is empty is the zone collapse: zones carry
 * no chrome of their own, so reflowing to a single column *is* "collapses
 * entirely and renders no chrome". Callers read `b.length === 0`.
 */
export function zoneRows(sections: readonly ViewSectionDefinition[]): ZoneRow[] {
  const rows: ZoneRow[] = [];
  let a: ViewSectionDefinition[] = [];
  let b: ViewSectionDefinition[] = [];

  const flushZones = () => {
    if (a.length === 0 && b.length === 0) return;
    rows.push({ kind: 'zones', a, b });
    a = [];
    b = [];
  };

  for (const section of sections) {
    if (spanOf(section) === 2) {
      flushZones();
      const last = rows[rows.length - 1];
      // Consecutive full-width sections share one row container.
      if (last && last.kind === 'full') last.sections.push(section);
      else rows.push({ kind: 'full', sections: [section] });
      continue;
    }
    if (zoneOf(section) === 'b') b.push(section);
    else a.push(section);
  }
  flushZones();

  return rows;
}

/**
 * Content-region sections in document order.
 *
 * This is the order the lazy-load gate counts against (first N eager), so it has
 * to be the one order both the renderer and the gate agree on.
 */
export function contentSectionOrder(partition: LayoutPartition): ViewSectionDefinition[] {
  return [
    ...partition.leading,
    ...partition.bands.flatMap((band) => band.sections),
    ...partition.ungrouped,
  ];
}

/** Whether the content region has nothing to render (a populated rail is not "empty"). */
export function isContentRegionEmpty(partition: LayoutPartition): boolean {
  return contentSectionOrder(partition).length === 0;
}
