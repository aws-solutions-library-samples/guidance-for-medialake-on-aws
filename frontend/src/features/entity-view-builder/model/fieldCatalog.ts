/**
 * The field vocabulary a binding picker may offer.
 *
 * ## Where the fields come from, and why not from somewhere better
 *
 * The authoritative field set of an entity type lives in its compiled schema, and the
 * server resolves it through `GET /v1/schemas/blocks/{blockId}/versions/{major}/artifact`
 * — an endpoint no client calls. What a client CAN read is the capabilities document, whose
 * `resolvableTypes[type].keys` map is built from that same resolved field set (one entry
 * per field, carrying the declared type token). So this is a proxy for the server's
 * answer, and the two agree by construction rather than by coincidence.
 *
 * Two things the capabilities document does not carry, stated so nobody looks for them:
 *
 * - **no human field label.** The projection emits `{match, editable, searchable,
 *   filterable, sortable, type}` per key and no `displayName`, so a picker offers the
 *   field NAME. Inventing a prettified label would put a string on screen that appears
 *   nowhere else in the product and cannot be searched for.
 * - **no enum value lists**, deliberately: `enum` survives as a type token, its
 *   values do not.
 *
 * ## Unresolvable is not empty
 *
 * The server's `FieldSet` is absent rather than empty when a type cannot be resolved,
 * because "this type has no fields" would fail every binding on the page. The same
 * distinction is load-bearing here for the opposite reason: an empty picker reads as
 * "this type has no fields you may bind", which would make an author delete correct
 * bindings. So {@link fieldOptionsFor} returns `null` for "not knowable" and an array —
 * possibly empty — for "knowable".
 *
 * ## The 200-field cap
 *
 * `SCHEMA-011` refuses a resolved schema above 200 fields at WRITE time, so a published
 * type never exceeds it and there is no runtime truncation to detect. The Schema Service
 * exposes no truncation marker (a filed, still-open coordinated ask), which is why
 * nothing here infers "capped" from a count: keying capped on `keys.length === 200` is
 * exactly the "capped on absence" the architecture forbids, and it would confuse a capped
 * type with a drifted one. The cap is communicated as what it is — a limit on the type —
 * and never as a claim about this particular type's list.
 */

import type { CapabilitiesDocument } from '@/shared/api/capabilities';

/** The 200-field ceiling a RESOLVED schema is refused above (`SCHEMA-011`). */
export const MAX_TYPE_FIELDS = 200;

/** Declared type tokens a timeline marker may bind (mirrors the server's rule). */
export const TIMELINE_FIELD_TYPES: readonly string[] = ['date', 'datetime', 'timerange'];

/** Declared type tokens the map component accepts (mirrors the server's rule). */
export const GEO_FIELD_TYPES: readonly string[] = ['geoPoint'];

/** One bindable field: the name the definition stores, plus its declared type. */
export interface FieldOption {
  name: string;
  /** The Schema Service's DECLARED token (`string`, `date`, `geoPoint`, …). */
  type: string | null;
}

/**
 * The bindable fields of one entity type, or `null` when the answer is not knowable.
 *
 * `null` means the document has not landed, or names no such type — both of which are
 * "cannot say", never "has none". An empty array means the type resolved and genuinely
 * enumerates nothing.
 */
export function fieldOptionsFor(
  document: CapabilitiesDocument | undefined,
  entityTypeId: string
): FieldOption[] | null {
  if (document === undefined || entityTypeId === '') return null;
  const entry = document.resolvableTypes?.[entityTypeId];
  if (entry === undefined) return null;
  const keys = entry.keys;
  if (keys === undefined) return null;
  return Object.entries(keys)
    .map(([name, key]) => ({ name, type: typeof key?.type === 'string' ? key.type : null }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

/**
 * Narrow field options to a component's required type tokens.
 *
 * Offering only the eligible fields is what keeps `ENTITYVIEW-022` ("needs at least one
 * bound field of type date…") from being reachable through the picker at all: a rule the
 * UI cannot violate is better than a rule the UI explains after the fact.
 *
 * A field whose type is unknown is KEPT. The token is absent when the capabilities
 * projection carried none, which says nothing about the field — dropping it would hide a
 * bindable field on the strength of a missing annotation.
 */
export function narrowToTypes(options: FieldOption[], allowed: readonly string[]): FieldOption[] {
  if (allowed.length === 0) return options;
  return options.filter((option) => option.type === null || allowed.includes(option.type));
}

/** The type tokens a component's field binding requires, or `[]` for "any". */
export function requiredFieldTypesFor(component: string): readonly string[] {
  if (component === 'timeline') return TIMELINE_FIELD_TYPES;
  if (component === 'map') return GEO_FIELD_TYPES;
  return [];
}

/**
 * The counterpart entity types of a relationship, from the page type's point of view.
 *
 * `targetFields` names fields on the entity at the OTHER end of the edge, so the picker's
 * vocabulary is the union of those types' fields. Endpoint lists are `[]` for an
 * unconstrained relationship, which yields no counterparts — and no picker, rather than a
 * picker offering the page type's own fields, which would be the wrong universe.
 */
export function counterpartTypes(
  relationship: { sourceTypes: string[]; targetTypes: string[] } | undefined,
  entityTypeId: string
): string[] {
  if (relationship === undefined) return [];
  const { sourceTypes, targetTypes } = relationship;
  const counterparts = new Set<string>();
  // The page type may sit on either end — direction is derived, not authored — so both
  // sides contribute unless the page type is the only member of one.
  if (sourceTypes.includes(entityTypeId)) targetTypes.forEach((type) => counterparts.add(type));
  if (targetTypes.includes(entityTypeId)) sourceTypes.forEach((type) => counterparts.add(type));
  counterparts.delete(entityTypeId);
  return [...counterparts].sort();
}

/** The union of several types' fields, deduplicated by name. `null` when none is knowable. */
export function fieldOptionsForTypes(
  document: CapabilitiesDocument | undefined,
  entityTypeIds: readonly string[]
): FieldOption[] | null {
  const resolved = entityTypeIds
    .map((id) => fieldOptionsFor(document, id))
    .filter((options): options is FieldOption[] => options !== null);
  if (resolved.length === 0) return null;
  const byName = new Map<string, FieldOption>();
  for (const options of resolved) {
    for (const option of options) if (!byName.has(option.name)) byName.set(option.name, option);
  }
  return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name));
}

/**
 * The fields a relationship's links carry, as picker options — or `null` when the catalog
 * does not say.
 *
 * `null` is a contract the catalog names without a field summary (a row projected before
 * the publish events carried one) or no contract at all: the author types names and
 * `ENTITYVIEW-028` judges them at save. A closed vocabulary reports `enum` whatever its
 * declared carrier type, because that is what a map legend and a timeline colour by.
 * Declared order is kept — it is the order the contract's author gave, and the category a
 * legend reads is the FIRST closed-vocabulary field among those chosen.
 */
export function edgeFieldOptionsFor(
  relationship:
    | { edgeFields?: readonly { name: string; type: string; allowedValues: string[] | null }[] }
    | undefined
): FieldOption[] | null {
  const fields = relationship?.edgeFields;
  if (fields === undefined) return null;
  return fields.map((field) => ({
    name: field.name,
    type: field.allowedValues && field.allowedValues.length > 0 ? 'enum' : field.type,
  }));
}
