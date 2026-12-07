/**
 * Activity rows → readable sentences and groups.
 *
 * Pure: no React, no i18n instance. {@link sentenceFor} returns the literal key and
 * its values; the panel translates. Every key is spelled out (never built from the
 * kind), so the i18n key-sync hook and grep both see it.
 *
 * Grouping: consecutive rows from one pipeline run (or one batch) collapse into one
 * group with a count and a net summary by category. A person's changes are never
 * collapsed, so a human edit can never hide inside an automated run.
 */

import type { ActivityFilters, ActivityItem, ActivityRelated } from '../api/lifecycle';
import type { Entity } from '../types';

export type ActorKind = 'you' | 'person' | 'pipeline' | 'agent' | 'system';

export interface ActorLabel {
  kind: ActorKind;
  /** Display name when known (a person's name, the pipeline or agent as named at write). */
  name?: string;
  /** Step id inside a pipeline run, when the row records one. */
  step?: string;
}

/** Who did it, from the row alone; a person's name comes from {@link resolvePerson}. */
export function actorOf(
  item: ActivityItem,
  currentUserId: string | undefined,
  resolvePerson: (id: string) => string | undefined
): ActorLabel {
  const writer = item.provenance?.writerRun;
  if (writer || item.actor.type === 'pipeline') {
    return {
      kind: 'pipeline',
      name: writer?.pipeline?.nameAtWrite || writer?.pipeline?.id || undefined,
      step: writer?.node?.nameAtWrite || writer?.node?.id || undefined,
    };
  }
  const agent = item.provenance?.agentRun?.agent;
  if (agent || item.actor.type === 'agent') {
    return { kind: 'agent', name: agent?.nameAtWrite || agent?.id || undefined };
  }
  if (item.actor.type === 'user' || item.actor.type === 'api_key') {
    if (currentUserId && item.actor.id === currentUserId) return { kind: 'you' };
    return { kind: 'person', name: resolvePerson(item.actor.id) };
  }
  return { kind: 'system', name: item.actor.id };
}

export function isAutomated(item: ActivityItem): boolean {
  return (
    Boolean(item.provenance?.writerRun || item.provenance?.agentRun) ||
    !['user', 'api_key'].includes(String(item.actor.type))
  );
}

/** One rendered related object: a name, or a placeholder the caller may not open. */
export interface RelatedLabel {
  kind: 'entity' | 'asset' | 'other';
  name?: string;
  id?: string;
  placeholder: boolean;
}

export function relatedLabels(related: ActivityRelated[] | undefined): RelatedLabel[] {
  return (related ?? []).map((r) => ({
    kind: r.kind === 'entity' || r.kind === 'asset' ? r.kind : 'other',
    name: r.name,
    id: r.id,
    placeholder: Boolean(r.placeholder) || (!r.name && !r.id),
  }));
}

export interface Sentence {
  key: string;
  values: Record<string, string | number>;
}

