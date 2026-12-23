import { describe, expect, it } from 'vitest';
import { parseCopiesStats, showsCopiesOverview } from '../copiesStats';

describe('showsCopiesOverview', () => {
  it('is on for a declaration with a landing bucket', () => {
    expect(
      showsCopiesOverview({
        declaration: { landingBucket: { ingest: { connector: 'x', version: '1' } } },
      } as never)
    ).toBe(true);
  });

  it('is off for a declaration without one, and when there is no connector', () => {
    expect(showsCopiesOverview({ declaration: { declared: true } } as never)).toBe(false);
    expect(showsCopiesOverview({ declaration: { landingBucket: null } } as never)).toBe(false);
    expect(showsCopiesOverview(undefined)).toBe(false);
  });
});

const FULL = {
  copied: 1200,
  waiting: 4,
  failed: 1,
  bytesCopied: 734003200,
  lastEventAt: '2026-12-19T01:02:03Z',
  lastFullCheckAt: '2026-12-18T03:00:00Z',
};

describe('parseCopiesStats', () => {
  it('reads the block of the design, beside blocks of the type itself', () => {
    expect(parseCopiesStats({ files: { tracked: 9 }, copies: FULL })).toEqual(FULL);
  });

  it('leaves the optional fields null when the worker does not say them', () => {
    expect(parseCopiesStats({ copies: { copied: 0, waiting: 0, failed: 0 } })).toEqual({
      copied: 0,
      waiting: 0,
      failed: 0,
      bytesCopied: null,
      lastEventAt: null,
      lastFullCheckAt: null,
    });
  });

  it.each([
    ['no copies block', { files: {} }],
    ['an answer that is not an object', 'x'],
    ['null', null],
    ['a copies block that is a list', { copies: [] }],
    ['a missing count', { copies: { copied: 1, waiting: 0 } }],
    ['a count that is text', { copies: { copied: '1', waiting: 0, failed: 0 } }],
    ['a negative count', { copies: { copied: 1, waiting: -1, failed: 0 } }],
    ['a fractional count', { copies: { copied: 1.5, waiting: 0, failed: 0 } }],
  ])('is not known for %s, never zero', (_name, raw) => {
    expect(parseCopiesStats(raw)).toBeNull();
  });

  it('drops a time that does not parse and a size that is negative', () => {
    const parsed = parseCopiesStats({
      copies: { copied: 1, waiting: 0, failed: 0, bytesCopied: -5, lastEventAt: 'soon' },
    });
    expect(parsed?.bytesCopied).toBeNull();
    expect(parsed?.lastEventAt).toBeNull();
  });
});
