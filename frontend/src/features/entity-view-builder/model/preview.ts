/**
 * What a preview needs decided before it renders: which body, which sample, how dense.
 *
 * ## Preview reads REAL entities, and the picker says which ones are worth looking at
 *
 * The preview bans fabricated data outright, so the sample list is the tenant's own entities and
 * nothing else. That makes the picker's real problem selection, not generation: a type with
 * two hundred entities has plenty that would preview as a page of designed empty states,
 * and an author checking a relationship section against one of those learns nothing.
 *
 * Hence {@link sampleDensity} — a per-entity summary of how much there is to draw, from
 * fields the LIST row already carries, so ranking costs no extra request.
 *
 * ## `assetCount` is not part of it, and that is a finding not an omission
 *
 * The list row carries `assetCount`, and it is **always 0**. Three writers exist in the
 * backend: `create_entity.py` sets it to zero, the API model reads it, the indexer copies
 * it — and nothing anywhere increments it. Ranking on it would have produced a confident
 * ordering with no information in it, and an author trusting "12 assets" on a chip would
 * have been trusting a literal constant. Real asset counts exist only on the per-entity
 * context summary (`counts.assets`), which is one request per candidate and therefore not
 * a list-ranking input. Filed; `relationshipCount` is atomic and honest, and carries the
 * ranking.
 */

import type { Entity } from '@/features/entities/types';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import type { ViewRecord } from '../api/drafts';

/** Which definition the preview draws. */
export type PreviewAs = 'draft' | 'published';

/**
 * The body a preview mode resolves to, and whether the mode is offerable at all.
 *
 * `published` is unavailable on a view that has never been published — there is no
 * comparison to make, and offering the option would be offering a blank page. The reason
 * rides along so the surface can say which of the two absences it is looking at.
 */
export interface PreviewTarget {
  body: ViewDefinitionBody | null;
  /** The published lifecycle number, when the mode is `published` and one exists. */
  version: number | null;
  /** `null` when the target resolves; otherwise why it does not. */
  unavailable: 'no-draft' | 'never-published' | null;
}

/**
 * Resolve a preview mode against the record the editor already holds.
 *
 * `draft` deliberately reads the WORKING body rather than the record's stored draft: an
 * author previews what is on their canvas, including edits they have not saved. That is
 * the whole point of the surface — a preview of the last save would answer a question
 * nobody asked.
 *
 * `published` reads the record, because the published version is by definition not on the
 * canvas.
 */
export function previewTargetFor(
  previewAs: PreviewAs,
  workingBody: ViewDefinitionBody | null,
  record: ViewRecord | undefined
): PreviewTarget {
  if (previewAs === 'published') {
    const active = record?.active ?? null;
    if (!active) return { body: null, version: null, unavailable: 'never-published' };
    return { body: active.definition, version: active.version ?? null, unavailable: null };
  }
  if (workingBody === null) return { body: null, version: null, unavailable: 'no-draft' };
  return { body: workingBody, version: null, unavailable: null };
}

/** Whether the published comparison is offerable. */
export function canPreviewPublished(record: ViewRecord | undefined): boolean {
  return (record?.active ?? null) !== null;
}

/**
 * How much of a page one entity would actually fill.
 *
 * Deliberately three independent facts rather than one opaque score, because they answer
 * three different authoring questions: relationship sections need edges, metadata sections
 * need namespace payloads, and the header's key art needs a thumbnail. An author checking
 * a hierarchy section wants edges and does not care about the thumbnail.
 */
export interface SampleDensity {
  /** Atomically maintained by the link/unlink transaction — trustworthy. */
  relationships: number;
  /** Namespace payload count on the list row's metadata mirror. */
  metadataNamespaces: number;
  hasThumbnail: boolean;
  /** The ranking key. Not shown as a number: it is an ordering, not a measurement. */
  score: number;
}

/**
 * The ranking weights.
 *
 * Relationships dominate because they are the sections most likely to be empty and the
 * ones an author most needs real rows for. A namespace payload is worth less than an edge
 * but more than nothing, and a thumbnail is worth a single point — it changes one element.
 */
const RELATIONSHIP_WEIGHT = 3;
const NAMESPACE_WEIGHT = 2;
const THUMBNAIL_WEIGHT = 1;

export function sampleDensity(entity: Entity): SampleDensity {
  const relationships = Number.isFinite(entity.relationshipCount)
    ? Math.max(0, entity.relationshipCount)
    : 0;
  // Namespace payloads only — a loose scalar on the mirror is not a section's worth of
  // content, and counting it would rank a mostly-empty entity above a governed one.
  const metadataNamespaces = Object.values(entity.metadata ?? {}).filter(isNamespacePayload).length;
  const hasThumbnail = typeof entity.thumbnail === 'string' && entity.thumbnail.trim() !== '';
  return {
    relationships,
    metadataNamespaces,
    hasThumbnail,
    score:
      relationships * RELATIONSHIP_WEIGHT +
      metadataNamespaces * NAMESPACE_WEIGHT +
      (hasThumbnail ? THUMBNAIL_WEIGHT : 0),
  };
}

function isNamespacePayload(value: unknown): boolean {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** One option in the sample picker. */
export interface SampleOption {
  entity: Entity;
  density: SampleDensity;
}

/**
 * Candidates, densest first, then by name — so the ordering is total and the picker does
 * not reshuffle equal-density entities between renders.
 *
 * Name is the tiebreak rather than id because the author reads names; an id tiebreak would
 * look random to them while being perfectly stable.
 */
export function rankSamples(entities: readonly Entity[] | undefined): SampleOption[] {
  return (
    (entities ?? [])
      /*
        An id is what the preview READS with — `useEntity(id)` and `useContextSummary(id)`
        both treat a falsy id as "do not fetch", so an option without one is an option that
        previews nothing. `id !== ''` alone let `null` and `undefined` through, which the
        type forbids and an unvalidated list response does not: the entity list is mapped
        from a raw envelope with no per-row schema, so a row missing `id` arrives as an
        `Entity` whose id is `undefined` and reaches this filter intact.
      */
      .filter((entity) => typeof entity?.id === 'string' && entity.id !== '')
      .map((entity) => ({ entity, density: sampleDensity(entity) }))
      .sort(
        (a, b) =>
          b.density.score - a.density.score ||
          (a.entity.name || a.entity.id).localeCompare(b.entity.name || b.entity.id)
      )
  );
}

/**
 * The sample a preview should open on: the author's choice if it is still in the list,
 * otherwise the densest candidate.
 *
 * "Still in the list" matters because the list is filtered and searched — a chosen sample
 * that scrolls out of a filtered result set must not leave the preview pointed at an entity
 * the picker no longer offers, which is how a preview comes to show one entity while the
 * control names another.
 */
export function resolveSample(
  chosenId: string | null,
  options: readonly SampleOption[]
): SampleOption | null {
  if (options.length === 0) return null;
  const chosen = chosenId === null ? undefined : options.find((o) => o.entity.id === chosenId);
  return chosen ?? options[0];
}
