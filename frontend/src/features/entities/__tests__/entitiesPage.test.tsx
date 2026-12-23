/**
 * Page-level tests of the entity list (`EntitiesPage`): the Trash view and the URL field
 * filters. The page's own logic runs for real (the filter store, the URL seeding, the write
 * back, the permission fork); the data hooks, the toolbar and the grid are stubs.
 *
 * Both are tested with the page's own `navigate` prop, the one Console's route file and
 * Library each pass, so neither host is assumed.
 */
import { useEffect } from 'react';
import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';

const state = vi.hoisted(() => ({
  restore: true,
  entityCalls: [] as Array<Record<string, unknown>>,
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/authorization', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  usePermission: () => ({ can: (action: string) => action !== 'restore' || state.restore }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ tenantId: 't1' }) }));
vi.mock('@/config/awsConfig', () => ({ getEntityTrashRetentionDays: () => 30 }));
vi.mock('@/features/entities/components/EntityTrashView', () => ({
  EntityTrashView: ({
    entityTypes,
    search,
  }: {
    entityTypes: readonly string[];
    search: string;
  }) => <div data-testid="trash-view" data-types={entityTypes.length} data-search={search} />,
}));
vi.mock('@/features/entities/components/EntityListCard', () => ({
  useEntityListCardRenderer: () => () => null,
}));
vi.mock('@/features/entities/view-renderer/identity', () => ({
  useEntityIdentityResolver: () => () => ({}),
}));
vi.mock('@/shared/components/cards/grid/VirtualCardGrid', () => ({
  VirtualCardGrid: () => <div data-testid="grid" />,
}));
vi.mock('@/features/asset-bin', () => ({
  useAssetBinActions: () => ({}),
  entityToBinItem: () => ({}),
}));
vi.mock('@/features/entities', async (original) => {
  const actual = await original<typeof import('@/features/entities')>();
  return {
    ...actual,
    EntityToolbar: () => {
      const { setFilters } = actual.useEntitiesActions();
      return (
        <button type="button" onClick={() => setFilters({ fields: { country: ['Spain'] } })}>
          pick Spain
        </button>
      );
    },
    EntityFilterModal: () => null,
    CreateEntityDialog: () => null,
    EntitiesGridSkeleton: () => null,
    useInfiniteEntities: (params: Record<string, unknown>) => {
      state.entityCalls.push(params);
      return {
        data: { pages: [{ entities: [] }] },
        isLoading: false,
        hasNextPage: false,
        isFetchingNextPage: false,
        fetchNextPage: vi.fn(),
        error: null,
        refetch: vi.fn(),
      };
    },
    useEntityFacets: () => ({ data: undefined, isError: false }),
    useEntityTypes: () => ({ data: [], isError: false }),
    usePrefetchResolvedViews: () => undefined,
    useDeleteEntity: () => ({ mutate: vi.fn() }),
  };
});

import { EntitiesPage, type EntitiesPageSearch } from '../pages/EntitiesPage';
import { useEntitiesActions, useEntityFilters } from '@/features/entities';

function FilterProbe() {
  const filters = useEntityFilters();
  return <output data-testid="store-fields">{JSON.stringify(filters.fields)}</output>;
}

function renderPage(urlState: EntitiesPageSearch, withMap = false) {
  const navigate = vi.fn();
  const client = new QueryClient();
  const page = (
    <>
      <EntitiesPage urlState={urlState} navigate={navigate} />
      <FilterProbe />
    </>
  );
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={client}>
        {withMap ? (
          <PathMapProvider map={[{ from: '/metadata/entities', to: '/s/library/entities' }]}>
            {page}
          </PathMapProvider>
        ) : (
          page
        )}
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: root.addChildren([
      createRoute({
        getParentRoute: () => root,
        path: '/metadata/entities',
        component: () => null,
      }),
      createRoute({
        getParentRoute: () => root,
        path: '/s/library/entities',
        component: () => null,
      }),
    ]),
    history: createMemoryHistory({ initialEntries: ['/metadata/entities'] }),
  });
  render(<RouterProvider router={router} />);
  return navigate;
}

// The filter store is module state: start every test from the defaults.
function ResetFilters() {
  const { resetFilters } = useEntitiesActions();
  useEffect(() => resetFilters(), [resetFilters]);
  return null;
}

beforeEach(() => {
  render(<ResetFilters />).unmount();
  state.restore = true;
  state.entityCalls = [];
});

const lastCall = () => state.entityCalls[state.entityCalls.length - 1];

describe('the entity list, URL field filters', () => {
  it('a link with a type and field filters seeds the query and the filter store', async () => {
    renderPage({ type: 'person', fields: { country: ['France'] } });
    expect(await screen.findByTestId('store-fields')).toBeInTheDocument();
    await vi.waitFor(() =>
      expect(lastCall()).toMatchObject({ type: 'person', fields: { country: ['France'] } })
    );
    expect(screen.getByTestId('store-fields').textContent).toBe('{"country":["France"]}');
  });

  it('field filters without a type are not sent (a field query needs one type)', async () => {
    renderPage({ fields: { country: ['France'] } });
    await screen.findByTestId('grid').catch(() => undefined);
    expect(state.entityCalls.every((call) => call.fields === undefined)).toBe(true);
  });

  it('a change made on the page is written back to the address, replacing the entry', async () => {
    const navigate = renderPage({ type: 'person', fields: { country: ['France'] } });
    await vi.waitFor(() => expect(lastCall()).toMatchObject({ type: 'person' }));
    await act(async () => {
      screen.getByRole('button', { name: 'pick Spain' }).click();
    });
    await vi.waitFor(() => expect(navigate).toHaveBeenCalled());
    const options = navigate.mock.calls[navigate.mock.calls.length - 1][0] as {
      search: (prev: object) => object;
      replace: boolean;
    };
    expect(options.replace).toBe(true);
    expect(options.search({ view: undefined })).toMatchObject({
      type: 'person',
      fields: { country: ['Spain'] },
    });
  });

  it("seeding from the address never writes anything but the link's own values back", async () => {
    const navigate = renderPage({ type: 'person', fields: { country: ['France'] } });
    await vi.waitFor(() => expect(lastCall()).toMatchObject({ type: 'person' }));
    for (const [options] of navigate.mock.calls as [{ search: (p: object) => object }][]) {
      expect(options.search({})).toEqual({ type: 'person', fields: { country: ['France'] } });
    }
  });

  it('junk in the link (an empty value list) is dropped, not sent', async () => {
    renderPage({ type: 'person', fields: { country: [], city: ['Paris'] } });
    await vi.waitFor(() => expect(lastCall()).toMatchObject({ type: 'person' }));
    expect(lastCall().fields).toEqual({ city: ['Paris'] });
  });
});

describe('the entity list, Trash view', () => {
  it('?view=trash shows Trash with every type, for a user who can restore', async () => {
    renderPage({ view: 'trash' });
    const view = await screen.findByTestId('trash-view');
    expect(view).toHaveAttribute('data-types', '0');
    expect(screen.getByText('TRASH.TITLE')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'pick Spain' })).toBeNull();
    expect(state.entityCalls).toEqual([]);
  });

  it('the Trash search box feeds the view', async () => {
    renderPage({ view: 'trash' });
    const input = await screen.findByPlaceholderText('TRASH.SEARCH');
    await act(async () => {
      (input as HTMLInputElement).focus();
    });
    const { fireEvent } = await import('@testing-library/react');
    fireEvent.change(input, { target: { value: 'ann' } });
    expect(screen.getByTestId('trash-view')).toHaveAttribute('data-search', 'ann');
  });

  it('a user who cannot restore gets the browse page, not Trash', async () => {
    state.restore = false;
    renderPage({ view: 'trash' });
    expect(await screen.findByRole('button', { name: 'pick Spain' })).toBeInTheDocument();
    expect(screen.queryByTestId('trash-view')).toBeNull();
  });

  it('the way back leaves Trash, on Console and on the Library address', async () => {
    renderPage({ view: 'trash' });
    expect((await screen.findByRole('link', { name: /TITLE/ })).getAttribute('href')).toBe(
      '/metadata/entities'
    );
  });

  it('inside Library the way back is the Library address', async () => {
    renderPage({ view: 'trash' }, true);
    expect((await screen.findByRole('link', { name: /TITLE/ })).getAttribute('href')).toBe(
      '/s/library/entities'
    );
  });
});
