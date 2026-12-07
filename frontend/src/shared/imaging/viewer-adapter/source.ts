/**
 * ViewerSource resolution — pure helpers (renderer-free).
 */

import type { ViewerSource } from './types';

export interface ResolveViewerSourceInput {
  /** Viewing-proxy URL (unsigned /media/proxy/* path or absolute URL). */
  url?: string | null;
  /** DZI descriptor path from the `tiles` representation (spec A-9). */
  dziPath?: string | null;
  masterWidthPx?: number | null;
  masterHeightPx?: number | null;
}

/**
 * Build a ViewerSource: the tiled path wins when a DZI pyramid exists;
 * otherwise the plain proxy renders untiled. Returns null when neither
 * source is available (caller shows its error state).
 */
export function resolveViewerSource(input: ResolveViewerSourceInput): ViewerSource | null {
  const dziPath = input.dziPath || undefined;
  const url = input.url || undefined;
  if (!dziPath && !url) return null;
  return {
    url,
    dziPath,
    tiled: Boolean(dziPath),
    masterWidthPx: input.masterWidthPx || undefined,
    masterHeightPx: input.masterHeightPx || undefined,
  };
}
