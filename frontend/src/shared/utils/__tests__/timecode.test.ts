/**
 * Timecode tests.
 *
 * The anchor case throughout is a real segment from the deployed corpus: the
 * transcript unit "Our top story today is stocks are rallying and bond yields
 * tumbling." at `startMs: 16636` on a 29.97 fps source (`frameCount: 42934`,
 * `durationSeconds: 1432.564` — consistent with exactly 30000/1001). It is the
 * case that exposed the `?? 25` fallback, so it is the case pinned hardest.
 */

import { describe, expect, it } from 'vitest';
import {
  frameRateFromFps,
  frameToMs,
  frameToSmpte,
  formatMediaPosition,
  formatMediaTime,
  formatSmpteTimecode,
  msToFrame,
  smpteToFrame,
} from '../timecode';

/**
 * 29.97 as the app resolves it by DEFAULT: drop-frame, because that is what the
 * deployed Omakase player renders and a card that disagreed with the player would
 * describe one instant two ways.
 */
const RATE_2997_DF = frameRateFromFps(29.97)!;
/** The same rate forced to non-drop-frame, for a source known to be NDF. */
const RATE_2997 = frameRateFromFps(29.97, { dropFrame: false })!;
const RATE_25 = frameRateFromFps(25)!;

describe('frameRateFromFps', () => {
  it('resolves 29.97 to the 30000/1001 rational, not the decimal', () => {
    expect(RATE_2997.numerator).toBe(30000);
    expect(RATE_2997.denominator).toBe(1001);
    expect(RATE_2997.nominal).toBe(30);
    expect(RATE_2997.value).toBeCloseTo(29.97003, 5);
  });

  it('reproduces the corpus asset frame count from duration', () => {
    // The asset reports frameCount 42934 over durationSeconds 1432.564. A count
    // is one more than the last zero-based index, so the rational is right when
    // the final frame is 42933 — the decimal 29.97 lands ~1.5 frames short over
    // this duration and would break the identity.
    expect(msToFrame(1432_564, RATE_2997) + 1).toBe(42934);
  });

  it('defaults to DROP-FRAME at 29.97, matching the player', () => {
    // Verified against the deployed Omakase player, which renders the moment at
    // 1425.694 s as 00:23:45;20 for this rate.
    expect(RATE_2997_DF.dropFrames).toBe(2);
    expect(RATE_2997.dropFrames).toBe(0);
  });

  it('uses 4 dropped frames at the 59.94 convention', () => {
    expect(frameRateFromFps(59.94)!.dropFrames).toBe(4);
  });

  it('never drops at 23.976, which has no drop-frame convention', () => {
    // Fractional, but ST 12-1 defines no correction for the 24-family, so
    // renumbering would be against nothing.
    expect(frameRateFromFps(23.976)!.dropFrames).toBe(0);
    expect(frameRateFromFps(23.976, { dropFrame: true })!.dropFrames).toBe(0);
  });

  it('never drops at an integer rate', () => {
    expect(frameRateFromFps(30)!.dropFrames).toBe(0);
    expect(frameRateFromFps(25)!.dropFrames).toBe(0);
  });

  it('treats integer rates as exact with no dropped frames', () => {
    expect(RATE_25.nominal).toBe(25);
    expect(RATE_25.dropFrames).toBe(0);
    expect(msToFrame(1000, RATE_25)).toBe(25);
  });

  it('accepts the string the probe actually reports', () => {
    // The technical map carries "29.97" as a STRING; a numeric-only read would
    // silently drop the rate and fall back to media time.
    expect(frameRateFromFps('29.97')).toEqual(RATE_2997_DF);
  });

  it('refuses to invent a rate', () => {
    expect(frameRateFromFps(undefined)).toBeUndefined();
    expect(frameRateFromFps(null)).toBeUndefined();
    expect(frameRateFromFps(0)).toBeUndefined();
    expect(frameRateFromFps(-30)).toBeUndefined();
    expect(frameRateFromFps('not a rate')).toBeUndefined();
  });
});

