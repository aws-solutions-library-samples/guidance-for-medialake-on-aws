/**
 * The telemetry emitters' contract: never block, never surface, never throw.
 *
 * A click emitter that awaited a POST before navigating would make analytics a latency tax on
 * every result open, and a rejected promise from a fire-and-forget call is an unhandled rejection
 * in the console. Both are the kind of thing that only shows up under a real network, so both are
 * pinned here.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
vi.mock('@/shared/api', () => ({ api: { post: (...args: unknown[]) => post(...args) } }));

const info = vi.fn();
vi.mock('@/utils/logger', () => ({ logger: { info: (...a: unknown[]) => info(...a) } }));

import {
  newImpressionId,
  recordClick,
  recordImpression,
  resetSearchSession,
  searchSessionId,
} from '../api/telemetry';

beforeEach(() => {
  post.mockReset();
  post.mockResolvedValue(undefined);
  info.mockClear();
});
afterEach(() => vi.clearAllMocks());

describe('newImpressionId', () => {
  it('mints a distinct id each time', () => {
    expect(newImpressionId()).not.toBe(newImpressionId());
  });
});

describe('recordImpression', () => {
  it('posts to the telemetry route with the impression kind', () => {
    recordImpression({ impressionId: 'i1', rows: [{ docId: 'd0', position: 0 }] });
    expect(post).toHaveBeenCalledWith(
      'search/telemetry',
      expect.objectContaining({ kind: 'impression', impressionId: 'i1' })
    );
  });

  it('returns void rather than a promise, so no caller can await it', () => {
    // The type says so; this pins the runtime shape too, because an `await` on a returned
    // promise is exactly how a fire-and-forget call becomes a blocking one.
    expect(recordImpression({ impressionId: 'i1', rows: [] })).toBeUndefined();
  });
});

describe('recordClick', () => {
  it('posts with the click kind and its position', () => {
    recordClick({ impressionId: 'i1', docId: 'd1', position: 3 });
    expect(post).toHaveBeenCalledWith(
      'search/telemetry',
      expect.objectContaining({ kind: 'click', docId: 'd1', position: 3 })
    );
  });

  it('does not block the caller', () => {
    expect(recordClick({ impressionId: 'i1', docId: 'd1', position: 0 })).toBeUndefined();
  });
});

describe('a failed write costs the event and nothing else', () => {
  it('swallows a rejection instead of leaving an unhandled one', async () => {
    post.mockRejectedValue(new Error('offline'));
    expect(() => recordImpression({ impressionId: 'i1', rows: [] })).not.toThrow();
    // Let the rejection settle; an unhandled rejection would fail the suite here.
    await Promise.resolve();
    await Promise.resolve();
    expect(info).toHaveBeenCalledWith(
      'Recording search telemetry failed',
      expect.objectContaining({ kind: 'impression' })
    );
  });

  it('logs at info, not error', async () => {
    // The user's search worked. `error` would also fill the console on every page load during a
    // telemetry outage, training everyone to ignore it.
    post.mockRejectedValue(new Error('offline'));
    recordClick({ impressionId: 'i1', docId: 'd1', position: 0 });
    await Promise.resolve();
    await Promise.resolve();
    expect(info).toHaveBeenCalledOnce();
  });

  it('swallows a SYNCHRONOUS throw from the client too', () => {
    // `.catch()` only sees a rejected promise. A misconfigured client or a missing session can
    // make `api.post` throw synchronously, and this is called from an effect and from a click
    // handler — so an uncaught synchronous throw would propagate into the render that called it
    // and take down the results page over a bookkeeping write.
    post.mockImplementation(() => {
      throw new Error('client misconfigured');
    });
    expect(() => recordClick({ impressionId: 'i1', docId: 'd1', position: 0 })).not.toThrow();
    expect(info).toHaveBeenCalledWith(
      'Recording search telemetry failed',
      expect.objectContaining({ kind: 'click' })
    );
  });
});

describe('searchSessionId', () => {
  beforeEach(() => resetSearchSession());

  it('is stable within a tab, so consecutive searches form one chain', () => {
    expect(searchSessionId()).toBe(searchSessionId());
  });

  it('survives a reload by living in sessionStorage', () => {
    // The whole reason it is not a module variable: refreshing and trying different words is
    // exactly the reformulation worth measuring, and a module variable loses it.
    const first = searchSessionId();
    expect(sessionStorage.getItem('ml.searchSessionId')).toBe(first);
  });

  it('mints a new chain once the session is cleared', () => {
    const first = searchSessionId();
    resetSearchSession();
    expect(searchSessionId()).not.toBe(first);
  });

  it('still returns a stable id when sessionStorage throws', () => {
    // Some privacy modes make `sessionStorage` access throw outright. A telemetry helper must
    // never be the reason a search page fails to render, and a chain is better than no chain.
    const original = Object.getOwnPropertyDescriptor(window, 'sessionStorage');
    Object.defineProperty(window, 'sessionStorage', {
      configurable: true,
      get() {
        throw new Error('denied');
      },
    });
    try {
      const id = searchSessionId();
      expect(id).toBeTruthy();
      expect(searchSessionId()).toBe(id);
    } finally {
      if (original) Object.defineProperty(window, 'sessionStorage', original);
      resetSearchSession();
    }
  });
});
