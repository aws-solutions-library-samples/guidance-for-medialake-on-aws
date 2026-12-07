/**
 * Where a live source's media still begins in its store (`availableFrom`): in ms after
 * `start` for the timeline surfaces, as flow seconds for the player, and whether a
 * complete source or cut has none left at all.
 */

import { describe, expect, it } from 'vitest';
import {
  availableFromRelMs,
  availableFromSeconds,
  isGoneFromStore,
  minPlayerSeconds,
  nsToEpochMs,
} from '../liveSource';

const START = '1761200000000000000';

describe('availableFromRelMs', () => {
  it('is how far after start the store still holds media', () => {
    expect(availableFromRelMs({ start: START, availableFrom: '1761200600500000000' })).toBe(
      600_500
    );
  });

  it('is 0 when absent, at or before start, or not a number', () => {
    expect(availableFromRelMs({ start: START })).toBe(0);
    expect(availableFromRelMs({ start: START, availableFrom: null })).toBe(0);
    expect(availableFromRelMs({ start: START, availableFrom: START })).toBe(0);
    expect(availableFromRelMs({ start: START, availableFrom: '1761199999000000000' })).toBe(0);
    expect(availableFromRelMs({ start: START, availableFrom: '-5' })).toBe(0);
    expect(availableFromRelMs(null)).toBe(0);
  });
});

describe('isGoneFromStore', () => {
  it('is true once a complete timeline has no media left', () => {
    expect(isGoneFromStore({ end: '5', availableFrom: '5' })).toBe(true);
    expect(isGoneFromStore({ end: '5', availableFrom: '6' })).toBe(true);
  });

  it('is false while any media is left, while open, or when not reported', () => {
    expect(isGoneFromStore({ end: '5', availableFrom: '4' })).toBe(false);
    expect(isGoneFromStore({ end: null, availableFrom: '9' })).toBe(false);
    expect(isGoneFromStore({ end: '5' })).toBe(false);
    expect(isGoneFromStore(undefined)).toBe(false);
  });
});

describe('the player clamp', () => {
  it('reads availableFrom as flow seconds', () => {
    expect(availableFromSeconds({ availableFrom: '1761200600250000000' })).toBe(1761200600.25);
    expect(availableFromSeconds({ availableFrom: null })).toBeNull();
    expect(nsToEpochMs('1761200600250000000')).toBe(1761200600250);
    expect(nsToEpochMs('x')).toBeNull();
  });

  it('is the player time of the first media, never below 0', () => {
    expect(minPlayerSeconds(1761200600, 1761200000)).toBe(600);
    expect(minPlayerSeconds(1761200600, 1761201000)).toBe(0);
    expect(minPlayerSeconds(null, 1761200000)).toBe(0);
    expect(minPlayerSeconds(1761200600, null)).toBe(0);
  });
});
