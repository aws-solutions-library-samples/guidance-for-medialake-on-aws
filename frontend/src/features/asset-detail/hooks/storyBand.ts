/**
 * The story lane's two row kinds on the player bar.
 *
 * The `editorial.stories` lane holds one BAND row per story in the hour (first part start
 * to last part end) and one PART row per interview or monologue inside it. Both colour by
 * the story (`colorBy: storyEntityId`), so a band would hide its parts if it painted at full
 * strength: the band takes the story colour at {@link STORY_BAND_ALPHA}, the parts the
 * full colour on top of it.
 *
 * One module for both colour paths (the overlay feed and the labelled timeline), so they
 * cannot disagree about which rows are bands. Pure: no React.
 */

import { markerColorWithAlpha } from '@/config/marker-colors';
import type { SegmentItem } from '../api/segments';

/** The story lane's namespace. */
export const STORY_LANE_NAMESPACE = 'editorial.stories';

/** How much of the story colour a band keeps, so its parts read on top of it. */
export const STORY_BAND_ALPHA = 0.35;

/** True for a band row (a whole story in the hour) on the story lane. */
export function isStoryBandRow(namespace: string, item: Pick<SegmentItem, 'payload'>): boolean {
  return namespace === STORY_LANE_NAMESPACE && item.payload?.kind === 'story';
}

/**
 * The colour a story lane row paints: the band at {@link STORY_BAND_ALPHA}, everything else
 * (a part, or a row on any other lane) the entity colour as given. `undefined` stays
 * `undefined`, so a row without a story keeps the lane colour.
 */
export function storyBandColor(
  namespace: string,
  item: Pick<SegmentItem, 'payload'>,
  entityColor: string | undefined
): string | undefined {
  if (!entityColor) return entityColor;
  return isStoryBandRow(namespace, item)
    ? markerColorWithAlpha(entityColor, STORY_BAND_ALPHA)
    : entityColor;
}

/** The story a click on a band opens, or `undefined` for a part or any other row. */
export function storyBandLink(
  namespace: string,
  item: Pick<SegmentItem, 'payload'>
): string | undefined {
  if (!isStoryBandRow(namespace, item)) return undefined;
  const ref = item.payload?.storyEntityId;
  return typeof ref === 'string' && ref.trim() ? ref.trim() : undefined;
}
