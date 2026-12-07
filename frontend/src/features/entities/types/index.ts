/**
 * Entity feature view models.
 *
 * These used to be re-exported from `@/data/sampleEntities`, a 671-line fixture
 * whose sample arrays had no consumers left but whose *types* had become the
 * feature's public shape. Deleting the fixture is what moved them here.
 *
 * The important change is that entity and relationship types are no longer
 * closed unions. The fixture declared exactly five entity slugs and eight
 * relationship slugs, and the API layer force-cast whatever the backend sent
 * into them (`(raw.entityTypeId ?? 'person') as EntityType`), so a tenant type
 * authored in the Schema Builder was silently relabelled `person`. The real
 * catalog is served at runtime by `GET /entities/types` and
 * `GET /entities/relationship-types` — see `EntityTypeOption` and
 * `RelationshipTypeOption` in `../api` — and it is open: the platform seeds a
 * small set, and everything else arrives by import or by authoring.
 */

import type { Provenance } from '@/shared/provenance/types';

/**
 * An entity type's stable slug (`person`, `location`, or any tenant-authored or
 * imported type). Deliberately a bare string: the authoritative list lives in
 * the catalog endpoint, not in this file, so a type declared here could only be
 * wrong. Resolve a slug to its labels and icon with `useEntityTypes()`.
 */
export type EntityTypeId = string;

/**
 * A relationship type's stable slug (`aboutTopic`, `mentions`, ...). Open for
 * the same reason as `EntityTypeId`; resolve with `useRelationshipTypes()`.
 */
export type RelationshipTypeId = string;

/**
 * What KIND of identity an entity is.
 *
 * A closed union here, unlike `EntityTypeId`, because this one really is closed:
 * the seeded schema declares it as an `enum` with `allowedValues`, so the backend
 * rejects anything else on write. It is a field rather than an entity type per
 * kind because the lifecycle promotes an `unknownRecurringIdentity` to a
 * `humanPerson` on review, and changing an entity's *type* would move its
 * canonical id.
 *
 * - `unknown_recurring_identity` — a recurring face with no name yet. What the
 *   face pipeline mints. Always a draft.
 * - `human_person` — a real person.
 * - `fictional_character` — a character, distinct from whoever portrays them.
 * - `animated_character` — drawn or CG, with no physical portrayer.
 */
export type IdentityKind =
  'unknown_recurring_identity' | 'human_person' | 'fictional_character' | 'animated_character';

/**
 * `draft` → `active` → `merged` | `archived`.
 *
 * A `merged` identity keeps its row and carries `mergedInto`, so any id ever
 * handed out still resolves — which is why merge does not delete. `draft` and
 * `merged` are both hidden from the default list (see `defaultEntityFilters`).
 */
export type IdentityLifecycleState = 'draft' | 'active' | 'merged' | 'archived';

/**
 * How much a name is trusted. `human_confirmed` is reachable only from a human
 * decision — an unattended pipeline tops out at `machine_named`, enforced by the
 * Entity Service's transition routes rather than by this type.
 */
export type IdentityVerificationState =
  'unverified' | 'machine_named' | 'human_confirmed' | 'disputed';

export const IDENTITY_KINDS: readonly IdentityKind[] = [
  'unknown_recurring_identity',
  'human_person',
  'fictional_character',
  'animated_character',
];

export const IDENTITY_LIFECYCLE_STATES: readonly IdentityLifecycleState[] = [
  'draft',
  'active',
  'merged',
  'archived',
];

export const IDENTITY_VERIFICATION_STATES: readonly IdentityVerificationState[] = [
  'unverified',
  'machine_named',
  'human_confirmed',
  'disputed',
];

/**
 * Lifecycle states shown when the user has not asked for anything specific.
 *
 * Excludes `draft` (an unnamed machine mint) and `merged` (its content moved
 * elsewhere). In a deployment that mints identities unattended, drafts are the
 * majority of rows, so showing them by default would bury everything a person
 * curated. Both stay reachable by selecting them explicitly.
 */
export const DEFAULT_VISIBLE_LIFECYCLE_STATES: readonly IdentityLifecycleState[] = [
  'active',
  'archived',
];

