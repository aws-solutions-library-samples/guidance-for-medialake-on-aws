/**
 * Face index types — the wire shape of
 * `GET /entities/platform/tenants/{tenantId}/face-indexes`.
 *
 * A face index is a Rekognition collection the Entity Service owns on a tenant's
 * behalf. Every tenant has exactly one DEFAULT index and may have up to
 * `maxCustomIndexes` custom ones. Identities are enrolled into exactly one index
 * (their "home"), recorded on first attachment; an association here is the DEFAULT
 * DESTINATION for future enrollment of an entity type, never a migration.
 */

export type FaceIndexStatus = 'provisioning' | 'active' | 'erasing';

export interface FaceIndex {
  collectionId: string;
  indexSlug: string;
  displayName: string;
  isDefault: boolean;
  searchable: boolean;
  /** Entity types whose NEW identities enroll here. Derived from routing rows. */
  associatedEntityTypes: string[];
  status: FaceIndexStatus | string;
  faceModelVersion: string;
  faceCount: number;
  /** Identities homed here; a display figure capped by the server. */
  identityCount: number;
  identityCountCapped: boolean;
  createdAt: string;
  createdBy: Record<string, string>;
}

export interface FaceIndexList {
  tenantId: string;
  items: FaceIndex[];
  /** `faces.enrollment_enabled` for the deployment — gates CREATE only. */
  enrollmentEnabled: boolean;
  maxCustomIndexes: number;
  customIndexCount: number;
}

export interface CreateFaceIndexInput {
  indexSlug: string;
  displayName: string;
  associatedEntityTypes?: string[];
  searchable?: boolean;
}

export interface UpdateFaceIndexInput {
  displayName?: string;
  associatedEntityTypes?: string[];
  searchable?: boolean;
}

export type FaceIndexErasureStatus = 'requested' | 'running' | 'completed' | string;

export interface FaceIndexErasure {
  erasureJobId: string;
  collectionId: string;
  status: FaceIndexErasureStatus;
  stepCounts: Record<string, number>;
  startedAt: string;
  updatedAt: string;
  completedAt: string;
}

/**
 * Mirror of the backend slug sanitizer (`domain.face_collection.sanitize_index_slug`):
 * lowercase, `[a-z0-9_.-]`, leading/trailing `-`/`.` stripped, ≤ 32, never `default`.
 * The backend is authoritative; this exists so the form can show the slug that will
 * actually be stored and refuse the obvious mistakes inline.
 */
export const MAX_INDEX_SLUG_LENGTH = 32;
export const RESERVED_INDEX_SLUG = 'default';

export function sanitizeIndexSlug(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_.-]/g, '')
    .replace(/^[-.]+|[-.]+$/g, '')
    .slice(0, MAX_INDEX_SLUG_LENGTH)
    .replace(/^[-.]+|[-.]+$/g, '');
}

/**
 * Entity types that carry `identityKind` and therefore cannot be routed to a custom
 * index. Mirrors `routes.platform_face_indexes.KIND_BEARING_ENTITY_TYPES`; the backend
 * refuses these with 422 regardless.
 */
export const KIND_BEARING_ENTITY_TYPES: ReadonlySet<string> = new Set(['person']);
