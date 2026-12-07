/**
 * Pure list models for the entities grid's grouped and duplicate-name cues.
 *
 * Kept beside `entityCard.ts` / `entitySort.ts` because both decisions are
 * testable without a DOM, a store, or the catalog.
 */

import type { Entity } from '../types';

export interface EntityTypeGroup {
  /** The entity-type slug (`entityTypeId`). */
  slug: string;
  /** The catalog display label the header renders. */
  label: string;
  /** The group's entities, in the caller's (sorted) order. */
  entities: Entity[];
}

/**
 * Partition entities into type groups.
 *
 * Group ORDER is alphabetical by display label (locale-aware, slug tiebreak
 * for label collisions) — predictable regardless of the active sort. Order
 * WITHIN a group is the caller's, so the user's chosen sort still governs the
 * cards.
 */
export function groupEntitiesByType(
  entities: Entity[],
  labelFor: (typeSlug: string) => string
): EntityTypeGroup[] {
  const bySlug = new Map<string, Entity[]>();
  for (const entity of entities) {
    const slug = entity.entityTypeId || '';
    const group = bySlug.get(slug);
    if (group) group.push(entity);
    else bySlug.set(slug, [entity]);
  }
  return [...bySlug.entries()]
    .map(([slug, grouped]) => ({ slug, label: labelFor(slug), entities: grouped }))
    .sort((a, b) => a.label.localeCompare(b.label) || a.slug.localeCompare(b.slug));
}

/** Normalize a canonical entity name for an informational loaded-result comparison. */
export function normalizeEntityName(name: string): string {
  return name.normalize('NFKC').trim().toLowerCase();
}

/**
 * Find visible, loaded rows that share a canonical name within one entity type.
 *
 * This is deliberately not identity resolution. Merged records and blank names
 * are excluded, and callers describe the result only as a same-name cue.
 */
export function duplicateNameEntityIds(entities: Entity[]): ReadonlySet<string> {
  const idsByKey = new Map<string, string[]>();
  for (const entity of entities) {
    if (entity.lifecycleState === 'merged') continue;
    const normalizedName = normalizeEntityName(entity.name);
    if (!normalizedName) continue;
    const key = `${entity.entityTypeId}\u0000${normalizedName}`;
    const ids = idsByKey.get(key);
    if (ids) ids.push(entity.id);
    else idsByKey.set(key, [entity.id]);
  }

  const duplicates = new Set<string>();
  for (const ids of idsByKey.values()) {
    if (ids.length > 1) ids.forEach((id) => duplicates.add(id));
  }
  return duplicates;
}
