/**
 * The schema service's authoring rules, mirrored for the screens.
 *
 * Each rule here is checked by the server too, and the server stays the authority: these
 * exist so a person sees the problem while typing instead of after a round trip. Each one
 * names the backend source it mirrors, so the two can be compared when either moves.
 */

import {
  displayOrder,
  jobsFrom,
  readFieldDisplay,
  readUnnamedKeys,
  showOfFrom,
  type FieldDisplayEntry,
  type FieldShow,
  type UnnamedKeys,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';
import { UNIT_TYPES, type FieldJob } from './jobs';
import type { BlockPresentation, BlockScope, IndexFlags } from './types';

export {
  FIELD_JOBS,
  FIELD_UNITS,
  JOB_RULES,
  UNIT_TYPES,
  isFieldJob,
  jobFitsBlock,
  jobsFor,
  type FieldJob,
  type FieldUnit,
  type JobRule,
} from './jobs';

/** `shared_utilities.media_types.MEDIA_TYPE_VALUES`. */
export const MEDIA_TYPES = [
  'video',
  'audio',
  'image',
  'timed_text',
  'document',
  'project',
  'model',
  'data',
  'archive',
  'other',
] as const;

/** `shared_utilities.purposes.PURPOSE_TYPE_VALUES`: the `type` half of `type/subtype`. */
export const PURPOSE_TYPES = [
  'source',
  'master',
  'proxy',
  'stem',
  'still',
  'text',
  'analysis',
] as const;

/** Every scope a block can serve, in the order the create dialog offers them. */
export const BLOCK_SCOPES: readonly BlockScope[] = [
  'asset',
  'representation',
  'entity',
  'relationship',
  'collection',
];

/** `domain.applies_to.ENTITY_TYPE_ID_PATTERN`. */
export const ENTITY_TYPE_ID_PATTERN = /^[a-z][a-z0-9]*(-[a-z0-9]+)*$/;
/** `domain.applies_to._PURPOSE_PATTERN`. */
const PURPOSE_PATTERN = /^[a-z]+\/[a-z0-9][a-z0-9-]*$/;
/** `domain.vocabulary.ONTOLOGY_NAMESPACE_PATTERN`. */
const ONTOLOGY_NAMESPACE_PATTERN = /^(entity|relationship)\.[a-z0-9]+(-[a-z0-9]+)*$/;
/** `domain.applies_to.EXTENSION_NAMESPACE_PATTERN`. */
const EXTENSION_NAMESPACE_PATTERN =
  /^(?!(entity|relationship)\.)[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$/;
/**
 * Asset, per-file and collection namespaces are free-form on the server. The screens keep
 * the catalog's own shape (two or more dot-separated lower-case names) so a tenant's
 * namespaces read like the platform's.
 */
const STORAGE_NAMESPACE_PATTERN = /^[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)+$/;

/** At most this many `appliesTo` entries (`domain.applies_to.MAX_APPLIES_TO`). */
export const MAX_APPLIES_TO = 64;

/** Which namespace rule a block takes. */
export type NamespaceRule = 'storage' | 'ontology' | 'extension';

/**
 * Entity and relationship blocks that define a type take `{scope}.{kebab-name}`, because the
 * Entity Service derives the type id by dropping the qualifier. An entity block that applies
 * to existing types is an extension and takes a free two-part name instead.
 */
export function namespaceRule(scope: BlockScope, appliesTo: readonly string[]): NamespaceRule {
  if (scope === 'entity' && appliesTo.length > 0) return 'extension';
  if (scope === 'entity' || scope === 'relationship') return 'ontology';
  return 'storage';
}

export function isNamespaceValid(namespace: string, scope: BlockScope, rule: NamespaceRule) {
  const value = namespace.trim();
  if (!value) return false;
  if (rule === 'extension') return EXTENSION_NAMESPACE_PATTERN.test(value);
  if (rule === 'ontology') {
    return value.startsWith(`${scope}.`) && ONTOLOGY_NAMESPACE_PATTERN.test(value);
  }
  return STORAGE_NAMESPACE_PATTERN.test(value);
}

/** What `appliesTo` holds for a scope (`domain.applies_to.validate_applies_to`). */
export type AppliesToKind = 'media' | 'media-and-purpose' | 'entity-types' | 'none';

export function appliesToKind(scope: BlockScope): AppliesToKind {
  switch (scope) {
    case 'asset':
      return 'media';
    case 'representation':
      return 'media-and-purpose';
    case 'entity':
      return 'entity-types';
    default:
      return 'none';
  }
}

/** The entries of `values` the server would refuse for `scope`. */
export function invalidAppliesTo(scope: BlockScope, values: readonly string[]): string[] {
  const kind = appliesToKind(scope);
  const media = new Set<string>(MEDIA_TYPES);
  const purposes = new Set<string>(PURPOSE_TYPES);
  return values.filter((value) => {
    if (kind === 'none') return true;
    if (kind === 'media') return !media.has(value);
    if (kind === 'entity-types') return !ENTITY_TYPE_ID_PATTERN.test(value);
    return !media.has(value) && !(PURPOSE_PATTERN.test(value) && purposes.has(value.split('/')[0]));
  });
}

/** A comma- or space-separated list as typed: trimmed, empties and repeats dropped. */
export function parseList(raw: string): string[] {
  const out: string[] = [];
  for (const part of raw.split(/[\s,]+/)) {
    const value = part.trim();
    if (value && !out.includes(value)) out.push(value);
  }
  return out;
}

/** Whether a field of this catalog type can hold a unit (`number` and `integer` only). */
export function takesUnit(type: string): boolean {
  return UNIT_TYPES.includes(type);
}

/** Translated display names with the blank rows dropped. */
export function cleanDisplayNames(value: Record<string, string>): Record<string, string> {
  return Object.fromEntries(
    Object.entries(value)
      .map(([code, text]) => [code, text.trim()] as const)
      .filter(([, text]) => text !== '')
  );
}

/** The values an enum field holds, from its constraints (`enum`), in stored order. */
export function enumValuesOf(constraints: Record<string, unknown> | undefined): string[] {
  const values = constraints?.enum;
  return Array.isArray(values)
    ? values.filter((value): value is string => typeof value === 'string')
    : [];
}

/** Value names with blank texts and values with no text dropped. */
export function cleanValueNames(
  value: Record<string, Record<string, string>>
): Record<string, Record<string, string>> {
  return Object.fromEntries(
    Object.entries(value)
      .map(([name, byLocale]) => [name, cleanDisplayNames(byLocale)] as const)
      .filter(([, byLocale]) => Object.keys(byLocale).length > 0)
  );
}

/** `camelCase`: the property name a document carries for a field reference. */
export const REFERENCE_NAME_PATTERN = /^[a-z][a-zA-Z0-9]*$/;

/** Suggest a reference name from a display name, so the common case needs no typing. */
export function suggestReferenceName(displayName: string, fallback = 'field'): string {
  const words = displayName
    .trim()
    .split(/[^a-zA-Z0-9]+/)
    .filter(Boolean);
  if (words.length === 0) return fallback;
  const [first, ...rest] = words;
  const name =
    first.toLowerCase() + rest.map((w) => w[0].toUpperCase() + w.slice(1).toLowerCase()).join('');
  return /^[a-z]/.test(name) ? name : fallback;
}

/** Scopes whose versions carry a key rule (`block_versions._KEYED_SCOPES`). */
export function hasKeyRule(scope: BlockScope): boolean {
  return scope === 'entity' || scope === 'collection';
}

const TEXT_TYPES = new Set(['string', 'text', 'enum']);
const STRUCTURAL_TYPES = new Set([
  'object',
  'timecode',
  'timerange',
  'boundingBox',
  'reference',
  'openMap',
]);

/** The array item type, whichever way `constraints.items` spells it. */
export function arrayItemType(constraints: Record<string, unknown> | undefined): string | null {
  const items = constraints?.items;
  if (typeof items === 'string') return items;
  if (
    items &&
    typeof items === 'object' &&
    typeof (items as { type?: unknown }).type === 'string'
  ) {
    return (items as { type: string }).type;
  }
  return null;
}

/**
 * Which index flags a field of `type` can ever carry (`domain.indexing.flag_ceiling`). An
 * `openMap` is word-search only; structural types have no typed path; an array takes its
 * item's ceiling and is never sortable.
 */
export function flagCeiling(type: string, itemType: string | null): IndexFlags {
  if (type === 'openMap') return { searchable: true, filterable: false, sortable: false };
  const base = type === 'array' && itemType ? itemType : type;
  if (STRUCTURAL_TYPES.has(base) || base === 'array') {
    return { searchable: false, filterable: false, sortable: false };
  }
  return {
    searchable: TEXT_TYPES.has(base),
    filterable: true,
    sortable: !STRUCTURAL_TYPES.has(type) && type !== 'array',
  };
}

// Which fields a card shows, and in what order

/** A block's presentation as read: the camelCase spelling is read too. */
type PresentationRecord = BlockPresentation & {
  fieldDisplay?: unknown;
  unnamedKeys?: unknown;
};

/**
 * What a block saved: the one display list (state and job of each field) and the unnamed-keys
 * pick. Missing or `null` reads as the default (empty list, `more`).
 */
export function displaySettings(presentation: PresentationRecord | null | undefined): {
  fieldDisplay: FieldDisplayEntry[];
  unnamedKeys: UnnamedKeys;
} {
  const record = presentation ?? {};
  return {
    fieldDisplay: readFieldDisplay(record.field_display ?? record.fieldDisplay),
    unnamedKeys: readUnnamedKeys(record.unnamed_keys ?? record.unnamedKeys),
  };
}

/** The three groups the block screen draws, in the order a card draws them, and the jobs. */
export interface DisplayGroups {
  /** `Shown on cards`: `card` names, in display order. */
  shown: string[];
  /** `Under more`: `more` names, in display order. */
  more: string[];
  /** `Hidden`: `hidden` names, in list order. Not drawn on a card at all. */
  hidden: string[];
  /** The job each field holds, by name. A job is held by one field. */
  jobs: Readonly<Record<string, FieldJob>>;
}

/**
 * Split a version's field names into the three groups, by the block's saved list. The same
 * order and states a card uses (`displayOrder`, `showOfFrom`), so the screen and the card
 * list the same fields in the same order and the same split.
 */
export function displayGroups(
  versionNames: readonly string[],
  fieldDisplay: readonly FieldDisplayEntry[]
): DisplayGroups {
  const showOf = showOfFrom(fieldDisplay);
  const ordered = displayOrder(versionNames, fieldDisplay);
  const jobs: Record<string, FieldJob> = {};
  for (const [job, name] of jobsFrom(fieldDisplay)) jobs[name] = job;
  return {
    shown: ordered.filter((name) => showOf(name) === 'card'),
    more: ordered.filter((name) => showOf(name) === 'more'),
    hidden: ordered.filter((name) => showOf(name) === 'hidden'),
    jobs,
  };
}

/** What a PATCH sends: the whole list, shown rows then under-more rows then hidden rows. */
export interface DisplayPatch {
  fieldDisplay: FieldDisplayEntry[];
}

/** The whole list for three groups: the shown rows, then the rows under more, then hidden. */
export function patchFromGroups(groups: DisplayGroups): DisplayPatch {
  const entry = (name: string, show: FieldShow): FieldDisplayEntry => {
    const job = groups.jobs[name];
    return job ? { name, show, job } : { name, show };
  };
  return {
    fieldDisplay: [
      ...groups.shown.map((name) => entry(name, 'card')),
      ...groups.more.map((name) => entry(name, 'more')),
      ...groups.hidden.map((name) => entry(name, 'hidden')),
    ],
  };
}

/** The group a state draws in. */
const GROUP_OF: Record<FieldShow, 'shown' | 'more' | 'hidden'> = {
  card: 'shown',
  more: 'more',
  hidden: 'hidden',
};

/** Which state a name is in now: `card` when it is in no group. */
export function showOfGroups(groups: DisplayGroups, name: string): FieldShow {
  if (groups.more.includes(name)) return 'more';
  if (groups.hidden.includes(name)) return 'hidden';
  return 'card';
}

/** Change one field's pick. The row moves to the end of its new group. */
export function setFieldShow(groups: DisplayGroups, name: string, show: FieldShow): DisplayPatch {
  const without = {
    shown: groups.shown.filter((candidate) => candidate !== name),
    more: groups.more.filter((candidate) => candidate !== name),
    hidden: groups.hidden.filter((candidate) => candidate !== name),
  };
  const target = GROUP_OF[show];
  return patchFromGroups({ ...groups, ...without, [target]: [...without[target], name] });
}

/**
 * Give a field a job, or clear it with `null`. A job is held by one field, so picking one
 * another row holds moves it: the other row's job clears in the same list.
 */
export function setFieldJob(
  groups: DisplayGroups,
  name: string,
  job: FieldJob | null
): DisplayPatch {
  const jobs: Record<string, FieldJob> = {};
  for (const [holder, held] of Object.entries(groups.jobs)) {
    if (holder !== name && held !== job) jobs[holder] = held;
  }
  if (job) jobs[name] = job;
  return patchFromGroups({ ...groups, jobs });
}

/** Move the row at `from` to `to` inside one of the two reorderable groups. */
export function moveField(
  groups: DisplayGroups,
  group: 'shown' | 'more',
  from: number,
  to: number
): DisplayPatch {
  const list = [...groups[group]];
  const [moved] = list.splice(from, 1);
  if (moved === undefined) return patchFromGroups(groups);
  list.splice(to, 0, moved);
  return patchFromGroups({ ...groups, [group]: list });
}

// The draft editor's identity

/**
 * The key the draft editor is mounted under. It changes when the editor must start over: the
 * draft's content changed on the server (a save, a drop, someone else's save), or a publish
 * moved the live version.
 *
 * It follows the draft's content, never the time the draft was last read. A display-settings
 * save re-reads the block's queries, the draft among them; a key made from the read time
 * would remount the editor on every such save, which throws away unsaved draft edits and
 * drops keyboard focus from the row that was just moved.
 */
export function draftEditorKey(
  draft: object | null,
  liveVersion: string | null | undefined
): string {
  return `${draft ? 'draft' : 'live'}:${liveVersion ?? ''}:${draft ? JSON.stringify(draft) : ''}`;
}
