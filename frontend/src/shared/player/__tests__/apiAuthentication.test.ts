/**
 * The page-wide player authentication: the token on API requests only, read
 * synchronously from a cache that priming fills and API requests refresh.
 */
import { describe, expect, it, vi } from 'vitest';
import {
  createApiAuthentication,
  isApiUrl,
  resolveApiUrl,
  TOKEN_REFRESH_MS,
} from '../apiAuthentication';

const ORIGIN = 'https://app.test';

function setup(tokens: (string | null)[] = ['t1', 't2']) {
  let clock = 1_000_000;
  const getAccessToken = vi.fn(() => Promise.resolve(tokens.shift() ?? null));
  const auth = createApiAuthentication({
    apiBaseUrl: () => '/v1',
    getAccessToken,
    extraApiHeaders: { 'X-Origin-Verify': 'v' },
    origin: ORIGIN,
    now: () => clock,
  });
  return { auth, getAccessToken, tick: (ms: number) => (clock += ms) };
}

describe('createApiAuthentication', () => {
  it('adds the primed token to API requests', async () => {
    const { auth } = setup();
    await auth.prime();
    expect(auth.authentication.headers(`${ORIGIN}/v1/media/tams/a/flows/f`)).toEqual({
      headers: { 'X-Origin-Verify': 'v', Authorization: 'Bearer t1' },
    });
  });

  it('adds nothing to a presigned segment or any other origin', async () => {
    const { auth } = setup();
    await auth.prime();
    expect(
      auth.authentication.headers('https://bucket.s3.amazonaws.com/o.ts?X-Amz-Signature=s')
    ).toEqual({ headers: {} });
    expect(auth.authentication.headers(`${ORIGIN}/media/proxy/x.mp4`)).toEqual({ headers: {} });
  });

  it('priming within the refresh window reuses the token', async () => {
    const { auth, getAccessToken } = setup();
    await auth.prime();
    await auth.prime();
    expect(getAccessToken).toHaveBeenCalledTimes(1);
  });

  it('an API request after the window refreshes in the background', async () => {
    const { auth, getAccessToken, tick } = setup();
    await auth.prime();
    tick(TOKEN_REFRESH_MS);
    const url = `${ORIGIN}/v1/media/tams/a/flows/f/segments`;
    // This request still carries the token in hand; the next one the fresh one.
    expect(auth.authentication.headers(url).headers.Authorization).toBe('Bearer t1');
    await vi.waitFor(() => expect(getAccessToken).toHaveBeenCalledTimes(2));
    await Promise.resolve();
    expect(auth.authentication.headers(url).headers.Authorization).toBe('Bearer t2');
  });

  it('forgetting drops the token until the next prime', async () => {
    const { auth, getAccessToken } = setup(['old-user', 'new-user']);
    await auth.prime();
    auth.forget();
    const url = `${ORIGIN}/v1/media/tams/a/flows/f`;
    expect(auth.authentication.headers(url).headers.Authorization).toBeUndefined();
    await auth.prime();
    expect(getAccessToken).toHaveBeenCalledTimes(2);
    expect(auth.authentication.headers(url).headers.Authorization).toBe('Bearer new-user');
  });

  it('a refresh that started before forget does not bring the old token back', async () => {
    let resolve: (value: string) => void = () => {};
    const auth = createApiAuthentication({
      apiBaseUrl: () => '/v1',
      getAccessToken: () => new Promise<string>((r) => (resolve = r)),
      origin: ORIGIN,
    });
    const pending = auth.prime();
    auth.forget();
    resolve('old-user');
    await pending;
    expect(auth.authentication.headers(`${ORIGIN}/v1/x`).headers.Authorization).toBeUndefined();
  });

  it('a failed token read still lets the load go ahead, and is retried', async () => {
    let calls = 0;
    const auth = createApiAuthentication({
      apiBaseUrl: () => '/v1',
      getAccessToken: () => {
        calls += 1;
        return calls === 1 ? Promise.reject(new Error('refresh failed')) : Promise.resolve('t2');
      },
      origin: ORIGIN,
    });
    await expect(auth.prime()).resolves.toBeUndefined();
    const url = `${ORIGIN}/v1/media/tams/a/flows/f`;
    expect(auth.authentication.headers(url).headers.Authorization).toBeUndefined();
    await auth.prime(); // not cached as fetched: asked again
    expect(calls).toBe(2);
    expect(auth.authentication.headers(url).headers.Authorization).toBe('Bearer t2');
  });

  it('signed out sends no Authorization', async () => {
    const { auth } = setup([null]);
    await auth.prime();
    expect(auth.authentication.headers(`${ORIGIN}/v1/x`)).toEqual({
      headers: { 'X-Origin-Verify': 'v' },
    });
  });
});

describe('url helpers', () => {
  it('resolves an API-relative path against the base', () => {
    expect(resolveApiUrl('media/tams/a/sources/s', '/v1', ORIGIN)).toBe(
      `${ORIGIN}/v1/media/tams/a/sources/s`
    );
    expect(resolveApiUrl('https://x.test/y', '/v1', ORIGIN)).toBe('https://x.test/y');
  });

  it('knows an API URL', () => {
    expect(isApiUrl(`${ORIGIN}/v1/a`, '/v1', ORIGIN)).toBe(true);
    expect(isApiUrl(`${ORIGIN}/v2/a`, '/v1', ORIGIN)).toBe(false);
    expect(isApiUrl('https://other.test/v1/a', '/v1', ORIGIN)).toBe(false);
  });
});
