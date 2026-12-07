/**
 * useOnboardingWriter — optimistic, and serialized.
 *
 * The settings PATCH is a non-atomic read-modify-write of the user's whole
 * settings item, so two onboarding writes in flight together lose one ("No
 * thanks" on a tour offer writes `offered` and `tours` back to back). These tests
 * pin: the cache updates immediately, the second PATCH waits for the first, an
 * early response does not clobber a still-queued optimistic patch, and a failed
 * write drops the optimistic claim by refetching.
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const patch = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { patch: (...a: unknown[]) => patch(...a) },
  meKeys: { detail: (k: string) => ['me', 'detail', k] },
}));
vi.mock('@/features/me/api/meHooks', () => ({ useSettings: () => ({ data: undefined }) }));

import { useOnboardingWriter } from '../onboardingProgress';

const KEY = ['me', 'detail', 'settings'];
let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  client.setQueryData(KEY, { onboarding: { tours: {}, offered: {} } });
  patch.mockReset();
});

describe('useOnboardingWriter', () => {
  it('serializes writes and keeps both optimistic patches', async () => {
    const first = deferred<{ data: unknown }>();
    const second = deferred<{ data: unknown }>();
    patch.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);

    const { result } = renderHook(() => useOnboardingWriter(), { wrapper });
    act(() => {
      result.current.markOffered('assets');
      result.current.saveTour('assets', { status: 'dismissed', version: 1 });
    });

    // Both are in the cache at once…
    const cached = client.getQueryData<{ onboarding: Record<string, Record<string, unknown>> }>(
      KEY
    );
    expect(cached?.onboarding.offered).toEqual({ assets: true });
    expect(cached?.onboarding.tours.assets).toMatchObject({ status: 'dismissed' });

    // …but only the first PATCH is on the wire.
    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    expect(patch.mock.calls[0][1]).toEqual({ onboarding: { offered: { assets: true } } });

    // The first response (which predates the tour write) must not erase it.
    await act(async () => {
      first.resolve({ data: { onboarding: { tours: {}, offered: { assets: true } } } });
    });
    await waitFor(() => expect(patch).toHaveBeenCalledTimes(2));
    expect(
      client.getQueryData<{ onboarding: Record<string, Record<string, unknown>> }>(KEY)?.onboarding
        .tours.assets
    ).toMatchObject({ status: 'dismissed' });

    // The last response is the server's truth and is applied.
    const final = {
      onboarding: {
        tours: { assets: { status: 'dismissed', version: 1 } },
        offered: { assets: true },
      },
    };
    await act(async () => {
      second.resolve({ data: final });
    });
    await waitFor(() => expect(client.getQueryData(KEY)).toEqual(final));
  });

  it('refetches settings when a write fails, dropping the optimistic claim', async () => {
    patch.mockRejectedValueOnce(Object.assign(new Error('nope'), { code: 'X' }));
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const { result } = renderHook(() => useOnboardingWriter(), { wrapper });
    act(() => result.current.markWelcomeSeen());
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: KEY }));
  });
});
