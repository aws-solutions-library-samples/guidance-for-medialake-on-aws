/**
 * Wire types for the Schema Service record family.
 *
 * Three resources, and the relationships between them are what the UI exists to make
 * navigable:
 *
 * * A **Field** is a reusable, typed definition with a CAPABILITY FLOOR. It is not owned by a
 *   block; the same field appears in several.
 * * A **Block** is a namespaced group of fields on one PLANE (`asset` or `segment`). The
 *   namespace IS the identity: it is the mapping path, the grant vocabulary and the
 *   query key, which is why it cannot be renamed.
 * * A **BlockVersion** (a "major") is immutable once published. Publishing freezes the field
 *   references, writes a resolved snapshot, and fans a mapping out per tenant.
 *
 * Shapes mirror the backend serializers key-for-key (`schema/api/routes/{fields,blocks,
 * block_versions}.py`), which emit each key explicitly rather than dumping a model
 * so the response cannot grow an undeclared attribute. Keeping these in step by hand is the
 * cost of that; the contract tests on the backend are what actually police the shape.
 */

import type {
  FieldDisplayEntry,
  UnnamedKeys,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-model';

import type { FieldUnit } from '../jobs';

/** Who authored a record. `system` records are the seeded platform catalog and are shared. */
export type SchemaOrigin = 'system' | 'tenant';

/**
 * Where a block's instance data physically lives. Intrinsic and immutable.
 *
 * `segment` blocks additionally carry a granularity policy that decides which documents
 * exist at all, which is why the plane cannot be changed after creation.
 */
export type BlockPlane = 'asset' | 'segment';

export type BlockStatus = 'active' | 'deprecated' | 'archived';

/** A major's lifecycle. Only `active` is pinnable and accepts instance writes. */
export type VersionStatus = 'draft' | 'active' | 'superseded' | 'deprecated' | 'archived';

/**
 * What a block's instance data describes. `representation` blocks describe one rendition of an
 * asset (read out of the file, so read-only).
 */
export type BlockScope = 'asset' | 'representation' | 'entity' | 'collection' | 'relationship';

/**
 * Every field type the platform can map, from `domain/field_types.ALLOWED_FIELD_TYPES`.
 *
 * Ordered for a human picking one, not alphabetically: the scalars people reach for first,
 * then the structured types, then the media-specific ones.
 */
export const FIELD_TYPES = [
  'string',
  'text',
  'number',
  'integer',
  'boolean',
  'date',
  'datetime',
  'enum',
  'array',
  'object',
  'openMap',
  'reference',
  'timecode',
  'timerange',
  'boundingBox',
  'geoPoint',
] as const;

export type FieldType = (typeof FIELD_TYPES)[number];

/**
 * The ceiling on what a block may ask of a field.
 *
 * A block may only ever TIGHTEN these, never widen them — so a field created without
 * `searchable` can never be searched in any block that uses it, and fixing that means a new
 * field rather than an edit. That is why the create dialog surfaces all four rather than
 * hiding them behind an "advanced" disclosure.
 */
export interface CapabilityFloor {
  editable: boolean;
  searchable: boolean;
  filterable: boolean;
  sortable: boolean;
  matchStrategies: string[];
}

export interface SchemaField {
  fieldId: string;
  type: FieldType | string;
  origin: SchemaOrigin;
  ownerTenantId: string | null;
  displayName: string;
  description: string;
  unit: FieldUnit | null;
  /** Display names by locale (`fr` → text); `displayName` is the default and the English text. */
  displayNames?: Record<string, string>;
  /** An enum field's names for its values: stored value to locale to text. */
  valueNames?: Record<string, Record<string, string>>;
  constraints: Record<string, unknown>;
  capabilityFloor: CapabilityFloor;
  /**
   * Semantically frozen. Set once the field is referenced by a published major, because a
   * consumer has pinned the meaning it had at that moment.
   */
  immutable: boolean;
  referencedByPublishedMajors: string[];
}

export interface CreateFieldInput {
  type: string;
  displayName: string;
  description?: string;
  /** A `number` or `integer` field only; one of the closed set. */
  unit?: FieldUnit;
  displayNames?: Record<string, string>;
  constraints?: Record<string, unknown>;
  capabilityFloor?: Partial<CapabilityFloor>;
}

/** `PATCH /schemas/fields/{id}` takes presentation only; type, kind and unit are fixed. */
export interface UpdateFieldInput {
  displayName?: string;
  displayNames?: Record<string, string>;
  /** An enum field only: names for its own values; the whole map is replaced. */
  valueNames?: Record<string, Record<string, string>>;
  /** Changeable until a published version references the field; `null` clears it. */
  unit?: FieldUnit | null;
  description?: string;
}

/** Icon / colour / grouping for a block, consumed by the marker-bar and tree renderers. */
export interface BlockPresentation {
  icon?: string | null;
  color?: string | null;
  group?: string | null;
  order?: number | null;
  levels?: unknown[] | null;
  /**
   * The entity/collection type-default half, restored by the presentation
   * work. Snake_case because the block routes serialize the domain record
   * verbatim (`convert_case=False` — unlike the entity catalog's camelCase
   * `EntityTypePresentation`, which is a different wire shape for the same
   * facts). Only entity/collection-scoped blocks may carry them (a segment block may
   * hold a job); the routes refuse them elsewhere (SCHEMA-026).
   */
  plural_display_name?: string | null;
  list_columns?: string[] | null;
  /** Stored + validated; no runtime consumer yet — carried authored intent. */
  facet_order?: string[] | null;
  /**
   * One ordered list of `{name, show, job}`: list order is the order a detail card draws the
   * fields in, `show` is `card`, `more` (behind the `＋ N more fields` pill) or `hidden`, and
   * `job` is what the field is for on a screen (title, confidence chip, …) or absent.
   * Display only. Missing or `null` is an empty list. Read through `displaySettings`, which
   * also accepts the camelCase spelling.
   */
  field_display?: FieldDisplayEntry[] | null;
  /** What a card does with a key the block does not name: `more` (default) or `hidden`. */
  unnamed_keys?: UnnamedKeys | null;
}

export interface SchemaBlock {
  blockId: string;
  namespace: string;
  displayName: string;
  description: string;
  plane: BlockPlane;
  scope: BlockScope;
  origin: SchemaOrigin;
  ownerTenantId: string | null;
  status: BlockStatus;
  isOutputContract: boolean;
  latestMajor: number;
  /**
   * The major a writer resolves to: the highest ACTIVE major, else the highest
   * DEPRECATED one, else `null`. `latestMajor` alone overstates a block whose newest major
   * is a draft or archived — `latestMajor: 1` with that major archived leaves nothing
   * usable, which is exactly the state `null` names.
   */
  resolvableMajor: number | null;
  presentation: BlockPresentation;
  /** Present on a method-variant (producer lane) of a canonical block. */
  variantOf?: { blockId: string; method: string } | null;
  /** The block this one was copied from, when it replaced it. */
  supersedes?: string | null;
  /** The copy that replaced this block. A superseded block takes no new versions. */
  supersededBy?: string | null;
  nameRevision?: number;
  previousDisplayNames?: string[];
  /** Only on the create response: the applies-to list the block was made with. */
  appliesTo?: string[];
  createdAt: string;
  updatedAt: string;
}

export interface CreateBlockInput {
  namespace: string;
  plane: BlockPlane;
  /** Defaults to `asset` on the server. */
  scope?: BlockScope;
  displayName: string;
  description?: string;
  /** By scope: media types; media types and file purposes; entity type ids; none. */
  appliesTo?: string[];
  /** Segment blocks only: this block stores the same kind of thing by another method. */
  variantOf?: { blockId: string; method: string };
}

/**
 * The presentation half a PATCH accepts. camelCase on the way in (the request model aliases
 * it); the block read answers in the record's snake_case, which `BlockPresentation` mirrors.
 */
export interface BlockPresentationInput {
  icon?: string | null;
  color?: string | null;
  group?: string | null;
  order?: number | null;
  pluralDisplayName?: string | null;
  listColumns?: string[];
  facetOrder?: string[];
  /** The whole display list, shown rows first; a PATCH replaces it, it does not merge. */
  fieldDisplay?: FieldDisplayEntry[];
  unnamedKeys?: UnnamedKeys;
}

export interface UpdateBlockInput {
  displayName?: string;
  description?: string;
  presentation?: BlockPresentationInput;
}

/** One field's inclusion in a major. The NAME is per-reference, not per-field. */
export interface BlockFieldReference {
  fieldId: string;
  name: string;
  required: boolean;
  tightenings: Record<string, unknown>;
  /** Per-file blocks only: the raw tag path that fills this field. Changing it is a patch. */
  sourceTag?: string | null;
}

/** The relationship cardinalities the Entity Service enforces (`domain/relationship.py`). */
export const CARDINALITIES = ['one_to_one', 'one_to_many', 'many_to_one', 'many_to_many'] as const;
export type Cardinality = (typeof CARDINALITIES)[number];

/** A closed list of field values one endpoint admits, e.g. `{identityKind: ['human_person']}`. */
export interface EndpointConstraint {
  entityTypeId?: string | null;
  fields: Record<string, string[]>;
}

/** One legal `(source, target)` pairing and the edge values every such link carries. */
export interface EndpointPair {
  source: string;
  target: string;
  edgeValues: Record<string, string>;
}

/** The typed-edge contract on a relationship block's version (`_relationship_wire`). */
export interface RelationshipSpec {
  sourceTypes: string[];
  targetTypes: string[];
  cardinality: Cardinality | string;
  reverseLabel: string;
  allowCircular: boolean;
  hierarchy: boolean;
  endpointConstraints: Record<string, EndpointConstraint>;
  endpointPairs: EndpointPair[];
}

/**
 * How a segment lane turns source facts into retrieval units.
 *
 * Every duration is milliseconds. `targetDurationMs` is also the STRIDE, because units
 * tile. `phrasePaddingMs` appends the following unit's opening text to this unit's phrase
 * surface — forward-only, which is what makes attribution unique: a phrase straddling a
 * boundary matches the unit containing its START and not its neighbour.
 */
export interface GranularityPolicy {
  enabled: boolean;
  policyVersion: number;
  targetDurationMs: number;
  minimumDurationMs: number;
  maximumDurationMs: number;
  boundaryStrategy: string;
  boundarySnapToleranceMs: number;
  inclusionThreshold: number;
  emitPartialFinalUnit: boolean;
  phrasePaddingMs: number;
  textFields: string[];
  correlationFields: string[];
  aggregateFields: Record<string, string>;
  memberFields: string[];
}

export interface BlockVersion {
  blockId: string;
  /** `MAJOR.MINOR.PATCH`; `null` on the draft, which has no number until publish. */
  version: string | null;
  major: number;
  minor: number;
  patch: number;
  /** On the draft, the version it started from. */
  baseVersion: string | null;
  status: VersionStatus;
  /** Whether the block accepts keys it does not name. */
  open: boolean;
  fields: BlockFieldReference[];
  fieldSnapshot: SchemaField[];
  granularityPolicy: GranularityPolicy | null;
  relationship?: RelationshipSpec | null;
  /** Ordered fallback keys (entity and collection blocks). Changing it is a major. */
  keyPolicy?: string[];
  contentHash: string | null;
  publishedAt: string | null;
}

/** `PUT .../draft` and `POST .../draft` with fields: the draft's whole content. */
export interface DraftContent {
  fields: Array<{
    fieldId: string;
    name: string;
    required?: boolean;
    tightenings?: Record<string, unknown>;
    sourceTag?: string | null;
  }>;
  granularityPolicy?: GranularityPolicy | null;
  relationship?: RelationshipSpec | null;
  keyPolicy?: string[];
  open?: boolean;
}

/** Instance-metadata write gate on a block (`promotionPolicy.writeMode`). */
export const WRITE_MODES = ['direct', 'gated', 'review'] as const;
export type WriteMode = (typeof WRITE_MODES)[number];

export interface PromotionPolicy {
  writeMode: WriteMode | string;
  confidenceThreshold: number;
  requireCompliant: boolean;
  requireDistinctPromoter: boolean;
}

export const INDEX_FLAGS = ['searchable', 'filterable', 'sortable'] as const;
export type IndexFlag = (typeof INDEX_FLAGS)[number];
export type IndexFlags = Record<IndexFlag, boolean>;

/** `GET/PATCH /schemas/blocks/{id}/config`: settings outside the version. */
export interface BlockConfig {
  versioningEnabled: boolean;
  promotionPolicy: PromotionPolicy;
  aliasPolicy: string | null;
  appliesTo: string[];
  /** Per field NAME; turn-on only. */
  indexing: Record<string, IndexFlags>;
  looseBlobIndex: boolean;
}

export interface UpdateBlockConfigInput {
  versioningEnabled?: boolean;
  promotionPolicy?: Partial<PromotionPolicy>;
  aliasPolicy?: string;
  appliesTo?: string[];
  indexing?: Record<string, Partial<IndexFlags>>;
  looseBlobIndex?: boolean;
}

/** `GET /schemas/blocks/{id}/impact`: what the schema service knows depends on a block. */
export interface BlockImpact {
  blockId: string;
  namespace: string;
  liveVersions: Array<{ major: number; version: string; status: VersionStatus }>;
  extensions: Array<{ blockId: string; namespace: string }>;
  variantLanes: Array<{ blockId: string; namespace: string; method: string }>;
  nameHistory: unknown[];
}

export interface CopyBlockInput {
  namespace: string;
  displayName?: string;
}

/** `POST /schemas/blocks/{id}/copy`. `superseded` is `null` for a fork of a system block. */
export interface CopyBlockResult {
  block: SchemaBlock;
  hasDraft: boolean;
  superseded: SchemaBlock | null;
  review: { pipelinesWritingTo: string; grantsNaming: string; note: string };
}

/** `GET /schemas/blocks/{id}/index-state`: what the block maps and the budget it uses. */
export interface BlockIndexState {
  blockId: string;
  namespace: string;
  kind: 'asset' | 'segment' | 'entity' | null;
  family: 'assets' | 'entities' | null;
  /** The block's publish counter, which the index reconcile compares. */
  revision: number;
  flaggedPaths: Record<string, { fieldId: string; type: string } & IndexFlags>;
  /** Field name to when the first version that flagged it was published. */
  introducedAt: Record<string, string>;
  budget: { family: string; used: number; limit: number } | null;
}

/** Whether one path is in the tenant's index mapping, as the indexes service recorded it. */
export type PathReadinessState = 'applied' | 'pending' | 'failed';

/**
 * `GET /indexes/content-indexes/{family}/paths?namespace=`: the reconcile row's record of one
 * namespace. `paths` is keyed by the path relative to the namespace; a path the row does not
 * list was never reconciled or was already mapped, which `revision` tells apart.
 */
export interface ContentPathReadiness {
  family: 'assets' | 'entities';
  namespace: string;
  indexState: string;
  /** The block revision the last reconcile run read for the namespace, if it has run. */
  revision: number | null;
  lastRunAt: string | null;
  paths: Record<string, { state: PathReadinessState; reason?: string }>;
}

/** One flagged field's state on the block screen. */
export interface FieldIndexState {
  state: PathReadinessState;
  /** The reason the reconcile recorded, for `failed`. */
  reason?: string;
}

/** One block's entry in `GET /schemas/mappings`: the mapping the indexes service applies. */
export interface ContentMappingItem {
  namespace: string;
  blockId: string;
  kind: 'asset' | 'segment' | 'entity';
  revision: number;
  mapping: Record<string, unknown>;
  introducedAt: Record<string, string>;
  flaggedPaths: Record<
    string,
    { field_id: string; kind: string; type: string } & Partial<IndexFlags>
  >;
}

export type VersionBump = 'major' | 'minor' | 'patch';

/** One difference between a draft and its base, as the server classified it. */
export interface VersionChange {
  bump: VersionBump;
  kind: string;
  subject: string;
  detail: string;
}

/** What publishing the draft does: `POST .../draft/preview`, and the publish response. */
export interface PublishPlan {
  bump: VersionBump;
  version: string;
  baseVersion: string | null;
  changes: VersionChange[];
}

/** Server-side filters. All three lists are cursor-paged with no total count. */
export interface SchemaFilters {
  pageSize?: number;
  cursor?: string;
  status?: string;
}
