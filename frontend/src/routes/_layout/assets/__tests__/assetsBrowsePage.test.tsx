/**
 * Assets page — what it asks the server for, and that it renders in server order.
 *
 * The page's whole migration is in the request: `types: ['asset']` (no moments on a
 * browse page), newest-created-first by default, and `fields` from the Fields menu. A
 * render test cannot see any of that, so the body is captured and asserted directly.
 */
import type { ReactNode } from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const m = vi.hoisted(() => ({
  search: {} as Record<string, unknown>,
  navigate: vi.fn(),
  post: vi.fn(),
  assetFields: ['filename', 'dateCreated'] as string[],
  capabilities: undefined as unknown,
  capabilitiesPending: false,
  sortProps: {} as Record<string, unknown>,
  showcaseProps: {} as Record<string, unknown>,
}));

vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({
    options,
    fullPath: '/assets/',
    useSearch: () => m.search,
  }),
  useNavigate: () => m.navigate,
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return { ...actual, api: { post: m.post, get: vi.fn() } };
});

vi.mock('@/features/search/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/features/search/api');
  return {
    ...actual,
    useSearchCapabilities: () => ({ data: m.capabilities, isPending: m.capabilitiesPending }),
  };
});

vi.mock('@/stores/cardPreferencesStore', () => ({
  useViewMode: () => 'grid',
  useAssetFields: () => m.assetFields,
}));

vi.mock('@/shared/components/cards', () => ({
  FieldsDropdown: () => <div data-testid="fields-dropdown" />,
  AppearanceDropdown: () => <div />,
  SortDropdown: (props: Record<string, unknown>) => {
    m.sortProps = props;
    return <div data-testid="sort-dropdown" />;
  },
}));

vi.mock('@/shared/components/assets', () => ({
  AssetShowcase: (props: { assets: { id: string }[] } & Record<string, unknown>) => {
    m.showcaseProps = props;
    return (
      <ol data-testid="order">
        {props.assets.map((a) => (
          <li key={a.id}>{a.id}</li>
        ))}
      </ol>
    );
  },
}));