/** Literal key per kind. Unknown kinds fall back to a generic sentence naming the kind. */
export const KIND_KEY: Record<string, string> = {
  'entity.created': 'ACTIVITY.KIND_ENTITY_CREATED',
  'entity.updated': 'ACTIVITY.KIND_ENTITY_UPDATED',
  'entity.primary_asset_changed': 'ACTIVITY.KIND_PRIMARY_ASSET_CHANGED',
  'entity.trashed': 'ACTIVITY.KIND_ENTITY_TRASHED',
  'entity.restored': 'ACTIVITY.KIND_ENTITY_RESTORED',
  'entity.merged': 'ACTIVITY.KIND_ENTITY_MERGED',
  'entity.absorbed': 'ACTIVITY.KIND_ENTITY_ABSORBED',
  'metadata.written': 'ACTIVITY.KIND_METADATA_WRITTEN',
  'metadata.promoted': 'ACTIVITY.KIND_METADATA_PROMOTED',
  'metadata.rolled_back': 'ACTIVITY.KIND_METADATA_ROLLED_BACK',
  'relationship.added': 'ACTIVITY.KIND_RELATIONSHIP_ADDED',
  'relationship.removed': 'ACTIVITY.KIND_RELATIONSHIP_REMOVED',
  'evidence.attached': 'ACTIVITY.KIND_EVIDENCE_ATTACHED',
  'evidence.removed': 'ACTIVITY.KIND_EVIDENCE_REMOVED',
  'face.attached': 'ACTIVITY.KIND_FACE_ATTACHED',
  'face.removed': 'ACTIVITY.KIND_FACE_REMOVED',
  'match_exclusion.added': 'ACTIVITY.KIND_MATCH_EXCLUSION_ADDED',
  'match_exclusion.removed': 'ACTIVITY.KIND_MATCH_EXCLUSION_REMOVED',
  'art.set': 'ACTIVITY.KIND_ART_SET',
  'art.removed': 'ACTIVITY.KIND_ART_REMOVED',
};
export const UNKNOWN_KIND_KEY = 'ACTIVITY.KIND_UNKNOWN';
/**
 * A write to a namespace with versioning off carries no version, and a revision that
 * re-sent unchanged values carries no changed fields. Their kind's sentence names a
 * value the row does not have, so these rows get a sentence without it.
 */
const METADATA_WRITTEN_UNVERSIONED_KEY = 'ACTIVITY.KIND_METADATA_WRITTEN_UNVERSIONED';
const ENTITY_UPDATED_NO_FIELDS_KEY = 'ACTIVITY.KIND_ENTITY_UPDATED_NO_FIELDS';

/**
 * The sentence for one row, minus the actor (the panel renders the actor first, as a
 * separate element, so it can be a link or a placeholder).
 *
 * `related` is passed already rendered (a name, "a restricted entity", …), so this
 * stays free of translation.
 */
export function sentenceFor(item: ActivityItem, related: string): Sentence {
  const details = item.details ?? {};
  const values: Record<string, string | number> = { related };
  if (item.changedFields?.length) values.fields = item.changedFields.join(', ');
  if (item.fromVersion != null) values.from = item.fromVersion;
  if (item.toVersion != null) values.to = item.toVersion;
  if (item.namespace) values.namespace = item.namespace;
  const version = item.toVersion ?? (details.version as number | null | undefined);
  if (version != null) values.version = version;
  const relType = details.relationshipType ?? item.related?.[0]?.role;
  if (relType) values.relationshipType = String(relType);
  if (details.modality) values.modality = String(details.modality);
  if (details.reviewId) values.review = String(details.reviewId);
  if (details.slot) values.slot = String(details.slot);
  values.kind = item.kind;
  let key = KIND_KEY[item.kind] ?? UNKNOWN_KIND_KEY;
  if (item.kind === 'metadata.written' && values.version === undefined) {
    key = METADATA_WRITTEN_UNVERSIONED_KEY;
  } else if (item.kind === 'entity.updated' && values.fields === undefined) {
    key = ENTITY_UPDATED_NO_FIELDS_KEY;
  }
  return { key, values };
}

/** Coarse category for a group's net summary. */
export type ChangeCategory = 'links' | 'metadata' | 'faces' | 'evidence' | 'core' | 'other';

export function categoryOf(kind: string): ChangeCategory {
  if (kind.startsWith('relationship.')) return 'links';
  if (kind.startsWith('metadata.')) return 'metadata';
  if (kind.startsWith('face.')) return 'faces';
  if (kind.startsWith('evidence.')) return 'evidence';
  if (kind.startsWith('entity.')) return 'core';
  return 'other';
}

export type ActivityEntry =
  | { type: 'row'; item: ActivityItem }
  | {
      type: 'group';
      /** Stable within a page sequence: the run or batch id plus the first row's id. */
      id: string;
      runId?: string;
      batchId?: string;
      items: ActivityItem[];
      counts: Partial<Record<ChangeCategory, number>>;
      /** The group's first row is a continuation of a group on the previous page. */
      continued: boolean;
    };

