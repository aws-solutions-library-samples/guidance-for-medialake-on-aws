/**
 * applySpanToTrim — a timeline span must land on the trim document exactly for
 * any valid span, regardless of where the previous range sat (each trim
 * command clamps against the other edge, so ordering matters).
 */

import { describe, expect, it } from 'vitest';
import { applySpan, createTrim } from '../trimModel';

describe('applySpan', () => {
  const base = createTrim(60_000);

  it('applies a span inside the current range', () => {
    const next = applySpan({ ...base, inMs: 0, outMs: 60_000 }, { startMs: 5_000, endMs: 20_000 });
    expect(next).toMatchObject({ inMs: 5_000, outMs: 20_000 });
  });

  it('applies a span entirely AFTER the current range', () => {
    const next = applySpan({ ...base, inMs: 0, outMs: 3_000 }, { startMs: 40_000, endMs: 50_000 });
    expect(next).toMatchObject({ inMs: 40_000, outMs: 50_000 });
  });

  it('applies a span entirely BEFORE the current range', () => {
    const next = applySpan(
      { ...base, inMs: 50_000, outMs: 60_000 },
      { startMs: 1_000, endMs: 2_000 }
    );
    expect(next).toMatchObject({ inMs: 1_000, outMs: 2_000 });
  });

  it('clamps a span that exceeds the source duration', () => {
    const next = applySpan(base, { startMs: 10_000, endMs: 90_000 });
    expect(next).toMatchObject({ inMs: 10_000, outMs: 60_000 });
  });

  it('clamps a negative start to zero', () => {
    const next = applySpan(base, { startMs: -5_000, endMs: 30_000 });
    expect(next).toMatchObject({ inMs: 0, outMs: 30_000 });
  });
});
