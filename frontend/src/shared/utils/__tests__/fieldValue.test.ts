/**
 * fieldValue — display formatting for loosely-typed metadata field values.
 *
 * The cases that matter are the ones where inference could make a value WRONG
 * rather than merely ugly: an opaque id regrouped as a number, a zero-padded
 * string re-based, a pixel dimension given a thousands separator that makes it
 * look like a different number.
 */
import { describe, it, expect } from 'vitest';
import {
  coerceFieldNumber,
  formatBitrate,
  formatBytes,
  formatFieldValue,
  formatSampleRate,
  humanizeFieldLabel,
} from '../fieldValue';

describe('humanizeFieldLabel', () => {
  it('turns wire keys into labels across casing conventions', () => {
    expect(humanizeFieldLabel('sample_rate')).toBe('Sample Rate');
    expect(humanizeFieldLabel('videoCodec')).toBe('Video Codec');
    expect(humanizeFieldLabel('frame-rate')).toBe('Frame Rate');
    expect(humanizeFieldLabel('codec')).toBe('Codec');
  });
});

describe('media-unit primitives', () => {
  it('formats bytes with binary units and no trailing zeros', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(300)).toBe('300 B');
    expect(formatBytes(612_000_000)).toBe('583.65 MB');
    expect(formatBytes(1_288_490_189)).toBe('1.2 GB');
    expect(formatBytes(1024)).toBe('1 KB');
  });

  it('signs a negative byte count instead of rendering NaN', () => {
    // `Math.log` of a negative is NaN, which used to produce the unit-less
    // `NaN undefined`. A corrupt size is worth surfacing as a signed number.
    expect(formatBytes(-1024)).toBe('-1 KB');
    expect(formatBytes(-300)).toBe('-300 B');
    expect(formatBytes(Number.NaN)).toBe('');
    expect(formatBytes(Number.POSITIVE_INFINITY)).toBe('');
  });

  it('keeps a sub-byte count in B instead of scaling it up', () => {
    // A fractional count has a negative log, which indexed behind the unit list
    // and divided by a negative power — `0.5` came out as `512 undefined`.
    expect(formatBytes(0.5)).toBe('0.5 B');
    expect(formatBytes(-0.5)).toBe('-0.5 B');
  });

  it('formats bitrate and sample rate in technical notation', () => {
    expect(formatBitrate(8_000_000)).toBe('8.0 Mbps');
    expect(formatBitrate(320_000)).toBe('320 kbps');
    expect(formatSampleRate(48_000)).toBe('48 kHz');
    expect(formatSampleRate(44_100)).toBe('44.1 kHz');
  });
});

