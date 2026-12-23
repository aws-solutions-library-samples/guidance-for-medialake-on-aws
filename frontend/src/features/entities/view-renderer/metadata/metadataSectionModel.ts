/**
 * The metadata sections' pure model — the ONE place `metadata-table` and
 * `field-group` differ, plus everything about a namespace's version chain that
 * can be decided without a DOM.
 *
 * ## The distinction the contract cannot express
 *
 * `contracts/entity-view-definition/view-definition.schema.json` gives both
 * components the same `bindings: {"type": "object"}` with no declared properties
 * and no `additionalProperties: false`, and `sectionSkeletons.ts` gives them one
 * identical spec. So there is **zero contract-level difference** between them and
 * the distinction is invented here — which is exactly why it is written down in
 * one authoritative place rather than implied by two components:
 *
 * | Component | Fields | Bindings |
 * |---|---|---|
 * | `metadata-table` | ONE governed namespace, **all** its fields (folded ones behind the `morepill`) | `{ namespace: string }` |
 * | `field-group` | a **curated subset**, in AUTHORED order | `{ fields: string[], namespace?: string }` |
 *
 * A field group **with** a `namespace` is that namespace's listed fields and
 * carries the full version chrome. **Without** one it renders loose (ungoverned)
 * entity metadata and the entity's own fields, and has no version chain to show —
 * which is honest absence, not configuration.
 *
 * **The versioning rule holds either way:** the difference is *which fields*, never *which
 * affordances*. Nothing in this module lets a definition turn versioning off for a
 * governed namespace.
 *
 * `bindings.namespace` and `bindings.fields` are **conventions**, not schema-
 * authoritative — `sectionSkeletons.ts`'s `boundFieldCount` already reads
 * `bindings.fields`, and this story is the one that makes `bindings.namespace`
 * real. Recorded here so the builder writes the same keys.
 *
 * ## Why the version chain is a second read
 *
 * There is **no bulk entity metadata read**. Assets get one
 * `GET assets/{id}/metadata` carrying `activeVersion` / `candidateVersion` /
 * `versionCount` / `provenance` per namespace; entities have only the production
 * mirror on `entity.metadata` plus `GET …/{ns}/versions` per namespace. Three
 * consequences live in this module rather than being papered over:
 *
 * - {@link versionCountOf} reads `versions.length`, so the `⧉ N versions` pill
 *   cannot render before that query lands (the asset card reads a bulk field);
 * - `confidence` and `modelId` are **per-VERSION only**, so {@link provenanceOf}
 *   *depends* on the versions query — it is not an enhancement on top of the
 *   mirror;
 * - a namespace with a **held candidate but no production value** is invisible to
 *   anything iterating `entity.metadata` keys. A section's namespace is AUTHORED,
 *   so {@link namespaceValues} returning `{}` still renders a card. That is a real
 *   improvement over the legacy floor and {@link isGateHeldCandidate} is what
 *   makes it visible.
 *
 * `.ts`, not `.tsx`: pure functions only, so a `.tsx` module full of non-component
 * exports cannot spend the zero-headroom `react-refresh` warning budget.
 */

