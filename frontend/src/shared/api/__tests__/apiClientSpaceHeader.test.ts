/**
 * The API client's `X-Space-Id` header: sent while a Space is open, nothing on root paths.
 * The header is the caller's claim; the server logs it when well formed and decides nothing on it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type BeforeRequest = (request: Request, options: object) => Promise<void> | void;
const captured = vi.hoisted(() => ({ hooks: [] as unknown[] }));

vi.mock('ky', () => {
  const instance = {};
  const mockKy = Object.assign(vi.fn(), {
    create: vi.fn((options: { hooks: { beforeRequest: unknown[] } }) => {
      captured.hooks = options.hooks.beforeRequest;
      return instance;
    }),
  });
  return {
    default: mockKy,
    HTTPError: class HTTPError extends Error {},
    TimeoutError: class TimeoutError extends Error {},
  };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { initializeApiClient, resetApiClient } from '../apiClient';
import {
  clearActiveSpaceId,
  getActiveSpaceId,
  setActiveSpaceId,
  SPACE_ID_HEADER,
} from '../activeSpace';

async function headersSentFor(options: object = {}, method = 'GET'): Promise<Headers> {
  const request = new Request('https://api.example.test/assets', {
    method,
    body: method === 'GET' ? undefined : '{}',
  });
  for (const hook of captured.hooks as BeforeRequest[]) await hook(request, options);
  return request.headers;
}

beforeEach(() => {
  resetApiClient();
  initializeApiClient({
    baseUrl: 'https://api.example.test',
    getAccessToken: vi.fn().mockResolvedValue('token'),
    refreshTokens: vi.fn(),
    onAuthFailure: vi.fn(),
    onError: vi.fn(),
  });
});

afterEach(() => {
  clearActiveSpaceId();
  resetApiClient();
});

describe('the header name', () => {
  it('is X-Space-Id', () => {
    expect(SPACE_ID_HEADER).toBe('X-Space-Id');
  });
});

describe('X-Space-Id on API requests', () => {
  it('is sent with the active Space id while a Space is open', async () => {
    setActiveSpaceId('agents');
    expect((await headersSentFor()).get('X-Space-Id')).toBe('agents');
  });

  it.each(['POST', 'PUT', 'PATCH', 'DELETE'])('is sent on %s, not only on GET', async (method) => {
    setActiveSpaceId('agents');
    expect((await headersSentFor({}, method)).get('X-Space-Id')).toBe('agents');
  });

  it('is also sent when the request skips auth', async () => {
    setActiveSpaceId('agents');
    expect((await headersSentFor({ skipAuth: true })).get('X-Space-Id')).toBe('agents');
  });

  it('is not sent on a root path, where no Space is active', async () => {
    expect((await headersSentFor()).has('X-Space-Id')).toBe(false);
  });

  it('is not sent after the Space is left', async () => {
    setActiveSpaceId('agents');
    clearActiveSpaceId('agents');
    expect((await headersSentFor()).has('X-Space-Id')).toBe(false);
  });

  it('follows the Space the user moved to', async () => {
    setActiveSpaceId('agents');
    setActiveSpaceId('library');
    expect((await headersSentFor()).get('X-Space-Id')).toBe('library');
  });
});

describe('the holder', () => {
  it('starts empty', () => {
    expect(getActiveSpaceId()).toBeNull();
  });

  it('is cleared by the Space that set it', () => {
    setActiveSpaceId('agents');
    clearActiveSpaceId('agents');
    expect(getActiveSpaceId()).toBeNull();
  });

  it('is not cleared by a Space that was already replaced', () => {
    setActiveSpaceId('agents');
    setActiveSpaceId('library');
    clearActiveSpaceId('agents'); // the old Space unmounts after the new one set its id
    expect(getActiveSpaceId()).toBe('library');
  });
});