function groupKeyOf(item: ActivityItem): string | null {
  if (!isAutomated(item)) return null;
  if (item.runId) return `run:${item.runId}`;
  if (item.batchId) return `batch:${item.batchId}`;
  return null;
}

/**
 * Collapse consecutive automated rows sharing a run (or batch) into groups.
 *
 * `pageStarts` holds the indexes where a new page began, so a group that crosses a
 * page boundary is split there and the second part is marked `continued`
 * ("a group that continues onto the next page repeats its header").
 */
export function groupActivity(items: ActivityItem[], pageStarts: number[] = []): ActivityEntry[] {
  const starts = new Set(pageStarts);
  const entries: ActivityEntry[] = [];
  let i = 0;
  while (i < items.length) {
    const key = groupKeyOf(items[i]);
    if (key === null) {
      entries.push({ type: 'row', item: items[i] });
      i += 1;
      continue;
    }
    let j = i + 1;
    while (j < items.length && !starts.has(j) && groupKeyOf(items[j]) === key) j += 1;
    const slice = items.slice(i, j);
    const previous = i > 0 ? groupKeyOf(items[i - 1]) : null;
    if (slice.length === 1 && previous !== key) {
      entries.push({ type: 'row', item: items[i] });
    } else {
      const counts: Partial<Record<ChangeCategory, number>> = {};
      for (const row of slice) {
        const category = categoryOf(row.kind);
        counts[category] = (counts[category] ?? 0) + 1;
      }
      entries.push({
        type: 'group',
        id: `${key}:${slice[0].activityId}`,
        runId: slice[0].runId,
        batchId: slice[0].batchId,
        items: slice,
        counts,
        continued: starts.has(i) && previous === key,
      });
    }
    i = j;
  }
  return entries;
}

/** Drop rows a later page repeats (the caller's optimistic row, then the indexed one). */
export function dedupeById(items: ActivityItem[]): ActivityItem[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.activityId)) return false;
    seen.add(item.activityId);
    return true;
  });
}

/** The newest metadata write per namespace, from newest-first rows (Origin's authorship list). */
export function latestAuthorshipByNamespace(rows: readonly ActivityItem[]): ActivityItem[] {
  const seen = new Set<string>();
  const out: ActivityItem[] = [];
  for (const row of rows) {
    if (!row.namespace || seen.has(row.namespace)) continue;
    seen.add(row.namespace);
    out.push(row);
  }
  return out.sort((a, b) => (a.namespace ?? '').localeCompare(b.namespace ?? ''));
}

/** Whether a row can expand to a before/after diff, and which source it reads. */
export function diffSourceOf(item: ActivityItem): 'core' | 'metadata' | null {
  if (item.pending) return null;
  if (
    item.kind === 'entity.updated' &&
    item.fromVersion !== undefined &&
    item.toVersion !== undefined &&
    item.fromVersion !== item.toVersion
  ) {
    return 'core';
  }
  if (
    item.kind === 'metadata.written' &&
    item.namespace &&
    item.fromVersion !== undefined &&
    item.toVersion !== undefined &&
    item.fromVersion !== item.toVersion
  ) {
    return 'metadata';
  }
  return null;
}

/** A diff value as short text. Objects are shown as JSON; nothing is silently dropped. */
/** Resolves a metadata namespace (a type schema id) to the name a person knows it by. */
export type NamespaceLabeler = (namespace: string) => string;

/**
 * The fallback label for a namespace with no catalog name: `sch-system-entity-location`
 * → `Location`, `editorial.interviews` → `Interviews`. A raw id is never the label.
 */
