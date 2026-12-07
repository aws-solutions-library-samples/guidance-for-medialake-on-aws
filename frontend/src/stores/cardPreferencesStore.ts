/**
 * Card Preferences Store
 *
 * Generic, page-independent Zustand store for card display preferences.
 *
 * v1 (asset-card-system redesign): visible metadata fields moved from a
 * booleans record (`visibleFields`) to ORDERED arrays per card type.
 * v2 adds `hideEmptyMetadataFields`; v0/v1 migrate it to false so existing
 * users do not lose the explicit empty-field cues they already saw.
 * A total `migrate()` converts old (and corrupt) payloads safely.
 *
 * Rules:
 * - Never export the internal store directly
 * - Only export atomic selector hooks + a single actions hook
 * - Persists to localStorage under key 'card-preferences'
 */

import { create } from 'zustand';
import { persist, createJSONStorage, subscribeWithSelector } from 'zustand/middleware';
import {
  DEFAULT_ASSET_FIELD_ORDER,
  DEFAULT_VISIBLE_ASSET_FIELDS,
  DEFAULT_COLLECTION_FIELD_ORDER,
  isMetadataFieldId,
  type MetadataFieldId,
  type CollectionFieldId,
} from '@/shared/components/cards/fields/registry';

// Types

export type CardSize = 'small' | 'medium' | 'large';
export type AspectRatio = 'portrait' | 'square' | 'landscape';
export type ThumbnailScale = 'fit' | 'fill';
export type GroupBy = 'none' | 'type' | 'date' | 'size' | 'tags';
export type ViewMode = 'grid' | 'grid-compact' | 'list' | 'table';
export type SortField =
  | 'name'
  | 'type'
  | 'size'
  | 'dateCreated'
  | 'dateModified'
  | 'owner'
  | 'relevance'
  // Collections only. Deliberately absent from `ALL_SORT_FIELDS` in SortDropdown, so it
  // appears only where a surface asks for it by name — an asset has no asset count.
  | 'assetCount';
export type SortDirection = 'asc' | 'desc';

export interface EntityFieldPreferences {
  visibleFieldsByType: Record<string, string[]>;
  showEntityMetadata: boolean;
}

/** Card types with ordered field preferences. */
export type FieldPrefCardType = 'asset' | 'collection';

// State & Actions interfaces

interface CardPreferencesState {
  viewMode: ViewMode;
  cardSize: CardSize;
  aspectRatio: AspectRatio;
  thumbnailScale: ThumbnailScale;
  sortField: SortField;
  sortDirection: SortDirection;
  groupBy: GroupBy;
  showMetadata: boolean;
  /** Entity cards only: omit selected summary rows whose resolved value is empty. */
  hideEmptyMetadataFields: boolean;
  /** Ordered visible metadata fields for asset cards. */
  assetFields: MetadataFieldId[];
  /** Ordered visible metadata fields for collection cards. */
  collectionFields: CollectionFieldId[];
  entityFields: EntityFieldPreferences;
}

interface CardPreferencesActions {
  setViewMode: (mode: ViewMode) => void;
  setCardSize: (size: CardSize) => void;
  setAspectRatio: (ratio: AspectRatio) => void;
  setThumbnailScale: (scale: ThumbnailScale) => void;
  setSortField: (field: SortField) => void;
  setSortDirection: (dir: SortDirection) => void;
  toggleSortDirection: () => void;
  setGroupBy: (groupBy: GroupBy) => void;
  toggleMetadata: () => void;
  toggleHideEmptyMetadataFields: () => void;

  // Ordered-fields API (v1)
  setFieldVisible: (cardType: FieldPrefCardType, id: string, visible: boolean) => void;
  moveField: (cardType: FieldPrefCardType, id: string, toIndex: number) => void;
  setFields: (cardType: FieldPrefCardType, ids: string[]) => void;
  resetFields: (cardType: FieldPrefCardType) => void;

  toggleEntityField: (entityTypeId: string, fieldKey: string) => void;
  setEntityVisibleFields: (entityTypeId: string, fields: string[]) => void;
  resetEntityFields: (entityTypeId: string) => void;
  toggleEntityMetadata: () => void;
  resetPreferences: () => void;
}

// Defaults

const defaultEntityFields: EntityFieldPreferences = {
  visibleFieldsByType: {},
  showEntityMetadata: true,
};

