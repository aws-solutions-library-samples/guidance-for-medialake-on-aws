/**
 * Browser-local asset bin persistence, scoped to authenticated user + tenant.
 *
 * The bin holds ITEMS — platform references (whole assets and asset
 * segments) with a display cache — keyed by their canonical `refKey`. The storage key is
 * new; a bin written by the asset-only store is discarded on first load (greenfield).
 */

import { create } from 'zustand';
import { persist, subscribeWithSelector } from 'zustand/middleware';
import { RefSchema, ProvenanceSchema, refKey } from '@/shared/types/ref';
import type {
  AssetBinState,
  AssetBinActions,
  AssetBinProfileState,
  BinItem,
  BinItemDisplay,
  BinItemInput,
  FavoriteCollection,
} from '../types';

const STORAGE_KEY = 'medialake-bin-items';
const PROFILE_KEY_PREFIX = 'v2:';
const EMPTY_PROFILE: AssetBinProfileState = {
  items: [],
  favoriteCollections: [],
};
const ASSET_TYPES = new Set<BinItemDisplay['type']>([
  'image',
  'video',
  'audio',
  'document',
  'other',
]);

type AssetBinStore = AssetBinState & { actions: AssetBinActions };

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isOptionalString = (value: unknown): value is string | undefined =>
  value === undefined || typeof value === 'string';

function isDisplay(value: unknown): value is BinItemDisplay {
  return (
    isRecord(value) &&
    typeof value.name === 'string' &&
    typeof value.type === 'string' &&
    ASSET_TYPES.has(value.type as BinItemDisplay['type']) &&
    isOptionalString(value.thumbnail) &&
    isOptionalString(value.size) &&
    isOptionalString(value.lane) &&
    isOptionalString(value.entityType)
  );
}

/**
 * A persisted item is trusted only when its ref parses and its stored key is the key the
 * ref derives — a hand-edited or stale entry never reaches the launch flow.
 */
function isBinItem(value: unknown): value is BinItem {
  if (!isRecord(value)) return false;
  const ref = RefSchema.safeParse(value.ref);
  if (!ref.success) return false;
  if (typeof value.refKey !== 'string' || value.refKey !== refKey(ref.data)) return false;
  if (value.provenance !== undefined) {
    if (!Array.isArray(value.provenance)) return false;
    if (!value.provenance.every((p) => ProvenanceSchema.safeParse(p).success)) return false;
  }
  return (
    typeof value.addedAt === 'number' && Number.isFinite(value.addedAt) && isDisplay(value.display)
  );
}

function isFavoriteCollection(value: unknown): value is FavoriteCollection {
  return (
    isRecord(value) &&
    typeof value.id === 'string' &&
    value.id.length > 0 &&
    typeof value.name === 'string' &&
    isOptionalString(value.color)
  );
}

function isProfile(value: unknown): value is AssetBinProfileState {
  return (
    isRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isBinItem) &&
    Array.isArray(value.favoriteCollections) &&
    value.favoriteCollections.every(isFavoriteCollection)
    // A `recentRunGroups` field saved before the run list moved to the server is
    // ignored, not refused: the profile still loads, and its next save drops the field.
  );
}

function isScopedProfileKey(value: string): boolean {
  const parts = value.split(':');
  return (
    parts.length === 3 && parts[0] === PROFILE_KEY_PREFIX.slice(0, -1) && !!parts[1] && !!parts[2]
  );
}

function getProfileId(userId: string | null, tenantId: string | null): string | null {
  const normalizedUserId = userId?.trim();
  const normalizedTenantId = tenantId?.trim();
  if (!normalizedUserId || !normalizedTenantId) return null;
  return `${PROFILE_KEY_PREFIX}${encodeURIComponent(normalizedUserId)}:${encodeURIComponent(normalizedTenantId)}`;
}

function parsePersistedProfiles(value: unknown): Record<string, AssetBinProfileState> | null {
  if (!isRecord(value) || Object.keys(value).some((key) => key !== 'profiles')) return null;
  if (!isRecord(value.profiles)) return null;

  const entries = Object.entries(value.profiles);
  if (entries.some(([key, profile]) => !isScopedProfileKey(key) || !isProfile(profile))) {
    return null;
  }
  return Object.fromEntries(entries) as Record<string, AssetBinProfileState>;
}

function discardUnsafePersistence(): void {
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Persistence is best-effort; unsafe state remains ignored in memory.
  }
}

/** Derive the stored item: the key from the ref, the timestamp from now. */
function toBinItem(input: BinItemInput): BinItem {
  const ref = RefSchema.parse(input.ref);
  return {
    ref,
    refKey: refKey(ref),
    ...(input.provenance && input.provenance.length > 0 ? { provenance: input.provenance } : {}),
    display: input.display,
    addedAt: Date.now(),
  };
}

