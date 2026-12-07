import { describe, expect, it } from 'vitest';
import { labelGutterFor } from '../labelGutter';

describe('labelGutterFor', () => {
  it('keeps the 96px gutter for short labels', () => {
    expect(labelGutterFor(['Assets', 'Audit', 'Search'])).toBe(96);
  });

  it('widens for a long domain name instead of clipping it', () => {
    // Regression (test deployment, QA): "Platform operations" was cut to "atform operations".
    const gutter = labelGutterFor(['Assets', 'Platform operations']);
    expect(gutter).toBeGreaterThan(96);
    expect(gutter).toBeGreaterThanOrEqual(Math.ceil('Platform operations'.length * 6.4) + 12);
  });

  it('is capped so the plot keeps its room', () => {
    expect(labelGutterFor(['x'.repeat(200)])).toBe(168);
  });

  it('handles no rows', () => {
    expect(labelGutterFor([])).toBe(96);
  });
});
