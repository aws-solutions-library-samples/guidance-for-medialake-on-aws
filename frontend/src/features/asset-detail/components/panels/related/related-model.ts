/**
 * Related-tab section composition — pure, direction-respecting.
 *
 * - outgoing DERIVED_FROM → "Derived from" (this asset was produced from the
 *   target by altering its content; the edge lives on the derived asset)
 * - incoming DERIVED_FROM → "Derived from this asset" (clips, AI edits, reframes)
 * - everything else, both directions → "Linked assets" (ATTACHES_TO /
 *   DUPLICATE_OF / MEMBER_OF / REFERENCES / DEPENDS_ON / GROUPED_WITH), the OTHER
 *   asset resolved per direction.
 */

import { humanizeFieldLabel } from '@/shared/utils/fieldValue';
import type { AssetRelationship } from '../../../api/relationships';

/**
 * The edge type that means "made from".
 *
 * Must match `RelationshipType` in the assets domain. It previously read
 * `DERIVED_AS_SUBASSET`, which exists nowhere in the backend — so the API could
 * never return it and BOTH derivation sections were permanently empty, while a real
 * `DERIVED_FROM` edge fell through to "Linked assets" and lost its meaning. Found
 * when a saved derivative showed no link back to the asset it was generated from.
 */
export const DERIVATION_TYPE = 'DERIVED_FROM';

/** Human-facing fallback for wire slugs in snake_case, kebab-case, or mixed input. */
export function humanizeRelationshipType(type: string): string {
  return humanizeFieldLabel(type.trim().toLowerCase());
}

/** One row the tab renders: the other asset + edge context. */
export interface RelatedRow {
  /** The other end of the edge (deep-link target). */
  otherAssetId: string;
  type: string;
  direction: 'outgoing' | 'incoming';
  /**
   * Display name: the edge's own title/label when its author gave one, else the other
   * asset's title as the server read it; the id is the fallback at render.
   */
  name?: string;
  metadata: Record<string, unknown>;
}

export interface RelatedSections {
  derivedFrom: RelatedRow[];
  derivedFromThis: RelatedRow[];
  linked: RelatedRow[];
}

function toRow(
  rel: AssetRelationship,
  direction: 'outgoing' | 'incoming',
  assetId: string
): RelatedRow {
  const otherAssetId = direction === 'outgoing' ? rel.targetAssetId : rel.sourceAssetId;
  const metadata = rel.metadata ?? {};
  // Never a producer's own metadata name such as an EDL's `clipName`: it names the
  // edge's SOURCE, which on the source's page is this asset, not the row's.
  const name =
    typeof metadata.title === 'string'
      ? metadata.title
      : typeof metadata.label === 'string'
        ? metadata.label
        : rel.counterpartName || undefined;
  return { otherAssetId: otherAssetId || assetId, type: rel.type, direction, name, metadata };
}

/** Compose the three sections from the two directional reads. */
export function composeSections(
  assetId: string,
  outgoing: AssetRelationship[],
  incoming: AssetRelationship[]
): RelatedSections {
  const sections: RelatedSections = { derivedFrom: [], derivedFromThis: [], linked: [] };
  for (const rel of outgoing) {
    const row = toRow(rel, 'outgoing', assetId);
    if (rel.type === DERIVATION_TYPE) sections.derivedFrom.push(row);
    else sections.linked.push(row);
  }
  for (const rel of incoming) {
    const row = toRow(rel, 'incoming', assetId);
    if (rel.type === DERIVATION_TYPE) sections.derivedFromThis.push(row);
    else sections.linked.push(row);
  }
  return sections;
}

/** How many characters of a provider id name a rendition that has no label. */
const SHORT_ID_LENGTH = 8;

/**
 * The origin rendition a DERIVED_FROM edge records (`metadata.originRendition`,
 * `{externalId, representationId, label?}`): its label, else its short external id.
 * Null on any other edge, or one written without it.
 */
export function originRenditionName(row: RelatedRow): string | null {
  if (row.type !== DERIVATION_TYPE) return null;
  const origin = row.metadata.originRendition;
  if (!origin || typeof origin !== 'object') return null;
  const { label, externalId } = origin as { label?: unknown; externalId?: unknown };
  if (typeof label === 'string' && label.trim()) return label.trim();
  if (typeof externalId === 'string' && externalId) return externalId.slice(0, SHORT_ID_LENGTH);
  return null;
}

/** True when every section is empty (tab-level empty state). */
export function isRelatedEmpty(sections: RelatedSections): boolean {
  return (
    sections.derivedFrom.length === 0 &&
    sections.derivedFromThis.length === 0 &&
    sections.linked.length === 0
  );
}
