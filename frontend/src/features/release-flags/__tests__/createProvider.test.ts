/**
 * The OFREP provider is built with the options the contract asks for (section 5). The
 * provider class is mocked so the test reads the options it was given.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const ctor = vi.hoisted(() => vi.fn());
const api = vi.hoisted(() => ({
  baseUrl: '/v1' as string | null,
  token: 'tok-1' as string | null,
}));

vi.mock('@openfeature/ofrep-web-provider', () => ({
  OFREPWebProvider: class {
    constructor(options: unknown) {
      ctor(options);
    }
  },
}));
vi.mock('@/shared/api', () => ({
  getApiBaseUrl: () => api.baseUrl,
  getApiAccessToken: async () => api.token,
}));

import { createReleaseFlagsProvider, RELEASE_FLAGS_POLL_INTERVAL_MS } from '../createProvider';

interface CapturedOptions {
  baseUrl: string;
  pollInterval: number;
  cacheMode: string;
  disableVisibilityRefresh?: boolean;
  headersFactory: () => Promise<[string, string][]>;
  cacheKeyGenerator: (input: {
    url: string;
    auth?: string;
    domain?: string;
    targetingKey?: string;
    context: Record<string, unknown>;
  }) => string;
}

function options(): CapturedOptions {
  return ctor.mock.calls[0][0] as CapturedOptions;
}

beforeEach(() => {
  ctor.mockReset();
  api.baseUrl = '/v1';
  api.token = 'tok-1';
});

describe('createReleaseFlagsProvider', () => {
  it('points at the config service under the API base', () => {
    api.baseUrl = 'https://api.example.test/v1';
    createReleaseFlagsProvider();
    expect(options().baseUrl).toBe('https://api.example.test/v1/config');
  });

  it('adds no double slash when the API base ends in one', () => {
    api.baseUrl = 'https://api.example.test/v1/';
    createReleaseFlagsProvider();
    expect(options().baseUrl).toBe('https://api.example.test/v1/config');
  });

  it('uses the same-origin /v1 base when the API client has none', () => {
    api.baseUrl = null;
    createReleaseFlagsProvider();
    expect(options().baseUrl).toBe('/v1/config');
  });

  it('sends the current access token as a bearer header, read fresh each time', async () => {
    createReleaseFlagsProvider();
    await expect(options().headersFactory()).resolves.toEqual([['Authorization', 'Bearer tok-1']]);

    api.token = 'tok-2';
    await expect(options().headersFactory()).resolves.toEqual([['Authorization', 'Bearer tok-2']]);
  });

  it('sends no header when there is no token', async () => {
    api.token = null;
    createReleaseFlagsProvider();
    await expect(options().headersFactory()).resolves.toEqual([]);
  });

  it('keeps the token out of the cache key, so a rotated token reuses the saved copy', () => {
    createReleaseFlagsProvider();
    const key = (auth: string) =>
      options().cacheKeyGenerator({ url: '/v1/config', auth, context: {} });

    expect(key('Bearer tok-1')).toBe(key('Bearer tok-2'));
    expect(key('Bearer tok-1')).not.toContain('tok-1');
  });

  it('keeps the cache of one API base apart from another', () => {
    createReleaseFlagsProvider();
    const key = (url: string) => options().cacheKeyGenerator({ url, context: {} });
    expect(key('https://a.example.test/v1/config')).not.toBe(
      key('https://b.example.test/v1/config')
    );
  });

  it('polls every 60 seconds, shows the saved copy first, and keeps the tab-visible refresh on', () => {
    createReleaseFlagsProvider();
    expect(RELEASE_FLAGS_POLL_INTERVAL_MS).toBe(60_000);
    expect(options().pollInterval).toBe(60_000);
    expect(options().cacheMode).toBe('local-cache-first');
    expect(options().disableVisibilityRefresh).not.toBe(true);
  });
});
