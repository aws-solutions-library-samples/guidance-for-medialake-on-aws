/**
 * Viewer registry — asset type → lazy AssetViewer.
 *
 * The single place asset type maps to a viewer component. The workspace shell,
 * annotation layer, and decision panel NEVER branch on asset type; they call
 * `resolveViewer(type)` and render whatever lazy component comes back through
 * the uniform {@link AssetViewerProps} contract. Adding a new media kind is a
 * one-line registry entry, not a change to the shell.
 */

import { lazy, type ComponentType, type LazyExoticComponent } from 'react';
import type { AssetViewerProps } from './types';

/** Coarse media kinds the registry keys on. */
export type ViewerKind = 'video' | 'image' | 'audio' | 'document';

type LazyViewer = LazyExoticComponent<ComponentType<AssetViewerProps>>;

/** The registry: each kind maps to a code-split viewer (React.lazy). */
export const VIEWER_REGISTRY: Record<ViewerKind, LazyViewer> = {
  video: lazy(() => import('./VideoViewer')),
  image: lazy(() => import('./ImageViewer')),
  audio: lazy(() => import('./AudioViewer')),
  document: lazy(() => import('./DocumentViewer')),
};

/**
 * Viewer kind from the RESOLVED proxy's file format (e.g. "webp", "mp4"), or `null` when the
 * format names no kind. Used when the review carries no asset type: a review a pipeline opens
 * (the human-review node) sends only `{assetId, role}`, and classifying that `undefined` as
 * `document` mounted the PDF viewer over an image's webp proxy ("Failed to load PDF file").
 * Same sets the asset-detail player picks by (`PlayerContainer`).
 */
const FORMAT_KINDS: Record<string, ViewerKind> = Object.fromEntries([
  ...['webp', 'png', 'jpg', 'jpeg', 'gif', 'avif', 'svg'].map((f) => [f, 'image']),
  ...['mp4', 'mov', 'webm', 'mkv', 'm4v', 'avi', 'm3u8'].map((f) => [f, 'video']),
  ...['wav', 'mp3', 'flac', 'm4a', 'aac', 'ogg', 'opus', 'wma'].map((f) => [f, 'audio']),
  ['pdf', 'document'],
]);

export function kindForFormat(format: string | null | undefined): ViewerKind | null {
  return FORMAT_KINDS[(format ?? '').toLowerCase().replace(/^\./, '')] ?? null;
}

/**
 * Classify a raw asset type / MIME string into a {@link ViewerKind}. When the type is
 * missing, the resolved proxy `format` decides; only when both say nothing does it fall back
 * to `document` (PDF-style page anchor is the safest generic surface). An explicit type
 * always wins over the format. Kept pure + exported for unit testing.
 */
export function classifyAssetType(
  rawType: string | null | undefined,
  format?: string | null
): ViewerKind {
  const type = (rawType ?? '').toLowerCase();
  if (!type) return kindForFormat(format) ?? 'document';
  if (type.startsWith('video/') || type === 'video') return 'video';
  if (type.startsWith('image/') || type === 'image') return 'image';
  if (type.startsWith('audio/') || type === 'audio') return 'audio';
  if (type === 'application/pdf' || type.startsWith('application/pdf')) return 'document';
  if (type.startsWith('application/') || type.startsWith('text/') || type === 'document') {
    return 'document';
  }
  // Unknown → generic document surface.
  return 'document';
}

/** Resolve the lazy viewer component for a raw asset type, falling back to the proxy format. */
export function resolveViewer(
  rawType: string | null | undefined,
  format?: string | null
): LazyViewer {
  return VIEWER_REGISTRY[classifyAssetType(rawType, format)];
}
