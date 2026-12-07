/**
 * Filmstrip cue tests.
 *
 * The fixture is the real `thumbnails.vtt` shape from the deployed corpus asset:
 * one-second cues, bare JPEG filenames, index == floor(seconds).
 */

import { describe, expect, it } from 'vitest';
import { cueAt, cueImageUrl, parseFilmstripVtt } from '../filmstrip';

const BASE_URL =
  '/media/thumb/tenant/default/assets/01a039da15ba_41c207b56b10/representations/rep-b95d7e29/v1/thumbnails.vtt';

/** Build the corpus VTT shape for `count` one-second cues. */
function corpusVtt(count: number): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  const stamp = (seconds: number) =>
    `${pad(Math.floor(seconds / 3600))}:${pad(Math.floor(seconds / 60) % 60)}:${pad(seconds % 60)}.000`;
  const cues = Array.from({ length: count }, (_, i) =>
    [
      String(i + 1),
      `${stamp(i)} --> ${stamp(i + 1)}`,
      `Markets082324frame_.${String(i).padStart(7, '0')}.jpg`,
      '',
    ].join('\n')
  );
  return `WEBVTT\n\n${cues.join('\n')}`;
}

const FILMSTRIP = parseFilmstripVtt(corpusVtt(40), BASE_URL);

describe('parseFilmstripVtt', () => {
  it('parses one cue per second with its image', () => {
    expect(FILMSTRIP.cues).toHaveLength(40);
    expect(FILMSTRIP.cues[16]).toEqual({
      startMs: 16_000,
      endMs: 17_000,
      target: 'Markets082324frame_.0000016.jpg',
    });
  });

  it('accepts an hour component and a comma decimal separator', () => {
    const vtt = 'WEBVTT\n\n1\n01:02:03.500 --> 01:02:04,250\nframe.jpg\n';
    const parsed = parseFilmstripVtt(vtt, BASE_URL);
    expect(parsed.cues[0].startMs).toBe(3_723_500);
    expect(parsed.cues[0].endMs).toBe(3_724_250);
  });

  it('skips a cue with no payload rather than keeping an empty poster', () => {
    const vtt =
      'WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.000\n\n2\n00:00:01.000 --> 00:00:02.000\nb.jpg\n';
    expect(parseFilmstripVtt(vtt, BASE_URL).cues).toHaveLength(1);
  });

  it('returns an empty track for junk instead of throwing', () => {
    // A poster is an enhancement; a malformed track must not blank the card.
    expect(parseFilmstripVtt('not a vtt at all', BASE_URL).cues).toEqual([]);
    expect(parseFilmstripVtt('', BASE_URL).cues).toEqual([]);
  });

  it('keeps a sprite fragment verbatim when one is present', () => {
    // Media Lake emits whole JPEGs today, but stripping #xywh would silently
    // point a card at an entire sprite sheet.
    const vtt = 'WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.000\nsprite.jpg#xywh=0,0,160,90\n';
    expect(parseFilmstripVtt(vtt, BASE_URL).cues[0].target).toBe('sprite.jpg#xywh=0,0,160,90');
  });
});

describe('cueAt', () => {
  it('picks the nearest cue start, matching Omakase MarkerList', () => {
    // 16636 ms is 636 ms after cue 16 and 364 ms before cue 17, so 17 wins.
    expect(cueAt(FILMSTRIP, 16_636)?.target).toBe('Markets082324frame_.0000017.jpg');
  });

  it('picks the containing cue when the position is early within it', () => {
    expect(cueAt(FILMSTRIP, 16_200)?.target).toBe('Markets082324frame_.0000016.jpg');
  });

  it('prefers the earlier cue on an exact tie', () => {
    // The media has reached the earlier frame; the later one it has not.
    expect(cueAt(FILMSTRIP, 16_500)?.target).toBe('Markets082324frame_.0000016.jpg');
  });

  it('clamps to the first and last cue outside the track', () => {
    expect(cueAt(FILMSTRIP, 0)?.target).toBe('Markets082324frame_.0000000.jpg');
    expect(cueAt(FILMSTRIP, -5_000)?.target).toBe('Markets082324frame_.0000000.jpg');
    expect(cueAt(FILMSTRIP, 9_999_999)?.target).toBe('Markets082324frame_.0000039.jpg');
  });

  it('returns the cue itself so a caller can label the frame it rendered', () => {
    // The point of returning the cue rather than a URL: at 1 s granularity the
    // poster is up to 500 ms from the segment start, and the card says so.
    const cue = cueAt(FILMSTRIP, 16_636)!;
    expect(cue.startMs).toBe(17_000);
  });

  it('has no cue for an empty track', () => {
    expect(cueAt(parseFilmstripVtt('', BASE_URL), 1000)).toBeUndefined();
  });
});

describe('cueImageUrl', () => {
  it('resolves a bare filename against the VTT directory, not the page', () => {
    const cue = cueAt(FILMSTRIP, 16_636)!;
    expect(cueImageUrl(FILMSTRIP, cue)).toContain(
      '/representations/rep-b95d7e29/v1/Markets082324frame_.0000017.jpg'
    );
  });

  it('leaves an absolute cue target alone', () => {
    const filmstrip = parseFilmstripVtt(
      'WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.000\nhttps://cdn.example/f.jpg\n',
      BASE_URL
    );
    expect(cueImageUrl(filmstrip, filmstrip.cues[0])).toBe('https://cdn.example/f.jpg');
  });
});
