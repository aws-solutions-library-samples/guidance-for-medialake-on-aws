/**
 * The list and facet reads send metadata field filters and the sort to the server.
 *
 * A field filter is `field.<name>=<value>`, repeated for OR; the order of the fields is
 * fixed so two equal selections make the same request (and the same cache entry).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: vi.fn() } };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => ({ id: 'u-me', tenantId: 'tenant-1' }),
}));

import { api } from '@/shared/api';
import { useEntityFieldFacets, useInfiniteEntities } from '../index';

const get = vi.mocked(api.get);

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

function query(url: string): URLSearchParams {
  return new URLSearchParams(url.split('?')[1] ?? '');
}

describe('field filters and sort on the wire', () => {
  beforeEach(() => get.mockReset());

  it('the browse sends sort and one parameter per selected value', async () => {
    get.mockResolvedValue({ data: { items: [], pagination: { nextCursor: null } } } as never);
    renderHook(
      () =>
        useInfiniteEntities({
          type: 'location',
          sort: '-field.country',
          fields: { locationType: ['City'], country: ['France', 'Spain'] },
        }),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(get).toHaveBeenCalled());
    const params = query(String(get.mock.calls[0]![0]));
    expect(params.get('type')).toBe('location');
    expect(params.get('sort')).toBe('-field.country');
    expect(params.getAll('field.country')).toEqual(['France', 'Spain']);
    expect(params.getAll('field.locationType')).toEqual(['City']);
    // Fields in name order, so equal selections are equal requests.
    expect([...params.keys()].filter((k) => k.startsWith('field.'))).toEqual([
      'field.country',
      'field.country',
      'field.locationType',
    ]);
  });

  it('the facets read asks for the type and the current field filters', async () => {
    get.mockResolvedValue({
      data: { total: 1, byType: [], entityType: 'location', matching: 1, fields: [] },
    } as never);
    const { result } = renderHook(
      () => useEntityFieldFacets({ type: 'location', fields: { country: ['France'] } }),
      { wrapper: wrapper() }
    );
    await waitFor(() => expect(result.current.data?.entityType).toBe('location'));
    const url = String(get.mock.calls[0]![0]);
    expect(url.startsWith('entities/facets?')).toBe(true);
    expect(query(url).get('type')).toBe('location');
    expect(query(url).getAll('field.country')).toEqual(['France']);
  });

  it('without a type there is no facets read', () => {
    renderHook(() => useEntityFieldFacets({ type: undefined }), { wrapper: wrapper() });
    expect(get).not.toHaveBeenCalled();
  });
});