const defaultState: CardPreferencesState = {
  viewMode: 'grid',
  cardSize: 'medium',
  aspectRatio: 'square',
  thumbnailScale: 'fit',
  sortField: 'name',
  sortDirection: 'asc',
  groupBy: 'type',
  showMetadata: true,
  hideEmptyMetadataFields: false,
  assetFields: [...DEFAULT_VISIBLE_ASSET_FIELDS],
  collectionFields: [...DEFAULT_COLLECTION_FIELD_ORDER],
  entityFields: { ...defaultEntityFields },
};

// Migration (v0 → v1) — TOTAL: never throws, corrupt payloads yield defaults

const VIEW_MODES: readonly ViewMode[] = ['grid', 'grid-compact', 'list', 'table'];
const CARD_SIZES: readonly CardSize[] = ['small', 'medium', 'large'];
const ASPECT_RATIOS: readonly AspectRatio[] = ['portrait', 'square', 'landscape'];
const THUMBNAIL_SCALES: readonly ThumbnailScale[] = ['fit', 'fill'];
const SORT_FIELDS: readonly SortField[] = [
  'name',
  'type',
  'size',
  'dateCreated',
  'dateModified',
  'owner',
  'relevance',
  // Must be here as well as in the union: this list validates the PERSISTED value, so
  // omitting it would silently reset a saved collection sort to the default on reload.
  'assetCount',
];
const GROUP_BYS: readonly GroupBy[] = ['none', 'type', 'date', 'size', 'tags'];

function oneOf<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value)
    ? (value as T)
    : fallback;
}

function isEntityFieldPreferences(value: unknown): value is EntityFieldPreferences {
  if (typeof value !== 'object' || value === null) return false;
  const v = value as Record<string, unknown>;
  if (typeof v.showEntityMetadata !== 'boolean') return false;
  if (typeof v.visibleFieldsByType !== 'object' || v.visibleFieldsByType === null) return false;
  return Object.values(v.visibleFieldsByType as Record<string, unknown>).every(
    (fields) => Array.isArray(fields) && fields.every((f) => typeof f === 'string')
  );
}

