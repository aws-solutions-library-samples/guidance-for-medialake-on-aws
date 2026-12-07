/**
 * formatTimestampFull — the tooltip companion to a shortened date.
 *
 * Pins the three things a caller depends on: seconds are present, the viewer's
 * timezone is NAMED (every timestamp on the wire is UTC, so without it a reader
 * cannot tell whose midnight a date near midnight belongs to), and invalid input
 * yields '' rather than "Invalid Date" — callers pass the result straight to
 * `title`, where an empty string simply renders no tooltip.
 */

import { describe, expect, it } from 'vitest';
import { formatTimestampFull } from '../format';

describe('formatTimestampFull', () => {
  it('includes seconds', () => {
    expect(formatTimestampFull('2026-08-22T20:28:46Z')).toMatch(/\d{1,2}:\d{2}:\d{2}/);
  });

  it('names the timezone, so a UTC value is not mistaken for local wall time', () => {
    const formatted = formatTimestampFull('2026-08-22T20:28:46Z');
    // Any zone designator: an abbreviation (PDT), a GMT offset (GMT+2), or UTC.
    expect(formatted).toMatch(/[A-Z]{2,5}$|GMT[+-]?\d*$|UTC$/);
  });

  it('renders the moment in the runtime timezone rather than echoing the input', () => {
    // Same instant, two spellings — one Z, one with an offset. Both must format
    // identically, which they only do if the value is converted rather than parsed
    // as wall-clock text.
    expect(formatTimestampFull('2026-08-22T20:28:46Z')).toBe(
      formatTimestampFull('2026-08-22T22:28:46+02:00')
    );
  });

  it('carries more information than the short date it annotates', () => {
    expect(formatTimestampFull('2026-08-22T20:28:46Z').length).toBeGreaterThan(
      'Aug 22, 2026'.length
    );
  });

  it.each([null, undefined, '', 'not-a-date'])('returns an empty string for %s', (value) => {
    // An empty `title` renders no tooltip, so callers need no guard.
    expect(formatTimestampFull(value as string | null | undefined)).toBe('');
  });
});