vi.mock('@/shared/components/errors', () => ({
  FeatureErrorBoundary: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

import { Route } from '../index';

const Page = (Route as unknown as { options: { component: () => ReactNode } }).options.component;

function page(items: Record<string, unknown>[], hasMore = false) {
  return {
    data: {
      items,
      pagination: { hasMore, nextCursor: hasMore ? 'c2' : null, pageSize: 48 },
      counts: {},
    },
  };
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Page />
    </QueryClientProvider>
  );
}

function lastBody(): Record<string, unknown> {
  return m.post.mock.calls[m.post.mock.calls.length - 1]?.[1] as Record<string, unknown>;
}

beforeEach(() => {
  m.search = {};
  m.assetFields = ['filename', 'dateCreated'];
  m.capabilities = { sorts: [{ fieldId: 'fld-system-asset-base-title' }] };
  m.capabilitiesPending = false;
  m.post.mockResolvedValue(
    page([
      { documentKind: 'asset', assetId: 'new', docId: 't:new', title: 'New' },
      { documentKind: 'asset', assetId: 'old', docId: 't:old', title: 'Old' },
    ])
  );
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('assets page request', () => {
  it('browses assets only, newest created first, through POST /search', async () => {
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    expect(m.post.mock.calls[0][0]).toBe('search');
    expect(lastBody()).toMatchObject({ types: ['asset'], sort: 'createdAt', order: 'desc' });
    expect(lastBody()).not.toHaveProperty('q');
  });

  it("requests the Fields menu's selection plus the card essentials", async () => {
    m.assetFields = ['filename', 'tags', 'dimensions'];
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    const fields = lastBody().fields as string[];
    expect(fields).toEqual(
      expect.arrayContaining(['title', 'tags', 'metadata.technical.video', 'thumbnailPath'])
    );
    expect(fields).not.toContain('createdBy');
  });

  it('honours a sort in the address', async () => {
    m.search = { sort: 'name', order: 'asc' };
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    expect(lastBody()).toMatchObject({ sort: 'fld-system-asset-base-title', order: 'asc' });
  });

  it('falls back to newest-first when the profile cannot sort by name', async () => {
    m.search = { sort: 'name', order: 'asc' };
    m.capabilities = { sorts: [] };
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    expect(lastBody()).toMatchObject({ sort: 'createdAt', order: 'desc' });
    expect(m.sortProps.availableFields).toEqual(['dateCreated', 'dateModified']);
  });

  it('forwards a keyword from the address as q', async () => {
    m.search = { q: 'sunset' };
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    expect(lastBody()).toMatchObject({ q: 'sunset', types: ['asset'] });
  });
});

describe('assets page rendering', () => {
  it('renders in server order and tells the grid not to re-sort', async () => {
    renderPage();
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(2));
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['new', 'old']);
    expect(m.showcaseProps.serverOrdered).toBe(true);
  });

  it('a sort change goes to the address, not the shared preference', async () => {
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    (m.sortProps.onChange as (v: unknown) => void)({ field: 'dateModified', direction: 'asc' });
    expect(m.navigate).toHaveBeenCalledWith(expect.objectContaining({ replace: true }));
    const { search } = m.navigate.mock.calls[0][0] as {
      search: (p: Record<string, unknown>) => Record<string, unknown>;
    };
    expect(search({ q: 'x' })).toEqual({ q: 'x', sort: 'dateModified', order: 'asc' });
  });

  it('explains a missing search profile instead of showing an empty library', async () => {
    const { ApiError } = await import('@/shared/api');
    m.post.mockRejectedValue(
      new ApiError({
        status: 503,
        error: {
          code: 'PROFILE_UNAVAILABLE',
          message: 'no profile',
          correlationId: 'c-1',
          timestamp: '2026-10-19T00:00:00Z',
        },
      })
    );
    renderPage();
    expect(await screen.findByTestId('assets-browse-error')).toHaveTextContent(
      'search:RESULTS.PROFILE_UNAVAILABLE'
    );
  });
});

function apiError(status: number, code: string) {
  return import('@/shared/api').then(
    ({ ApiError }) =>
      new ApiError({
        status,
        error: { code, message: code, correlationId: 'c-1', timestamp: '2026-10-19T00:00:00Z' },
      })
  );
}

describe('assets page failure handling (review regressions)', () => {
  it('a search outage is a retryable failure, not "search is not configured"', async () => {
    const outage = await apiError(503, 'SEARCH_UNAVAILABLE');
    m.post.mockRejectedValue(outage);
    renderPage();
    const alert = await screen.findByTestId('assets-browse-error', {}, { timeout: 4000 });
    expect(alert).toHaveTextContent('BROWSE.LOAD_FAILED');
    expect(alert).not.toHaveTextContent('PROFILE_UNAVAILABLE');
    expect(screen.getByText('common:ACTIONS.RETRY')).toBeInTheDocument();
    // Retried once before giving up — a dependency outage may recover.
    expect(m.post).toHaveBeenCalledTimes(2);
  });

  it('a missing profile is not retried', async () => {
    m.post.mockRejectedValue(await apiError(503, 'PROFILE_UNAVAILABLE'));
    renderPage();
    await screen.findByTestId('assets-browse-error');
    expect(m.post).toHaveBeenCalledTimes(1);
  });

  it('a failed next page keeps the loaded grid and offers an inline retry', async () => {
    m.post.mockResolvedValueOnce(
      page([{ documentKind: 'asset', assetId: 'p1', docId: 't:p1', title: 'P1' }], true)
    );
    m.post.mockRejectedValue(await apiError(400, 'VALIDATION_ERROR'));
    renderPage();
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(1));

    await act(async () => {
      (m.showcaseProps.onLoadMore as () => void)();
    });

    expect(await screen.findByTestId('assets-browse-next-page-error')).toBeInTheDocument();
    expect(screen.queryByTestId('assets-browse-error')).toBeNull();
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['p1']);
  });

  it('a name-sorted link waits for capabilities instead of fetching newest-first first', async () => {
    m.search = { sort: 'name', order: 'asc' };
    m.capabilitiesPending = true;
    m.capabilities = undefined;
    const { rerender } = renderPage();
    // Held back, and showing the skeleton rather than an empty library.
    await new Promise((r) => setTimeout(r, 50));
    expect(m.post).not.toHaveBeenCalled();
    expect(m.showcaseProps.isLoading).toBe(true);

    m.capabilitiesPending = false;
    m.capabilities = { sorts: [{ fieldId: 'fld-system-asset-base-title' }] };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <Page />
      </QueryClientProvider>
    );
    await waitFor(() => expect(m.post).toHaveBeenCalledTimes(1));
    expect(lastBody()).toMatchObject({ sort: 'fld-system-asset-base-title', order: 'asc' });
  });
});

describe('table header sort wiring', () => {
  it('hands the grid the server sort and what the profile can sort by', async () => {
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    expect(m.showcaseProps.sort).toEqual({ field: 'dateCreated', direction: 'desc' });
    expect(m.showcaseProps.sortableFields).toEqual(['dateCreated', 'dateModified', 'name']);
  });

  it('a header sort goes to the address; clearing it drops the sort for the default', async () => {
    renderPage();
    await waitFor(() => expect(m.post).toHaveBeenCalled());
    const onSortChange = m.showcaseProps.onSortChange as (v: unknown) => void;

    onSortChange({ field: 'name', direction: 'asc' });
    const set = m.navigate.mock.calls[0][0] as {
      search: (p: Record<string, unknown>) => Record<string, unknown>;
    };
    expect(set.search({ q: 'x' })).toEqual({ q: 'x', sort: 'name', order: 'asc' });

    onSortChange(null);
    const cleared = m.navigate.mock.calls[1][0] as {
      search: (p: Record<string, unknown>) => Record<string, unknown>;
    };
    expect(cleared.search({ q: 'x', sort: 'name', order: 'asc' })).toEqual({ q: 'x' });
  });
});