import {
  showOfFrom,
  type FieldDisplayEntry,
  type FieldShow,
  type UnnamedKeys,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';
import { modelLabels } from '@/shared/provenance/types';
import type { EntityMetaVersion, EntityNamespaceVersions } from '../../api';
import { isNamespacePayload } from '../../components/entity-metadata-model';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

/** One rendered field row: the user's key verbatim, and its raw value. */
export type MetadataFieldEntry = readonly [key: string, value: unknown];

/**
 * The governed namespace a section is bound to, or `null`.
 *
 * `bindings` is an OPEN object, so the value can be anything an author typed —
 * only a non-empty string counts.
 */
export function namespaceBinding(section: ViewSectionDefinition): string | null {
  const namespace = section.bindings?.namespace;
  if (typeof namespace !== 'string') return null;
  const trimmed = namespace.trim();
  return trimmed === '' ? null : trimmed;
}

/**
 * The curated field list, in AUTHORED order, or `null` when none is bound.
 *
 * Authored order is the point: not alphabetical, and not object-key order either
 * — a field group is a curated reading order (the design system's "Description w/
 * provenance" group is one field, deliberately first).
 */
export function fieldsBinding(section: ViewSectionDefinition): string[] | null {
  const fields = section.bindings?.fields;
  if (!Array.isArray(fields)) return null;
  const named = fields.filter(
    (field): field is string => typeof field === 'string' && field !== ''
  );
  return named.length > 0 ? named : null;
}

/**
 * The AUTHOR half of the two-key inline-editing rule.
 *
 * **`=== true`, never `!== false`.** The contract's `inlineEditing: {default:
 * false}` is a JSON-Schema ANNOTATION and no validator in this stack applies
 * defaults, so a definition that omits it arrives `undefined` — third occurrence
 * of this trap in the epic after `arrangement` and `breadcrumb`. Reading it as
 * `!== false` would make every section that never mentioned editing editable.
 */
export function isInlineEditingEnabled(section: ViewSectionDefinition): boolean {
  return section.inlineEditing === true;
}

/**
 * The production mirror for one namespace on the entity row.
 *
 * `{}` for every kind of miss — no entity yet (the entity payload races
 * view resolution, so a section must render its frame from the definition alone),
 * no such namespace, or a namespace whose mirror is not a field map.
 */
export function namespaceValues(
  entity: Entity | undefined,
  namespace: string | null
): Record<string, unknown> {
  if (!entity || namespace === null) return {};
  const value = entity.metadata?.[namespace];
  return isNamespacePayload(value) ? value : {};
}

/**
 * The entity's LOOSE metadata — the entries that are not namespace payloads.
 *
 * This is what a field group with no `namespace` renders: ungoverned values set
 * directly on the entity, which no version chain covers.
 */
export function looseMetadataFields(entity: Entity | undefined): MetadataFieldEntry[] {
  return Object.entries(entity?.metadata ?? {}).filter(([, value]) => !isNamespacePayload(value));
}

/**
 * One loose field's value: the entity's own top-level field first, then loose
 * metadata. Governed namespace payloads are deliberately NOT searched — a field
 * group without a namespace is the ungoverned surface, and reaching into a
 * namespace here would render governed values with no version chrome, which is
 * the one thing the versioning rule forbids.
 */
export function looseFieldValue(entity: Entity | undefined, field: string): unknown {
  if (!entity) return undefined;
  const own = (entity as unknown as Record<string, unknown>)[field];
  if (own !== undefined) return own;
  const loose = entity.metadata?.[field];
  return isNamespacePayload(loose) ? undefined : loose;
}

/**
 * The namespace a `field-group` renders: its bound one, else — when none of its
 * authored fields has a loose value — the entity's own type namespace
 * (`entity.{entityTypeId}`) if that holds any of them; otherwise `null` (loose).
 *
 * A system writer keeps a type's governed fields in its own namespace: the live
 * interview summary writes a person's description to `entity.person`, and
 * `_refresh_minted_flat_keys` mirrors only keys minted flat, so a person created
 * without one has no loose `description` and its Bio read `—`. Switching the WHOLE
 * group to that namespace renders the value with its version chrome, so the rule holds:
 * a governed value is never shown as a loose one. A loose value still wins, so a
 * group that rendered before renders the same.
 */
export function fieldGroupNamespace(
  section: ViewSectionDefinition,
  entity: Entity | undefined
): string | null {
  const bound = namespaceBinding(section);
  if (bound !== null) return bound;
  const authored = fieldsBinding(section);
  const typeId = entity?.entityTypeId;
  if (authored === null || !entity || typeof typeId !== 'string' || typeId === '') return null;
  if (authored.some((field) => looseFieldValue(entity, field) != null)) return null;
  const own = `entity.${typeId}`;
  const values = namespaceValues(entity, own);
  return authored.some((field) => values[field] != null) ? own : null;
}

/**
 * The field entries a section renders, in the order it renders them.
 *
 * The single function both components go through, so the table/group difference
 * is one branch here instead of two divergent components.
 */
export function sectionFieldEntries(
  section: ViewSectionDefinition,
  entity: Entity | undefined
): MetadataFieldEntry[] {
  const namespace = namespaceBinding(section);
  const authored = fieldsBinding(section);

  if (namespace !== null) {
    const values = namespaceValues(entity, namespace);
    // Authored order wins; an authored field with no value yet still renders its
    // row (as `—`), because the row is what tells the reader the field exists.
    if (authored !== null) return authored.map((field) => [field, values[field]] as const);
    return Object.entries(values);
  }

  if (authored !== null) return authored.map((field) => [field, looseFieldValue(entity, field)]);
  return looseMetadataFields(entity);
}

/**
 * Whether a field has no value to show — the SAME notion `formatMetadataValue` renders
 * as the em dash: null, undefined, a blank string, an empty list or an empty object.
 * `0` and `false` are values.
 */
export function isEmptyFieldValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object') return Object.keys(value as object).length === 0;
  return false;
}