describe('formatSmpteTimecode', () => {
  it('agrees with the deployed player on a real moment', () => {
    // The cross-check that set the default. The player shows 00:23:45;20 for this
    // position at 29.97; two independent implementations of the ST 12-1 correction
    // landing on the same label is the strongest evidence available here.
    expect(formatSmpteTimecode(1_425_694, RATE_2997_DF)).toBe('00:23:45;20');
    // The same frame in non-drop-frame numbering, for contrast.
    expect(formatSmpteTimecode(1_425_694, RATE_2997)).toBe('00:23:44:08');
  });

  it('renders the corpus moment at its true frame', () => {
    // 16.636 s * 30000/1001 = 498.58 -> frame 498 -> 16 s and 18 frames.
    expect(msToFrame(16_636, RATE_2997)).toBe(498);
    expect(formatSmpteTimecode(16_636, RATE_2997)).toBe('00:00:16:18');
  });

  it('differs from the 25 fps fallback that was shipping', () => {
    // The bug this fixes: same millisecond, three frames out, and the error
    // grows with position.
    expect(formatSmpteTimecode(16_636, RATE_25)).toBe('00:00:16:15');
  });

  it('floors to the frame the position is inside', () => {
    const frame = msToFrame(16_636, RATE_2997);
    expect(frameToMs(frame, RATE_2997)).toBeLessThanOrEqual(16_636);
    expect(frameToMs(frame + 1, RATE_2997)).toBeGreaterThan(16_636);
  });

  it('separates frames with : for non-drop-frame and ; for drop-frame', () => {
    expect(formatSmpteTimecode(0, RATE_2997)).toBe('00:00:00:00');
    expect(formatSmpteTimecode(0, RATE_2997_DF)).toBe('00:00:00;00');
  });

  it('drifts behind wall clock in non-drop-frame, by design', () => {
    // Wall clock at the end of the corpus asset is 00:23:52.564, but a
    // non-drop-frame label counts 30 frames per labelled second while only
    // 29.97 elapse, so the label reads ~1.4 s earlier. That gap is the whole
    // reason drop-frame exists; asserting it keeps the two modes honest.
    expect(formatMediaTime(1432_564)).toBe('00:23:52.564');
    expect(formatSmpteTimecode(1432_564, RATE_2997)).toBe('00:23:51:03');
  });

  it('applies the SMPTE minute correction only in drop-frame', () => {
    // Stated in FRAMES, not wall clock, because that is where the modes diverge.
    // At 29.97 the minute boundary by LABEL is frame 1800 — wall-clock 60 s is
    // only frame 1798, still labelled 00:00:59 in both modes.
    const atFrame1798 = frameToMs(1798, RATE_2997);
    const atFrame1800 = frameToMs(1800, RATE_2997);

    expect(formatSmpteTimecode(atFrame1798, RATE_2997)).toBe('00:00:59:28');
    expect(formatSmpteTimecode(atFrame1798, RATE_2997_DF)).toBe('00:00:59;28');

    // Frame 1800 is where drop-frame skips labels 00 and 01.
    expect(formatSmpteTimecode(atFrame1800, RATE_2997)).toBe('00:01:00:00');
    expect(formatSmpteTimecode(atFrame1800, RATE_2997_DF)).toBe('00:01:00;02');
  });

  it('does not skip labels at the tenth minute', () => {
    // The exemption is what keeps drop-frame honest against wall clock.
    expect(formatSmpteTimecode(600_000, RATE_2997_DF)).toBe('00:10:00;00');
  });

  it('keeps drop-frame within a frame of wall clock over an hour', () => {
    const oneHour = 3_600_000;
    expect(formatSmpteTimecode(oneHour, RATE_2997_DF)).toBe('01:00:00;00');
    // Non-drop-frame drifts by ~3.6 s over the same hour, by design.
    expect(formatSmpteTimecode(oneHour, RATE_2997)).toBe('00:59:56:12');
  });

  it('offsets by first frame of media, in frame space', () => {
    // A 10:00:00:00 master start. Expressed in FRAMES because label space is
    // where FFOM lives: adding ten hours of milliseconds instead lands on
    // 09:59:40:19, since a non-drop-frame label drifts from wall clock.
    const ffomFrames = smpteToFrame('10:00:00:00', RATE_2997)!;
    expect(ffomFrames).toBe(1_080_000);
    expect(formatSmpteTimecode(16_636, RATE_2997, { ffomFrames })).toBe('10:00:16:18');
  });

  it('round-trips a timecode through smpteToFrame in both modes', () => {
    for (const rate of [RATE_2997, RATE_2997_DF, RATE_25]) {
      const separator = rate.dropFrames > 0 ? ';' : ':';
      const original = `01:23:45${separator}12`;
      const frame = smpteToFrame(original, rate)!;
      expect(frameToSmpte(frame, rate)).toBe(original);
    }
  });

  it('rejects a timecode it cannot parse rather than returning zero', () => {
    expect(smpteToFrame('nonsense', RATE_2997)).toBeUndefined();
    expect(smpteToFrame('00:00:00', RATE_2997)).toBeUndefined();
    // 30 frames is out of range at a nominal-30 rate (labels run 00..29).
    expect(smpteToFrame('00:00:00:30', RATE_2997)).toBeUndefined();
    expect(smpteToFrame('00:70:00:00', RATE_2997)).toBeUndefined();
  });

  it('treats absent or negative positions as zero rather than throwing', () => {
    expect(formatSmpteTimecode(null, RATE_2997)).toBe('00:00:00:00');
    expect(formatSmpteTimecode(undefined, RATE_2997)).toBe('00:00:00:00');
    expect(formatSmpteTimecode(Number.NaN, RATE_2997)).toBe('00:00:00:00');
    expect(formatSmpteTimecode(-1, RATE_2997)).toBe('00:00:00:00');
  });
});

describe('formatMediaTime', () => {
  it('renders milliseconds to three places, unrounded', () => {
    expect(formatMediaTime(16_636)).toBe('00:00:16.636');
    expect(formatMediaTime(16_636.9)).toBe('00:00:16.636');
  });

  it('pads every component', () => {
    expect(formatMediaTime(0)).toBe('00:00:00.000');
    expect(formatMediaTime(61_007)).toBe('00:01:01.007');
  });

  it('carries hours past the first', () => {
    expect(formatMediaTime(3_661_001)).toBe('01:01:01.001');
  });

  it('treats absent or negative positions as zero', () => {
    expect(formatMediaTime(null)).toBe('00:00:00.000');
    expect(formatMediaTime(-5)).toBe('00:00:00.000');
  });
});

describe('formatMediaPosition', () => {
  it('uses SMPTE when the asset has a frame rate', () => {
    expect(formatMediaPosition(16_636, RATE_2997)).toBe('00:00:16:18');
  });

  it('falls back to media time rather than a guessed rate', () => {
    // This is the audio case, and also the video-with-no-extracted-rate case:
    // milliseconds are true at any rate, invented frames are not.
    expect(formatMediaPosition(16_636, undefined)).toBe('00:00:16.636');
  });
});