/** Sanitize a persisted ordered field list (v1 payloads). */
function sanitizeAssetFields(value: unknown): MetadataFieldId[] {
  if (!Array.isArray(value)) return [...DEFAULT_VISIBLE_ASSET_FIELDS];
  const seen = new Set<string>();
  const out: MetadataFieldId[] = [];
  for (const id of value) {
    if (isMetadataFieldId(id) && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

function sanitizeCollectionFields(value: unknown): CollectionFieldId[] {
  if (!Array.isArray(value)) return [...DEFAULT_COLLECTION_FIELD_ORDER];
  const allowed = new Set<string>([
    'name',
    'description',
    'assetCount',
    'owner',
    'createdAt',
    'updatedAt',
    'tags',
  ]);
  const seen = new Set<string>();
  const out: CollectionFieldId[] = [];
  for (const id of value) {
    if (typeof id === 'string' && allowed.has(id) && !seen.has(id)) {
      seen.add(id);
      out.push(id as CollectionFieldId);
    }
  }
  return out;
}

/**
 * Total migration: v0 (booleans record, implicit version 0) → v1 (ordered
 * arrays). Any unrecognized/corrupt payload degrades to defaults per key.
 * MUST never throw — a throwing migrate bricks the persisted store.
 */
export function migrateCardPreferences(persisted: unknown, version: number): CardPreferencesState {
  try {
    const p = (persisted ?? {}) as Record<string, unknown>;

    const shared = {
      viewMode: oneOf(p.viewMode, VIEW_MODES, defaultState.viewMode),
      cardSize: oneOf(p.cardSize, CARD_SIZES, defaultState.cardSize),
      aspectRatio: oneOf(p.aspectRatio, ASPECT_RATIOS, defaultState.aspectRatio),
      thumbnailScale: oneOf(p.thumbnailScale, THUMBNAIL_SCALES, defaultState.thumbnailScale),
      sortField: oneOf(p.sortField, SORT_FIELDS, defaultState.sortField),
      sortDirection: p.sortDirection === 'desc' ? ('desc' as const) : ('asc' as const),
      groupBy: oneOf(p.groupBy, GROUP_BYS, defaultState.groupBy),
      showMetadata: typeof p.showMetadata === 'boolean' ? p.showMetadata : true,
      hideEmptyMetadataFields:
        version >= 2 && typeof p.hideEmptyMetadataFields === 'boolean'
          ? p.hideEmptyMetadataFields
          : false,
      entityFields: isEntityFieldPreferences(p.entityFields)
        ? (p.entityFields as EntityFieldPreferences)
        : { ...defaultEntityFields },
    };

    if (version >= 1) {
      return {
        ...shared,
        assetFields: sanitizeAssetFields(p.assetFields),
        collectionFields: sanitizeCollectionFields(p.collectionFields),
      };
    }

    // v0 → v1: booleans record → ordered array (default order, hidden removed).
    const v0Fields =
      typeof p.visibleFields === 'object' && p.visibleFields !== null
        ? (p.visibleFields as Record<string, unknown>)
        : {};
    return {
      ...shared,
      assetFields: DEFAULT_ASSET_FIELD_ORDER.filter((id) => v0Fields[id] !== false),
      collectionFields: [...DEFAULT_COLLECTION_FIELD_ORDER],
    };
  } catch {
    return { ...defaultState };
  }
}

// Ordered-field helpers

/** Insert `id` at its DEFAULT_ASSET_FIELD_ORDER position among current fields. */
function insertAtCanonicalPosition(
  fields: MetadataFieldId[],
  id: MetadataFieldId
): MetadataFieldId[] {
  if (fields.includes(id)) return fields;
  const canonical = DEFAULT_ASSET_FIELD_ORDER.indexOf(id);
  const index = fields.findIndex((f) => DEFAULT_ASSET_FIELD_ORDER.indexOf(f) > canonical);
  const next = [...fields];
  next.splice(index === -1 ? next.length : index, 0, id);
  return next;
}

// Internal Store (never exported)

const useCardPreferencesInternal = create<
  CardPreferencesState & { actions: CardPreferencesActions }
>()(
  subscribeWithSelector(
    persist(
      (set) => ({
        ...defaultState,

        actions: {
          setViewMode: (mode) => set({ viewMode: mode }),
          setCardSize: (size) => set({ cardSize: size }),
          setAspectRatio: (ratio) => set({ aspectRatio: ratio }),
          setThumbnailScale: (scale) => set({ thumbnailScale: scale }),
          setSortField: (field) => set({ sortField: field }),
          setSortDirection: (dir) => set({ sortDirection: dir }),
          toggleSortDirection: () =>
            set((s) => ({ sortDirection: s.sortDirection === 'asc' ? 'desc' : 'asc' })),
          setGroupBy: (groupBy) => set({ groupBy }),
          toggleMetadata: () => set((s) => ({ showMetadata: !s.showMetadata })),
          toggleHideEmptyMetadataFields: () =>
            set((s) => ({ hideEmptyMetadataFields: !s.hideEmptyMetadataFields })),

          // Ordered-fields API (v1)

          setFieldVisible: (cardType, id, visible) =>
            set((s) => {
              if (cardType === 'asset') {
                if (!isMetadataFieldId(id)) return s;
                return {
                  assetFields: visible
                    ? insertAtCanonicalPosition(s.assetFields, id)
                    : s.assetFields.filter((f) => f !== id),
                };
              }
              const exists = s.collectionFields.includes(id as CollectionFieldId);
              if (visible === exists) return s;
              return {
                collectionFields: visible
                  ? [...s.collectionFields, id as CollectionFieldId]
                  : s.collectionFields.filter((f) => f !== id),
              };
            }),

          moveField: (cardType, id, toIndex) =>
            set((s) => {
              const fields: string[] =
                cardType === 'asset' ? [...s.assetFields] : [...s.collectionFields];
              const from = fields.indexOf(id);
              if (from === -1) return s;
              const clamped = Math.max(0, Math.min(toIndex, fields.length - 1));
              fields.splice(from, 1);
              fields.splice(clamped, 0, id);
              return cardType === 'asset'
                ? { assetFields: fields as MetadataFieldId[] }
                : { collectionFields: fields as CollectionFieldId[] };
            }),

          setFields: (cardType, ids) =>
            set(() =>
              cardType === 'asset'
                ? { assetFields: sanitizeAssetFields(ids) }
                : { collectionFields: sanitizeCollectionFields(ids) }
            ),

          resetFields: (cardType) =>
            set(() =>
              cardType === 'asset'
                ? { assetFields: [...DEFAULT_VISIBLE_ASSET_FIELDS] }
                : { collectionFields: [...DEFAULT_COLLECTION_FIELD_ORDER] }
            ),

          // Entity fields (unchanged from v0 — already ordered)

          toggleEntityField: (entityTypeId, fieldKey) =>
            set((s) => {
              const current = s.entityFields.visibleFieldsByType[entityTypeId] ?? [];
              const updated = current.includes(fieldKey)
                ? current.filter((k) => k !== fieldKey)
                : [...current, fieldKey];
              return {
                entityFields: {
                  ...s.entityFields,
                  visibleFieldsByType: {
                    ...s.entityFields.visibleFieldsByType,
                    [entityTypeId]: updated,
                  },
                },
              };
            }),

          setEntityVisibleFields: (entityTypeId, fields) =>
            set((s) => ({
              entityFields: {
                ...s.entityFields,
                visibleFieldsByType: {
                  ...s.entityFields.visibleFieldsByType,
                  [entityTypeId]: fields,
                },
              },
            })),

          resetEntityFields: (entityTypeId) =>
            set((s) => {
              // eslint-disable-next-line @typescript-eslint/no-unused-vars
              const { [entityTypeId]: _, ...rest } = s.entityFields.visibleFieldsByType;
              return {
                entityFields: {
                  ...s.entityFields,
                  visibleFieldsByType: rest,
                },
              };
            }),

          toggleEntityMetadata: () =>
            set((s) => ({
              entityFields: {
                ...s.entityFields,
                showEntityMetadata: !s.entityFields.showEntityMetadata,
              },
            })),

          resetPreferences: () =>
            set({
              ...defaultState,
              assetFields: [...DEFAULT_VISIBLE_ASSET_FIELDS],
              collectionFields: [...DEFAULT_COLLECTION_FIELD_ORDER],
              entityFields: { ...defaultEntityFields },
            }),
        },
      }),
      {
        name: 'card-preferences',
        version: 2,
        storage: createJSONStorage(() => localStorage),
        migrate: migrateCardPreferences,
        partialize: (state) => ({
          viewMode: state.viewMode,
          cardSize: state.cardSize,
          aspectRatio: state.aspectRatio,
          thumbnailScale: state.thumbnailScale,
          sortField: state.sortField,
          sortDirection: state.sortDirection,
          groupBy: state.groupBy,
          showMetadata: state.showMetadata,
          hideEmptyMetadataFields: state.hideEmptyMetadataFields,
          assetFields: state.assetFields,
          collectionFields: state.collectionFields,
          entityFields: state.entityFields,
        }),
      }
    )
  )
);

// PUBLIC API — Atomic Selectors (never export store directly)

export const useViewMode = () => useCardPreferencesInternal((s) => s.viewMode);
export const useCardSize = () => useCardPreferencesInternal((s) => s.cardSize);
export const useAspectRatio = () => useCardPreferencesInternal((s) => s.aspectRatio);
export const useThumbnailScale = () => useCardPreferencesInternal((s) => s.thumbnailScale);
export const useSortField = () => useCardPreferencesInternal((s) => s.sortField);
export const useSortDirection = () => useCardPreferencesInternal((s) => s.sortDirection);
export const useGroupBy = () => useCardPreferencesInternal((s) => s.groupBy);
export const useShowMetadata = () => useCardPreferencesInternal((s) => s.showMetadata);
export const useHideEmptyMetadataFields = () =>
  useCardPreferencesInternal((s) => s.hideEmptyMetadataFields);

/** Ordered visible asset-card fields (v1 API). */
export const useAssetFields = () => useCardPreferencesInternal((s) => s.assetFields);
/** Ordered visible collection-card fields (v1 API). */
export const useCollectionFields = () => useCardPreferencesInternal((s) => s.collectionFields);

export const useEntityFieldPreferences = () => useCardPreferencesInternal((s) => s.entityFields);
export const useEntityVisibleFields = (typeId: string) =>
  useCardPreferencesInternal((s) => s.entityFields.visibleFieldsByType[typeId] ?? null);
export const useShowEntityMetadata = () =>
  useCardPreferencesInternal((s) => s.entityFields.showEntityMetadata);
export const useCardPreferencesActions = () => useCardPreferencesInternal((s) => s.actions);
