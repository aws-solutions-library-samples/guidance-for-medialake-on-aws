/**
 * `expectedStatuses`: a status the caller reads as a normal answer is thrown to the caller but
 * does not reach the global error handler (no `[GlobalApiError]` log). Other statuses still do.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const captured = vi.hoisted(() => ({ beforeError: [] as unknown[] }));

vi.mock('ky', () => {
  class HTTPError extends Error {
    response: Response;
    request: Request;
    options: object;
    constructor(response: Response, request: Request, options: object) {
      super('HTTP Error');
      this.response = response;
      this.request = request;
      this.options = options;
    }
  }
  return {
    default: Object.assign(vi.fn(), {
      create: vi.fn((options: { hooks: { beforeError: unknown[] } }) => {
        captured.beforeError = options.hooks.beforeError;
        return {};
      }),
    }),
    HTTPError,
    TimeoutError: class TimeoutError extends Error {},
  };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { HTTPError } from 'ky';
import { initializeApiClient, resetApiClient } from '../apiClient';
import { ApiError } from '../errors';

const onError = vi.fn();

async function fail(status: number, options: object): Promise<unknown> {
  const response = new Response(JSON.stringify({}), { status });
  const request = new Request('https://api.example.test/me');
  const error = new (HTTPError as unknown as new (r: Response, q: Request, o: object) => Error)(
    response,
    request,
    options
  );
  const hook = captured.beforeError[0] as (e: Error) => Promise<Error>;
  return hook(error).catch((e: unknown) => e);
}

beforeEach(() => {
  vi.clearAllMocks();
  resetApiClient();
  initializeApiClient({
    baseUrl: 'https://api.example.test',
    getAccessToken: vi.fn().mockResolvedValue('t'),
    refreshTokens: vi.fn(),
    onAuthFailure: vi.fn(),
    onError,
  });
});

describe('expectedStatuses', () => {
  it('throws an expected status without telling the global handler', async () => {
    const thrown = await fail(404, { expectedStatuses: [404] });
    expect(thrown).toBeInstanceOf(ApiError);
    expect((thrown as ApiError).status).toBe(404);
    expect(onError).not.toHaveBeenCalled();
  });

  it('still reports a status that was not listed', async () => {
    const thrown = await fail(500, { expectedStatuses: [404] });
    expect((thrown as ApiError).status).toBe(500);
    expect(onError).toHaveBeenCalledTimes(1);
  });

  it('reports every status when nothing is listed', async () => {
    await fail(404, {});
    expect(onError).toHaveBeenCalledTimes(1);
  });
});
