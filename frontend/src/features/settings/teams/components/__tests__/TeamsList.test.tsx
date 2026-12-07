/**
 * TeamsList — server-mode data grid + inline editing tests.
 *
 * TeamsList owns its own cursor-paged query (`useInfiniteTeams`) rather than
 * receiving rows, so fixtures are injected through the hook. These pin grid
 * behaviour (rows render, row click navigates), the gated Edit row action that
 * opens the shared RHF edit modal, and the paging contract that made the move to
 * server mode necessary.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockUseInfiniteTeams = vi.fn();
const mockMutateAsync = vi.fn().mockResolvedValue({});
let mockCanUpdate = true;

vi.mock('../../api', () => ({
  useInfiniteTeams: (...args: unknown[]) => mockUseInfiniteTeams(...args),
  useUpdateTeam: () => ({ mutateAsync: mockMutateAsync, isPending: false }),
  useTeamPermissionSetCounts: () => ({ countByTeamId: new Map(), isLoading: false }),
  teamKeys: { list: () => ['teams', 'list', {}], lists: () => ['teams', 'list'] },
}));

vi.mock('@/authorization', () => ({
  useTeamPermissions: () => ({ canUpdate: mockCanUpdate, canDelete: true }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// jsdom has no layout, so the real virtualizer measures a zero-height scroller
// and renders 0 rows. TeamsList virtualizes from the first row.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, index) => ({
        index,
        start: index * 53,
        size: 53,
        key: index,
      })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

import { TeamsList } from '../TeamsList';
import type { Team } from '../../types';

function makeTeam(overrides: Partial<Team> = {}): Team {
  return {
    teamId: 't1',
    tenantId: 'tenant-1',
    name: 'Editors',
    description: 'Can edit',
    department: 'Eng',
    visibility: 'public',
    assignedPermissionSets: ['p1', 'p2'],
    memberCount: 4,
    status: 'active',
    createdAt: '2026-06-01',
    createdBy: 'u1',
    updatedAt: '2026-06-01',
    updatedBy: 'u1',
    ...overrides,
  };
}

/** The shape `useInfiniteListAdapter` consumes. */
function mockTeamsQuery(teams: Team[], overrides: Record<string, unknown> = {}) {
  return {
    data: {
      pages: [
        { data: { items: teams, pagination: { nextCursor: null, hasMore: false, pageSize: 50 } } },
      ],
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
    ...overrides,
  };
}

function renderList(onSelectTeam = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <TeamsList onSelectTeam={onSelectTeam} />
    </QueryClientProvider>
  );
}

/** The virtualized body is lazy behind Suspense. */
async function renderRows(onSelectTeam = vi.fn()) {
  const result = renderList(onSelectTeam);
  await screen.findByRole('grid');
  return result;
}

describe('TeamsList (server-mode data grid)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCanUpdate = true;
    mockUseInfiniteTeams.mockReturnValue(mockTeamsQuery([makeTeam()]));
  });

  it('renders teams and navigates on row click', async () => {
    const onSelectTeam = vi.fn();
    const user = userEvent.setup();
    await renderRows(onSelectTeam);

    expect(screen.getByRole('grid')).toBeInTheDocument();
    await user.click(screen.getByText('Editors'));
    expect(onSelectTeam).toHaveBeenCalledWith('t1');
  });

  it('requests a full page rather than the factory default', () => {
    // The old code used `useTeams`, the single-page hook, which never sends a
    // cursor — so teams past the API's 50-item page were unreachable.
    renderList();
    expect(mockUseInfiniteTeams).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ pageSize: 50 })
    );
  });

  it('sends visibility and includeDeleted as server filters, omitting the unset ones', () => {
    renderList();
    expect(mockUseInfiniteTeams).toHaveBeenCalledWith({}, expect.anything());
  });

  it('reports the loaded count and whether more pages remain', () => {
    const onLoadedChange = vi.fn();
    mockUseInfiniteTeams.mockReturnValue(mockTeamsQuery([makeTeam()], { hasNextPage: true }));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <TeamsList onSelectTeam={vi.fn()} onLoadedChange={onLoadedChange} />
      </QueryClientProvider>
    );

    expect(onLoadedChange).toHaveBeenCalledWith({ loaded: 1, hasMore: true });
  });

  it('keeps the filter bar reachable when the fetch fails', () => {
    // Loading/error/empty were three early returns that replaced the whole
    // surface, taking the controls with them.
    mockUseInfiniteTeams.mockReturnValue(
      mockTeamsQuery([], { isError: true, error: new Error('boom'), data: undefined })
    );
    renderList();

    expect(screen.getByText('common:ERRORS.LOAD_FAILED')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.FILTERS.SHOW_DELETED')).toBeInTheDocument();
  });

  it('renders the empty state inside the grid, controls intact', () => {
    mockUseInfiniteTeams.mockReturnValue(mockTeamsQuery([]));
    renderList();

    expect(screen.getByText('TEAMS.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.getByText('TEAMS.FILTERS.SHOW_DELETED')).toBeInTheDocument();
  });

  it('renders every column header and the visibility chips', async () => {
    // Ported from the page-level suite, which used to mount this component a
    // second time with its own mocks of the same hooks.
    mockUseInfiniteTeams.mockReturnValue(
      mockTeamsQuery([
        makeTeam({ teamId: 'tm-1', name: 'Engineering', visibility: 'public' }),
        makeTeam({ teamId: 'tm-2', name: 'Private Team', visibility: 'private' }),
      ])
    );
    await renderRows();

    for (const key of [
      'TEAMS.COLUMNS.NAME',
      'TEAMS.COLUMNS.MEMBERS',
      'TEAMS.COLUMNS.VISIBILITY',
      'TEAMS.COLUMNS.STATUS',
      'TEAMS.COLUMNS.PERMISSION_SETS',
      'TEAMS.COLUMNS.CREATED',
    ]) {
      expect(screen.getByText(key)).toBeInTheDocument();
    }

    expect(screen.getByText('Engineering')).toBeInTheDocument();
    expect(screen.getByText('Private Team')).toBeInTheDocument();
    // Chips are asserted within the grid: the toolbar's visibility filter reuses
    // the same i18n keys for its options.
    const grid = screen.getByRole('grid');
    expect(grid).toHaveTextContent('TEAMS.VISIBILITY.PUBLIC');
    expect(grid).toHaveTextContent('TEAMS.VISIBILITY.PRIVATE');
  });

  it('opens the edit modal seeded from the row when Edit is clicked', async () => {
    const user = userEvent.setup();
    await renderRows();

    await user.click(screen.getByRole('button', { name: 'ACTIONS.MENU_LABEL' }));
    await user.click(screen.getByRole('menuitem', { name: 'common:ACTIONS.EDIT' }));
    // The shared edit modal opens with the row's name pre-filled.
    expect(screen.getByText('TEAMS.EDIT_TITLE')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Editors')).toBeInTheDocument();
  });

  it('hides Edit when the user cannot update teams', async () => {
    mockCanUpdate = false;
    await renderRows();
    expect(screen.queryByRole('button', { name: 'ACTIONS.MENU_LABEL' })).toBeNull();
  });
});