export interface EntityRelationship {
  id: string;
  relationshipType: RelationshipTypeId;
  targetId: string;
  targetType: 'entity' | 'asset';
  targetName: string;
  targetEntityType?: EntityTypeId;
  targetAssetType?: 'image' | 'video' | 'audio';
  targetThumbnail?: string;
  metadata?: {
    role?: string;
    timecodeStart?: string;
    timecodeEnd?: string;
    confidence?: number;
    date?: string;
  };
}

/** The asset -> entity edge behind an entity's primary asset. See {@link Entity.primaryAssetEdge}. */
export interface PrimaryAssetEdge {
  relationshipId: string;
  relationshipType: string;
  /** Seconds into the asset, verbatim off the edge — parse with `edgeTimeToSeconds`. */
  startTime?: number | string | null;
  endTime?: number | string | null;
  /**
   * An interview's guest's first turn on that edge, verbatim (timecode or seconds). Absent
   * or null for every other edge.
   */
  guestStartTime?: number | string | null;
  /**
   * The timed parts on that edge (`[{startTime, endTime}]`, at most 16): an interview's
   * parts around its ad breaks, or a story's parts in the hour. Absent or null otherwise.
   */
  parts?: Array<{ startTime?: number | string | null; endTime?: number | string | null }> | null;
}

/**
 * How an entity record came to exist.
 *
 * `system` is what the Entity Service stores for a record a pipeline minted, and it was
 * missing from this union for a while — with real consequences, because the response model
 * types `origin` as an open string and nothing made the two agree: the header's origin chip
 * looked its label up in a map with no `system` key and rendered blank, and the list's
 * origin filter could not express the value at all.
 *
 * Named once and shared by `Entity` and `EntityFilters` so those two cannot drift again —
 * which is exactly how the blank chip survived. Consumers must still tolerate a value
 * outside this union: the service is not constrained by it.
 */
export type EntityOrigin = 'manual' | 'workflow' | 'system';

/**
 * The origins the frontend can label, as a runtime list.
 *
 * Exists because the mapper has to narrow an open string and the hand-rolled version
 * (`raw.origin === 'manual' || raw.origin === 'workflow'`) is precisely what silently
 * DROPPED `system` — a type widening alone could not have fixed it, because the runtime
 * check never consulted the type. One list, used by `narrow()` in the mapper, so the two
 * cannot disagree again.
 */
export const ENTITY_ORIGINS: readonly EntityOrigin[] = ['manual', 'workflow', 'system'];

