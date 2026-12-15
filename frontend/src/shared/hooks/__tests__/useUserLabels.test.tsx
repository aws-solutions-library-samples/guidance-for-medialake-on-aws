import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args) },
}));

import { useUserLabels } from '../useUserLabels';
import hookSource from '../useUserLabels.ts?raw';

function makeWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('useUserLabels (shared)', () => {
  beforeEach(() => {
    get.mockReset();
  });

  it('resolves names from reviews/directory with fallbacks', async () => {
    get.mockResolvedValue({
      data: {
        users: [
          { id: 'u1', displayName: 'Ada', email: 'ada@x.io' },
          { id: 'u2', displayName: '', email: 'bob@x.io' },
        ],
        teams: [{ id: 't1', name: 'Editors' }],
      },
    });
    const { result } = renderHook(() => useUserLabels(), { wrapper: makeWrapper() });
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(get).toHaveBeenCalledWith('reviews/directory');
    expect(result.current.resolveUser('u1')).toBe('Ada');
    expect(result.current.resolveUser('u2')).toBe('bob@x.io');
    expect(result.current.resolveUser('zzz')).toBe('zzz');
    expect(result.current.resolveUser(null)).toBe('—');
    expect(result.current.resolveTeam('t1')).toBe('Editors');
  });

  it('degrades to raw ids and flags failure when the lookup fails', async () => {
    get.mockRejectedValue({ status: 403 });
    const { result } = renderHook(() => useUserLabels(), { wrapper: makeWrapper() });
    await waitFor(() => expect(result.current.isReady).toBe(true));
    expect(result.current.usersFailed).toBe(true);
    expect(result.current.resolveUser('u1')).toBe('u1');
  });

  it('does not import from any feature', () => {
    expect(hookSource).not.toMatch(/features\//);
  });
});
