/**
 * Resolving a live-source asset: `accepts` includes `source/original` (the asset's only
 * representation), and `data.playback` is a TAMS descriptor whose API-base-relative
 * `url` is resolved against the API client's base. The viewer resolve
 * (`resolvePlayback`) asks the same in ONE call, so a live-source card never meets a 404
 * first, while every other asset still plays only a proxy.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
const baseUrl = vi.fn<() => string | null>(() => '/v1');
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    getApiBaseUrl: () => baseUrl(),
    api: { ...actual.api, post: (...args: unknown[]) => post(...args) },
  };
});

const {
  resolvePlayback,
  resolveSourcePlayback,
  SOURCE_PLAYBACK_ACCEPTS,
  tamsSeconds,
  toTamsTimestamp,
} = await import('../playback');

const ORIGIN = window.location.origin;

/** The resolve the assets service answers for a live-source asset. */
const resolved = (playback: Record<string, unknown> | undefined, purpose = 'source/original') => ({
  data: {
    purpose,
    representationId: 'rep-src',
    primaryComponentId: 'comp-src',
    components: [
      {
        componentId: 'comp-src',
        format: 'mp2t',
        location: { provider: 'source', delivery: 'tams', uri: 'source://store.example/s-1' },
      },
    ],
    ...(playback ? { playback } : {}),
  },
});

const LIVE = {
  kind: 'tams',
  live: true,
  url: 'media/tams/a-1/sources/s-1',
  origin: '1761200000:500000000',
  windowSeconds: 3600,
};

beforeEach(() => {
  post.mockReset();
  baseUrl.mockReturnValue('/v1');
});

describe('resolveSourcePlayback', () => {
  it('asks for source/original alongside the viewing proxy', async () => {
    post.mockResolvedValue(resolved(LIVE));
    await resolveSourcePlayback('a-1');

    expect(post).toHaveBeenCalledWith('assets/a-1/resolve', {
      accepts: ['proxy/viewing', 'source/original'],
    });
    expect(SOURCE_PLAYBACK_ACCEPTS).toContain('source/original');
  });

  it('a growing source plays a sliding window, against the same-origin API base', async () => {
    post.mockResolvedValue(resolved(LIVE));
    expect(await resolveSourcePlayback('a-1')).toEqual({
      kind: 'tams',
      live: true,
      url: `${ORIGIN}/v1/media/tams/a-1/sources/s-1`,
      load: { duration: 3600 },
      originSeconds: 1761200000.5,
    });
  });

  it('a range plays as its timerange, against an absolute API base', async () => {
    baseUrl.mockReturnValue('https://api.example.test/v1');
    post.mockResolvedValue(
      resolved({
        kind: 'tams',
        live: false,
        url: 'media/tams/a-1/sources/s-1',
        origin: '1761200000:0',
        timerange: '[1761200000:0_1761203600:0)',
      })
    );
    expect(await resolveSourcePlayback('a-1')).toMatchObject({
      live: false,
      url: 'https://api.example.test/v1/media/tams/a-1/sources/s-1',
      load: { timerange: '[1761200000:0_1761203600:0)' },
    });
  });

  it('answers null when the resolve carries no TAMS descriptor', async () => {
    post.mockResolvedValue(resolved(undefined));
    expect(await resolveSourcePlayback('a-1')).toBeNull();
    post.mockResolvedValue(resolved({ kind: 'hls', manifestUrl: 'x' }));
    expect(await resolveSourcePlayback('a-1')).toBeNull();
  });
});

describe('resolvePlayback (the viewer resolve)', () => {
  it('a live-source asset answers its TAMS source in the one call', async () => {
    post.mockResolvedValue(resolved(LIVE));
    const playback = await resolvePlayback('a-1', undefined, { tams: true });
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith('assets/a-1/resolve', {
      accepts: ['proxy/viewing', 'source/original'],
    });
    expect(playback).toMatchObject({
      url: `${ORIGIN}/v1/media/tams/a-1/sources/s-1`,
      format: 'tams',
      live: true,
      source: { load: { duration: 3600 } },
    });
  });

  it('a file whose original wins for want of a proxy is still "no proxy"', async () => {
    post.mockResolvedValue({
      data: {
        purpose: 'source/original',
        representationId: 'rep-orig',
        components: [{ componentId: 'c', format: 'mov', location: { signedUrl: 'https://x' } }],
      },
    });
    await expect(resolvePlayback('a-2', undefined, { tams: true })).rejects.toMatchObject({
      status: 404,
      code: 'REPRESENTATION_UNAVAILABLE',
    });
  });

  it('a caller that cannot play TAMS keeps the proxy-only resolve', async () => {
    // A cut with a proxy of its own answers the proxy AND the descriptor; this caller
    // gets the proxy's bytes, never the TAMS source URL.
    post.mockResolvedValue(resolved(LIVE, 'proxy/viewing'));
    const playback = await resolvePlayback('a-4');
    expect(post).toHaveBeenCalledWith('assets/a-4/resolve', { accepts: ['proxy/viewing'] });
    expect(playback.source).toBeUndefined();
    expect(playback.format).not.toBe('tams');
  });

  it('another purpose asks only for itself', async () => {
    post.mockResolvedValue({ data: { purpose: 'still/filmstrip', components: [] } });
    await resolvePlayback('a-3', 'still/filmstrip', { tams: true });
    expect(post).toHaveBeenCalledWith('assets/a-3/resolve', { accepts: ['still/filmstrip'] });
  });
});

describe('TAMS timestamps', () => {
  it('round-trip through seconds', () => {
    expect(tamsSeconds('10:500000000')).toBe(10.5);
    expect(tamsSeconds('nope')).toBeNull();
    expect(toTamsTimestamp(10.25)).toBe('10:250000000');
  });

  it('reads the part after the colon as a count of nanoseconds', () => {
    // TAMS writes `<seconds>:<nanoseconds>` without padding. Read as a decimal
    // fraction, `10:5` was 10.5 s and an origin at 10.006 s placed moments 594 ms late.
    expect(tamsSeconds('10:5')).toBeCloseTo(10.000000005, 9);
    expect(tamsSeconds('10:6000000')).toBeCloseTo(10.006, 9);
    expect(tamsSeconds('10:000000005')).toBeCloseTo(10.000000005, 9);
    expect(tamsSeconds('10:0')).toBe(10);
    expect(tamsSeconds('-0:500000000')).toBe(-0.5);
  });

  it('reads back what it writes, on a short nanosecond count too', () => {
    for (const seconds of [0, 10.006, 10.05, 10.5, 3599.999]) {
      expect(tamsSeconds(toTamsTimestamp(seconds))).toBeCloseTo(seconds, 6);
    }
    expect(toTamsTimestamp(10.006)).toBe('10:6000000');
  });
});
