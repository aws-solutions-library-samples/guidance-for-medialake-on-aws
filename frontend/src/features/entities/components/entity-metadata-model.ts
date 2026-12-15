/**
 * Pure view-model helpers for entity namespace metadata.
 *
 * Kept out of the component file so the renderer only exports components
 * (react-refresh) and these stay directly unit-testable — same split as the
 * asset-detail `metadata-model.ts`.
 */

/**
 * Render one metadata field value.
 *
 * Primitives print as-is; objects/arrays are JSON-stringified rather than
 * coerced — string coercion is what produced the `[object Object]` the entity
 * detail page used to show for every namespace payload.
 */
export function formatMetadataValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  // An empty list is no value — "[]" is syntax, and the row should read like any unset
  // field (a person or object with no aliases).
  if (Array.isArray(value) && value.length === 0) return '—';
  // A list of plain values (aliases, tags, keywords) reads as a list, not as JSON: the
  // brackets and quotes are syntax, not content. Anything nested still falls through to
  // JSON, which is the only honest rendering of a structure.
  if (
    Array.isArray(value) &&
    value.length > 0 &&
    value.every((item) => ['string', 'number', 'boolean'].includes(typeof item))
  ) {
    return value.map(String).join(', ');
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/** Short, stable reference for a run/execution id (last 8 chars). */
export function shortRef(id: string | undefined | null): string {
  if (!id) return '';
  return id.length > 8 ? id.slice(-8) : id;
}

/**
 * Whether a `metadata` entry is a namespace payload (a plain object of fields)
 * rather than a loose scalar set directly on the entity.
 *
 * Shared by the namespace cards and the detail page's "other metadata" list so
 * the two renderers partition the same map without disagreeing.
 */
export function isNamespacePayload(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** One summary row on an entity card. */
export interface EntityCardDisplayField {
  key: string;
  label: string;
  value: string;
  fieldType: 'text';
}

/**
 * Card summary rows for an entity's `metadata` map.
 *
 * A card had rendered every entry with `String(value)`, so a governed namespace
 * (whose key is a schema id and whose value is a nested payload) showed as
 * `Sch-bc65a642-…: [object Object]`. Namespace payloads are flattened to their
 * own fields — those are the values a reader actually scans for — and loose
 * scalars keep their own key. Namespace order then field order; the card
 * component decides how many to show.
 */
export function entityCardDisplayFields(
  metadata: Record<string, unknown> | undefined
): EntityCardDisplayField[] {
  const fields: EntityCardDisplayField[] = [];

  for (const [key, value] of Object.entries(metadata ?? {})) {
    if (isNamespacePayload(value)) {
      for (const [fieldName, fieldValue] of Object.entries(value)) {
        fields.push({
          // Namespace-qualified so two namespaces with the same field name
          // cannot collide on the React key.
          key: `${key}.${fieldName}`,
          label: humanizeFieldName(fieldName),
          value: formatMetadataValue(fieldValue),
          fieldType: 'text',
        });
      }
      continue;
    }
    fields.push({
      key,
      label: humanizeFieldName(key),
      value: formatMetadataValue(value),
      fieldType: 'text',
    });
  }

  return fields;
}

// Relationship rows

/**
 * Wire value the Entity Service uses for an endpoint that is an asset rather
 * than another entity (`ASSET_ENDPOINT_KIND` in the relationships domain).
 */
export const ASSET_ENDPOINT_KIND = 'asset';

/** The endpoint fields of a relationship row, relative to the viewed entity. */
export interface RelationshipEndpoints {
  sourceId: string;
  targetId: string;
  sourceType?: string;
  targetType?: string;
  /** `incoming` when the viewed entity is the target; otherwise outgoing. */
  direction?: string;
}

/** The *other* end of a relationship, and what kind of thing it is. */
export interface RelationshipCounterpart {
  id: string;
  kind: 'asset' | 'entity';
}

/**
 * Resolve which end of a relationship row is the counterpart (the thing that is
 * not the entity being viewed) and whether it is an asset or another entity.
 *
 * The row only carries ids, so the display name has to be resolved by a read
 * against the owning service — and which service depends on the endpoint kind.
 * A relationship row's own `sourceType`/`targetType` is the only reliable
 * discriminator: asset ids carry no type prefix, so they are not recognizable
 * by shape.
 */
export function relationshipCounterpart(
  relationship: RelationshipEndpoints
): RelationshipCounterpart {
  const isIncoming = relationship.direction === 'incoming';
  const id = isIncoming ? relationship.sourceId : relationship.targetId;
  const endpointType = isIncoming ? relationship.sourceType : relationship.targetType;
  return { id, kind: endpointType === ASSET_ENDPOINT_KIND ? 'asset' : 'entity' };
}

/** The label fields of a relationship *type* catalog entry. */
export interface RelationshipTypeLabels {
  displayName?: string;
  reverseLabel?: string;
}

/**
 * Friendly label for a relationship row: the relationship *type*'s display name,
 * never the row's own slug.
 *
 * A row carries `relationshipType` — the type's stable edge label, e.g.
 * `appears-with2-115232` — which is what the page used to print. The catalog
 * (`GET /entities/relationship-types`) holds the authored display name for it.
 *
 * The label is direction-neutral: the row separately renders "from …"/"to …",
 * which is what carries direction, so a reverse reading ("depicted in") would
 * read backwards against it ("depicted in from <asset>"). `reverseLabel` is kept
 * only as a fallback for a type authored without a display name. An unresolvable
 * type (unpublished, or archived out from under the row) degrades to the raw
 * slug rather than a blank — an unlabeled row should still be diagnosable.
 */
export function relationshipTypeLabel(
  relationshipType: string,
  type: RelationshipTypeLabels | undefined
): string {
  for (const candidate of [type?.displayName, type?.reverseLabel]) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate.trim();
  }
  return relationshipType;
}

/**
 * Field name → readable label: split camelCase and snake_case, capitalize.
 *
 * `firstAppearance` → `First appearance`. Previously only the first character
 * was upper-cased, which left camelCase field names running together.
 */
export function humanizeFieldName(name: string): string {
  const spaced = name
    .replace(/[_-]+/g, ' ')
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .trim();
  if (spaced.length === 0) return name;
  return spaced.charAt(0).toUpperCase() + spaced.slice(1).toLowerCase();
}
