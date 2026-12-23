/**
 * What {@link ViewComposition} needs decided before it can draw: which sections, which
 * arrangement, which partition.
 *
 * A `.ts` module rather than exports beside the component: a non-component export from a
 * `.tsx` file costs a `react-refresh/only-export-components` warning each, against a
 * warning budget this repo keeps at zero headroom. Same reason `dropTargets.ts` and
 * `componentCapabilities.ts` exist in the builder.
 */

import { useMemo } from 'react';
import { logger } from '@/utils/logger';
import { partitionSections, resolveArrangement, type LayoutPartition } from './layout';
import type { ViewArrangement, ViewDefinitionBody, ViewSectionDefinition } from './types';

/** Which definition, on whose behalf — what the collision and partition logs report under. */
export interface ViewCompositionContext {
  entityId: string;
  entityType: string | null;
  version: number | null;
  /**
   * The relationship types this tenant's catalog was READ and found to publish, as
   * normalised slugs — or `undefined` when nothing has been read (a catalog still in
   * flight or failed, or the view builder, which shows an author everything).
   *
   * The reader passes it so a section whose only source is a contract the tenant never
   * installed is left out of the page instead of drawing an empty list whose link action
   * the Entity Service would refuse. A platform page binds optional, package-shipped
   * contracts (the character page's "Appears in scenes" is `omc-narrative-package`'s
   * `features-character`); this is what makes that safe for every other tenant.
   */
  publishedRelationshipTypes?: ReadonlySet<string> | undefined;
}

/** The components whose rows are a relationship read and nothing else. */
const RELATIONSHIP_ONLY_COMPONENTS: ReadonlySet<string> = new Set([
  'relationship-list',
  'relationship-table',
  'sequence-strip',
  'segment-bar',
  'hierarchy-cards',
]);

/** The components that plot a relationship OR the page's own fields (dual sources). */
const DUAL_SOURCE_COMPONENTS: ReadonlySet<string> = new Set(['map', 'timeline']);

function slugOf(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : '';
}

/**
 * The relationship types a section cannot draw without, or `[]` when it has another
 * source.
 *
 * A map or a timeline that also binds the page's own fields still has something to draw
 * when its relationship is missing, so it depends on nothing here.
 */
export function requiredRelationshipTypesOf(section: ViewSectionDefinition): string[] {
  const profile = section.relationshipProfile;
  const hop = slugOf(profile?.relationshipType);
  if (hop === '') return [];
  const component = String(section.component);
  if (DUAL_SOURCE_COMPONENTS.has(component)) {
    const own = section.bindings?.fields;
    if (Array.isArray(own) && own.length > 0) return [];
  } else if (!RELATIONSHIP_ONLY_COMPONENTS.has(component)) {
    return [];
  }
  const via = slugOf(profile?.via?.relationshipType);
  return via === '' ? [hop] : [hop, via];
}

/** Whether a section reads only relationship types the tenant publishes. */
export function isSectionPublished(
  section: ViewSectionDefinition,
  published: ReadonlySet<string> | undefined
): boolean {
  if (published === undefined) return true;
  return requiredRelationshipTypesOf(section).every((type) => published.has(type));
}

/** The three derived facts the composition draws from. */
export interface ViewCompositionShape {
  sections: ViewSectionDefinition[];
  arrangement: ViewArrangement;
  partition: LayoutPartition;
}

/**
 * Visible sections in definition order (`visible` defaults to true), deduped by `id` with
 * the first occurrence winning.
 *
 * The dedupe is defensive, not decorative: section `id` is the stable addressing handle
 * but nothing enforces uniqueness — not the JSON Schema, not `definition_gate.py`
 * — so the API will accept a definition with two sections sharing an id.
 * Rendering both would produce a React duplicate-key warning and two elements answering
 * one `data-testid`, so the duplicate is dropped and the collision logged.
 */
export function visibleSectionsOf(
  body: ViewDefinitionBody | null | undefined,
  context: ViewCompositionContext
): ViewSectionDefinition[] {
  const { publishedRelationshipTypes, ...logContext } = context;
  const visible = (body?.sections ?? []).filter(
    (section) =>
      section.visible !== false && isSectionPublished(section, publishedRelationshipTypes)
  );
  const seen = new Set<string>();
  const deduped: ViewSectionDefinition[] = [];
  const collisions: string[] = [];
  for (const section of visible) {
    if (seen.has(section.id)) {
      collisions.push(section.id);
      continue;
    }
    seen.add(section.id);
    deduped.push(section);
  }
  if (collisions.length > 0) {
    logger.warn('[EntityView] duplicate section ids in the resolved definition', {
      ...logContext,
      duplicateIds: collisions,
    });
  }
  return deduped;
}

/**
 * The composition's three derived facts, memoised.
 *
 * A hook rather than three inline memos per caller, so the view builder's preview cannot
 * compute the partition differently from the reader — the layout algebra is the part of
 * this feature with the most rules in it (rail vs content, bands vs zones, empty bands
 * dropped for a reader and kept for an author) and two implementations of it would be two
 * answers.
 */
export function useViewComposition(
  body: ViewDefinitionBody | null | undefined,
  context: ViewCompositionContext
): ViewCompositionShape {
  const { entityId, entityType, version, publishedRelationshipTypes } = context;
  const sections = useMemo(
    () => visibleSectionsOf(body, { entityId, entityType, version, publishedRelationshipTypes }),
    [body, entityId, entityType, version, publishedRelationshipTypes]
  );
  const arrangement = resolveArrangement(body);
  const partition = useMemo(
    () => partitionSections(sections, body?.groups, arrangement, { entityId, entityType, version }),
    [sections, body?.groups, arrangement, entityId, entityType, version]
  );
  return { sections, arrangement, partition };
}
