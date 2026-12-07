/**
 * The poster frame for CUED art — the frame at the second the entity actually starts.
 *
 * ## The problem this solves
 *
 * An entity whose art is a playable primary asset showed that ASSET's thumbnail, which is
 * a frame from wherever the pipeline took it — the top of the file. For an entity that is a
 * SPAN inside the asset (an interview nine minutes into a programme, a person's first
 * appearance) that frame is a picture of someone else's story: eleven interviews out of one
 * programme all rendered the same opening shot, and the card told the reader nothing about
 * which one it was.
 *
 * The frame at the cue needs no new pipeline output. A transcoded video already carries a
 * `still/filmstrip` WebVTT whose cues each name a JPEG at roughly one-second intervals —
 * the same track a search moment draws its poster from and the player draws hover-scrub
 * previews from. This points that machinery at an entity's `primaryAssetEdge` in point.
 *
 * ## Why a RESOLVER and not a hook per card
 *
 * The entity card is deliberately renderable without a `QueryClient` — its `identity` is
 * passed in rather than looked up for exactly that reason, and `PresentationCard.test.tsx`
 * holds the line. So the read belongs to the surface that owns the page, and the answer is
 * handed down. This is the same shape as `useEntityIdentityResolver`: ONE read per distinct
 * asset for the whole page, then a pure function every row calls. Twelve interview cards
 * out of one programme are one filmstrip read, not twelve.
 *
 * ## Absence is the normal case, and it degrades to what shipped before
 *
 * Only pipeline-transcoded video has a filmstrip, so audio, images and anything ingested
 * without a transcode have none — and a cue can point past the last cue of a short proxy.
 * Every one of those resolves to `null`, and the caller falls back to the thumbnail it used
 * before. A poster is an enhancement; it must never blank a card.
 */

import { useFrameAtResolver } from '@/features/search/api/momentPoster';
import type { EntityCardArt } from './entityCard';

/** Milliseconds per second — a cue is carried in seconds, the filmstrip asks in ms. */
const MS = 1000;

/** The asset whose filmstrip this art would need, or `null`. */
function cuedAssetId(art: EntityCardArt | undefined): string | null {
  if (!art) return null;
  // Only video has a filmstrip. Reading one for audio art was a 404
  // REPRESENTATION_UNAVAILABLE per audio asset on every page that showed it (twice, with
  // the query's retry): console errors on a live audio hour's interview page.
  if (art.kind !== 'video' || !art.assetId) return null;
  return art.cueSeconds !== undefined && art.cueSeconds > 0 ? art.assetId : null;
}

/**
 * Resolve the cued poster frame for every art on a page.
 *
 * Pass every art the surface is about to render; the reads are per distinct ASSET, and an
 * art with no cue contributes none. The returned function is pure and safe to call inside
 * a `.map()`.
 *
 * Use this when one component maps over many cards. When a component renders exactly ONE
 * card — a grid's per-card bridge, a page header — {@link useCuedPosterUrl} says the same
 * thing without the array.
 */
export function useCuedPosterResolver(
  arts: readonly (EntityCardArt | undefined)[]
): (art: EntityCardArt | undefined) => string | null {
  const assetIds = arts.map(cuedAssetId).filter((id): id is string => id !== null);
  const frameAt = useFrameAtResolver(assetIds);
  return (art) => {
    const assetId = cuedAssetId(art);
    if (!assetId || !art?.cueSeconds) return null;
    return frameAt(assetId, art.cueSeconds * MS) ?? null;
  };
}

/**
 * The cued poster frame for ONE art.
 *
 * For a host that renders a single card and already reads other hooks — the entities grid's
 * per-card bridge (which reads the card config on the card's behalf for the same reason) or
 * a page header. The query underneath is keyed by asset, so a grid of forty cards out of one
 * programme is still ONE filmstrip read however many of these subscribe to it.
 */
export function useCuedPosterUrl(art: EntityCardArt | undefined): string | null {
  return useCuedPosterResolver([art])(art);
}
