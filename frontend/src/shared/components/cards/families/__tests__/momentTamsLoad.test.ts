/** A moment on a live-source asset loads the store from its own in point. */
import { describe, expect, it } from 'vitest';
import { MOMENT_TAMS_SECONDS, momentTamsLoad } from '../momentTams';

describe('momentTamsLoad', () => {
  it('starts at the in point, in flow time', () => {
    expect(momentTamsLoad(1761200000, 90_500)).toEqual({
      timerange: `[1761200090:500000000_${1761200090 + MOMENT_TAMS_SECONDS}:500000000)`,
    });
  });

  it('a moment with no in point starts at the asset', () => {
    expect(momentTamsLoad(1761200000.25, undefined).timerange).toMatch(/^\[1761200000:250000000_/);
  });
});
