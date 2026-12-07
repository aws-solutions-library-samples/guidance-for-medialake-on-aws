/**
 * A live hour's scrub track in player time: the shift between the hour's timeline and
 * the load, and the filmstrip VTT rewritten by it with absolute managed frame targets.
 */

import { describe, expect, it } from 'vitest';
import { shiftThumbnailVtt, thumbnailOffsetSeconds } from '../liveSource';

const START = '1761200000000000000';
const VTT_URL =
  'https://app.example/media/thumb/tenant/t-1/assets/a-1/representations/rep-fs/thumbnails-0123456789abcdef.vtt';
const FRAMES = 'https://app.example/media/thumb/tenant/t-1/assets/a-1/representations/rep-fs/scrub';

const vtt = (...cues: Array<[string, string, string]>) =>
  ['WEBVTT', '', ...cues.flatMap(([from, to, target]) => [`${from} --> ${to}`, target, ''])].join(
    '\n'
  );

describe('thumbnailOffsetSeconds', () => {
  it("is the load's start in seconds after the timeline's start", () => {
    expect(thumbnailOffsetSeconds(1761200000, START)).toBe(0);
    expect(thumbnailOffsetSeconds(1761200600.5, START)).toBe(600.5);
    expect(thumbnailOffsetSeconds(1761199990, START)).toBe(-10);
  });

  it('is null until the load has started, or without a usable start', () => {
    expect(thumbnailOffsetSeconds(null, START)).toBeNull();
    expect(thumbnailOffsetSeconds(1761200000, null)).toBeNull();
    expect(thumbnailOffsetSeconds(1761200000, undefined)).toBeNull();
    expect(thumbnailOffsetSeconds(1761200000, 'soon')).toBeNull();
  });
});

describe('shiftThumbnailVtt', () => {
  it('shifts every cue by the offset and makes the targets absolute', () => {
    const text = vtt(
      ['00:10:00.000', '00:10:02.000', 'scrub/00600000.jpg'],
      ['01:00:02.000', '01:00:04.000', 'scrub/03602000.jpg']
    );
    expect(shiftThumbnailVtt(text, VTT_URL, 600)).toBe(
      vtt(
        ['00:00:00.000', '00:00:02.000', `${FRAMES}/00600000.jpg`],
        ['00:50:02.000', '00:50:04.000', `${FRAMES}/03602000.jpg`]
      )
    );
  });

  it('drops cues that end before the load and starts a straddling one at 0', () => {
    const text = vtt(
      ['00:00:00.000', '00:00:02.000', 'scrub/00000000.jpg'],
      ['00:00:02.000', '00:00:04.000', 'scrub/00002000.jpg'],
      ['00:00:04.000', '00:00:06.000', 'scrub/00004000.jpg']
    );
    expect(shiftThumbnailVtt(text, VTT_URL, 3)).toBe(
      vtt(
        ['00:00:00.000', '00:00:01.000', `${FRAMES}/00002000.jpg`],
        ['00:00:01.000', '00:00:03.000', `${FRAMES}/00004000.jpg`]
      )
    );
  });

  it('moves cues later when the load began before the timeline', () => {
    const text = vtt(['00:00:00.000', '00:00:02.000', 'scrub/00000000.jpg']);
    expect(shiftThumbnailVtt(text, VTT_URL, -1.5)).toBe(
      vtt(['00:00:01.500', '00:00:03.500', `${FRAMES}/00000000.jpg`])
    );
  });

  it('keeps an absolute target and yields an empty track for an empty one', () => {
    const absolute = 'https://app.example/media/thumb/other/00000000.jpg';
    expect(shiftThumbnailVtt(vtt(['00:00:10.000', '00:00:12.000', absolute]), VTT_URL, 10)).toBe(
      vtt(['00:00:00.000', '00:00:02.000', absolute])
    );
    expect(shiftThumbnailVtt('WEBVTT\n', VTT_URL, 10)).toBe('WEBVTT\n');
  });
});
