/**
 * The key-art slot's one non-URL value: "render the map of this entity's own place".
 *
 * The art precedence is key art → primary asset → map → monogram, so a located entity
 * with ANY linked asset shows that asset and the map only ever replaces the monogram.
 * A curator who wants the map for a location that also has photos had no lever.
 *
 * {@link MAP_KEY_ART} is that lever. The "Change key art" picker writes it into the
 * SAME field it writes an asset's thumbnail path into, through the same governed
 * metadata write, under the same grant. Two consequences, both deliberate:
 *
 * - **the server treats it as a key-art hit** (`routes/thumbnail_resolution.py`): the
 *   primary-asset arm is skipped, and `thumbnail` resolves to `null` rather than to a
 *   string an `<img>` would be handed. So every consumer reading the SERVER's
 *   `thumbnail` is already correct with no change;
 * - **the client walks the binding itself** (`resolveThumbnail` reads the Block's
 *   `thumbnailField` off `metadata` before it reads the server's `thumbnail`), so it
 *   sees the raw value and has to recognise it here — as a miss for image purposes,
 *   and as the explicit choice that makes the header draw the map too.
 *
 * Star-always-wins covers the way back: `useSetPrimaryAsset` clears key art whenever
 * a primary is chosen, so "use something associated instead" is the star, unchanged.
 *
 * This is one half of a two-sided contract; the other is
 * `backend/src/entities/domain/key_art.py`, which must spell the value identically.
 */

/** The key-art value meaning "the static map of this entity's own coordinates". */
export const MAP_KEY_ART = 'map:coordinates';

/** Whether a resolved key-art value is the map choice rather than an image path. */
export function isMapKeyArt(value: unknown): value is typeof MAP_KEY_ART {
  return typeof value === 'string' && value.trim() === MAP_KEY_ART;
}
