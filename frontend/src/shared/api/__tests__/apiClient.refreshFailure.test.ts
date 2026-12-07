import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  create: vi.fn((options: unknown) => {
    void options;
    return {};
  }),
}));
vi.mock('ky', () => ({
  default: Object.assign(vi.fn(), { create: mocks.create }),
  HTTPError: class HTTPError extends Error {},
  TimeoutError: class TimeoutError extends Error {},
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { initializeApiClient, resetApiClient } from '../apiClient';

describe('API client failed refresh flight', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetApiClient();
  });

  it('shares the refresh and notifies auth failure once for concurrent 401s', async () => {
    let rejectRefresh!: (error: Error) => void;
    const refreshTokens = vi.fn(
      () =>
        new Promise<string>((_resolve, reject) => {
          rejectRefresh = reject;
        })
    );
    const onAuthFailure = vi.fn();

    initializeApiClient({
      baseUrl: 'https://api.example.com',
      getAccessToken: vi.fn().mockResolvedValue('expired'),
      refreshTokens,
      onAuthFailure,
    });

    const options = mocks.create.mock.calls[0][0] as unknown as {
      hooks: {
        afterResponse: Array<
          (
            request: Request,
            options: Record<string, unknown>,
            response: Response
          ) => Promise<Response>
        >;
      };
    };
    const onResponse = options.hooks.afterResponse[0];
    const response = new Response(null, { status: 401 });
    const first = onResponse(new Request('https://api.example.com/a'), {}, response);
    const second = onResponse(new Request('https://api.example.com/b'), {}, response);

    expect(refreshTokens).toHaveBeenCalledOnce();
    rejectRefresh(new Error('refresh rejected'));
    await Promise.all([first, second]);

    expect(onAuthFailure).toHaveBeenCalledOnce();
  });
});

describe('API client refresh ownership', () => {
  it('ignores stale refresh failure after auth owner replacement', async () => {
    let rejectRefresh!: (error: Error) => void;
    let owner = 1;
    const onAuthFailure = vi.fn();

    initializeApiClient({
      baseUrl: 'https://api.example.com',
      getAccessToken: vi.fn().mockResolvedValue('expired'),
      refreshTokens: () =>
        new Promise<string>((_resolve, reject) => {
          rejectRefresh = reject;
        }),
      captureAuthRefreshOwner: () => owner,
      isAuthRefreshOwnerCurrent: (captured) => captured === owner,
      onAuthFailure,
    });

    const options = mocks.create.mock.calls[mocks.create.mock.calls.length - 1]![0] as unknown as {
      hooks: {
        afterResponse: Array<
          (
            request: Request,
            options: Record<string, unknown>,
            response: Response
          ) => Promise<Response>
        >;
      };
    };
    const pending = options.hooks.afterResponse[0](
      new Request('https://api.example.com/a'),
      {},
      new Response(null, { status: 401 })
    );

    owner = 2;
    rejectRefresh(new Error('stale refresh rejected'));
    await pending;

    expect(onAuthFailure).not.toHaveBeenCalled();
  });

  it('does not let an old client generation notify or retry after reinitialization', async () => {
    let rejectRefresh!: (error: Error) => void;
    const staleFailure = vi.fn();

    initializeApiClient({
      baseUrl: 'https://old.example.com',
      getAccessToken: vi.fn().mockResolvedValue('expired'),
      refreshTokens: () =>
        new Promise<string>((_resolve, reject) => {
          rejectRefresh = reject;
        }),
      onAuthFailure: staleFailure,
    });
    const oldOptions = mocks.create.mock.calls[
      mocks.create.mock.calls.length - 1
    ]![0] as unknown as {
      hooks: {
        afterResponse: Array<
          (
            request: Request,
            options: Record<string, unknown>,
            response: Response
          ) => Promise<Response>
        >;
      };
    };
    const pending = oldOptions.hooks.afterResponse[0](
      new Request('https://old.example.com/a'),
      {},
      new Response(null, { status: 401 })
    );

    initializeApiClient({
      baseUrl: 'https://new.example.com',
      getAccessToken: vi.fn().mockResolvedValue('current'),
      refreshTokens: vi.fn().mockResolvedValue('current'),
      onAuthFailure: vi.fn(),
    });
    rejectRefresh(new Error('old client failed'));
    await pending;

    expect(staleFailure).not.toHaveBeenCalled();
  });
});
