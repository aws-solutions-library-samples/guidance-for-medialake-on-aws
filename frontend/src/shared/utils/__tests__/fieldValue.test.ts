/**
 * fieldValue — display formatting keyed on a field's catalog type and unit.
 *
 * The cases that matter are the ones where a guess could make a value WRONG rather than merely
 * ugly: a string regrouped as a number or re-dated, a zero-padded string re-based, a pixel
 * dimension given a thousands separator that makes it look like a different number. No case
 * here depends on a field's name: the same value under any name reads the same.
 */
import { describe, it, expect } from 'vitest';
import { FIELD_UNITS, type FieldUnit } from '@/features/schema/jobs';
import {
  coerceFieldNumber,
  formatBitrate,
  formatBytes,
  formatFieldNumber,
  formatFieldValue,
  formatSampleRate,
  humanizeFieldLabel,
} from '../fieldValue';

const number = (unit?: FieldUnit): { type: string; unit: FieldUnit | null } => ({
  type: 'number',
  unit: unit ?? null,
});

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

  it('groups a number with no unit, and a value with no format', () => {
    expect(formatFieldValue(1_048_576, number())).toBe('1,048,576');
    expect(formatFieldValue(1234.5678)).toBe('1,234.568');
    expect(formatFieldValue(8_000_000)).toBe('8,000,000');
  });

  it('formats each unit once', () => {
    expect(formatFieldValue(612_000_000, number('bytes'))).toBe('583.65 MB');
    expect(formatFieldValue(8_000_000, number('bps'))).toBe('8.0 Mbps');
    expect(formatFieldValue(8_000, number('kbps'))).toBe('8.0 Mbps');
    expect(formatFieldValue(320, number('kbps'))).toBe('320 kbps');
    expect(formatFieldValue(48_000, number('Hz'))).toBe('48 kHz');
    expect(formatFieldValue(29.97, number('fps'))).toBe('29.97 fps');
    expect(formatFieldValue(30, number('fps'))).toBe('30 fps');
    expect(formatFieldValue(64, number('seconds'))).toBe(formatFieldNumber(64, 'seconds'));
    expect(formatFieldValue(64, number('seconds'))).not.toBe('64');
    expect(formatFieldValue(1200, number('ms'))).toBe('1.2s');
    expect(formatFieldValue(1080, number('px'))).toBe('1080');
    expect(formatFieldValue(-23.4, number('LUFS'))).toBe('-23.4');
    expect(formatFieldValue(2026, number('plain'))).toBe('2026');
  });

  it('formats every unit of the closed set', () => {
    for (const unit of FIELD_UNITS) {
      expect(formatFieldNumber(1500, unit)).not.toBe('');
    }
  });

  it('reads the unit, not the name: the same value under any name reads the same', () => {
    // A field called `weight` with unit bytes is a size; one called `bitrate` with no unit is
    // a grouped number.
    expect(formatFieldValue(612_000_000, { type: 'integer', unit: 'bytes' })).toBe('583.65 MB');
    expect(formatFieldValue(8_000_000, { type: 'integer', unit: null })).toBe('8,000,000');
  });

  it('leaves digit-for-digit integers ungrouped under px and plain', () => {
    // `1,080` invites a double-take about whether it is the same number as the 1080 in the
    // probe output it is being compared against.
    expect(formatFieldValue(1080, number('px'))).toBe('1080');
    expect(formatFieldValue(1920, number('plain'))).toBe('1920');
    expect(formatFieldValue(3, number('plain'))).toBe('3');
  });

  it('coerces only values that are genuinely quantities', () => {
    expect(coerceFieldNumber(42)).toBe(42);
    expect(coerceFieldNumber('42')).toBe(42);
    expect(coerceFieldNumber('1280x720')).toBeNull();
    expect(coerceFieldNumber('0042')).toBeNull(); // padding is significant
    expect(coerceFieldNumber(Number.NaN)).toBeNull();
    expect(coerceFieldNumber(null)).toBeNull();
  });

  it('reads a stringified number only for a number or integer field', () => {
    expect(formatFieldValue('612000000', number('bytes'))).toBe('583.65 MB');
    expect(formatFieldValue('8000', number('kbps'))).toBe('8.0 Mbps');
    expect(formatFieldValue('1048576', { type: 'integer' })).toBe('1,048,576');
    // The same text on a string field, or on a value with no field, is shown as written.
    expect(formatFieldValue('1048576', { type: 'string' })).toBe('1048576');
    expect(formatFieldValue('612000000')).toBe('612000000');
  });

  it('keeps a leading zero and a signed pad on a number field', () => {
    expect(formatFieldValue('00123', number())).toBe('00123');
    expect(formatFieldValue('-0042', number())).toBe('-0042');
    expect(formatFieldValue('+0042', number())).toBe('+0042');
  });

  it('shows a string field as written, whatever it looks like', () => {
    expect(formatFieldValue('00123', { type: 'string' })).toBe('00123');
    expect(formatFieldValue('2026-08-17', { type: 'string' })).toBe('2026-08-17');
    expect(formatFieldValue('881234', { type: 'string' })).toBe('881234');
  });

  it('draws a date or datetime field by its type', () => {
    expect(formatFieldValue('2026-08-17', { type: 'date' })).not.toBe('2026-08-17');
    expect(formatFieldValue('2026-08-17T10:30:00Z', { type: 'datetime' })).not.toBe(
      '2026-08-17T10:30:00Z'
    );
    // A date field holding text that is not a date is shown as written.
    expect(formatFieldValue('sometime in May', { type: 'date' })).toBe('sometime in May');
  });

  it('does not date a string with no field', () => {
    expect(formatFieldValue('2026-08-17')).toBe('2026-08-17');
  });

  it('passes non-numeric strings through verbatim', () => {
    expect(formatFieldValue('H.264')).toBe('H.264');
    expect(formatFieldValue('1280x720')).toBe('1280x720');
    expect(formatFieldValue('s3://bucket/key.mp4')).toBe('s3://bucket/key.mp4');
  });

  it('renders booleans as words rather than as literals', () => {
    // i18n is stubbed to echo keys in this environment; the point is that a
    // boolean is translated rather than printed as `true`.
    expect(formatFieldValue(true)).not.toBe('true');
    expect(formatFieldValue(false)).not.toBe('false');
  });

  it('formats array items by the unit of the field', () => {
    expect(formatFieldValue([1024, 2048], number('bytes'))).toBe('1 KB, 2 KB');
    expect(formatFieldValue(['a', 'b'])).toBe('a, b');
    expect(formatFieldValue([])).toBe('');
  });

  it('falls back to JSON for structures', () => {
    expect(formatFieldValue({ a: 1 })).toBe('{"a":1}');
  });
});

describe('formatFieldValue — empty structures', () => {
  it('shows an empty object as empty, not as "{}"', () => {
    expect(formatFieldValue({})).toBe('');
  });

  it('still renders a populated object', () => {
    expect(formatFieldValue({ make: 'X' })).toBe('{"make":"X"}');
  });

  it('shows an empty array as empty', () => {
    expect(formatFieldValue([])).toBe('');
  });
});