/**
 * The entries to draw. With `hideEmpty` on, a field with no value is dropped unless
 * `keep(field)` says it must stay (a field the reader can edit inline has to remain
 * reachable, or an empty field could never be filled in).
 */
export function withoutEmptyEntries(
  entries: readonly MetadataFieldEntry[],
  hideEmpty: boolean,
  keep: (field: string) => boolean
): MetadataFieldEntry[] {
  if (!hideEmpty) return [...entries];
  return entries.filter(([field, value]) => !isEmptyFieldValue(value) || keep(field));
}

/** The most facts a `facts-strip` draws. A strip is one glance; a seventh fact is a table. */
export const MAX_FACTS = 6;

/** One drawn fact: the author's field key verbatim, and the value as display text. */
export interface Fact {
  field: string;
  text: string;
}

/**
 * The facts a `facts-strip` draws, in AUTHORED order.
 *
 * Reuses the `field-group` resolution on purpose ({@link fieldGroupNamespace} then
 * {@link sectionFieldEntries}), so a fact reads the same value a field group bound to the
 * same fields would, including the type-own-namespace fallback. What differs is the
 * filter: a fact with no value is NOT drawn (a field group draws it as `—` because the row
 * is what tells a reader the field exists; a strip has no room for a row of dashes), and
 * only the first {@link MAX_FACTS} facts THAT HAVE A VALUE are kept, so an unset field early
 * in the list does not cost a later one its place.
 *
 * `null` when no `bindings.fields` is authored: the strip has no "all fields" mode, because
 * that is what `metadata-table` is for, and an unbound strip is the authoring gap rather
 * than an empty answer.
 *
 * `format` is the display formatter, injected so this module stays free of the component
 * layer; it returns `null` for "no value".
 */
export function factsOf(
  section: ViewSectionDefinition,
  entity: Entity | undefined,
  format: (value: unknown) => string | null
): Fact[] | null {
  if (fieldsBinding(section) === null) return null;
  const namespace = fieldGroupNamespace(section, entity);
  const bound =
    namespace === null ? section : { ...section, bindings: { ...section.bindings, namespace } };
  const facts: Fact[] = [];
  for (const [field, value] of sectionFieldEntries(bound, entity)) {
    const text = format(value);
    if (text === null) continue;
    facts.push({ field, text });
    if (facts.length === MAX_FACTS) break;
  }
  return facts;
}

/**
 * Split a table's entries into the rows it draws and the rows behind its `＋N more fields`
 * pill, by the block's display settings (`displayOrder` and `splitForDisplay`, the same rule
 * the asset card uses). A field with no value yet keeps its row: a table lists every field
 * of the namespace, so the row is what tells the reader the field exists.
 */
export function splitTableEntries(
  entries: readonly MetadataFieldEntry[],
  order: readonly string[],
  showOf: (name: string) => FieldShow,
  unnamedKeys: UnnamedKeys
): { shown: MetadataFieldEntry[]; more: MetadataFieldEntry[] } {
  if (order.length === 0) return { shown: [...entries], more: [] };
  const named = new Set(order);
  const byKey = new Map(entries);
  const shown: MetadataFieldEntry[] = [];
  const more: MetadataFieldEntry[] = [];
  for (const name of order) {
    if (!byKey.has(name)) continue;
    const show = showOf(name);
    if (show === 'hidden') continue;
    (show === 'more' ? more : shown).push([name, byKey.get(name)]);
  }
  if (unnamedKeys === 'hidden') return { shown, more };
  const loose = entries
    .filter(([key]) => !named.has(key))
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return { shown, more: [...more, ...loose] };
}

/**
 * Split an uncurated field group's entries by the entity type's own display settings.
 *
 * These are the entity's own values, set directly on it, and the type's block names some of
 * them. A field the block puts under `more` goes behind the pill; a `hidden` field is not
 * drawn; a field the block lists takes its listed place; everything else keeps the place and
 * the visibility it had. A value the block does not name is NOT governed here, whatever the
 * block's unnamed-keys pick says: this group is the ungoverned surface, so an unnamed value
 * is ordinary content, not the stray key of an open block.
 */
