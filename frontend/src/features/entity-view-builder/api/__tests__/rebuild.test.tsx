/**
 * The rebuild hooks' CACHE behaviour.
 *
 * A separate file from the component suite because three of these claims are invisible from the
 * component's own assertions: what a mutation invalidates, what it SETS, and whether a non-404
 * read error is treated as "nothing there". A component test that watches the api mock sees the
 * request and not the consequence, and all three of these were mutation-proved to survive one.
 *
 * Each row drives the hook against a QueryClient this file owns, so the consequence is a value it
 * can read.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockDelete = vi.fn();
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      // The OPTIONS argument is forwarded deliberately. A mock that drops it makes any
      // assertion about request options vacuous, and `suppressGlobalError` on the candidate
      // read is exactly such an option — the kind of claim a stub silently erases.
      get: (url: string, options?: unknown) => mockGet(url, options),
      post: (url: string, body?: unknown) => mockPost(url, body),
      delete: (url: string) => mockDelete(url),
    },
  };
});

import { viewDraftKeys } from '../drafts';
import {
  rebuildKeys,
  useAcceptRebuild,
  useCreateRebuild,
  useDiscardRebuild,
  useRebuildCandidate,
} from '../rebuild';

function candidate() {
  return {
    entityTypeId: 'person',
    definition: { schemaVersion: '1', entityTypeId: 'person' },
    source: 'ai',
    comparedAgainst: 'draft',
    identical: false,
  };
}

function harness() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, wrapper };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockRejectedValue({ status: 404 });
  mockPost.mockResolvedValue({ data: candidate() });
  mockDelete.mockResolvedValue({ data: null });
});

describe('useRebuildCandidate', () => {
  it('maps a 404 to null, because "no rebuild waiting" is the common case', async () => {
    const { wrapper } = harness();
    const { result } = renderHook(() => useRebuildCandidate('person'), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toBeNull();
  });

  it('PROPAGATES a 403 rather than reading it as "nothing there"', async () => {
    // A permission failure and an absence are different facts. Swallowing the first would show an
    // author "no rebuild waiting" for a row they are simply not allowed to read, and the offer
    // beside it would be an offer they cannot take.
    mockGet.mockRejectedValue({ status: 403 });
    const { wrapper } = harness();
    const { result } = renderHook(() => useRebuildCandidate('person'), { wrapper });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.data).toBeUndefined();
  });

  it('PROPAGATES a transport error too', async () => {
    mockGet.mockRejectedValue(new Error('network down'));
    const { wrapper } = harness();
    const { result } = renderHook(() => useRebuildCandidate('person'), { wrapper });

    await waitFor(() => expect(result.current.isError).toBe(true));
  });

  it('does not fire for an empty entity type id', () => {
    const { wrapper } = harness();
    renderHook(() => useRebuildCandidate(''), { wrapper });

    expect(mockGet).not.toHaveBeenCalled();
  });

  it('does not fire when the caller DISABLES it', () => {
    // The gate `RebuildSection` uses for both a missing permission and a server refusal. Pinned
    // here rather than only at the component, because "no request was made" is a property of the
    // hook and a component test cannot distinguish it from a request whose result was ignored.
    const { wrapper } = harness();
    renderHook(() => useRebuildCandidate('person', { enabled: false }), { wrapper });

    expect(mockGet).not.toHaveBeenCalled();
  });

  it('SUPPRESSES the global error handler, because its 404 is the steady state', async () => {
    // Most views have no candidate, so without this every side-panel open reported
    // ENTITYVIEW-043 through the app's `[GlobalApiError]` channel — noise in the one place
    // someone looks when chasing a real failure. The error is still thrown and still handled;
    // it is just not announced globally.
    const { wrapper } = harness();
    const { result } = renderHook(() => useRebuildCandidate('person'), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith('entity-views/person/rebuild', {
      suppressGlobalError: true,
    });
  });
});

describe('useCreateRebuild', () => {
  it('writes the candidate into the cache so the panel renders without a second read', async () => {
    const { client, wrapper } = harness();
    const { result } = renderHook(() => useCreateRebuild(), { wrapper });

    await result.current.mutateAsync('person');

    expect(client.getQueryData(rebuildKeys.detail('person'))).toEqual(candidate());
  });

  it('does NOT invalidate the draft, because a rebuild changes nothing about it', async () => {
    // Invalidating it would put a spinner over the author's own work at the moment they asked to
    // LOOK at an alternative — and the AC's whole clause is that the draft is untouched.
    const { client, wrapper } = harness();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const { result } = renderHook(() => useCreateRebuild(), { wrapper });

    await result.current.mutateAsync('person');

    const invalidated = invalidate.mock.calls.map(([args]) => JSON.stringify(args?.queryKey));
    expect(invalidated).not.toContain(JSON.stringify(viewDraftKeys.detail('person')));
    expect(invalidate).not.toHaveBeenCalled();
  });
});

describe('useAcceptRebuild', () => {
  it('SETS the candidate to null rather than invalidating it', async () => {
    // The row is gone server-side, so a refetch would 404 and the panel would flicker through an
    // error state on the happy path.
    const { client, wrapper } = harness();
    client.setQueryData(rebuildKeys.detail('person'), candidate());
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', revision: 4 } });
    const { result } = renderHook(() => useAcceptRebuild(), { wrapper });

    await result.current.mutateAsync({ entityTypeId: 'person', revision: 3 });

    expect(client.getQueryData(rebuildKeys.detail('person'))).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('INVALIDATES the draft, which this write does change', async () => {
    const { client, wrapper } = harness();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', revision: 4 } });
    const { result } = renderHook(() => useAcceptRebuild(), { wrapper });

    await result.current.mutateAsync({ entityTypeId: 'person', revision: 3 });

    const invalidated = invalidate.mock.calls.map(([args]) => JSON.stringify(args?.queryKey));
    expect(invalidated).toContain(JSON.stringify(viewDraftKeys.detail('person')));
  });

  it('sends a null revision rather than omitting the field', async () => {
    // The server distinguishes "no revision" (create on absence) from a stale one. An omitted key
    // and an explicit null must not be two different requests from this client's point of view.
    const { wrapper } = harness();
    mockPost.mockResolvedValue({ data: { entityTypeId: 'person', revision: 1 } });
    const { result } = renderHook(() => useAcceptRebuild(), { wrapper });

    await result.current.mutateAsync({ entityTypeId: 'person' });

    expect(mockPost).toHaveBeenCalledWith('entity-views/person/rebuild/accept', { revision: null });
  });
});

describe('useDiscardRebuild', () => {
  it('clears the cache entry without touching the draft', async () => {
    const { client, wrapper } = harness();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    client.setQueryData(rebuildKeys.detail('person'), candidate());
    const { result } = renderHook(() => useDiscardRebuild(), { wrapper });

    await result.current.mutateAsync('person');

    expect(client.getQueryData(rebuildKeys.detail('person'))).toBeNull();
    expect(invalidate).not.toHaveBeenCalled();
  });

  it('encodes the entity type id, so a slug with a slash cannot escape the path', async () => {
    const { wrapper } = harness();
    const { result } = renderHook(() => useDiscardRebuild(), { wrapper });

    await result.current.mutateAsync('person/../assets');

    expect(mockDelete).toHaveBeenCalledWith('entity-views/person%2F..%2Fassets/rebuild');
  });
});
