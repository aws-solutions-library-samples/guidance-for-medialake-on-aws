/**
 * The story lane's band and part rows: one colour helper for both colour
 * paths, and the band's click-through to the story page.
 */
import { describe, expect, it } from 'vitest';

import {
  STORY_BAND_ALPHA,
  STORY_LANE_NAMESPACE,
  isStoryBandRow,
  storyBandColor,
  storyBandLink,
} from '../storyBand';

const band = { payload: { kind: 'story', storyEntityId: 'entity-story-1', label: 'Nvidia' } };
const part = { payload: { kind: 'part', storyEntityId: 'entity-story-1', partEntityId: 'e-2' } };

describe('isStoryBandRow', () => {
  it('is true for a story row on the story lane only', () => {
    expect(isStoryBandRow(STORY_LANE_NAMESPACE, band)).toBe(true);
    expect(isStoryBandRow(STORY_LANE_NAMESPACE, part)).toBe(false);
    expect(isStoryBandRow('editorial.interviews', band)).toBe(false);
  });
});

describe('storyBandColor', () => {
  it('paints a band at the band alpha as rgba()', () => {
    expect(storyBandColor(STORY_LANE_NAMESPACE, band, '#ff0000')).toBe(
      `rgba(255, 0, 0, ${STORY_BAND_ALPHA})`
    );
    expect(storyBandColor(STORY_LANE_NAMESPACE, band, 'rgb(0, 128, 255)')).toBe(
      `rgba(0, 128, 255, ${STORY_BAND_ALPHA})`
    );
  });

  it('paints a part, and any other lane, at full colour', () => {
    expect(storyBandColor(STORY_LANE_NAMESPACE, part, '#ff0000')).toBe('#ff0000');
    expect(storyBandColor('editorial.interviews', band, '#ff0000')).toBe('#ff0000');
  });

  it('keeps an absent colour absent (the lane colour applies)', () => {
    expect(storyBandColor(STORY_LANE_NAMESPACE, band, undefined)).toBeUndefined();
  });

  it('leaves a colour it cannot decompose untouched', () => {
    expect(storyBandColor(STORY_LANE_NAMESPACE, band, 'oklch(70% 0.1 200)')).toBe(
      'oklch(70% 0.1 200)'
    );
  });
});

describe('storyBandLink', () => {
  it("is the band's story", () => {
    expect(storyBandLink(STORY_LANE_NAMESPACE, band)).toBe('entity-story-1');
  });

  it('is undefined for a part, another lane or a band without a story', () => {
    expect(storyBandLink(STORY_LANE_NAMESPACE, part)).toBeUndefined();
    expect(storyBandLink('editorial.interviews', band)).toBeUndefined();
    expect(storyBandLink(STORY_LANE_NAMESPACE, { payload: { kind: 'story' } })).toBeUndefined();
  });
});
