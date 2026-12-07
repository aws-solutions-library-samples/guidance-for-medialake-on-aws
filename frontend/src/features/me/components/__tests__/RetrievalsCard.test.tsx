/**
 * The profile page's retrievals card: it lists the caller's
 * retrievals from `GET assets/retrievals`, says what each one is doing, pages with the
 * server cursor, and stays out of the way without `assets:restore`.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';
import type { MyRetrieval } from '@/features/asset-detail/api/storageTiering';

const get = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args), post: vi.fn(), delete: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: ReactNode; params: { assetId: string } }) => (
    <a href={`/assets/${params.assetId}`}>{children}</a>
  ),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key} ${JSON.stringify(opts)}` : key,
  }),
}));

import { RetrievalsCard } from '../RetrievalsCard';
import { retrievalRowState } from '../../utils/retrievalState';

function wrapper(scopes: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ability = createAbilityFor(createUser({ scopes }));
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

const retrieval = (
  requestId: string,
  overrides: Partial<MyRetrieval> = {},
  request: Partial<MyRetrieval['request']> = {}
): MyRetrieval => ({
  assetId: `asset-${requestId}`,
  assetTitle: `Interview ${requestId}`,
  representationId: 'rep-1',
  purposes: ['source/original'],
  storageClass: 'DEEP_ARCHIVE',
  readability: 'offline',
  restoreExpiry: null,
  estimatedReadyBy: '2026-12-01T12:00:00Z',
  request: {
    status: 'requested',
    kind: 'retrieve',
    requestId,
    requestedAt: '2026-12-01T00:00:00Z',
    retrievalTier: 'Standard',
    days: 7,
    ...request,
  },
  ...overrides,
});

describe('RetrievalsCard', () => {
  beforeEach(() => {
    get.mockReset();
    get.mockResolvedValue({ data: { items: [], nextCursor: null } });
  });

  it('lists my retrievals with what each is doing, linked to its asset', async () => {
    get.mockResolvedValue({
      data: {
        items: [
          retrieval('tr-1'),
          retrieval(
            'tr-2',
            { readability: 'retrieved', restoreExpiry: '2026-12-08T00:00:00Z' },
            { status: 'completed' }
          ),
          retrieval('tr-3', {}, { status: 'failed', error: 'RESTORE_NOT_IN_PROGRESS' }),
        ],
        nextCursor: null,
      },
    });
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:restore']) });

    const first = await screen.findByTestId('profile-retrieval-tr-1');
    expect(get).toHaveBeenCalledWith('assets/retrievals', { searchParams: { limit: 25 } });
    expect(first.getAttribute('data-state')).toBe('retrieving');
    expect(first.textContent).toContain('MY_RETRIEVALS.READY_BY');
    expect(screen.getByText('Interview tr-1').getAttribute('href')).toBe('/assets/asset-tr-1');
    const second = screen.getByTestId('profile-retrieval-tr-2');
    expect(second.getAttribute('data-state')).toBe('retrieved');
    expect(second.textContent).toContain('MY_RETRIEVALS.READABLE_UNTIL');
    const third = screen.getByTestId('profile-retrieval-tr-3');
    expect(third.getAttribute('data-state')).toBe('failed');
    expect(third.textContent).toContain('RESTORE_NOT_IN_PROGRESS');
  });

  it('pages with the server cursor on "Show more"', async () => {
    get
      .mockResolvedValueOnce({ data: { items: [retrieval('p1')], nextCursor: 'c2' } })
      .mockResolvedValueOnce({ data: { items: [retrieval('p2')], nextCursor: null } });
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:restore']) });

    await screen.findByTestId('profile-retrieval-p1');
    fireEvent.click(screen.getByTestId('profile-retrievals-more'));
    await screen.findByTestId('profile-retrieval-p2');
    expect(get.mock.calls[1][1]).toMatchObject({ searchParams: { limit: 25, cursor: 'c2' } });
    expect(screen.queryByTestId('profile-retrievals-more')).toBeNull();
  });

  it('says so when there are none', async () => {
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:restore']) });
    expect(await screen.findByText('MY_RETRIEVALS.EMPTY')).toBeInTheDocument();
  });

  it("points to the Downloads card for a download's retrievals when the user can download", async () => {
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:restore', 'assets:download']) });
    await screen.findByText('MY_RETRIEVALS.EMPTY');
    expect(screen.getByTestId('profile-retrievals-card').textContent).toContain(
      'MY_RETRIEVALS.DOWNLOADS_NOTE'
    );
    expect(screen.getByTestId('profile-retrievals-downloads-link').getAttribute('href')).toBe(
      '#downloads'
    );
  });

  it('offers no link to a Downloads card the user cannot see', async () => {
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:restore']) });
    await screen.findByText('MY_RETRIEVALS.EMPTY');
    expect(screen.queryByTestId('profile-retrievals-downloads-link')).toBeNull();
  });

  it('renders nothing and fetches nothing without assets:restore', () => {
    render(<RetrievalsCard />, { wrapper: wrapper(['assets:read']) });
    expect(screen.queryByTestId('profile-retrievals-card')).toBeNull();
    expect(get).not.toHaveBeenCalled();
  });
});

describe('retrievalRowState', () => {
  it.each([
    [{}, { status: 'requested' }, 'retrieving'],
    [{ readability: 'retrieving' }, { status: 'requested' }, 'retrieving'],
    [{ readability: 'retrieved' }, { status: 'completed' }, 'retrieved'],
    // Completed once, and the copy has gone since: say it is offline again.
    [{ readability: 'offline' }, { status: 'completed' }, 'expired'],
    [{}, { status: 'stalled' }, 'stalled'],
    [{}, { status: 'expired' }, 'expired'],
    [{}, { status: 'superseded' }, 'superseded'],
  ] as const)('%o + %o → %s', (overrides, request, expected) => {
    expect(retrievalRowState(retrieval('x', overrides, request))).toBe(expected);
  });
});