describe('formatFieldValue', () => {
  it('returns empty for absent values so the caller owns its placeholder', () => {
    expect(formatFieldValue(null)).toBe('');
    expect(formatFieldValue(undefined)).toBe('');
    expect(formatFieldValue('   ')).toBe('');
  });

  it('groups plain numbers with the locale separator', () => {
    expect(formatFieldValue(1_048_576, 'frame_count')).toBe('1,048,576');
    expect(formatFieldValue(1234.5678, 'score')).toBe('1,234.568');
  });

  it('selects units from the field name', () => {
    expect(formatFieldValue(612_000_000, 'size_bytes')).toBe('583.65 MB');
    expect(formatFieldValue(8_000_000, 'bitrate')).toBe('8.0 Mbps');
    expect(formatFieldValue(8_000, 'bitrate_kbps')).toBe('8.0 Mbps');
    expect(formatFieldValue(320, 'maxBitrateKbps')).toBe('320 kbps');
    expect(formatFieldValue(8_000, 'bitrate')).toBe('8 kbps');
    expect(formatFieldValue(48_000, 'sampleRate')).toBe('48 kHz');
    expect(formatFieldValue(29.97, 'frame_rate')).toBe('29.97 fps');
    expect(formatFieldValue(30, 'fps')).toBe('30 fps');
  });

  it('leaves digit-for-digit integers ungrouped', () => {
    // `1,080` invites a double-take about whether it is the same number as the
    // 1080 in the probe output it is being compared against.
    expect(formatFieldValue(1080, 'height')).toBe('1080');
    expect(formatFieldValue(1920, 'pixel_width')).toBe('1920');
    expect(formatFieldValue(2026, 'year')).toBe('2026');
    expect(formatFieldValue(2026, 'release_year')).toBe('2026');
    expect(formatFieldValue(3, 'version')).toBe('3');
  });

  it('does not read a trailing "ms" out of a word that merely ends in it', () => {
    // `rms` is an audio level, not a millisecond count.
    expect(formatFieldValue(1200, 'rms')).toBe('1,200');
    expect(formatFieldValue(1200, 'duration_ms')).not.toBe('1,200');
  });

  it('recognises the camelCase millisecond suffix', () => {
    // The capital M is the word boundary, which is why this is matched
    // case-sensitively and separately from the `_ms` form.
    const camel = formatFieldValue(1200, 'latencyMs');
    expect(camel).not.toBe('1,200');
    expect(camel).toBe(formatFieldValue(1200, 'latency_ms'));
  });

  it('coerces only values that are genuinely quantities', () => {
    expect(coerceFieldNumber(42, 'frames')).toBe(42);
    expect(coerceFieldNumber('42', 'frames')).toBe(42);
    expect(coerceFieldNumber('1280x720', 'resolution')).toBeNull();
    expect(coerceFieldNumber('42', 'asset_id')).toBeNull(); // opaque token
    expect(coerceFieldNumber('0042', 'track')).toBeNull(); // padding is significant
    expect(coerceFieldNumber(Number.NaN, 'frames')).toBeNull();
    expect(coerceFieldNumber(null, 'frames')).toBeNull();
  });

  it('formats numeric strings, which every stringifying backend produces', () => {
    expect(formatFieldValue('612000000', 'size_bytes')).toBe('583.65 MB');
    expect(formatFieldValue('8000', 'bitrate_kbps')).toBe('8.0 Mbps');
    expect(formatFieldValue('1048576', 'frame_count')).toBe('1,048,576');
  });

  it('leaves opaque tokens and padded numbers alone', () => {
    // A digits-only id is a token, not a quantity.
    expect(formatFieldValue('1048576', 'asset_id')).toBe('1048576');
    expect(formatFieldValue('881234', 'runId')).toBe('881234');
    // A leading zero is significant — regrouping would change what is read.
    expect(formatFieldValue('00123', 'track')).toBe('00123');
    // Including behind a sign: `-0042` is as padded as `0042`.
    expect(formatFieldValue('-0042', 'offset')).toBe('-0042');
    expect(formatFieldValue('+0042', 'offset')).toBe('+0042');
  });

  it('does not re-date a token that happens to look like one', () => {
    // An opaque key returns before every inference, date detection included:
    // rewriting a code as `Aug 17, 2026` would change the string being quoted.
    expect(formatFieldValue('2026-08-17', 'batch_code')).toBe('2026-08-17');
    expect(formatFieldValue('2026-08-17', 'external_id')).toBe('2026-08-17');
    // A real date field still formats.
    expect(formatFieldValue('2026-08-17', 'created_at')).not.toBe('2026-08-17');
  });

  it('passes non-numeric strings through verbatim', () => {
    expect(formatFieldValue('H.264', 'codec')).toBe('H.264');
    expect(formatFieldValue('1280x720', 'resolution')).toBe('1280x720');
    expect(formatFieldValue('s3://bucket/key.mp4', 'uri')).toBe('s3://bucket/key.mp4');
  });

  it('renders booleans as words rather than as literals', () => {
    // i18n is stubbed to echo keys in this environment; the point is that a
    // boolean is translated rather than printed as `true`.
    expect(formatFieldValue(true, 'has_audio')).not.toBe('true');
    expect(formatFieldValue(false, 'has_audio')).not.toBe('false');
  });

  it('formats array elements under the same key', () => {
    expect(formatFieldValue([1024, 2048], 'size_bytes')).toBe('1 KB, 2 KB');
    expect(formatFieldValue(['a', 'b'], 'tags')).toBe('a, b');
    expect(formatFieldValue([], 'tags')).toBe('');
  });

  it('falls back to JSON for structures', () => {
    expect(formatFieldValue({ a: 1 }, 'raw')).toBe('{"a":1}');
  });
});

describe('formatFieldValue — empty structures', () => {
  it('shows an empty object as empty, not as "{}"', () => {
    expect(formatFieldValue({})).toBe('');
    expect(formatFieldValue({}, 'exif')).toBe('');
  });

  it('still renders a populated object', () => {
    expect(formatFieldValue({ make: 'X' })).toBe('{"make":"X"}');
  });

  it('shows an empty array as empty', () => {
    expect(formatFieldValue([])).toBe('');
  });
});
