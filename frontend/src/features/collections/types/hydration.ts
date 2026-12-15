/** Batch hydration types: what an item reference resolves to for display. */

/** Why a reference shows what it shows. */
export type HydrationState = 'found' | 'not_found' | 'no_access' | 'trashed';

export interface AssetHydrationSummary {
  kind: 'asset';
  id: string;
  title: string;
  /** The asset type (`video`, `audio`, `image`, ...). */
  assetType: string | null;
  status: string | null;
  thumbnailPath?: string;
  proxyPath?: string;
  durationSeconds?: number;
}

export interface EntityHydrationSummary {
  kind: 'entity';
  id: string;
  entityTypeId: string | null;
  name: string | null;
  status: string | null;
  thumbnail?: string;
  thumbnailAssetType?: string;
  mergedInto?: string | null;
}

export type HydrationSummary = AssetHydrationSummary | EntityHydrationSummary;

/** `summary` is absent for `not_found` and `no_access`: nothing about the target is exposed. */
export interface HydratedItem {
  state: HydrationState;
  summary?: HydrationSummary;
}

/** The map the hydration hooks return, keyed by the item's `refKey`. */
export type HydrationMap = Record<string, HydratedItem>;

/** What a hook needs to hydrate one item. A segment hydrates its owning asset. */
export interface HydrationInput {
  refKey: string;
  kind: 'asset' | 'asset_segment' | 'entity';
  /** The owning asset or entity id (`refId` on a list entry). */
  refId: string;
}

/** Wire shapes of the two batch endpoints (the fields the mapper reads). */
export interface AssetResolveResult {
  ref: Record<string, unknown>;
  refKey?: string;
  decision: 'resolved' | 'no_match' | 'denied' | 'unsupported' | 'invalid' | 'error';
  result?: 'found' | 'not_found' | 'no_access';
  asset?: {
    id: string;
    kind: string;
    title: string;
    type: string | null;
    status: string | null;
    trashed: boolean;
    thumbnailPath?: string;
    proxyPath?: string;
    durationSeconds?: number;
  };
}

export interface EntityBatchResult {
  entityId: string;
  result: 'found' | 'not_found' | 'no_access';
  entityTypeId?: string | null;
  name?: string | null;
  status?: string | null;
  lifecycleState?: string | null;
  mergedInto?: string | null;
  trashed?: boolean | null;
  thumbnail?: string | null;
  thumbnailAssetType?: string | null;
}