export interface Entity {
  id: string;
  entityTypeId: EntityTypeId;
  name: string;
  aliases?: string[];
  /**
   * Read-time resolved display image (unsigned `/media/thumb/*` path or an
   * absolute URL). The server resolves it as: explicit key art (the type's
   * `thumbnailField` binding) → the primary asset's projection thumbnail →
   * absent. Absent means "render the monogram".
   */
  thumbnail?: string;
  /**
   * The primary asset's type (`video` / `audio` / `image` / …) WHEN the
   * thumbnail came from the primary asset — the card renders TYPED art from it
   * (a video primary arms the pooled inline player). Absent for explicit key
   * art (a curated image, never playable) and when there is no art at all.
   */
  thumbnailAssetType?: string;
  /**
   * The linked asset representing this entity visually. Auto-assigned on the
   * first asset link, re-pointed to the oldest remaining link on unlink, and
   * human-overridable via `useSetPrimaryAsset` (PUT /entities/{id}/primary-asset).
   */
  primaryAssetId?: string;
  /**
   * The asset -> entity EDGE behind `primaryAssetId`, when one exists — its type and
   * the in/out point the producer wrote on it (`startTime` / `endTime`, seconds; the
   * news-persona pipeline's key on `contains-interview`). The header cues the primary
   * video to `startTime` so an interview opens on the interview and not on the
   * programme's first frame. Only the detail read carries it; list items do not.
   */
  primaryAssetEdge?: PrimaryAssetEdge;
  externalIds?: Record<string, string>;
  metadata: Record<string, unknown>;
  /** `deleted` is in Trash, `purging` is being permanently deleted. */
  status: 'active' | 'inactive' | 'deprecated' | 'deleted' | 'purging';
  /** The `CORE` version this read reflects; sent back as `expectedVersion`. */
  coreVersion?: number;
  /** Trash: when it was deleted, by whom (a principal id), and when it purges. */
  deletedAt?: string;
  deletedBy?: string;
  purgeAt?: string;
  confidence?: number;
  /**
   * How the record came to exist. `system` is what a pipeline-minted record carries — the
   * Entity Service types this as an open string, so this union is the frontend's view of
   * the values it knows how to label, and `HeaderBadges` renders no chip for one it does
   * not recognise rather than a blank one.
   */
  origin?: EntityOrigin;
  /**
   * Identity model. Absent on entity types that have no
   * identity — a location carries none of these, and the UI treats absence as
   * "not an identity" rather than as a missing value to warn about.
   *
   * All four are read-only here: they are `systemDefined` on the seeded schema,
   * so the only writers are the Entity Service's promote / verify / merge routes.
   */
  identityKind?: IdentityKind;
  lifecycleState?: IdentityLifecycleState;
  verificationState?: IdentityVerificationState;
  /** Set when `lifecycleState === 'merged'` — the surviving identity's id. */
  mergedInto?: string;
  /**
   * `live` or `final` for an interview analysed from a live source, off the entity SEARCH
   * index document (`analysis_status`), which carries no `metadata`. A browse or detail read
   * carries the same value in `metadata`; read it through `readAnalysisStatus`, which
   * consults both.
   */
  analysisStatus?: 'live' | 'final';
  assetCount: number;
  relationshipCount: number;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  updatedBy: string;
  isFavorited?: boolean;
  relationships?: EntityRelationship[];
  /**
   * The ONE provenance stamp recorded when the entity was created: the run (or
   * agent, or person) that made it and every model call whose output named it,
   * each with its name as it was when written.
   */
  provenance?: Provenance | null;
}

// Entity filter state
export interface EntityFilters {
  search: string;
  entityTypes: EntityTypeId[];
  status: ('active' | 'inactive' | 'deprecated')[];
  origin: EntityOrigin[];
  /** Identity facets. Empty array = no restriction on that axis. */
  identityKinds: IdentityKind[];
  verificationStates: IdentityVerificationState[];
  /**
   * Which lifecycle states to show. Defaults to the visible set rather than to
   * empty, because "no restriction" and "the sensible default" differ here: an
   * empty selection would surface every draft.
   */
  lifecycleStates: IdentityLifecycleState[];
  dateRange?: {
    start: string | null;
    end: string | null;
  };
  minAssetCount?: number;
  maxAssetCount?: number;
  /**
   * Metadata field filters for the ONE selected entity type, `{field: values}`. Values of
   * one field OR, fields AND. Applied by the server (`GET /entities?field.<name>=`), which
   * refuses a field the type's schema does not mark filterable. Cleared whenever the type
   * selection changes, because a field belongs to one type.
   */
  fields: Record<string, string[]>;
}

// Default filter values
export const defaultEntityFilters: EntityFilters = {
  search: '',
  entityTypes: [],
  status: [],
  origin: [],
  identityKinds: [],
  verificationStates: [],
  lifecycleStates: [...DEFAULT_VISIBLE_LIFECYCLE_STATES],
  dateRange: undefined,
  minAssetCount: undefined,
  maxAssetCount: undefined,
  fields: {},
};

// View mode for entities display
export type EntityViewMode = 'grid' | 'list';

// Sort options. The server orders the list (`GET /entities?sort=`), so only keys the
// search projection holds are offered: name, the two dates, and a metadata field of the one
// selected type (`field:<name>`, when its schema marks it sortable). Link counts are read
// live and are not in the projection, so they cannot be a sort key.
export type EntityFieldSort = `field:${string}`;
export type EntitySortField = 'name' | 'createdAt' | 'updatedAt' | EntityFieldSort;
export type EntitySortDirection = 'asc' | 'desc';

export interface EntitySort {
  field: EntitySortField;
  direction: EntitySortDirection;
}

export const defaultEntitySort: EntitySort = {
  field: 'updatedAt',
  direction: 'desc',
};
