/**
 * EntityCardMedia — the entity card's media slot, dispatched by art KIND.
 *
 * `image` renders {@link KeyArt} exactly as the card always has (thumbnail →
 * failed-load monogram → monogram). `video`/`audio` route through the SAME
 * card media registry asset cards use, so the primary asset's poster arms the
 * pooled Omakase stamp player — one live engine per document, resolved lazily
 * per armed card from the asset id, muted, its own play control, and pointer
 * events stopped so playing never fights the card's open press. `map` renders
 * a static basemap PNG centred on the entity's coordinates
 * ({@link StaticMapArt}) — the imageless-location case, with the monogram as
 * both its loading and failure floor.
 *
 * The decision of WHICH kind lives in the model (`entityCardArt` +
 * `entityCardCoordinates`), not here: this component only draws what the model
 * already decided, which is what keeps the playable/curated/map/monogram rules
 * table-testable.
 *
 * Provider notes: the media registry's renderers read only their props, so
 * image and playable art need no providers (`EntitySection` renders
 * `PresentationCard` with no `CardConfigProvider`). Map art additionally needs
 * the app's QueryClient — which every surface that can produce a located
 * entity already has.
 */

import { MediaRenderer } from '@/shared/components/cards/media/MediaRenderer';
import type { CardSize } from '@/shared/components/cards/types';
import { artAssetCardData, type EntityCardModel } from '../model/entityCard';
import { KeyArt } from '../view-renderer/KeyArt';
import { StaticMapArt } from './StaticMapArt';

export interface EntityCardMediaProps {
  model: EntityCardModel;
  /** `true` letterboxes (`fit`); `false` covers (`fill`) — the Appearance choice. */
  contain: boolean;
  /** Placeholder-icon scale for the typed renderers. */
  size?: CardSize;
  /**
   * The frame at the art's CUE, when the host resolved one — see `KeyArt.cuedPosterUrl`.
   * A prop because this tree must stay renderable without a `QueryClient`.
   */
  cuedPosterUrl?: string | null;
  'data-testid'?: string;
}

export function EntityCardMedia({
  model,
  contain,
  size = 'medium',
  cuedPosterUrl = null,
  'data-testid': testId = 'entity-card-media',
}: EntityCardMediaProps) {
  const monogram = (
    <KeyArt
      src={cuedPosterUrl ?? model.thumbnail}
      monogram={model.monogram}
      slug={model.typeSlug}
      title={model.title}
      aspectClass=""
      frameless
      imageFit={contain ? 'contain' : 'cover'}
      // A card is a read surface. The key-art editor belongs to the entity page.
      canChange={false}
      size="sm"
      data-testid={testId}
    />
  );

  if ((model.art.kind === 'video' || model.art.kind === 'audio') && model.art.assetId) {
    const data = artAssetCardData(model);
    return (
      <div className="relative size-full" data-testid={`${testId}-${model.art.kind}`}>
        <MediaRenderer
          data={cuedPosterUrl ? { ...data, thumbnail: cuedPosterUrl } : data}
          size={size}
          thumbnailScale={contain ? 'fit' : 'fill'}
          // The still IS the answer on an entity card — the frame at that entity's own
          // moment. Arming a player just because the card scrolled into view replaced it
          // with a black box while the engine loaded and seeked, so the player waits for
          // an actual hover or focus.
          armOn="hover"
        />
      </div>
    );
  }
  if (model.art.kind === 'map' && model.art.coordinates) {
    // Loading and failure both render the monogram — the same floor KeyArt
    // guarantees, so a map card can never be a broken image or an empty box.
    return (
      <StaticMapArt
        lat={model.art.coordinates.lat}
        lon={model.art.coordinates.lon}
        // The place's extent, so a country card renders the country rather than the
        // city its representative point happens to sit in.
        extent={model.art.extent ?? null}
        title={model.title}
        fallback={monogram}
        data-testid={`${testId}-map`}
      />
    );
  }
  return monogram;
}
