/**
 * The 404 request storm — a regression lock on the fallback branch.
 *
 * ## What went wrong
 *
 * On any entity whose id-only reads fail — a stale link to a deleted entity is
 * the ordinary way to get there — the page issued `GET /entities/{id}` forever,
 * paced only by the round trip: ~300 ms against a deployed environment, so
 * roughly 350 requests in the two minutes it was left open, each with its own
 * correlation id. The screen never left the neutral shell.
 *
 * It was NOT retry. `useEntity` sets `retry: false`, ky's `shouldRetry` refuses
 * any non-transient status, and the query client's global default refuses to
 * retry any non-429 4xx. It was the fallback branch feeding itself:
 *
 * 1. Both id-only reads error, so both have settled with no entity type, and the
 *    route degrades to the Generic Fallback View.
 * 2. That screen reads the SAME entity query, so its mount subscribes a second
 *    observer, and `retryOnMount` — React Query's default `true` — refetches a
 *    query sitting in `error`.
 * 3. React Query's `fetch` reducer clears the error and returns the status to
 *    `pending` whenever the query has no data, which a 404 guarantees. The
 *    route's "has this read settled?" test went back to false.
 * 4. The route left the fallback branch for the shell, unmounting the screen
 *    whose own mount had caused it. The refetch failed, the status returned to
 *    `error`, and the cycle started again.
 *
 * The fix latches settledness per `entityId` (`useHasSettled`), so a refetch
 * cannot retract a conclusion the route has already acted on. The companion
 * property — that ANY later refetch is equally unable to retract it — is pinned
 * in `notFoundRefetch.test.tsx`, in its own file because a regression here
 * leaks unbounded async work that would mask a second case in this one.
 *
 * ## Why the fallback is stubbed the way it is
 *
 * The stub reads the entity. That is not incidental, it is the whole mechanism: a
 * stub that read nothing would subscribe no second observer, would never trigger
 * the mount refetch, and would pass against the broken code. The real screen is
 * not used because its not-found branch renders a router `<Link>`, which would
 * need a `RouterProvider` and put an unrelated harness between this assertion and
 * the loop it pins.
 *
 * The client is the REAL `createQueryClient()`: the loop depends on production
 * defaults (`retryOnMount`), and the shared test helpers override `retry`, so a
 * hand-built client would have hidden the defect.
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

// See the module doc: reading the entity here is the ingredient the defect needs.
vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => {
    const { isError } = useEntity(entityId);
    return <div data-testid="legacy-fallback">{isError ? 'not-found' : 'loading'}</div>;
  },
}));

import { ApiError } from '@/shared/api/errors';
import { createQueryClient } from '@/lib/queryClient';
import { useEntity } from '../../api';
import { EntityViewRoute } from '../EntityViewRoute';

const ENTITY_ID = 'ent-deleted';
const DETAIL_URL = `entities/${ENTITY_ID}`;

/** The shape the API client produces for a 404 — see `normalizeHttpErrorBody`. */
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

/**
 * A hard ceiling on reads of the detail endpoint.
 *
 * Past the cap the mock stops answering instead of rejecting again. Without it a
 * regression would starve the macrotask queue — the loop is bounded only by the
 * round trip, and in jsdom there is none — and this file would report a timeout
 * rather than the assertion below.
 */
const CAP = 12;
let detailReads = 0;

beforeEach(() => {
  vi.clearAllMocks();
  detailReads = 0;
  mockGet.mockImplementation((url: string) => {
    if (url === DETAIL_URL) {
      detailReads += 1;
      if (detailReads > CAP) return new Promise(() => {});
      return Promise.reject(notFound());
    }
    if (url.endsWith('/context-summary')) return Promise.reject(notFound());
    if (url.startsWith('entity-views/resolve')) {
      throw new Error('resolution must stay disabled while the entity type is unknown');
    }
    return Promise.resolve({ data: { items: [] }, meta: {} });
  });
});

describe('EntityViewRoute — an entity that is not there', () => {
  it('degrades to the fallback and stops reading, instead of looping on the shell', async () => {
    const client = createQueryClient();
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument());

    // Let every microtask the loop would have used run out.
    await new Promise((resolve) => setTimeout(resolve, 250));

    // The fallback is still on screen: it is not trading places with the shell.
    expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-shell')).not.toBeInTheDocument();

    // Two reads is the honest ceiling — the route's own, plus the one the
    // fallback's mount triggers through `retryOnMount`. The defect produced an
    // unbounded series here.
    expect(detailReads).toBeLessThanOrEqual(2);
  });
});
