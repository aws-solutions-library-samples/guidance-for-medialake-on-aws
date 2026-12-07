/**
 * Hooks Barrel Export
 *
 * Custom hooks for the asset-detail feature. The player engine itself
 * (useOmakasePlayer, usePlayerShuttle, playerTimeStore) lives in the shared
 * player library — import it from `@/shared/player`.
 */

export { usePlayerSync } from './usePlayerSync';
export type { UsePlayerSyncOptions, UsePlayerSyncReturn } from './usePlayerSync';

export { useAssetDetailKeyboard, KEYBOARD_SHORTCUTS } from './useAssetDetailKeyboard';
export type {
  KeyboardShortcut,
  UseAssetDetailKeyboardOptions,
  UseAssetDetailKeyboardReturn,
} from './useAssetDetailKeyboard';

export { useResponsiveLayout, BREAKPOINTS, BREAKPOINT_ORDER } from './useResponsiveLayout';
export type {
  BreakpointSize,
  ResponsiveLayoutState,
  UseResponsiveLayoutOptions,
  UseResponsiveLayoutReturn,
} from './useResponsiveLayout';

export { useDeepLinkSeek } from './useDeepLinkSeek';
export type { DeepLinkSeekReady, UseDeepLinkSeekOptions } from './useDeepLinkSeek';