export function humanizeNamespace(namespace: string): string {
  const trimmed = namespace.trim();
  if (!trimmed) return '';
  const leaf =
    trimmed
      .replace(/^sch-system-(entity|relationship|asset|segment|repr)-/, '')
      .replace(/^blk-[0-9a-f-]{8,}$/i, '')
      .split('.')
      .pop() ?? trimmed;
  const words = leaf
    .replace(/[-_]+/g, ' ')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : '';
}

/** Core attributes an `entity.updated` row can name, as i18n keys (`ACTIVITY.FIELD_*`). */
export const CORE_FIELD_KEYS: Record<string, string> = {
  name: 'ACTIVITY.FIELD_NAME',
  aliases: 'ACTIVITY.FIELD_ALIASES',
  external_ids: 'ACTIVITY.FIELD_EXTERNAL_IDS',
  externalIds: 'ACTIVITY.FIELD_EXTERNAL_IDS',
  schemas: 'ACTIVITY.FIELD_SCHEMAS',
  primary_asset_id: 'ACTIVITY.FIELD_PRIMARY_ASSET',
  primaryAssetId: 'ACTIVITY.FIELD_PRIMARY_ASSET',
  identity_kind: 'ACTIVITY.FIELD_IDENTITY_KIND',
  identityKind: 'ACTIVITY.FIELD_IDENTITY_KIND',
  lifecycle_state: 'ACTIVITY.FIELD_LIFECYCLE',
  lifecycleState: 'ACTIVITY.FIELD_LIFECYCLE',
  verification_state: 'ACTIVITY.FIELD_VERIFICATION',
  verificationState: 'ACTIVITY.FIELD_VERIFICATION',
  description: 'ACTIVITY.FIELD_DESCRIPTION',
  status: 'ACTIVITY.FIELD_STATUS',
};

/** A schema binding as stored on the entity: `{schemaId, major}`. */
interface SchemaBinding {
  schemaId?: unknown;
  schema_id?: unknown;
  major?: unknown;
}

function isBindingList(value: unknown): value is SchemaBinding[] {
  return (
    Array.isArray(value) &&
    value.every((v) => v && typeof v === 'object' && ('schemaId' in v || 'schema_id' in v))
  );
}

/**
 * A diff value as text a person can read. Schema bindings become their names
 * (`Location (version 1)`); other objects stay JSON, since their shape is the content.
 */