export const useAssetBinStore = create<AssetBinStore>()(
  subscribeWithSelector(
    persist(
      (set, get) => {
        const updateProfile = (patch: Partial<AssetBinProfileState>) =>
          set((state) => {
            if (!state.activeProfileId) return state;
            const current: AssetBinProfileState = {
              items: state.items,
              favoriteCollections: state.favoriteCollections,
              ...patch,
            };
            return {
              ...patch,
              profiles: { ...state.profiles, [state.activeProfileId]: current },
            };
          });

        return {
          items: [],
          isOpen: false,
          panelWidth: 380,
          favoriteCollections: [],
          profiles: {},
          activeProfileId: null,
          activeRunGroup: null,
          view: 'bin',
          activityFocusId: null,

          actions: {
            addItem: (input) => {
              const item = toBinItem(input);
              const { items } = get();
              if (items.some((existing) => existing.refKey === item.refKey)) return;
              updateProfile({ items: [...items, item] });
            },
            addItems: (inputs) => {
              const { items } = get();
              const existing = new Set(items.map((item) => item.refKey));
              const toAdd: BinItem[] = [];
              for (const input of inputs) {
                const item = toBinItem(input);
                if (existing.has(item.refKey)) continue;
                existing.add(item.refKey);
                toAdd.push(item);
              }
              if (toAdd.length > 0) updateProfile({ items: [...items, ...toAdd] });
            },
            removeItem: (key) => {
              updateProfile({ items: get().items.filter((item) => item.refKey !== key) });
            },
            removeItems: (keys) => {
              const set = new Set(keys);
              updateProfile({ items: get().items.filter((item) => !set.has(item.refKey)) });
            },
            clearBin: () => updateProfile({ items: [] }),
            isInBin: (key) => get().items.some((item) => item.refKey === key),
            toggleItem: (input) => {
              const key = refKey(RefSchema.parse(input.ref));
              const { items, actions } = get();
              if (items.some((existing) => existing.refKey === key)) {
                actions.removeItem(key);
              } else {
                actions.addItem(input);
              }
            },
            openBin: () => set({ isOpen: true }),
            closeBin: () => set({ isOpen: false }),
            toggleBin: () => set((state) => ({ isOpen: !state.isOpen })),
            setPanelWidth: (width) => set({ panelWidth: width }),
            setView: (view) => set({ view, ...(view === 'bin' ? { activityFocusId: null } : {}) }),
            showActivity: (focusId = null) =>
              set({ isOpen: true, view: 'activity', activityFocusId: focusId ?? null }),
            addFavoriteCollection: (collection) => {
              updateProfile({
                favoriteCollections: [...get().favoriteCollections, collection],
              });
            },
            removeFavoriteCollection: (collectionId) => {
              updateProfile({
                favoriteCollections: get().favoriteCollections.filter(
                  (collection) => collection.id !== collectionId
                ),
              });
            },
            setProfileId: (userId, tenantId) => {
              set((state) => {
                const nextId = getProfileId(userId, tenantId);
                if (nextId === state.activeProfileId) return state;

                const profiles = { ...state.profiles };
                if (state.activeProfileId) {
                  profiles[state.activeProfileId] = {
                    items: state.items,
                    favoriteCollections: state.favoriteCollections,
                  };
                }
                const next = nextId ? (profiles[nextId] ?? EMPTY_PROFILE) : EMPTY_PROFILE;
                return {
                  profiles,
                  activeProfileId: nextId,
                  items: next.items,
                  favoriteCollections: next.favoriteCollections,
                  activeRunGroup: null,
                };
              });
            },
            setActiveRunGroup: (runGroup) => {
              set({ activeRunGroup: { ...runGroup, startedAt: runGroup.startedAt ?? Date.now() } });
            },
            clearActiveRunGroup: () => set({ activeRunGroup: null }),
          },
        };
      },
      {
        name: STORAGE_KEY,
        partialize: (state) => ({ profiles: state.profiles }),
        merge: (persistedState, currentState) => {
          const profiles = parsePersistedProfiles(persistedState);
          if (!profiles) {
            discardUnsafePersistence();
            return currentState;
          }
          return {
            ...currentState,
            profiles,
            activeProfileId: null,
            items: [],
            favoriteCollections: [],
            activeRunGroup: null,
          };
        },
      }
    )
  )
);

export const useAssetBinItems = () => useAssetBinStore((state) => state.items);
export const useAssetBinIsOpen = () => useAssetBinStore((state) => state.isOpen);
export const useAssetBinPanelWidth = () => useAssetBinStore((state) => state.panelWidth);
export const useAssetBinView = () => useAssetBinStore((state) => state.view);
export const useActivityFocusId = () => useAssetBinStore((state) => state.activityFocusId);
export const useAssetBinCount = () => useAssetBinStore((state) => state.items.length);
export const useFavoriteCollections = () => useAssetBinStore((state) => state.favoriteCollections);
export const useActiveRunGroup = () => useAssetBinStore((state) => state.activeRunGroup);
export const useAssetBinProfileId = () => useAssetBinStore((state) => state.activeProfileId);
/** Whether an item with this canonical ref key is in the bin. */
export const useIsInBin = (key: string) =>
  useAssetBinStore((state) => state.items.some((item) => item.refKey === key));
/** Whether the WHOLE asset (not a segment of it) is in the bin. */
export const useIsAssetInBin = (assetId: string) => useIsInBin(`ASSET#${assetId}`);
export const useAssetBinActions = () => useAssetBinStore((state) => state.actions);
