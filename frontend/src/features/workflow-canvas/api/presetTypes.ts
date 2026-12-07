/**
 * TypeScript types for the Node Presets API.
 *
 * Matches the camelCase wire shape of the Nodes Service preset routes
 * (`/nodes/{nodeId}/presets`, `/nodes/presets` library).
 *
 * @
 */

// Core entities

/** The three authoring planes for a preset. */
export type PresetOrigin = 'system' | 'platform' | 'tenant';

/** Reserved id of the synthesized read-only "Default" preset (never persisted). */
export const DEFAULT_PRESET_ID = '__default__';

/** Latest-pointer record for a node preset. */
export interface NodePreset {
  presetId: string;
  nodeId: string;
  /** Exact pin (`2.0.0`) or SemVer range (`^2.0.0`, `>=2.3.0 <3.0.0`). */
  nodeVersionRange: string;
  /** Exact node version the preset was authored/validated against. */
  targetNodeVersion: string;
  name: string;
  description: string;
  /** A system preset's name and description by locale, from its node's locale files. */
  translations?: Record<string, { name?: string; description?: string }>;
  icon: string;
  origin: PresetOrigin;
  ownerTenantId?: string | null;
  tags: string[];
  /** True when the preset sets only a subset of fields (overlay semantics). */
  partial: boolean;
  configuration: Record<string, unknown>;
  /** Tenant mutable-preset optimistic-lock counter. */
  revision: number;
  /** system/platform only — latest immutable version. */
  latestVersion?: string | null;
  copiedFrom?: { origin: PresetOrigin; presetId: string; version?: string | null } | null;
  deprecated: boolean;
  /**
   * ISO-8601 date or datetime after which this preset is no longer supported.
   *
   * DECOUPLED from `deprecated`, not derived from it. `deprecated` answers "should
   * this still be offered?"; a sunset answers "when does it go away?", and it is
   * useful precisely while the preset is still selectable — that is the window in
   * which someone can migrate off it. So a preset can carry a sunset date and still
   * appear in every picker, and the date passing does not deprecate it: withdrawal
   * stays a deliberate act with an actor behind it.
   *
   * Shared planes only. The API refuses it on a tenant preset (400
   * `PRESET_015_SUNSET_NOT_APPLICABLE`) rather than accepting and dropping it.
   */
  sunsetAt?: string | null;
  /** Why it is going away and what to use instead. Only ever set alongside a date. */
  sunsetNote?: string;
  /**
   * True when the preset has been soft-deleted (tombstoned).
   *
   * Only ever `true` on a read-by-id: every list path hides tombstones, so a
   * deleted preset can never be picked or applied. It surfaces here so a pipeline
   * instance's provenance chip can say "Transcode HD (deleted)" instead of
   * "source no longer available" — which is the reason delete became a tombstone.
   */
  deleted?: boolean;
  deletedAt?: string | null;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

/** Immutable published version of a system/platform preset. */
export interface NodePresetVersion {
  presetId: string;
  nodeId: string;
  nodeVersionRange: string;
  targetNodeVersion: string;
  version: string;
  origin: PresetOrigin;
  partial: boolean;
  configuration: Record<string, unknown>;
  createdAt: string;
  createdBy: string;
}

// Requests

/** POST /nodes/{nodeId}/presets */
export interface CreatePresetInput {
  name: string;
  description?: string;
  icon?: string;
  nodeVersionRange?: string;
  targetNodeVersion: string;
  configuration: Record<string, unknown>;
  partial?: boolean;
  tags?: string[];
  /** `tenant` (default) or `platform` (platform admin only). */
  scope?: 'tenant' | 'platform';
}

/** PATCH /nodes/{nodeId}/presets/{presetId} */
export interface UpdatePresetInput {
  name?: string;
  description?: string;
  icon?: string;
  nodeVersionRange?: string;
  tags?: string[];
  configuration?: Record<string, unknown>;
  partial?: boolean;
  deprecated?: boolean;
  /**
   * Announce a dated sunset (`system`/`platform` only, platform admin).
   *
   * `''` CANCELS a previous announcement — a distinction `undefined` cannot make,
   * because on a PATCH `undefined` already means "leave unchanged".
   */
  sunsetAt?: string;
  /** Only valid alongside a non-empty `sunsetAt`; the API rejects a note on its own. */
  sunsetNote?: string;
  /** Optimistic-lock guard — 409 when the stored revision differs. */
  expectedRevision?: number;
}

/** POST /nodes/{nodeId}/presets/from-instance ("Save as preset"). */
export interface SaveAsPresetInput {
  name: string;
  description?: string;
  icon?: string;
  configuration: Record<string, unknown>;
  targetNodeVersion: string;
  /** Defaults to `^{targetNodeVersion}` server-side. */
  nodeVersionRange?: string;
  partial?: boolean;
  tags?: string[];
  /** Explicit save-over of an existing tenant preset (revision bump). */
  overwritePresetId?: string;
  /**
   * Optimistic-lock guard for the save-over path — 409 when the stored revision
   * differs. Send the revision the preset was loaded at: without it, two people
   * with the same preset open silently overwrite each other and the loser gets no
   * signal at all.
   */
  expectedRevision?: number;
}

/** POST /nodes/{nodeId}/presets/{presetId}/versions (platform admin). */
export interface PublishPresetVersionInput {
  version: string;
  configuration: Record<string, unknown>;
  nodeVersionRange?: string;
  targetNodeVersion?: string;
  partial?: boolean;
}

/** POST /nodes/{nodeId}/presets/{presetId}/copy */
export interface CopyPresetInput {
  name?: string;
  description?: string;
}

// Filters

/**
 * Which slice of the library to read.
 *
 * - `mine` — the caller's own tenant presets (default).
 * - `shared` — the cross-tenant `system` + `platform` catalog, readable by every
 *   tenant, so this is NOT platform-admin-only.
 * - `all` — the union.
 *
 * This only ever NARROWS the server's mandatory visibility predicate; it cannot widen
 * it. These three are the whole contract: the server collapses anything else to `mine`
 * rather than to the widest scope, so a typo shows too little rather than too much.
 */
export type PresetScope = 'mine' | 'shared' | 'all';

/** Server-side sortable fields (`sort_by`), in the API's snake_case. */
export type PresetSortField =
  'name' | 'updated_at' | 'created_at' | 'origin' | 'node_id' | 'revision';

/** Query params for preset listings. */
export interface PresetFilters {
  nodeVersion?: string;
  includeDeprecated?: boolean;
  scope?: PresetScope;
  /** Relevance search over name / tags / description / node id. */
  search?: string;
  /** Restrict to specific origins (OR-ed). Empty/omitted means all. */
  origin?: PresetOrigin[];
  /** Restrict to specific node types (OR-ed). Empty/omitted means all. */
  nodeId?: string[];
  /** Tags, AND-ed. */
  tags?: string[];
  sortBy?: PresetSortField;
  sortOrder?: 'asc' | 'desc';
  pageSize?: number;
  nextCursor?: string;
}

/**
 * Distinct filter axes across the caller's visible presets
 * (`GET /nodes/presets/facets`).
 *
 * Computed server-side over the same scope predicate as the list, so the values
 * offered are the real value space rather than whatever landed on the loaded page.
 * Degrades to empty arrays during a search outage — the controls then read as "no
 * options yet" instead of taking the page down.
 */
export interface PresetFacets {
  nodes: PresetFacetBucket[];
  origins: PresetFacetBucket[];
  tags: PresetFacetBucket[];
}

/**
 * One facet value with its occurrence count — the shape the gateway emits from an
 * OpenSearch `terms` aggregation (`{value, count}`), not a bare string. Reading a
 * bucket as a string is how the library page used to throw on the shared scope.
 */
export interface PresetFacetBucket {
  value: string;
  count: number;
}

// Instance provenance (fields on NodeConfig)

/** Preset provenance carried on a node instance (lineage only). */
export interface PresetProvenance {
  sourcePresetId: string;
  /** system/platform immutable SemVer at apply time. */
  sourcePresetVersion?: string | null;
  /** tenant preset revision counter at apply time. */
  sourcePresetRevision?: number | null;
  sourcePresetOrigin: PresetOrigin;
}

/** Build the provenance block recorded when a preset is applied. */
export function provenanceFromPreset(preset: NodePreset): PresetProvenance {
  return {
    sourcePresetId: preset.presetId,
    sourcePresetVersion:
      preset.origin === 'tenant' ? null : (preset.latestVersion ?? preset.targetNodeVersion),
    sourcePresetRevision: preset.origin === 'tenant' ? preset.revision : null,
    sourcePresetOrigin: preset.origin,
  };
}

// Sunset (dated withdrawal notice)

/**
 * How a sunset announcement should read right now.
 *
 * - `none` — no announcement.
 * - `upcoming` — announced, still in the future: the preset is fully usable and the
 *   point of saying so is that there is still time to migrate.
 * - `elapsed` — the date has passed but the preset is still here. This state is
 *   REAL and has to be renderable: nothing runs on a schedule to withdraw a preset
 *   when its date arrives (that would be a behaviour change with no actor and no
 *   audit trail), so an elapsed sunset means "past its stated support date, still
 *   selectable" and should read more urgently than an upcoming one.
 *
 * The comparison is lexicographic on ISO-8601, which is valid for that format and avoids
 * parsing a date on every row of a virtualized grid. The API validates the format on
 * write, so the only two shapes that can reach here are a bare date and a full instant —
 * both handled below.
 */
export type SunsetState = 'none' | 'upcoming' | 'elapsed';

export function sunsetState(
  preset: Pick<NodePreset, 'sunsetAt'>,
  now: Date = new Date()
): SunsetState {
  const at = preset.sunsetAt;
  if (!at) return 'none';
  const reference = now.toISOString();
  // A bare `2026-12-01` must not read as elapsed for the whole of that day, so a
  // date-only value is compared against a date-only reference. Anything longer is an
  // instant and compares directly — the UI writes absolute UTC (`…Z`) for exactly
  // this reason, so the boundary does not shift with the reader's timezone.
  if (at.length <= 10) return at < reference.slice(0, 10) ? 'elapsed' : 'upcoming';
  return at < reference ? 'elapsed' : 'upcoming';
}

/**
 * Deep-merge an overlay into a base, one level of objects at a time.
 *
 * Plain objects merge key by key; everything else replaces. Arrays REPLACE rather
 * than concatenate or merge index-wise, because in this domain an array is a
 * complete list, not a set of slots — MediaConvert's `outputs[]` is the whole output
 * ladder, so merging a 1-output overlay into a 3-output base index-wise would
 * silently keep two outputs the preset never asked for.
 *
 * `undefined` in the overlay is treated as "not set" and leaves the base value
 * alone; `null` is a real value and overwrites, so a preset can deliberately clear
 * a field.
 */
function deepMerge(
  base: Record<string, unknown>,
  overlay: Record<string, unknown>
): Record<string, unknown> {
  const merged: Record<string, unknown> = { ...base };
  for (const [key, value] of Object.entries(overlay)) {
    if (value === undefined) continue;
    const existing = merged[key];
    if (isPlainObject(value)) {
      // Always recurse, even when the base has nothing at this key: that branch
      // used to assign the overlay's object BY REFERENCE, so the caller held a live
      // handle into the preset's `configuration` — which is React Query cache data
      // shared by every component reading that preset. Editing the node's form then
      // mutated the cached preset.
      merged[key] = deepMerge(isPlainObject(existing) ? existing : {}, value);
    } else if (Array.isArray(value)) {
      merged[key] = value.map(cloneValue);
    } else {
      merged[key] = value;
    }
  }
  return merged;
}

/** Structural copy of a config value, so nothing aliases back into the source. */
function cloneValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(cloneValue);
  if (isPlainObject(value)) return deepMerge({}, value);
  return value;
}

/** A mergeable object — not null, not an array, not a Date/Map/class instance. */
function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/**
 * Apply a preset's configuration to an instance's current values.
 *
 * - `partial: false` → replaces the configuration wholesale.
 * - `partial: true` → overlays only the fields the preset sets, preserving the rest.
 *
 * The overlay is a DEEP merge. It used to be a shallow spread, which honoured the
 * AC only for flat configs: a partial preset setting one key inside a nested object
 * replaced the entire object, dropping every sibling the user had configured. Node
 * config is routinely nested — MediaConvert alone has `input` and `outputs` — so
 * "preserving the rest" has to mean the rest of each object, not just the rest of
 * the top level. No shipped preset overlays a partial nested object today, so this
 * fixes the semantics before the first one does rather than after.
 */
export function applyPresetConfiguration(
  preset: Pick<NodePreset, 'partial' | 'configuration'>,
  currentValues: Record<string, unknown>
): Record<string, unknown> {
  if (preset.partial) {
    return deepMerge(currentValues, preset.configuration);
  }
  // Wholesale replace still has to be a COPY, or the instance's form values alias
  // the cached preset for every nested key.
  return deepMerge({}, preset.configuration);
}
