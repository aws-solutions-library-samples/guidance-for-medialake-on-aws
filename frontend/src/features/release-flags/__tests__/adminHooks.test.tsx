/**
 * The admin hooks read `GET config/release-flags` and write `PATCH config/release-flags`
 * (contract 2.2 and 2.3). After a write the list comes from the response.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockPatch = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: {
    get: (...args: unknown[]) => mockGet(...args),
    patch: (...args: unknown[]) => mockPatch(...args),
  },
}));

import { releaseFlagKeys, useReleaseFlagList, useUpdateReleaseFlags } from '../adminHooks';

const flag = (value: boolean) => ({
  key: 'alpha-flag',
  value,
  reason: 'STATIC' as const,
  variant: value ? ('on' as const) : ('off' as const),
  metadata: { default: false, owner: 'o', removeBy: '2099-01-01', description: 'd' },
});

let queryClient: QueryClient;
function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  mockGet.mockReset();
  mockPatch.mockReset();
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

describe('release flag admin hooks', () => {
  it('reads the list from config/release-flags, with no leading slash', async () => {
    mockGet.mockResolvedValue({ data: { flags: [flag(false)] } });
    const { result } = renderHook(() => useReleaseFlagList(), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(mockGet).toHaveBeenCalledWith('config/release-flags');
    expect(result.current.data).toEqual({ flags: [flag(false)] });
  });

  it('writes the body as given and puts the response into the list', async () => {
    mockGet.mockResolvedValue({ data: { flags: [flag(false)] } });
    mockPatch.mockResolvedValue({ data: { flags: [flag(true)] } });
    const list = renderHook(() => useReleaseFlagList(), { wrapper });
    await waitFor(() => expect(list.result.current.isSuccess).toBe(true));

    const update = renderHook(() => useUpdateReleaseFlags(), { wrapper });
    update.result.current.mutate({ flags: { 'alpha-flag': true } });

    await waitFor(() => expect(list.result.current.data).toEqual({ flags: [flag(true)] }));
    expect(mockPatch).toHaveBeenCalledWith('config/release-flags', {
      flags: { 'alpha-flag': true },
    });
    expect(queryClient.getQueryData(releaseFlagKeys.custom('admin'))).toEqual({
      flags: [flag(true)],
    });
  });
});
