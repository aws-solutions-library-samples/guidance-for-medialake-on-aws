/**
 * Asset Detail Constants
 *
 * Pure (React-free) domain constants for the asset-detail feature. Kept free
 * of component / icon imports so the store can consume it without pulling UI
 * code into its bundle.
 */

import type { AssetType } from './types';

/**
 * Right-panel tabs — the descriptive world (locked axis):
 * - `asset-metadata`   → whole-asset, namespaced, versioned metadata
 * - `entities`         → whole-asset entity relations + link entry point
 * - `segment-metadata` → all time-bound metadata (groups = player lanes);
 *                        only offered for timed media (see
 *                        {@link supportsSegmentMetadata})
 * - `comments-reviews` → merged conversation tab (service deferred — chrome only)
 */
export type RightPanelTabId =
  | 'asset-metadata'
  | 'entities'
  | 'segment-metadata'
  | 'comments-reviews';

/** Canonical, ordered list of right-panel tab ids. */
export const RIGHT_PANEL_TAB_IDS = [
  'asset-metadata',
  'entities',
  'segment-metadata',
  'comments-reviews',
] as const;

/** Default tab when none is persisted or a persisted value is invalid. */
export const DEFAULT_RIGHT_PANEL_TAB: RightPanelTabId = 'asset-metadata';

/** Type guard for {@link RightPanelTabId}. */
export function isRightPanelTabId(value: unknown): value is RightPanelTabId {
  return typeof value === 'string' && (RIGHT_PANEL_TAB_IDS as readonly string[]).includes(value);
}

/**
 * Asset types whose media has a time axis. Segments are strictly time-coded
 * (seek targets in seconds), so the Segment Metadata tab only means anything
 * for these — images / documents / 3D / etc. have no timeline to bind to.
 */
export const SEGMENT_CAPABLE_ASSET_TYPES = ['video', 'audio'] as const;

/**
 * Whether segment (time-bound) metadata applies to this asset type.
 * Strict allowlist — `unknown` and every non-timed type hide the tab.
 */
export function supportsSegmentMetadata(type: AssetType): boolean {
  return (SEGMENT_CAPABLE_ASSET_TYPES as readonly AssetType[]).includes(type);
}

/**
 * Ordered right-panel tabs available for a given asset type: the locked axis,
 * minus `segment-metadata` when the asset has no time axis.
 */
export function rightPanelTabIdsFor(type: AssetType): readonly RightPanelTabId[] {
  return supportsSegmentMetadata(type)
    ? RIGHT_PANEL_TAB_IDS
    : RIGHT_PANEL_TAB_IDS.filter((id) => id !== 'segment-metadata');
}

/**
 * Normalize an arbitrary (possibly stale/persisted) value to a valid tab id.
 * Legacy ids from the previous IA migrate onto the locked axis:
 * `details`/`ai` → asset-metadata, `transcript` → segment-metadata (Speech
 * lives there), `technical` → asset-metadata (folded), `pipelines` moved to
 * the LEFT rail so it falls back to the default here.
 *
 * When `assetType` is given, the result is additionally clamped to the tabs
 * available for that type ({@link rightPanelTabIdsFor}) — e.g. a persisted
 * `segment-metadata` from a video falls back to the default on an image.
 */
export function normalizeRightPanelTab(value: unknown, assetType?: AssetType): RightPanelTabId {
  let resolved: RightPanelTabId;
  if (value === 'details' || value === 'ai' || value === 'technical') {
    resolved = 'asset-metadata';
  } else if (value === 'transcript') {
    resolved = 'segment-metadata';
  } else {
    resolved = isRightPanelTabId(value) ? value : DEFAULT_RIGHT_PANEL_TAB;
  }
  if (assetType !== undefined && !rightPanelTabIdsFor(assetType).includes(resolved)) {
    return DEFAULT_RIGHT_PANEL_TAB;
  }
  return resolved;
}

/**
 * Left-panel tabs — the object world (locked axis):
 * Files · Embedded · Pipelines · Related.
 */
export type LeftPanelTabId = 'files' | 'embedded' | 'pipelines' | 'related';

/** Canonical, ordered list of left-panel tab ids. */
export const LEFT_PANEL_TAB_IDS = ['files', 'embedded', 'pipelines', 'related'] as const;

/** Default left tab when none is persisted or a persisted value is invalid. */
export const DEFAULT_LEFT_PANEL_TAB: LeftPanelTabId = 'files';

/** Type guard for {@link LeftPanelTabId}. */
export function isLeftPanelTabId(value: unknown): value is LeftPanelTabId {
  return typeof value === 'string' && (LEFT_PANEL_TAB_IDS as readonly string[]).includes(value);
}

/** Normalize a persisted left-tab value (legacy `technical` → files). */
export function normalizeLeftPanelTab(value: unknown): LeftPanelTabId {
  return isLeftPanelTabId(value) ? value : DEFAULT_LEFT_PANEL_TAB;
}

/**
 * How long the asset page's background reads wait for a player that reports ready before
 * starting anyway (see `playerSettledAssetId` in the asset-detail store).
 */
export const PLAYER_SETTLE_FALLBACK_MS = 3000;
