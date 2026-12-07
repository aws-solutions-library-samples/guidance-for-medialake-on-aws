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
  const visible = (body?.sections ?? []).filter((section) => section.visible !== false);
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
      ...context,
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
  const { entityId, entityType, version } = context;
  const sections = useMemo(
    () => visibleSectionsOf(body, { entityId, entityType, version }),
    [body, entityId, entityType, version]
  );
  const arrangement = resolveArrangement(body);
  const partition = useMemo(
    () => partitionSections(sections, body?.groups, arrangement, { entityId, entityType, version }),
    [sections, body?.groups, arrangement, entityId, entityType, version]
  );
  return { sections, arrangement, partition };
}
