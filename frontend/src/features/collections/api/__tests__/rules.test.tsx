import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get },
}));

import { RULES_POLL_MS, useCollectionRules, useRuleFields } from '../rules';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => get.mockReset());

describe('useRuleFields', () => {
  it('asks Search for the catalog of the target, with no leading slash', async () => {
    const catalog = {
      target: 'entity',
      schemaVersion: 1,
      limits: { maxDepth: 5, maxLeafClauses: 20 },
      fields: [],
    };
    get.mockResolvedValue({ data: catalog });
    const { result } = renderHook(() => useRuleFields('entity'), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.data).toEqual(catalog));
    expect(get.mock.calls[0][0]).toBe('search/rule-fields?target=entity');
  });
});

describe('useCollectionRules', () => {
  it('reads the rules of a collection and exposes the poll interval', async () => {
    get.mockResolvedValue({ data: { items: [{ ruleId: 'r-1', state: 'backfilling' }] } });
    const { result } = renderHook(() => useCollectionRules('c-1'), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.data).toHaveLength(1));
    expect(get.mock.calls[0][0]).toBe('collections/c-1/rules');
    expect(RULES_POLL_MS).toBeGreaterThan(0);
  });
});
