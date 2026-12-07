import { describe, expect, it } from 'vitest';
import { createSpanGuard, playbackSpan } from '../playbackSpan';

describe('playbackSpan', () => {
  it.each([
    [10, 20, { start: 10, end: 20 }],
    [10, undefined, { start: 10, end: null }],
    [undefined, 20, { start: 0, end: 20 }],
    [10, 5, { start: 10, end: null }],
    [-3, 20, { start: 0, end: 20 }],
    [Number.NaN, 20, { start: 0, end: 20 }],
  ])('(%s, %s) → %j', (start, end, expected) => {
    expect(playbackSpan(start, end)).toEqual(expected);
  });

  it('is null when there is nothing to enforce', () => {
    expect(playbackSpan(undefined, undefined)).toBeNull();
    expect(playbackSpan(0, null)).toBeNull();
    expect(playbackSpan(0, 0)).toBeNull();
  });
});

describe('createSpanGuard', () => {
  const span = { start: 10, end: 20 };

  it('cues the player to the start on ready, and not when it is already there', () => {
    expect(createSpanGuard(span).onReady(0)).toEqual({ seek: 10 });
    expect(createSpanGuard(span).onReady(10.01)).toEqual({});
  });

  it('stops at the end when playback started inside the span', () => {
    const guard = createSpanGuard(span);
    guard.onReady(0);
    expect(guard.onPlay(10)).toEqual({});
    expect(guard.onProgress(15)).toEqual({});
    expect(guard.onProgress(19.99)).toEqual({ pause: true, seek: 20 });
    // Once only: the next tick (before the pause lands) does nothing.
    expect(guard.onProgress(20.02)).toEqual({});
  });

  it('never stops playback the viewer started outside the span', () => {
    const guard = createSpanGuard(span);
    expect(guard.onPlay(25)).toEqual({});
    expect(guard.onProgress(30)).toEqual({});
    const before = createSpanGuard(span);
    expect(before.onPlay(2)).toEqual({});
    // Runs straight through the span and past its end.
    expect(before.onProgress(20.5)).toEqual({});
  });

  it('restarts the span when played again while parked on the end', () => {
    const guard = createSpanGuard(span);
    guard.onPlay(10);
    guard.onProgress(20);
    // The park seek reports back without clearing the park.
    expect(guard.onSeeked(20, false)).toEqual({});
    expect(guard.onPlay(20)).toEqual({ seek: 10 });
    // And that run stops at the end again.
    expect(guard.onProgress(20)).toEqual({ pause: true, seek: 20 });
  });

  it('plays on past the end when the viewer moved off the parked end first', () => {
    const guard = createSpanGuard(span);
    guard.onPlay(10);
    guard.onProgress(20);
    guard.onSeeked(22, false);
    expect(guard.onPlay(22)).toEqual({});
    expect(guard.onProgress(25)).toEqual({});
  });

  it('re-decides on a seek while playing', () => {
    const guard = createSpanGuard(span);
    guard.onPlay(10);
    guard.onSeeked(25, true);
    expect(guard.onProgress(26)).toEqual({});
    guard.onSeeked(12, true);
    expect(guard.onProgress(20)).toEqual({ pause: true, seek: 20 });
  });

  it('never stops a span that runs to the end of the file', () => {
    const guard = createSpanGuard({ start: 10, end: null });
    guard.onPlay(10);
    expect(guard.onProgress(10_000)).toEqual({});
  });
});
