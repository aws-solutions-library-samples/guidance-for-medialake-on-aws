/**
 * Presentation-art slots — the shapes curated art can be cropped to.
 *
 * Mirrors `S3.DisplayArt.SLOT_ASPECTS` (infra) and
 * `shared_utilities.display_art.SLOT_ASPECTS` (backend). The server validates the
 * slot and echoes the aspect back on the stored record, so a client that got this
 * wrong would crop to one shape and have the frame reserve another — visible as
 * letterboxing rather than as an error.
 *
 * `poster` is the only slot v1 writes. The others exist because the slot is a key
 * segment on both sides, so adding a second shape later needs no migration.
 */

/** Slots the platform accepts. Must match the backend's `SLOTS`. */
export const ART_SLOTS = ['poster', 'banner', 'square'] as const;

export type ArtSlot = (typeof ART_SLOTS)[number];

/** Aspect ratio of each slot, as `width / height`. */
export const SLOT_ASPECT: Record<ArtSlot, number> = {
  poster: 2 / 3,
  banner: 16 / 9,
  square: 1,
};

/** The slot every v1 surface writes. */
export const DEFAULT_ART_SLOT: ArtSlot = 'poster';

/**
 * The aspect as the backend spells it (`"2:3"`), for comparing against the
 * `aspect` field on a stored art record.
 */
export const SLOT_ASPECT_LABEL: Record<ArtSlot, string> = {
  poster: '2:3',
  banner: '16:9',
  square: '1:1',
};

export function isArtSlot(value: string): value is ArtSlot {
  return (ART_SLOTS as readonly string[]).includes(value);
}
