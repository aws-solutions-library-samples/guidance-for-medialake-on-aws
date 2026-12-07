/**
 * Playback-URL identity.
 *
 * One question: is this the same media, or different media? The answer decides
 * whether a playback position is carried across a source swap, so both wrong answers
 * are user-visible — "different" for a signature refresh restarts a viewer at zero,
 * and "same" for genuinely new media seeks into an asset the position does not
 * describe.
 *
 * The signature shapes here are real: CloudFront canned/custom policies use
 * `Expires` / `Signature` / `Key-Pair-Id`, and SigV4 presigning uses `X-Amz-*`.
 */

import { describe, it, expect } from 'vitest';
import { isSameMedia, playbackIdentity } from '../playbackIdentity';

describe('playbackIdentity', () => {
  it('drops the query, which is where the signature lives', () => {
    expect(playbackIdentity('https://cdn.example/media/a.mp4?Expires=1&Signature=abc')).toBe(
      'https://cdn.example/media/a.mp4'
    );
  });

  it('drops the fragment too', () => {
    expect(playbackIdentity('https://cdn.example/media/a.mp4#t=10')).toBe(
      'https://cdn.example/media/a.mp4'
    );
  });

  it('keeps the origin, so two hosts serving the same path are different media', () => {
    expect(playbackIdentity('https://a.example/m.mp4')).not.toBe(
      playbackIdentity('https://b.example/m.mp4')
    );
  });

  it('handles a relative path', () => {
    // A stable `/media/...` path is one of the shapes this codebase may move to.
    expect(playbackIdentity('/media/a.mp4?sig=1')).toBe(playbackIdentity('/media/a.mp4?sig=2'));
  });

  it('returns empty for empty or whitespace', () => {
    expect(playbackIdentity('')).toBe('');
    expect(playbackIdentity('   ')).toBe('');
    expect(playbackIdentity(null)).toBe('');
    expect(playbackIdentity(undefined)).toBe('');
  });
});

describe('isSameMedia', () => {
  it('is true across a CloudFront signature refresh', () => {
    expect(
      isSameMedia(
        'https://cdn.example/media/a.mp4?Expires=1700000000&Signature=AAA&Key-Pair-Id=K1',
        'https://cdn.example/media/a.mp4?Expires=1700003600&Signature=BBB&Key-Pair-Id=K1'
      )
    ).toBe(true);
  });

  it('is true across a SigV4 signature refresh', () => {
    expect(
      isSameMedia(
        'https://b.s3.amazonaws.com/a.mp4?X-Amz-Signature=aaa&X-Amz-Date=20260101T000000Z',
        'https://b.s3.amazonaws.com/a.mp4?X-Amz-Signature=bbb&X-Amz-Date=20260101T010000Z'
      )
    ).toBe(true);
  });

  it('is false for a different object on the same host', () => {
    expect(isSameMedia('https://cdn.example/a.mp4?sig=1', 'https://cdn.example/b.mp4?sig=1')).toBe(
      false
    );
  });

  it('is false when either side is empty', () => {
    // There is no media to preserve a position within, so "same" would be a lie that
    // costs a seek into whatever loads next.
    expect(isSameMedia('', '')).toBe(false);
    expect(isSameMedia('https://cdn.example/a.mp4', '')).toBe(false);
    expect(isSameMedia(null, undefined)).toBe(false);
  });

  it('treats an unparseable value as equal only to itself', () => {
    // The fallback is the raw string, deliberately: it must still recognise an
    // unchanged source, and must never collapse two different bad values into one.
    expect(isSameMedia('::not a url::', '::not a url::')).toBe(true);
    expect(isSameMedia('::not a url::', '::also not::')).toBe(false);
  });
});
