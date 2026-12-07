/**
 * The format hint that keeps the player off its own detection path.
 *
 * What matters here is not the mapping table for its own sake — it is that a KNOWN format
 * never falls through to Omakase's probe chain (URL extension → `HEAD` → metadata read),
 * because a source whose format resolves to nothing renders as a black player. And the
 * inverse: an unknown value must return `undefined` rather than a guess, because
 * `fileFormatType` takes precedence over the library's own detection, so a wrong hint is
 * worse than no hint.
 */

import { describe, expect, it } from 'vitest';

import { canSkipMetadataResolution, toOmakaseFileFormat } from '../fileFormat';

describe('the formats this platform actually produces', () => {
  it('maps the viewing proxy to video MP4, not audio', () => {
    // `proxy/viewing` is an mp4 and `.mp4` is registered for BOTH MP4 (video/mp4) and
    // MP4_AUDIO (audio/mp4) in the library — which is precisely why the extension alone
    // is ambiguous and the HEAD request became load-bearing. Asserting video here is
    // asserting the disambiguation we are making on the platform's behalf.
    expect(toOmakaseFileFormat('mp4')).toBe('MP4');
  });

  it.each([
    ['mov', 'MOV'],
    ['mkv', 'MKV'],
    ['webm', 'WEBM'],
    ['m4v', 'MP4'],
    ['mp3', 'MP3'],
    ['wav', 'WAV'],
    ['flac', 'FLAC'],
    ['aac', 'AAC'],
    ['ogg', 'OGG'],
    ['m3u8', 'HLS'],
    ['mpd', 'DASH'],
  ])('maps %s → %s', (input, expected) => {
    expect(toOmakaseFileFormat(input)).toBe(expected);
  });

  it('treats a standalone m4a as AAC, not as an MP4 video track', () => {
    // MP4_AUDIO means "the audio track of an MP4 the video engine opened", which a
    // standalone .m4a is not.
    expect(toOmakaseFileFormat('m4a')).toBe('AAC');
  });
});

describe('it tolerates the shapes the field arrives in', () => {
  it.each(['MP4', ' mp4 ', '.mp4', '.MP4', 'Mp4'])('normalizes %s', (input) => {
    expect(toOmakaseFileFormat(input)).toBe('MP4');
  });
});

describe('absence and the unknown fall back to the library', () => {
  it.each([undefined, null, '', '   '])('returns undefined for %s', (input) => {
    expect(toOmakaseFileFormat(input)).toBeUndefined();
  });

  it('returns undefined for a format we do not assert', () => {
    // A hint takes PRECEDENCE over detection, so guessing here would make the player
    // commit to the wrong engine. Falling through is the safe answer.
    expect(toOmakaseFileFormat('avi')).toBeUndefined();
    expect(toOmakaseFileFormat('mxf')).toBeUndefined();
    expect(toOmakaseFileFormat('webp')).toBeUndefined();
    expect(toOmakaseFileFormat('pdf')).toBeUndefined();
  });

  it('never returns a value outside the library’s enum', () => {
    const allowed = new Set([
      'HLS',
      'DASH',
      'MP4',
      'MKV',
      'WEBM',
      'MOV',
      'MP3',
      'AAC',
      'WAV',
      'FLAC',
      'OGG',
    ]);
    for (const input of ['mp4', 'mov', 'mkv', 'webm', 'm4v', 'mp3', 'wav', 'flac', 'm4a']) {
      const resolved = toOmakaseFileFormat(input);
      expect(resolved && allowed.has(resolved)).toBe(true);
    }
  });
});

/**
 * `forceSkipMetadataResolution` removes the one request the library never cancels (see the
 * function's own doc). It is derived, not exposed, because the library fails outright when the
 * flag is set without what it replaces: no frame rate on video → "Could not infer frame rate",
 * no format → no engine. These pin the rule, so a caller can never produce a black player by
 * supplying one hint without the other.
 */
describe('canSkipMetadataResolution', () => {
  it('is true for a video format with a frame rate, in either shape the hook accepts', () => {
    expect(canSkipMetadataResolution('MP4', 25)).toBe(true);
    expect(canSkipMetadataResolution('MP4', '30000/1001')).toBe(true);
    expect(canSkipMetadataResolution('MOV', 24)).toBe(true);
  });

  it('is false for a video format with no frame rate — the flag would fail the load', () => {
    expect(canSkipMetadataResolution('MP4', undefined)).toBe(false);
    expect(canSkipMetadataResolution('MP4', '')).toBe(false);
  });

  it('is true for an audio format regardless of frame rate — the audio engine needs none', () => {
    for (const format of ['MP3', 'AAC', 'WAV', 'FLAC', 'OGG'] as const) {
      expect(canSkipMetadataResolution(format, undefined)).toBe(true);
    }
  });

  it('is false without a format — the probe is what picks the engine', () => {
    expect(canSkipMetadataResolution(undefined, 25)).toBe(false);
    expect(canSkipMetadataResolution(undefined, undefined)).toBe(false);
  });

  it('is false for adaptive manifests — their segments are small and the flag zeroes the init offset', () => {
    expect(canSkipMetadataResolution('HLS', 25)).toBe(false);
    expect(canSkipMetadataResolution('DASH', 25)).toBe(false);
  });
});
