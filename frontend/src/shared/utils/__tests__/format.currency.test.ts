/**
 * formatCurrency — the ways a money formatter lies.
 *
 * The formatter already widened to six decimal places because rounding a
 * fraction-of-a-cent invocation to "$0.00" reads as free. These pin the same
 * hazard one order further down, which is the COMMON case for a single call: a
 * 6-in/2-out Nova Micro turn costs about $0.00000049 and rounded to "$0.000000"
 * on the deployed Models usage tab.
 */

import { describe, it, expect } from 'vitest';
import { formatCurrency } from '../format';

describe('formatCurrency', () => {
  it('renders an ordinary amount at six places', () => {
    expect(formatCurrency('1.5')).toBe('$1.500000');
  });

  it('keeps a sub-cent amount visible rather than rounding to $0.00', () => {
    expect(formatCurrency('0.000301')).toBe('$0.000301');
  });

  it('shows a real charge too small for six places as a bound, not as zero', () => {
    // $0.000000 asserts the call was free. It was not — it cost 49 nano-dollars.
    expect(formatCurrency('0.00000049')).toBe('< $0.000001');
  });

  it('still renders a genuine zero as zero', () => {
    // Zero is a true statement and must not become "< $0.000001", which would
    // claim a nonzero charge.
    expect(formatCurrency('0')).toBe('$0.000000');
    expect(formatCurrency(0)).toBe('$0.000000');
  });

  it('keeps the sign on a tiny credit', () => {
    expect(formatCurrency('-0.00000049')).toBe('> -$0.000001');
  });

  it('renders the exact boundary value normally', () => {
    expect(formatCurrency('0.000001')).toBe('$0.000001');
  });

  it('renders an amount that rounds UP to the last place, rather than bounding it', () => {
    // The bound belongs only to amounts the formatter would show as zero, and
    // rounding to six places happens at half the last digit. Comparing against
    // MONEY_EPSILON itself replaced these real, displayable figures with
    // "< $0.000001" — the same class of misreport the bound exists to prevent,
    // in the opposite direction.
    expect(formatCurrency('0.0000008')).toBe('$0.000001');
    expect(formatCurrency('0.0000005')).toBe('$0.000001');
    expect(formatCurrency('-0.0000008')).toBe('-$0.000001');
  });

  it('still bounds an amount just below the rounding threshold', () => {
    expect(formatCurrency('0.00000049')).toBe('< $0.000001');
  });

  it('respects a caller that asked for cents, without adding a bound', () => {
    // A caller asking for 2dp wants money rounded to cents; "< $0.01" on every
    // sub-cent row would be noise, not information.
    expect(
      formatCurrency('0.004', 'USD', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    ).toBe('$0.00');
  });

  it('returns empty for nothing, rather than a fabricated zero', () => {
    expect(formatCurrency(null)).toBe('');
    expect(formatCurrency(undefined)).toBe('');
    expect(formatCurrency('')).toBe('');
    expect(formatCurrency('not-a-number')).toBe('');
  });

  it('falls back to a plain decimal and the code for an unknown currency', () => {
    // A missing figure is worse than an unstyled one.
    expect(formatCurrency('1.5', 'XYZZY')).toBe('1.500000 XYZZY');
  });

  it('applies the bound in the fallback path too', () => {
    expect(formatCurrency('0.00000049', 'XYZZY')).toBe('< 0.000001 XYZZY');
  });
});

/**
 * Findings from code review, each verified against Intl before being fixed.
 */
describe('formatCurrency input validation', () => {
  it('rejects a partially-numeric string instead of showing the part that parsed', () => {
    // Number.parseFloat('1.25USD') is 1.25 and Number.isFinite accepts it, so a
    // corrupted cost value used to render as a plausible amount.
    expect(formatCurrency('1.25USD')).toBe('');
    expect(formatCurrency('12abc')).toBe('');
    expect(formatCurrency('$1.25')).toBe('');
    expect(formatCurrency('1,25')).toBe('');
  });

  it('still accepts the decimal forms a backend actually emits', () => {
    expect(formatCurrency('1.5')).toBe('$1.500000');
    expect(formatCurrency('.5')).toBe('$0.500000');
    expect(formatCurrency('-1.5')).toBe('-$1.500000');
    expect(formatCurrency('+1.5')).toBe('$1.500000');
    expect(formatCurrency('2')).toBe('$2.000000');
    // Exponent form, which a serialiser can produce for a very small rate.
    expect(formatCurrency('1e-7')).toBe('< $0.000001');
  });

  it('tolerates surrounding whitespace', () => {
    expect(formatCurrency('  1.5  ')).toBe('$1.500000');
  });
});

describe('formatCurrency decimal precision', () => {
  it('keeps every digit of a value beyond double precision', () => {
    // Parsed to a double this becomes 9007199254740994, changing the figure a
    // reader sees. The string is handed to Intl untouched.
    expect(formatCurrency('9007199254740993.000001')).toBe('$9,007,199,254,740,993.000001');
  });

  it('does not drift on a long decimal near the rendering boundary', () => {
    expect(formatCurrency('0.1234565')).toBe('$0.123457');
    expect(formatCurrency('0.1234564')).toBe('$0.123456');
  });
});

describe('formatCurrency partial fraction-digit options', () => {
  it('does not throw when only the maximum is given', () => {
    // min defaulted to 6 while max was 2, so Intl raised RangeError — and the
    // invalid-currency fallback reused the same bounds and threw again, so the
    // error escaped a function whose contract is to degrade to a plain string.
    expect(formatCurrency('1.5', 'USD', { maximumFractionDigits: 2 })).toBe('$1.50');
  });

  it('does not throw when only the minimum is given', () => {
    // "$1.50", not "$1.500000": a minimum is a floor, and the derived maximum only
    // permits more digits when the value has them.
    expect(formatCurrency('1.5', 'USD', { minimumFractionDigits: 2 })).toBe('$1.50');
    expect(formatCurrency('1.5000005', 'USD', { minimumFractionDigits: 2 })).toBe('$1.500001');
  });

  it('honours a minimum wider than the default', () => {
    expect(formatCurrency('1.5', 'USD', { minimumFractionDigits: 8 })).toBe('$1.50000000');
  });

  it('degrades rather than throwing for an unknown currency with a partial override', () => {
    // The point of the test: it returns a string at all. Two places because the
    // caller capped the maximum at two.
    expect(formatCurrency('1.5', 'XYZZY', { maximumFractionDigits: 2 })).toBe('1.50 XYZZY');
  });
});
