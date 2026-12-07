/**
 * The request BODY shape of the bulk currency call.
 *
 * `api.post(url, body)` takes the body as its second argument. Passing
 * `{ json: refs }` — the ky option shape, which is only correct on `api.raw()` —
 * transmits a literal `"json"` key, and `CurrencyRequest` is `extra=forbid` with
 * `refs` required. So every call was refused with `400 refs: Field required` and
 * every currency chip on the pipelines list and the workflow header rendered
 * nothing at all. Confirmed live against a dev environment before the fix.
 *
 * `api/imports.ts` and `api/jobs.ts` both carry a comment saying this mistake was
 * already found in production on their routes; `api/currency.ts` was missed. A
 * comment is not a guard, so this is the guard.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  updateAvailabilityKeyOf,
  useTemplateUpdateAvailability,
  type UpdateAvailabilityRef,
} from '../api/updateAvailability';

const postMock = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', () => ({ api: { post: postMock, get: vi.fn() } }));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const REFS: UpdateAvailabilityRef[] = [
  { destination: 'pipelines', runtimeResourceId: 'pl-1' },
  { destination: 'prompts', runtimeResourceId: 'pr-2' },
];

describe('useTemplateUpdateAvailability request body', () => {
  beforeEach(() => {
    postMock.mockReset();
    postMock.mockResolvedValue({ data: { items: [] } });
  });

  it('sends refs at the top level of the body', async () => {
    const { result } = renderHook(() => useTemplateUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(postMock).toHaveBeenCalledTimes(1);
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('templates/update-availability');
    expect(body).toEqual({ refs: REFS });
  });

  it('splits more than 100 loaded resources into backend-safe batches', async () => {
    const refs = Array.from({ length: 101 }, (_, index) => ({
      destination: 'pipelines',
      runtimeResourceId: `pl-${index}`,
    }));
    postMock.mockImplementation((_url: string, body: { refs: UpdateAvailabilityRef[] }) =>
      Promise.resolve({
        data: {
          items: body.refs.map((ref) => ({ ...ref, status: 'current' })),
        },
      })
    );

    const { result } = renderHook(() => useTemplateUpdateAvailability(refs), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(postMock).toHaveBeenCalledTimes(2);
    expect(postMock.mock.calls.map(([, body]) => body.refs.length)).toEqual([100, 1]);
    expect(Object.keys(result.current.data ?? {})).toHaveLength(101);
  });

  it('does NOT wrap the body in a `json` key', async () => {
    // The literal regression. `extra=forbid` on the backend model means this is a
    // 400, not a tolerated extra.
    const { result } = renderHook(() => useTemplateUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const [, body] = postMock.mock.calls[0];
    expect(body).not.toHaveProperty('json');
    expect(Object.keys(body as object)).toEqual(['refs']);
  });

  it('sends the two fields UpdateAvailabilityRef requires and nothing else', async () => {
    // `destination` + `runtime_resource_id`, both required with min_length=1.
    // A ref missing `destination` is also a 400 — found while confirming the fix.
    const { result } = renderHook(() => useTemplateUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const [, body] = postMock.mock.calls[0];
    for (const ref of (body as { refs: UpdateAvailabilityRef[] }).refs) {
      expect(Object.keys(ref).sort()).toEqual(['destination', 'runtimeResourceId']);
    }
  });

  it('does not call the route at all with an empty page', async () => {
    // `refs` has min_length=1, so an empty list would be a 400 rather than an
    // empty answer.
    const { result } = renderHook(() => useTemplateUpdateAvailability([]), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(postMock).not.toHaveBeenCalled();
  });

  it('keys the returned map the way a row looks itself up', async () => {
    postMock.mockResolvedValue({
      data: {
        items: [
          { destination: 'pipelines', runtimeResourceId: 'pl-1', status: 'update_available' },
        ],
      },
    });
    const { result } = renderHook(() => useTemplateUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const key = updateAvailabilityKeyOf(REFS[0]);
    expect(result.current.data?.[key]?.status).toBe('update_available');
  });
});
