/**
 * A deep link selects an entity nothing on the page has named: the hook resolves the id once
 * and remembers the name, so the chip reads `Entity: Warren Ashby`, not an id.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const fetchEntity = vi.fn();
vi.mock('@/features/entities/api', () => ({
  entityKeys: { detail: (id: string) => ['entities', 'detail', id] },
  fetchEntity: (id: string) => fetchEntity(id),
}));

import { rememberEntityNames, entityNameFor } from '../entityNames';
import { useSelectedEntityNames } from '../hooks/useSelectedEntityNames';

afterEach(cleanup);

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('useSelectedEntityNames', () => {
  it('resolves unknown ids and remembers their names', async () => {
    fetchEntity.mockImplementation(async (id: string) => ({ id, name: `Name of ${id}` }));
    renderHook(() => useSelectedEntityNames(['entity-a']), { wrapper: wrapper() });
    await waitFor(() => expect(entityNameFor('entity-a')).toBe('Name of entity-a'));
    expect(fetchEntity).toHaveBeenCalledWith('entity-a');
  });

  it('does not fetch ids the page already knows', async () => {
    fetchEntity.mockClear();
    rememberEntityNames([{ id: 'entity-known', name: 'Known' }]);
    renderHook(() => useSelectedEntityNames(['entity-known']), { wrapper: wrapper() });
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchEntity).not.toHaveBeenCalled();
  });

  it('leaves an id that cannot be resolved as it is', async () => {
    fetchEntity.mockClear();
    fetchEntity.mockRejectedValue(new Error('404'));
    renderHook(() => useSelectedEntityNames(['entity-gone']), { wrapper: wrapper() });
    await waitFor(() => expect(fetchEntity).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(entityNameFor('entity-gone')).toBeUndefined();
  });
});
