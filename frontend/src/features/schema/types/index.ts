/**
 * Wire types for the Schema Service record family.
 *
 * Five resources, and the relationships between them are what the UI exists to make
 * navigable:
 *
 * * A **Field** is a reusable, typed definition with a CAPABILITY FLOOR — the most a mount
 *   may ever be tightened to. It is not owned by a block; the same field appears in several.
 * * A **Block** is a namespaced group of fields on one PLANE (`asset` or `segment`). The
 *   namespace IS the identity: it is the mapping path, the grant vocabulary and the
 *   query key, which is why it cannot be renamed.
 * * A **BlockVersion** (a "major") is the immutable unit a consumer PINS. Publishing freezes
 *   the field references, writes a resolved snapshot, and fans a mapping out per tenant.
 * * A **Profile** is a set of **Mounts** binding block majors to paths.
 * * A **Mount** carries the per-path decisions a block cannot make for itself —
 *   cardinality, required, and capability tightenings.
 *
 * Shapes mirror the backend serializers key-for-key (`schema/api/routes/{fields,blocks,
 * block_versions,profiles}.py`), which emit each key explicitly rather than dumping a model
 * so the response cannot grow an undeclared attribute. Keeping these in step by hand is the
 * cost of that; the contract tests on the backend are what actually police the shape.
 */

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
export type VersionStatus = 'draft' | 'active' | 'deprecated' | 'archived';

/** How a profile reaches an instance. `derived` may be recomputed; `asserted` may not. */
export type ProfileAssignment = 'derived' | 'asserted';

/** `path` mounts carry an absolute path; `slot` mounts bind relatively to a parent's slot. */
export type MountKind = 'path' | 'slot';

export type MountCardinality = 'one' | 'many';

/**
 * What a block's instance data describes. `representation` blocks describe one rendition of an
 * asset (read out of the file, so read-only) and are the only ones a mount's `purposes` apply to.
 */
export type BlockScope = 'asset' | 'representation' | 'entity' | 'collection' | 'relationship';

/** First-level representation purposes, from `shared_utilities.purposes.PurposeType`. */
export const MOUNT_PURPOSES = [
  'source',
  'master',
  'proxy',
  'stem',
  'still',
  'text',
  'analysis',
] as const;

export type MountPurpose = (typeof MOUNT_PURPOSES)[number];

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
 * The ceiling on what a mount may ask of a field.
 *
 * A mount may only ever TIGHTEN these, never widen them — so a field created without
 * `searchable` can never be searched anywhere it is mounted, and fixing that means a new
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
  unit: string | null;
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
  unit?: string;
  constraints?: Record<string, unknown>;
  capabilityFloor?: Partial<CapabilityFloor>;
}

export interface UpdateFieldInput {
  displayName?: string;
  description?: string;
  unit?: string;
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
   * facts). Only entity/collection-scoped blocks may carry them; the routes
   * refuse them elsewhere (SCHEMA-026).
   */
  plural_display_name?: string | null;
  title_field?: string | null;
  subtitle_field?: string | null;
  thumbnail_field?: string | null;
  list_columns?: string[] | null;
  /** Stored + validated; no runtime consumer yet — carried authored intent. */
  facet_order?: string[] | null;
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
  /** `null` means SEALED — no extension is permitted. Absent means "use the default". */
  extensionSlot: string | null;
  latestMajor: number;
  /**
   * The major a new mount would resolve to: the highest ACTIVE major, else the highest
   * DEPRECATED one, else `null`. `latestMajor` alone overstates a block whose newest major
   * is a draft or archived — `latestMajor: 1` with that major archived leaves nothing
   * usable, which is exactly the state `null` names.
   */
  resolvableMajor: number | null;
  presentation: BlockPresentation;
  createdAt: string;
  updatedAt: string;
}

export interface CreateBlockInput {
  namespace: string;
  plane: BlockPlane;
  displayName: string;
  description?: string;
}

export interface UpdateBlockInput {
  displayName?: string;
  description?: string;
}

/** One field's inclusion in a major. The NAME is per-reference, not per-field. */
export interface BlockFieldReference {
  fieldId: string;
  name: string;
  required: boolean;
  tightenings: Record<string, unknown>;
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
  major: number;
  status: VersionStatus;
  fields: BlockFieldReference[];
  fieldSnapshot: unknown[];
  granularityPolicy: GranularityPolicy | null;
  contentHash: string | null;
  publishedAt: string | null;
}

export interface SchemaMount {
  mountId: string;
  kind: MountKind;
  blockId: string;
  major: number;
  /** Absolute for a `path` mount; DERIVED and read-only for a `slot` mount. */
  path: string | null;
  parentBlockId: string | null;
  slotName: string | null;
  cardinality: MountCardinality;
  /** Which renditions a representation block applies to; empty means every one. */
  purposes: string[];
  required: boolean;
  tightenings: Record<string, unknown>;
  revision: number;
}

export interface CreateMountInput {
  kind: MountKind;
  blockId: string;
  major: number;
  path?: string;
  parentBlockId?: string;
  slotName?: string;
  cardinality: MountCardinality;
  required: boolean;
  /** Representation blocks only: which renditions the mount applies to. Omitted means all. */
  purposes?: MountPurpose[];
}

/** A profile-selection axis (`GET /schemas/axes`), e.g. media type. */
export interface SchemaAxis {
  axisId: string;
  displayName: string;
  exclusive: boolean;
  origin: SchemaOrigin;
  ownerTenantId: string | null;
  assignment: ProfileAssignment;
}

export interface SchemaProfile {
  profileId: string;
  displayName: string;
  axisId: string | null;
  axisValue: string | null;
  assignment: ProfileAssignment;
  origin: SchemaOrigin;
  ownerTenantId: string | null;
  revision: number;
  /** Returned inline by the detail read, so a profile view needs no second request. */
  mounts: SchemaMount[];
}

export interface CreateProfileInput {
  displayName: string;
  axisId?: string;
  axisValue?: string;
  assignment?: ProfileAssignment;
}

export interface UpdateProfileInput {
  displayName?: string;
}

/** Server-side filters. All three lists are cursor-paged with no total count. */
export interface SchemaFilters {
  pageSize?: number;
  cursor?: string;
  status?: string;
}
