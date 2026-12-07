/**
 * Card System — Metadata Field Registry
 *
 * Single source of truth for the metadata fields a card can display:
 * typed accessors over AssetCardData, i18n label keys, grouping, and
 * per-asset-type applicability.
 *
 * Pure module (no React, no side effects) — safe to import from stores.
 *
 * Rules:
 * - Omit-empty: an accessor returning undefined / '' / [] means the field
 *   row is not rendered (no dangling labels).
 * - Visible fields are ORDERED arrays persisted in cardPreferencesStore;
 *   resolveVisibleFields() filters them against this registry.
 */

import type { AssetType } from '@/features/asset-detail/types/asset.types';
import type { AssetCardData } from '../types';

// Types

/** Every metadata field an asset card can display. */
export type MetadataFieldId =
  | 'filename'
  | 'fileType'
  | 'fileSize'
  | 'dimensions'
  | 'duration'
  | 'dateCreated'
  | 'dateModified'
  | 'tags'
  | 'description'
  | 'owner';

/** Metadata fields a collection card can display (ordered prefs). */
export type CollectionFieldId =
  | 'name'
  | 'description'
  | 'assetCount'
  | 'owner'
  | 'createdAt'
  | 'updatedAt'
  | 'tags';

export type FieldGroup = 'common' | 'technical';

export interface FieldDefinition {
  id: MetadataFieldId;
  /** i18n key under the `assets` namespace (e.g. 'FIELDS.FILENAME'). */
  labelKey: string;
  group: FieldGroup;
  /** Omitted = applies to all asset types. */
  applicableTo?: AssetType[];
  /**
   * Pure accessor. undefined / '' / [] ⇒ the field row is not rendered
   * (omit-empty rule).
   */
  accessor: (data: AssetCardData) => string | string[] | undefined;
}

// Registry

export const FIELD_REGISTRY: Record<MetadataFieldId, FieldDefinition> = {
  filename: {
    id: 'filename',
    labelKey: 'FIELDS.FILENAME',
    group: 'common',
    accessor: (d) => d.filename,
  },
  fileType: {
    id: 'fileType',
    labelKey: 'FIELDS.FILE_TYPE',
    group: 'common',
    accessor: (d) => d.fileType,
  },
  fileSize: {
    id: 'fileSize',
    labelKey: 'FIELDS.FILE_SIZE',
    group: 'technical',
    accessor: (d) => d.fileSize,
  },
  dimensions: {
    id: 'dimensions',
    labelKey: 'FIELDS.DIMENSIONS',
    group: 'technical',
    applicableTo: ['image', 'video', '3d'],
    accessor: (d) => d.dimensions,
  },
  duration: {
    id: 'duration',
    labelKey: 'FIELDS.DURATION',
    group: 'technical',
    applicableTo: ['video', 'audio'],
    accessor: (d) => d.duration,
  },
  dateCreated: {
    id: 'dateCreated',
    labelKey: 'FIELDS.DATE_CREATED',
    group: 'common',
    accessor: (d) => d.dateCreated,
  },
  dateModified: {
    id: 'dateModified',
    labelKey: 'FIELDS.DATE_MODIFIED',
    group: 'common',
    accessor: (d) => d.dateModified,
  },
  tags: {
    id: 'tags',
    labelKey: 'FIELDS.TAGS',
    group: 'common',
    accessor: (d) => (d.tags && d.tags.length > 0 ? d.tags : undefined),
  },
  description: {
    id: 'description',
    labelKey: 'FIELDS.DESCRIPTION',
    group: 'common',
    accessor: (d) => d.description,
  },
  owner: {
    id: 'owner',
    labelKey: 'FIELDS.OWNER',
    group: 'common',
    accessor: (d) => d.owner?.name,
  },
};

/** All field ids in canonical display order (also the v0→v1 migration order). */
export const DEFAULT_ASSET_FIELD_ORDER: MetadataFieldId[] = [
  'filename',
  'fileType',
  'fileSize',
  'dimensions',
  'duration',
  'dateCreated',
  'dateModified',
  'tags',
  'description',
  'owner',
];

/** Fields visible by default (mirrors the pre-v1 defaults). */
export const DEFAULT_VISIBLE_ASSET_FIELDS: MetadataFieldId[] = [
  'filename',
  'fileType',
  'fileSize',
  'dimensions',
  'dateCreated',
  'tags',
];

export const DEFAULT_COLLECTION_FIELD_ORDER: CollectionFieldId[] = [
  'name',
  'assetCount',
  'owner',
  'updatedAt',
];

// Resolution

/** Runtime guard for persisted / external field ids. */
export function isMetadataFieldId(value: unknown): value is MetadataFieldId {
  // hasOwnProperty — `in` would accept prototype keys like 'constructor'.
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(FIELD_REGISTRY, value);
}

/**
 * Filter an ordered visible-field preference list against the registry:
 * - unknown ids are dropped (stale persisted prefs survive registry changes)
 * - `applicableTo` is enforced for the given asset type
 *
 * Omit-empty is NOT applied here (it needs the data); the metadata renderer
 * applies it per card via each definition's accessor.
 */
export function resolveVisibleFields(
  ordered: readonly string[],
  assetType: AssetType
): FieldDefinition[] {
  const out: FieldDefinition[] = [];
  for (const id of ordered) {
    if (!isMetadataFieldId(id)) continue;
    const def = FIELD_REGISTRY[id];
    if (def.applicableTo && !def.applicableTo.includes(assetType)) continue;
    out.push(def);
  }
  return out;
}

// Collection fields

/**
 * Every collection field, in the order a card renders them.
 *
 * Distinct from {@link DEFAULT_COLLECTION_FIELD_ORDER}, which is the subset shown by
 * default. This is the full set the Fields control can offer, and the canonical order
 * a card lays them out in — so switching a field on puts it in its proper place rather
 * than wherever it was clicked.
 */
export const ALL_COLLECTION_FIELDS: CollectionFieldId[] = [
  'name',
  'description',
  'assetCount',
  'owner',
  'tags',
  'createdAt',
  'updatedAt',
];

/** i18n keys under the `collections` namespace. */
export const COLLECTION_FIELD_LABEL_KEYS: Record<CollectionFieldId, string> = {
  name: 'FIELDS.NAME',
  description: 'FIELDS.DESCRIPTION',
  assetCount: 'FIELDS.ASSET_COUNT',
  owner: 'FIELDS.OWNER',
  tags: 'FIELDS.TAGS',
  createdAt: 'FIELDS.CREATED',
  updatedAt: 'FIELDS.UPDATED',
};