export function splitLooseEntries(
  entries: readonly MetadataFieldEntry[],
  fieldDisplay: readonly FieldDisplayEntry[]
): { shown: MetadataFieldEntry[]; more: MetadataFieldEntry[] } {
  if (fieldDisplay.length === 0) return { shown: [...entries], more: [] };
  const showOf = showOfFrom(fieldDisplay);
  const rank = new Map<string, number>();
  fieldDisplay.forEach((entry, index) => {
    if (!rank.has(entry.name)) rank.set(entry.name, index);
  });
  const ordered = entries
    .map((entry, index) => ({ entry, index, rank: rank.get(entry[0]) ?? Infinity }))
    .sort((a, b) => (a.rank === b.rank ? a.index - b.index : a.rank - b.rank))
    .map(({ entry }) => entry);
  return {
    shown: ordered.filter(([key]) => showOf(key) === 'card'),
    more: ordered.filter(([key]) => showOf(key) === 'more'),
  };
}

// The version chain

/** The production alias, or `null` before the versions query lands. */
export function activeVersionOf(versions: EntityNamespaceVersions | undefined): number | null {
  return versions?.aliases?.production ?? null;
}

/** The candidate alias, or `null`. */
export function candidateVersionOf(versions: EntityNamespaceVersions | undefined): number | null {
  return versions?.aliases?.candidate ?? null;
}

/**
 * The `⧉ N versions` count.
 *
 * `null`, not `0`, before the query lands: the pill must be ABSENT rather than
 * claim a namespace has no history. A real zero is also `null` here for the same
 * reason the asset card hides the pill at `versionCount === 0` — an empty chain
 * has nothing to open.
 */
export function versionCountOf(versions: EntityNamespaceVersions | undefined): number | null {
  if (versions === undefined) return null;
  // `versions.length` alone UNDER-reports past the 1MB DynamoDB page:
  // `list_meta_versions` issues one `query` with no `LastEvaluatedKey` loop, so a
  // long chain arrives truncated. `latestVersion` comes from the ALIAS row
  // (`alias_row["latest"]`) — one item, never paged — so it is the number that
  // cannot be truncated. Clamped rather than preferred outright: if the alias row
  // is missing or stale-low, the rows actually in hand still count.
  const rows = versions.versions?.length ?? 0;
  const latest = typeof versions.latestVersion === 'number' ? versions.latestVersion : 0;
  const count = Math.max(rows, latest);
  return count > 0 ? count : null;
}

/**
 * Whether the ✎ is offered for one field — the whole two-key gate, in one place.
 *
 * Pure so the gate is table-testable without a DOM, and so the third condition
 * cannot be forgotten at the call site:
 *
 * 1. **the AUTHOR toggle** (`inlineEditing === true`);
 * 2. **a governed namespace** — a loose field group has none, so the contract
 *    carries no grant for it and it is read-only;
 * 3. **the type token is KNOWN.** With an empty token, `isFieldEditable` cannot
 *    consult `resolvableTypes[token].keys` at all and silently collapses to the
 *    namespace grant — which would offer the ✎ over a value whose own `editable`
 *    flag has not been read yet. Deferring is the fail-safe direction, and it
 *    costs nothing: either page-open read teaches the token.
 *
 * `isFieldEditable` is passed in rather than imported so this stays pure and the
 * renderer keeps computing no permissions itself.
 */
export function isFieldEditAffordanceOffered(options: {
  authorEnabled: boolean;
  namespace: string | null;
  typeToken: string;
  field: string;
  isFieldEditable: (typeToken: string, namespace: string, field: string) => boolean;
}): boolean {
  const { authorEnabled, namespace, typeToken, field, isFieldEditable } = options;
  if (!authorEnabled) return false;
  if (namespace === null) return false;
  if (typeToken === '') return false;
  return isFieldEditable(typeToken, namespace, field);
}

/**
 * Whether a candidate is being HELD — a version exists that production does not
 * point at.
 *
 * `candidate !== production` matters: a namespace whose candidate alias still
 * equals production is not holding anything back.
 */
export function isGateHeldCandidate(versions: EntityNamespaceVersions | undefined): boolean {
  const candidate = candidateVersionOf(versions);
  return candidate !== null && candidate !== activeVersionOf(versions);
}

