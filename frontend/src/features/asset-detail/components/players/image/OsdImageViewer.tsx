/**
 * OsdImageViewer — the PLAYER_REGISTRY `image` entry (spec A-8).
 *
 * Thin PlayerProps adapter over `shared/imaging/viewer-osd`: resolves the
 * asset's viewing proxy (and, once supported, its DZI pyramid) into a
 * ViewerSource and hands rendering to OsdViewer. Replaces the retired
 * panzoom ImageViewer; PlayerContainer's shell/lanes/toolbar are unchanged.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { OsdViewer } from '@/shared/imaging/viewer-osd';
import { resolveViewerSource } from '@/shared/imaging/viewer-adapter';
import type { PlayerProps } from '../../../types/player.types';

export default function OsdImageViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);

  // Master dimensions ride the image variant's technical metadata; other
  // variants routed here (document proxies rendered as images) fall back
  // to the displayed derivative's natural size (adapter contract).
  const typeMetadata = asset.type === 'image' ? asset.typeMetadata : undefined;
  const source = resolveViewerSource({
    url: asset.url,
    // Tiled path: a registered `tiles` representation streams
    // full-resolution detail through the /media/tiles/* plane.
    dziPath: asset.dziPath,
    masterWidthPx: typeMetadata?.width,
    masterHeightPx: typeMetadata?.height,
  });

  if (!source) {
    // No viewing proxy resolved — which is NOT a load failure. It is the state
    // every asset is in between the connector registering it and the default
    // pipelines producing a proxy, and the generated-media save links straight to
    // the asset page as soon as registration resolves, so a user following that
    // link lands inside that window. Saying "Failed to load image" there reports an
    // error for something that has not been attempted, and sends people looking for
    // a fault that does not exist.
    //
    // Neutral styling for the same reason: nothing is wrong yet. A proxy that
    // exists and genuinely fails to load still reports an error — OsdViewer's own
    // `hasError` branch owns that case.
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-surface-variant',
          className
        )}
      >
        <p className="text-text-tertiary">{t('PLAYER.NO_PREVIEW_YET')}</p>
      </div>
    );
  }

  return <OsdViewer source={source} aria-label={asset.name} className={className} />;
}
