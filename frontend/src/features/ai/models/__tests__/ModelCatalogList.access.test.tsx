/**
 * ModelCatalogList — provider access and provider details.
 *
 * A model the provider account is not entitled to is listed (so an admin can see
 * it exists and request it) and badged "Access required" — distinct from "Not
 * supported yet". The Access filter is server-side, and the model cell carries
 * the provider's category, credit rate and duration limit when it sent them.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ModelCatalogList } from '../components/ModelCatalogList';
import type { ProviderModel } from '../types';

const { i18nMock } = vi.hoisted(() => {
  const translate = (key: string, params?: Record<string, unknown>) =>
    params ? `${key}:${JSON.stringify(params)}` : key;
  return {
    i18nMock: () => ({
      useI18n: () => ({
        t: translate,
        i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
        currentLanguage: 'en',
        changeLanguage: vi.fn(),
        isRTL: false,
        ready: true,
      }),
    }),
  };
});

const permission = vi.hoisted(() => ({ allow: true }));
vi.mock('@/authorization', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/authorization')>()),
  usePermission: () => ({ can: () => permission.allow }),
}));

vi.mock('@/i18n', () => i18nMock());
vi.mock('@/hooks/useI18n', () => i18nMock());
vi.mock('@/utils/logger');

const mockUseProviderModelsInfinite = vi.fn();
vi.mock('../api', () => ({
  useProviderModelFacets: () => ({ data: { inferenceProviders: [], modelProviders: [] } }),
  useProviderModelsInfinite: (...args: unknown[]) => mockUseProviderModelsInfinite(...args),
  useTestModel: () => ({ mutate: vi.fn(), reset: vi.fn(), isPending: false, isError: false }),
}));
// Imported by the (closed) TestModelDialog the list hosts.
vi.mock('@/features/search/api', () => ({ useContentSearch: () => ({ data: undefined }) }));
vi.mock('@/features/asset-detail/api/playback', () => ({ resolvePlayback: vi.fn() }));

// jsdom has no layout, so the real virtualizer measures a zero-height scroller
// and renders 0 rows. This grid virtualizes from the first row.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, index) => ({
        index,
        start: index * 45,
        size: 45,
        key: index,
      })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

function makeModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
  return {
    providerId: 'audioshake',
    providerModelId: 'vocals',
    modelName: 'Vocals',
    providerName: 'AudioShake',
    region: '',
    inputModalities: ['audio', 'video'],
    outputModalities: ['audio'],
    responseStreamingSupported: false,
    inferenceTypesSupported: [],
    status: 'active',
    lastSyncedAt: '2026-10-14T00:00:00Z',
    ...overrides,
  };
}

/** One cursor page, in the shape `useInfiniteListAdapter` consumes. */
function catalogQuery(items: ProviderModel[]) {
  return {
    data: {
      pages: [{ data: { items, pagination: { nextCursor: null, hasMore: false, pageSize: 25 } } }],
      pageParams: [undefined],
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    dataUpdatedAt: 1,
  };
}

const ROWS = [
  makeModel({
    providerModelId: 'vocals',
    modelName: 'Vocals',
    category: 'instrumentStemSeparation',
    creditsPerMinute: 1,
    maxDurationSeconds: 5400,
  }),
  makeModel({ providerModelId: 'music', modelName: 'Music', access: 'request_access' }),
  makeModel({
    providerModelId: 'smart_mute',
    modelName: 'Smart Mute',
    access: 'request_access',
    unsupportedReason: 'contract unknown',
  }),
];

const rowFor = (name: string) => screen.getByText(name).closest('[role="row"]') as HTMLElement;
const lastFilters = () =>
  mockUseProviderModelsInfinite.mock.calls[mockUseProviderModelsInfinite.mock.calls.length - 1][0];

describe('ModelCatalogList — access and provider details', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseProviderModelsInfinite.mockReturnValue(catalogQuery(ROWS));
  });

  it('badges each blocker distinctly', async () => {
    render(<ModelCatalogList />);
    await screen.findByRole('grid');

    expect(within(rowFor('Vocals')).getByText('AI_MODELS.STATUS.ACTIVE')).toBeInTheDocument();
    expect(
      within(rowFor('Music')).getByText('AI_MODELS.STATUS.ACCESS_REQUIRED')
    ).toBeInTheDocument();
    // Not callable by Media Lake wins over access: requesting access would not help.
    expect(
      within(rowFor('Smart Mute')).getByText('AI_MODELS.STATUS.NOT_SUPPORTED')
    ).toBeInTheDocument();
  });

  it('shows the provider category, credit rate and duration limit on their own line', async () => {
    render(<ModelCatalogList />);
    await screen.findByRole('grid');

    const line =
      'Instrument stem separation · AI_MODELS.MODELS.CREDITS_PER_MINUTE:{"value":"1"} · ' +
      'AI_MODELS.MODELS.MAX_DURATION:{"value":"90 min"}';
    const details = within(rowFor('Vocals')).getByText(line);
    // Truncates, so the full text must stay recoverable.
    expect(details).toHaveAttribute('title', line);
    // A row that sent none of it gets no empty line.
    expect(within(rowFor('Music')).queryByText(/AI_MODELS.MODELS.CREDITS_PER_MINUTE/)).toBeNull();
  });

  it('filters by access on the server', async () => {
    render(<ModelCatalogList />);
    await screen.findByRole('grid');
    expect(lastFilters().access).toBeUndefined();

    await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.FIELDS.ACCESS/ }));
    await userEvent.click(screen.getByRole('option', { name: 'AI_MODELS.ACCESS.REQUEST_ACCESS' }));
    expect(lastFilters().access).toBe('request_access');

    await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.FIELDS.ACCESS/ }));
    await userEvent.click(
      screen.getByRole('option', { name: 'AI_MODELS.MODELS.FILTER_ANY_ACCESS' })
    );
    expect(lastFilters().access).toBeUndefined();
  });
});