/** Newest-first version rows.
 *
 * The endpoint returns them ASCENDING (`list_meta_versions` sorts by version), so
 * a panel that rendered them verbatim would put v1 at the top — the opposite of
 * the reviewed-newest-first anatomy. Sorted on a copy; the query's cached array is
 * never mutated.
 */
export function versionsNewestFirst(
  versions: EntityNamespaceVersions | undefined
): EntityMetaVersion[] {
  return [...(versions?.versions ?? [])].sort((a, b) => b.version - a.version);
}

/** Short, scannable tail of an opaque run id (last-resort attribution). */
export function shortRunRef(runId: string): string {
  return runId.length > 8 ? runId.slice(-8) : runId;
}

/**
 * The version a reader is looking at: production, else the held candidate, else
 * the newest recorded.
 *
 * Production first because that is the value the field grid shows. The candidate
 * fallback is the correction-4 case — a namespace with a held candidate and NO
 * production value, which has provenance worth showing and no mirror at all.
 */
export function displayedVersion(
  versions: EntityNamespaceVersions | undefined
): EntityMetaVersion | null {
  const rows = versionsNewestFirst(versions);
  if (rows.length === 0) return null;
  for (const target of [activeVersionOf(versions), candidateVersionOf(versions)]) {
    if (target === null) continue;
    const match = rows.find((row) => row.version === target);
    if (match) return match;
  }
  return rows[0];
}

/**
 * The provenance of one version.
 *
 * `system` marks model/pipeline authorship (the design system's ✦). `modelId` and
 * `confidence` are on the VERSION and nowhere else — the entity row's mirror
 * carries neither — which is why this takes a version rather than the entity.
 */
export interface MetadataProvenanceLine {
  system: boolean;
  /** A model id, a short run reference, or the writing user. Never blank. */
  author: string;
  modelId: string | null;
  /** 0–1, when the version recorded one. */
  confidence: number | null;
  createdAt: string | null;
}

/**
 * Build the provenance line for a version, or `null` when there is nothing to
 * attribute.
 *
 * `runLabel` lets the caller supply the i18n'd `run #{ref}` wording, so this stays
 * a pure function.
 */
export function provenanceOf(
  version: EntityMetaVersion | null,
  labels?: { runLabel?: (ref: string) => string }
): MetadataProvenanceLine | null {
  if (version === null) return null;
  const modelId = modelLabels(version.provenance)[0] ?? null;
  const runId =
    typeof version.createdByRunId === 'string' && version.createdByRunId
      ? version.createdByRunId
      : null;
  const executionId =
    typeof version.executionId === 'string' && version.executionId ? version.executionId : null;
  const createdBy =
    typeof version.createdBy === 'string' && version.createdBy ? version.createdBy : null;
  const system = Boolean(modelId || runId || executionId);
  const confidence =
    typeof version.confidence === 'number' && Number.isFinite(version.confidence)
      ? version.confidence
      : null;
  if (!system && !createdBy && !version.createdAt) return null;

  const runRef = runId ? shortRunRef(runId) : null;
  const runLabel = runRef ? (labels?.runLabel?.(runRef) ?? `run #${runRef}`) : null;
  const author = system ? [modelId, runLabel].filter(Boolean).join(' · ') : (createdBy ?? '');

  return { system, author, modelId, confidence, createdAt: version.createdAt ?? null };
}

/**
 * A version row's author label — camelCase, because the ENTITY wire type is.
 *
 * `VersionHistoryPanel.authorLabel` in asset-detail reads `v.model_id` /
 * `v.created_by_run_id` / `v.created_by`, which are the ASSET route's snake_case
 * keys. `json_response` camelCases the entity route's payload, so copying that
 * function verbatim would produce a panel where every author reads "unknown".
 *
 * `unknownLabel` is the caller's i18n'd fallback.
 */
