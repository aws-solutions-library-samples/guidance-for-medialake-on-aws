/**
 * art-bake — the client half of a presentation-art write.
 *
 * Curated art (an entity's key art, a collection's cover) is cropped and encoded
 * in the browser; the cropped bytes are what the API stores. See `bake.ts` for why.
 */

export {
  ArtBakeError,
  bakeArt,
  MAX_ART_BYTES,
  MAX_LONG_EDGE_PX,
  MIN_ART_EDGE_PX,
  targetSize,
  WEBP_QUALITY,
  type BakedArt,
} from './bake';
export {
  ART_SLOTS,
  DEFAULT_ART_SLOT,
  isArtSlot,
  SLOT_ASPECT,
  SLOT_ASPECT_LABEL,
  type ArtSlot,
} from './slots';