export function formatDiffValue(
  value: unknown,
  labelNamespace: NamespaceLabeler = humanizeNamespace
): string {
  if (value === undefined) return '';
  if (typeof value === 'string') return value;
  if (isBindingList(value)) {
    return value
      .map((b) => {
        const id = String(b.schemaId ?? b.schema_id ?? '');
        const major = b.major === undefined ? '' : ` (v${String(b.major)})`;
        return `${labelNamespace(id) || id}${major}`;
      })
      .join(', ');
  }
  if (Array.isArray(value) && value.every((v) => typeof v !== 'object' || v === null)) {
    return value.join(', ');
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/** How long a row the page inserted itself may wait for the projection before it is dropped. */
export const PENDING_ROW_TTL_MS = 5 * 60 * 1000;
/** Clock slack when matching a pending row to the indexed row the server wrote for it. */
const PENDING_MATCH_SLACK_MS = 30 * 1000;

/** Whether a pending row would appear under these filters (it has no run or batch). */
export function pendingMatchesFilters(item: ActivityItem, filters: ActivityFilters): boolean {
  if (filters.runId || filters.batchId) return false;
  if (filters.kind?.length && !filters.kind.includes(item.kind)) return false;
  if (filters.actorType && item.actor.type !== filters.actorType) return false;
  if (filters.from && item.occurredAt < filters.from) return false;
  if (filters.to && item.occurredAt > filters.to) return false;
  return true;
}

/**
 * The feed with the caller's own not-yet-indexed rows on top.
 *
 * A pending row is dropped as soon as the indexed feed has it: by `activityId` when the
 * write returned the authoritative id, otherwise by a row of the same kind, namespace and
 * actor written no earlier than the pending row. Expired pending rows are dropped too, so a
 * write the projection never reports cannot linger as "syncing" forever.
 */
export function mergePendingRows(
  indexed: ActivityItem[],
  pending: ActivityItem[],
  filters: ActivityFilters,
  now: number = Date.now()
): ActivityItem[] {
  const ids = new Set(indexed.map((row) => row.activityId));
  const keep = pending.filter((row) => {
    if (ids.has(row.activityId)) return false;
    const at = new Date(row.occurredAt).getTime();
    if (Number.isNaN(at) || now - at > PENDING_ROW_TTL_MS) return false;
    if (!pendingMatchesFilters(row, filters)) return false;
    return !indexed.some(
      (real) =>
        row.activityId.startsWith('pending:') &&
        real.kind === row.kind &&
        (real.namespace ?? '') === (row.namespace ?? '') &&
        real.actor.id === row.actor.id &&
        new Date(real.occurredAt).getTime() >= at - PENDING_MATCH_SLACK_MS
    );
  });
  if (keep.length === 0) return indexed;
  const ordered = [...keep].sort((a, b) => (a.occurredAt < b.occurredAt ? 1 : -1));
  return [...ordered, ...indexed];
}

/**
 * Whether *iso* is less than {@link PURGE_SOON_DAYS} days away. Compared in milliseconds,
 * so 2.1 days is "soon" while {@link daysUntil} (rounded up for display) reads 3.
 */
export function isPurgeSoon(iso: string | undefined, now: Date = new Date()): boolean {
  if (!iso) return false;
  const when = new Date(iso).getTime();
  return !Number.isNaN(when) && when - now.getTime() < PURGE_SOON_DAYS * 86_400_000;
}

/** Trash rows soonest-to-purge first; rows with no date last. Stable for equal dates. */
export function sortByPurge(items: readonly Entity[]): Entity[] {
  const at = (e: Entity) => (e.purgeAt ? new Date(e.purgeAt).getTime() : Number.POSITIVE_INFINITY);
  return items
    .map((entity, index) => ({ entity, index }))
    .sort((a, b) => at(a.entity) - at(b.entity) || a.index - b.index)
    .map(({ entity }) => entity);
}

/** Whole days until *iso*, never negative (Trash "purges in N days"). */
export function daysUntil(iso: string | undefined, now: Date = new Date()): number | null {
  if (!iso) return null;
  const when = new Date(iso).getTime();
  if (Number.isNaN(when)) return null;
  return Math.max(0, Math.ceil((when - now.getTime()) / 86_400_000));
}

/** Days under which the Trash purge cue turns into a warning. */
export const PURGE_SOON_DAYS = 3;

/**
 * Trash rows matching the list's type filter and, when `search` is given, a name/alias
 * substring. The Trash view leaves `search` empty: its name search is the server's.
 */
export function filterTrash(
  items: readonly Entity[],
  entityTypes: readonly string[],
  search: string
): Entity[] {
  const needle = search.trim().toLowerCase();
  return items.filter(
    (entity) =>
      (entityTypes.length === 0 || entityTypes.includes(entity.entityTypeId)) &&
      (!needle ||
        entity.name.toLowerCase().includes(needle) ||
        (entity.aliases ?? []).some((alias) => alias.toLowerCase().includes(needle)))
  );
}

/**
 * Whether the page may offer edits on this entity.
 *
 * An entity in Trash, being purged, or merged into another opens read-only: the server
 * refuses every write to it, so no pencil or link button is drawn. `undefined` (still
 * loading) is writable so a live page does not flash its affordances away.
 */
export function isEntityWritable(
  entity: Pick<Entity, 'status' | 'lifecycleState'> | undefined
): boolean {
  if (!entity) return true;
  return (
    entity.status !== 'deleted' && entity.status !== 'purging' && entity.lifecycleState !== 'merged'
  );
}
