import type { PreviewStrategy } from '../diagnostics';
import { clipAssetId } from '../model';
import type { EditorDocument } from '../model';
import type { RuntimeCapabilities } from './engine';

export type { PreviewStrategy };

export interface StrategyDecision {
  strategy: PreviewStrategy;
  reason: string;
}

/**
 * Choose the preview strategy for a document.
 *
 * mse-sequence only when the browser supports MSE and every video asset used
 * by a clip is classified compatible-sequence. Anything unknown, pending or
 * incompatible selects direct-clip — the fallback is a first-class path.
 */
export function selectPreviewStrategy(
  doc: EditorDocument,
  capabilities: RuntimeCapabilities,
  forceDirect = false
): StrategyDecision {
  if (forceDirect) {
    return {
      strategy: 'direct-clip',
      reason: 'forced direct (previous MSE failure or manual override)',
    };
  }
  if (!capabilities.mse) {
    return { strategy: 'direct-clip', reason: 'MediaSource not supported' };
  }

  const usedVideoAssetIds = new Set<string>();
  for (const clip of Object.values(doc.clips)) {
    const asset = doc.assets[clipAssetId(clip)];
    if (asset?.kind === 'video') usedVideoAssetIds.add(asset.id);
  }

  if (usedVideoAssetIds.size === 0) {
    return { strategy: 'direct-clip', reason: 'no video clips in sequence' };
  }

  for (const assetId of usedVideoAssetIds) {
    const asset = doc.assets[assetId];
    if (!asset || asset.probeStatus !== 'ready' || asset.previewClass !== 'compatible-sequence') {
      return {
        strategy: 'direct-clip',
        reason: `asset ${assetId} is not sequence-compatible (probe=${asset?.probeStatus}, class=${asset?.previewClass ?? 'unknown'})`,
      };
    }
  }

  return {
    strategy: 'mse-sequence',
    reason: 'all sequence assets are compatible and MSE is available',
  };
}
