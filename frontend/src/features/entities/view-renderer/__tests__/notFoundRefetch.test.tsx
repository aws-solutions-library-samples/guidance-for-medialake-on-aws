/**
 * A refetch of a failed page-open read may not retract a rendered page.
 *
 * The companion property to `notFoundStorm.test.tsx`, which pins the defect this
 * came from. Once the route has concluded the entity type is unresolvable and
 * degraded to the Generic Fallback View, ANYTHING that refetches the entity read
 * — an `invalidateQueries`, a reconnect, a window refocus — puts a data-less
 * query back to `pending`, and none of it may pull the page back to the neutral
 * shell.
 *
 * The fallback stub here reads NOTHING, so no second observer exists and no loop
 * is possible: the invalidation is the only thing under test. That is also why
 * this lives in its own file — a regression in the storm case leaks unbounded
 * async work, which would mask this assertion if the two shared a module.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: () => <div data-testid="legacy-fallback" />,
}));

import { ApiError } from '@/shared/api/errors';
import { createQueryClient } from '@/lib/queryClient';
import { EntityViewRoute } from '../EntityViewRoute';

const ENTITY_ID = 'ent-deleted';
const DETAIL_URL = `entities/${ENTITY_ID}`;
const DETAIL_KEY = ['entities', 'detail', ENTITY_ID];

const notFound = () =>
  new ApiError({
    status: 404,
    error: {
      code: 'NOT_FOUND',
      message: 'HTTP 404 error',
      correlationId: 'c-1',
      timestamp: '2026-01-01T00:00:00Z',
    },
  });

let detailReads = 0;
/** Leaves the refetch in flight, which is the window this test inspects. */
let hangAfterFirstRead = false;

beforeEach(() => {
  vi.clearAllMocks();
  detailReads = 0;
  hangAfterFirstRead = false;
  mockGet.mockImplementation((url: string) => {
    if (url === DETAIL_URL) {
      detailReads += 1;
      if (hangAfterFirstRead && detailReads > 1) return new Promise(() => {});
      return Promise.reject(notFound());
    }
    if (url.endsWith('/context-summary')) return Promise.reject(notFound());
    return Promise.resolve({ data: { items: [] }, meta: {} });
  });
});

describe('EntityViewRoute — a refetch of a failed read', () => {
  it('keeps the fallback on screen while the refetch is in flight', async () => {
    const client = createQueryClient();
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument());

    // The invalidation is deliberately NOT awaited: `invalidateQueries` resolves
    // only once the refetch has settled, which is precisely the window in which
    // the un-latched branch swapped the page for the shell. Awaiting it would
    // step over the state this test exists to observe.
    hangAfterFirstRead = true;
    void client.invalidateQueries({ queryKey: DETAIL_KEY });
    await new Promise((resolve) => setTimeout(resolve, 100));

    // The refetch really is in flight — otherwise this test proves nothing.
    const query = client.getQueryCache().find({ queryKey: DETAIL_KEY });
    expect(query?.state.fetchStatus).toBe('fetching');
    expect(query?.state.status).toBe('pending');

    expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-shell')).not.toBeInTheDocument();
  });
});
