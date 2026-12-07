/**
 * Viewer registry — public barrel.
 */

export { VIEWER_REGISTRY, resolveViewer, classifyAssetType, type ViewerKind } from './registry';
export {
  clamp01,
  containRect,
  fromNormalized,
  projectRegion,
  regionFromPixels,
  toNormalized,
} from './geometry';
export type {
  AssetViewerHandle,
  AssetViewerProps,
  AssetViewerEvents,
  ContentRect,
  FrameContext,
  InteractionMode,
  NormalizedPoint,
  PixelPoint,
  ViewerAsset,
  ViewerCapabilities,
} from './types';