export function versionAuthorLabel(
  version: EntityMetaVersion,
  labels: {
    unknownLabel: string;
    runLabel?: (ref: string) => string;
    /**
     * Names a human author from their id. Without it the id itself is the label, which
     * is what a reader saw in the version history: a user's UUID where a name belonged.
     */
    personLabel?: (id: string) => string;
  }
): string {
  const modelId = modelLabels(version.provenance)[0] ?? '';
  const runId = typeof version.createdByRunId === 'string' ? version.createdByRunId : '';
  if (modelId || runId) {
    const runLabel = runId
      ? (labels.runLabel?.(shortRunRef(runId)) ?? `run #${shortRunRef(runId)}`)
      : '';
    return [modelId, runLabel].filter(Boolean).join(' · ') || labels.unknownLabel;
  }
  if (!version.createdBy) return labels.unknownLabel;
  return labels.personLabel ? labels.personLabel(version.createdBy) : version.createdBy;
}

// Key art

/**
 * The FIELD "✎ Change key art" writes to, or `null` when the type configures none.
 *
 * **The same pointer the READ consults first**, so the write and the read agree by
 * construction: `resolveThumbnail`'s precedence is `header.thumbnailBinding` →
 * `presentation.thumbnailField` → the entity's own `thumbnail`. The third arm is
 * excluded on purpose — `EntityDetailResponse` emits no `thumbnail` and never
 * populates it, so writing there would invent a backend
 * field. `null` therefore means "disabled with a reason", never "guess a key".
 *
 * A pointer naming a top-level `Entity` field would be read from the entity
 * rather than from metadata, and so would shadow this write; `thumbnail` is the
 * only plausible such name and it is already excluded.
 */
export function keyArtWriteField(
  thumbnailBinding: string | undefined,
  thumbnailField: string | undefined
): string | null {
  for (const candidate of [thumbnailBinding, thumbnailField]) {
    if (typeof candidate === 'string' && candidate.trim() !== '') return candidate.trim();
  }
  return null;
}

/** Where the key-art write lands: a real field inside a real namespace. */
export interface KeyArtWriteTarget {
  /** The type's bound schema id — the namespace the metadata route grant-checks. */
  namespace: string;
  /** The field inside it, from {@link keyArtWriteField}. */
  field: string;
}

/**
 * The `{namespace, field}` the key-art picker writes, or `null` when there is none.
 *
 * ## Why this is namespace-QUALIFIED, and why the flat form was wrong
 *
 * `PATCH /entities/{id}/metadata` treats its top-level keys as **NAMESPACES**, not
 * fields: `apply_metadata_patch` iterates `for namespace in patch` and calls
 * `assert_write_grant(grants, namespace, …)` on each. So the story's first cut —
 * a flat `{[thumbnailField]: url}` body — did not write a field at all. It made a
 * PRESENTATION FIELD NAME into a namespace, with two consequences the review
 * caught separately:
 *
 * - the write needed `metadata_grants: write` on a namespace literally called
 *   `posterImage`, which nothing in a real grant configuration names — so the chip
 *   was enabled precisely for the callers guaranteed to 403;
 * - `SchemaBindingWriteModeResolver` answers `{write_mode: 'direct'}` for a key
 *   that is not a schema binding and `_versioning_disabled` only degrades on an
 *   explicit `versioning_enabled is False`, so the write went down
 *   `_write_namespace_version` and created a MetaVersion, a production alias and a
 *   `MetadataWritten` event for `posterImage`. The stored value being a string,
 *   `isNamespacePayload` rejected it, {@link looseMetadataFields} swept it up, and
 *   a namespace-less `field-group` rendered a now-VERSIONED key as a flat value
 *   with no version chrome — the exact state the versioning rule refuses to produce.
 *
 * Naming the type's own schema fixes both at once. The body becomes the ordinary
 * `{[namespace]: {[field]: value}}` every other field write already sends, so it
 * inherits the identical validate → editability → grants → gate path and the same
 * three-rejection handling; the grant it needs is one a tenant actually grants; and
 * the value lands INSIDE a namespace payload, so it leaves the loose partition and
 * renders with the version chrome like any other governed field.
 *
 * `null` when the type names no key-art field, and `null` when the type has no
 * source schema (an ungoverned type has no namespace to write to). Both mean the
 * chip is DISABLED WITH A REASON — never a guessed key.
 */
export function keyArtWriteTarget(
  thumbnailBinding: string | undefined,
  thumbnailField: string | undefined,
  sourceSchemaId: string | null | undefined
): KeyArtWriteTarget | null {
  const field = keyArtWriteField(thumbnailBinding, thumbnailField);
  if (field === null) return null;
  const namespace = typeof sourceSchemaId === 'string' ? sourceSchemaId.trim() : '';
  if (namespace === '') return null;
  return { namespace, field };
}
