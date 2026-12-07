/**
 * Request/profile revision consistency on the client.
 *
 * The request is shaped from capabilities for one profile revision. If the profile was
 * republished, the route answers `409 PROFILE_REVISION_CHANGED`; the hook refreshes the
 * capabilities and retries ONCE with the current revision. A second conflict surfaces.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { createElement, type ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.fn();
const get = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    api: { post: (...a: unknown[]) => post(...a), get: (...a: unknown[]) => get(...a) },
  };
});
vi.mock('../capabilitiesSnapshot', () => ({
  readCapabilitiesSnapshot: () => undefined,
  writeCapabilitiesSnapshot: vi.fn(),
}));

import { ApiError } from '@/shared/api';
import { buildContentSearchBody, useContentSearch } from '../index';

const conflict = () =>
  new ApiError({
    status: 409,
    error: { code: 'PROFILE_REVISION_CHANGED', message: 'changed' },
  } as ConstructorParameters<typeof ApiError>[0]);

const page = { items: [], pagination: { hasMore: false, nextCursor: null, pageSize: 24 } };

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

const sort = { field: 'relevance', order: 'desc' } as const;

beforeEach(() => {
  post.mockReset();
  get.mockReset();
});

describe('buildContentSearchBody', () => {
  it('sends profileRevision when known, and omits it otherwise', () => {
    expect(buildContentSearchBody({ query: 'x' }, sort, 24, { profileRevision: 4 })).toMatchObject({
      profileRevision: 4,
    });
    expect(buildContentSearchBody({ query: 'x' }, sort, 24)).not.toHaveProperty('profileRevision');
  });
});

describe('useContentSearch revision conflicts', () => {
  it('refreshes capabilities and retries once with the current revision', async () => {
    post.mockRejectedValueOnce(conflict()).mockResolvedValueOnce({ data: page });
    get.mockResolvedValue({ data: { profile: { profileId: 'sp', revision: 5 } } });

    const { result } = renderHook(
      () => useContentSearch({ query: 'x' }, sort, 24, { profileId: 'sp', profileRevision: 4 }),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[0][1]).toMatchObject({ profileRevision: 4 });
    expect(post.mock.calls[1][1]).toMatchObject({ profileRevision: 5 });
    expect(get).toHaveBeenCalledWith('search/capabilities?profileId=sp', expect.anything());
  });

  it('surfaces a second conflict instead of looping', async () => {
    post.mockRejectedValue(conflict());
    get.mockResolvedValue({ data: { profile: { profileId: 'sp', revision: 5 } } });

    const { result } = renderHook(
      () => useContentSearch({ query: 'x' }, sort, 24, { profileId: 'sp', profileRevision: 4 }),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(post).toHaveBeenCalledTimes(2);
  });

  it('does not retry other errors', async () => {
    post.mockRejectedValue(new Error('boom'));
    const { result } = renderHook(
      () => useContentSearch({ query: 'x' }, sort, 24, { profileRevision: 4 }),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(post).toHaveBeenCalledTimes(1);
    expect(get).not.toHaveBeenCalled();
  });
});
