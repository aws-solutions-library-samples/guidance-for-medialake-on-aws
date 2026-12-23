/**
 * One number per group: the band, its jump bar chip and the card move together.
 *
 * `useContextSummary` hands out the summary with this session's unlinks capped
 * (`recentlyRemoved.ts`), and every count on the page is read off it. The rows drive the REAL
 * unlink button, the REAL summary hook and the REAL create-link success path, with a read
 * plane that lags: the refetch right after an unlink still counts the removed row.
 */

import { useMemo } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockDelete = vi.fn();
const mockPost = vi.fn();
const mockConfirm = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      delete: (url: string) => mockDelete(url),
      post: (url: string, body: unknown) => mockPost(url, body),
    },
  };
});
vi.mock('@/shared/components/feedback', () => ({
  confirm: (options: unknown) => mockConfirm(options),
}));
vi.mock('@/features/auth/store/authStore', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));

import {
  contextSummaryKey,
  useContextSummary,
  useCreateRelationship,
  type ContextSummary,
} from '../../api';
import { resetRecentRemovals } from '../../api/recentlyRemoved';
import { BandCountContext } from '../bandCounts';
import { bandChipCounts, bandEchoedCounts, sectionPrimaryCount } from '../groupCounts';
import { JumpBar } from '../JumpBar';
import type { SectionBand } from '../layout';
import { RelationshipCount } from '../relationships/RelationshipChrome';
import { UnlinkButton } from '../relationships/UnlinkRelationship';
import { resetRemovedRelationships } from '../relationships/removedRelationships';
import type { ViewSectionDefinition } from '../types';

const summaryWith = (count: number) =>
  ({
    entityId: 'e1',
    entityType: 'person',
    view: { entityType: 'person', scope: 'tenant', version: 1, rung: 'tenant' },
    counts: {
      relationships: [{ relationshipType: 'appearsIn', direction: 'outgoing', count }],
      assets: { total: 0, byType: [] },
    },
    ancestry: [],
    actions: { link: true },
  }) as unknown as ContextSummary;

const section = {
  id: 'appears',
  component: 'relationship-list',
  relationshipProfile: { relationshipType: 'appearsIn', direction: 'outgoing' },
} as unknown as ViewSectionDefinition;
const bands: SectionBand[] = [
  { group: { id: 'g', label: 'Appearances' } as never, sections: [section] },
];

/** What the read plane answers for the summary right now. */
let served = 5;
let client: QueryClient;

function Page() {
  const { data: summary } = useContextSummary('e1');
  const link = useCreateRelationship('e1');
  // The same derivations `ContentRegion` makes, over the same summary.
  const chips = useMemo(() => bandChipCounts(bands, summary, undefined), [summary]);
  const echoed = useMemo(
    () => bandEchoedCounts(bands, summary, undefined, () => false, true),
    [summary]
  );
  const cardCount = sectionPrimaryCount(section, summary, undefined);
  return (
    <BandCountContext.Provider value={echoed}>
      <output data-testid="band">{String(chips.get('g'))}</output>
      <JumpBar bands={bands} counts={chips} activeGroupId={null} onActivate={() => {}} />
      <output data-testid="card">{String(cardCount)}</output>
      <RelationshipCount sectionId="appears" count={cardCount} />
      <UnlinkButton
        entityId="e1"
        relationshipId="rel-1"
        relationshipType="appearsIn"
        direction="outgoing"
        name="Acme"
      />
      {/* Stands in for the link dialog's submit, which calls the same mutation. */}
      <button
        type="button"
        data-testid="add-link"
        onClick={() => link.mutate({ relationshipType: 'appearsIn', targetEntityId: 't' })}
      />
    </BandCountContext.Provider>
  );
}

const readAll = () => ({
  band: screen.getByTestId('band').textContent,
  tab: screen.queryByTestId('jump-chip-count-g')?.textContent,
  card: screen.getByTestId('card').textContent,
});

const mountPage = () =>
  render(
    <QueryClientProvider client={client}>
      <Page />
    </QueryClientProvider>
  );

beforeEach(() => {
  vi.clearAllMocks();
  resetRecentRemovals();
  resetRemovedRelationships();
  served = 5;
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  mockGet.mockImplementation(async () => ({ data: summaryWith(served) }));
  mockConfirm.mockResolvedValue(true);
  mockDelete.mockResolvedValue(undefined);
  mockPost.mockResolvedValue({ data: { id: 'new' } });
});
afterEach(() => {
  resetRecentRemovals();
  resetRemovedRelationships();
});

describe('after an unlink', () => {
  it('shows one number in the band, the tab and the card, though the summary still lags', async () => {
    mountPage();
    await waitFor(() => expect(readAll()).toEqual({ band: '5', tab: '5', card: '5' }));
    // The band and the card are the same number, so the card's own line is an echo.
    expect(screen.queryByTestId('relationship-count-appears')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('relationship-unlink-rel-1'));
    await waitFor(() => expect(readAll()).toEqual({ band: '4', tab: '4', card: '4' }));
    // The unlink re-read the summary, and the read plane still said 5: the cap holds.
    await waitFor(() => expect(mockGet.mock.calls.length).toBeGreaterThan(1));
    expect(readAll()).toEqual({ band: '4', tab: '4', card: '4' });
    expect(screen.queryByTestId('relationship-count-appears')).not.toBeInTheDocument();
  });

  it('does not take the row off twice once the refreshed summary excludes it', async () => {
    mountPage();
    await waitFor(() => expect(readAll().band).toBe('5'));
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-1'));
    await waitFor(() => expect(readAll().band).toBe('4'));

    served = 4;
    await client.invalidateQueries({ queryKey: contextSummaryKey('e1') });
    await waitFor(() => expect(readAll()).toEqual({ band: '4', tab: '4', card: '4' }));
  });
});

describe('after a link is added', () => {
  it('re-reads the summary, so the band, the tab and the card move to the new number together', async () => {
    mountPage();
    await waitFor(() => expect(readAll().band).toBe('5'));
    const before = mockGet.mock.calls.length;

    served = 6;
    await userEvent.click(screen.getByTestId('add-link'));
    await waitFor(() => expect(mockGet.mock.calls.length).toBeGreaterThan(before));
    await waitFor(() => expect(readAll()).toEqual({ band: '6', tab: '6', card: '6' }));
  });

  it('lifts an earlier unlink cap of the same type, which would hide the new row', async () => {
    mountPage();
    await waitFor(() => expect(readAll().band).toBe('5'));
    await userEvent.click(screen.getByTestId('relationship-unlink-rel-1'));
    await waitFor(() => expect(readAll().band).toBe('4'));

    // One removed, one added: the read plane now says 5 and means it.
    served = 5;
    await userEvent.click(screen.getByTestId('add-link'));
    await waitFor(() => expect(readAll()).toEqual({ band: '5', tab: '5', card: '5' }));
  });
});
