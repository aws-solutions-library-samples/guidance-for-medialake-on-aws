/**
 * The relationship region's pure model — no components, no hooks.
 *
 * Split from `RelationshipsRegion.tsx` so that file exports only components (Fast
 * Refresh breaks for a whole module that mixes the two), which is the same reason
 * `identity-labels.ts` and `related-asset-model.ts` exist beside their components.
 * It also lets the sentence's grammar be tested without rendering a grid.
 */

import { relationshipCounterpart, relationshipTypeLabel } from './entity-metadata-model';
import type { EntityRelationship, LinkedEntityStatus, RelationshipTypeOption } from '../api';

/**
 * Edge count at which the spelled-out list becomes a grid.
 *
 * Eight, because that is roughly where scanning turns into searching: below it a
 * reader takes in the whole set at once, above it they are hunting for one row.
 */
export const GRID_THRESHOLD = 8;

/** One edge, flattened for display — resolved once, by the region. */
export interface RelationshipRowModel {
  relationshipId: string;
  /** The type's display label, e.g. "Crewed By". */
  label: string;
  /** `to` for an outgoing edge, `from` for an incoming one. */
  direction: 'to' | 'from';
  /** The counterpart's name, or its id when the name cannot be resolved. */
  counterpartName: string;
  counterpartId: string;
  counterpartKind: 'entity' | 'asset';
  /** `trashed` shows "In trash", `gone` a no-longer-exists state; `active` when unknown. */
  counterpartStatus: LinkedEntityStatus;
  createdAt: string | null;
  canUnlink: boolean;
}

/** A status the API sent, normalised; anything absent or unrecognised reads as `active`. */
export function normalizeLinkedStatus(raw: unknown): LinkedEntityStatus {
  return raw === 'trashed' || raw === 'gone' ? raw : 'active';
}

/**
 * Flatten edges for display.
 *
 * The two things most likely to regress here are which END gets named and whether
 * the sentence reads "to" or "from" — an incoming edge names its SOURCE and reads
 * "from", and getting that backwards silently reverses the meaning of every row on
 * the page. Hence its own tests.
 */
export function toRelationshipRows(
  relationships: EntityRelationship[],
  typesById: Map<string, RelationshipTypeOption>,
  names: Map<string, { name: string }>,
  canLink: boolean
): RelationshipRowModel[] {
  return relationships.map((relationship) => {
    const counterpart = relationshipCounterpart(relationship);
    const display =
      relationship.direction === 'incoming'
        ? relationship.sourceDisplay
        : relationship.targetDisplay;
    return {
      relationshipId: relationship.relationshipId,
      label: relationshipTypeLabel(
        relationship.relationshipType,
        typesById.get(relationship.relationshipType)
      ),
      direction: relationship.direction === 'incoming' ? ('from' as const) : ('to' as const),
      // Fall back to the id so a counterpart the caller cannot read still says
      // WHICH one it is rather than leaving an empty cell.
      counterpartName: display?.name?.trim() || names.get(counterpart.id)?.name || counterpart.id,
      counterpartId: counterpart.id,
      counterpartKind: counterpart.kind,
      counterpartStatus:
        counterpart.kind === 'asset' ? 'active' : normalizeLinkedStatus(display?.status),
      createdAt: relationship.createdAt ?? null,
      // An incoming edge is owned by the other end.
      canUnlink: canLink && relationship.direction !== 'incoming',
    };
  });
}
