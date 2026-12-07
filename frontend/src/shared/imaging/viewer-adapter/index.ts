/**
 * shared/imaging/viewer-adapter — public API.
 *
 * Renderer-neutral viewer contract. Zero renderer dependencies.
 */

export type {
  ViewerSource,
  ViewerViewport,
  ViewerPointerType,
  ViewerPointerEvent,
  ViewerInteractionMode,
  ViewerAdapter,
} from './types';

export { resolveViewerSource, type ResolveViewerSourceInput } from './source';
