/**
 * `PresetManagementPage` — the node-preset library. It had NO test at all, which
 * is how both of the defects this suite pins survived: the page filtered and
 * searched the loaded page in memory (so a preset on page 3 was invisible to a
 * search that should have found it), and "Load more" REPLACED the rows instead of
 * appending.
 *
 * What is asserted here is the page's own wiring, not the grid's rendering: the
 * data-grid is mocked so `useDataGrid`'s options object can be inspected directly.
 * The filter chrome is NOT mocked — the point of several of these tests is that a
 * real click on a real control turns into a real server param.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodePreset, PresetFacets } from '@/features/workflow-canvas/api/presetTypes';

const mockT = (key: string, options?: Record<string, unknown>) => {
  // Facet options fold their count into the accessible name via this key. Mirror
  // the real string so the assertions below see "label, count" rather than the
  // bare key, which would make every counted option indistinguishable.
  const template = key.endsWith('FILTERS.OPTION_WITH_COUNT') ? '{{value}}, {{amount}}' : key;
  return template
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Debouncing is its own unit with its own tests; here it would only add timer
// plumbing to every search assertion.
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (value: unknown) => value }));

const { navigateMock, searchParams } = vi.hoisted(() => ({
  navigateMock: vi.fn(),
  searchParams: { current: {} as Record<string, unknown> },
}));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  useSearch: () => searchParams.current,
  // The detail drawer's "used by" link needs a router; a plain anchor is enough
  // for a page-level suite (the link itself is asserted in PresetDetail.test.tsx).
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));

const hasScope = vi.fn<(scope: string) => boolean>(() => false);
vi.mock('@/authorization', () => ({ usePermission: () => ({ hasScope }) }));

// `vi.hoisted` because the mock factory below puts these fns directly in the
// returned object, which is evaluated when the factory runs — before this file's
// `const` initializers would have executed.
const { toastError, toastSuccess, toastInfo } = vi.hoisted(() => ({
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
  toastInfo: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    toast: { error: toastError, success: toastSuccess, info: toastInfo },
  };
});

const gridOptions = vi.fn();
const selectionClear = vi.fn();
// The node catalog reads live in `nodeHooks` and are only needed by the create
// dialog's pickers; mocking them keeps this suite off a QueryClientProvider.
vi.mock('@/features/workflow-canvas/api/nodeHooks', () => ({
  useNodes: () => ({ data: [{ nodeId: 'mediaconvert-submit', title: 'MediaConvert' }] }),
  useNodeVersions: () => ({ data: [{ nodeId: 'mediaconvert-submit', version: '2.2.0' }] }),
  useNodeVersion: () => ({ data: undefined, isLoading: false, isError: true }),
}));
vi.mock('@/shared/components/ui/data-grid', () => ({
  DataGrid: () => <div data-testid="data-grid" />,
  DataGridToolbar: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="data-grid-toolbar">{children}</div>
  ),
  useDataGrid: (options: unknown) => {
    gridOptions(options);
    return { selection: { clear: selectionClear, count: 0 } };
  },
  useInfiniteListAdapter: (query: {
    data?: { pages: Array<{ data: { items: NodePreset[] } }> };
  }) => ({
    rows: query.data?.pages.flatMap((page) => page.data.items) ?? [],
    isLoading: false,
    isFetchingNextPage: false,
    hasMore: false,
    fetchNextPage: vi.fn(),
    isError: false,
    refetch: vi.fn(),
  }),
  serverSortParams: () => ({ field: 'updated_at', order: 'desc' }),
  // Real implementations: they are pure string helpers and the URL round-trip is
  // part of what this suite asserts.
  parseSorting: (raw: unknown) =>
    typeof raw === 'string' && raw
      ? raw
          .split(',')
          .filter(Boolean)
          .map((token) => ({
            id: token.startsWith('-') ? token.slice(1) : token,
            desc: token.startsWith('-'),
          }))
      : [],
  serializeSorting: (sorting: Array<{ id: string; desc: boolean }>) =>
    sorting.length ? sorting.map((s) => (s.desc ? `-${s.id}` : s.id)).join(',') : undefined,
  renderDateCell: (value: unknown) => <span>{String(value)}</span>,
}));

const libraryQuery = vi.fn();
const facetsQuery = vi.fn();
const updateMutate = vi.fn();
const copyMutate = vi.fn();
const deleteMutate = vi.fn();
const restoreMutate = vi.fn();
vi.mock('@/features/workflow-canvas/api/presetHooks', () => ({
  usePresetLibraryInfinite: (filters: unknown, options: unknown) => libraryQuery(filters, options),
  usePresetFacets: (scope: unknown) => facetsQuery(scope),
  presetLibraryIsDegraded: (data?: {
    pages: Array<{ meta?: { summary?: { degraded?: boolean } } }>;
  }) => Boolean(data?.pages.some((page) => page.meta?.summary?.degraded)),
  useUpdatePreset: () => ({ mutate: updateMutate, isPending: false }),
  useCopyPresetToTenant: () => ({ mutate: copyMutate, isPending: false }),
  useDeletePreset: () => ({ mutate: deleteMutate, isPending: false }),
  useRestorePreset: () => ({ mutate: restoreMutate, isPending: false }),
  // Read by the detail drawer. Answering with the fixture keeps this suite about
  // the page's wiring; the drawer has its own suite.
  usePreset: () => ({ data: undefined, isError: false, isFetching: false, refetch: vi.fn() }),
  usePresetVersions: () => ({ data: [], isLoading: false, isError: false }),
  useCreatePreset: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

// The delete dialog and the detail drawer both report preset usage, which reads the
// PIPELINES list. Mocked so this suite needs no QueryClient.
vi.mock('../usePresetUsage', () => ({
  usePresetUsage: () => ({ count: 0, atLeast: false, isLoading: false, isError: false }),
}));

// The upgrade planner reads the PIPELINES api (a list plus a detail fan-out) and has its
// own suite. Stubbed here so this file stays about the page's wiring rather than
// standing up a second feature's query surface.
vi.mock('../PresetUpgradeDialog', () => ({
  PresetUpgradeDialog: ({ preset }: { preset: NodePreset }) => (
    <div data-testid="preset-upgrade-dialog-stub">{preset.presetId}</div>
  ),
}));

import { PresetManagementPage } from '../PresetManagementPage';
function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: 'H.264 720p proxy',
    icon: 'film',
    origin: 'tenant',
    ownerTenantId: 't-1',
    tags: ['proxy', 'h264'],
    partial: false,
    configuration: {},
    revision: 3,
    latestVersion: null,
    copiedFrom: null,
    deprecated: false,
    createdBy: 'user-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

function setup({
  items = [preset()],
  degraded = false,
  // The bucket shape the API actually returns (`{value, count}`), not bare strings.
  // The page used to type these as `string[]` and call `.toUpperCase()` on an
  // object, which threw the moment a scope had any facet values at all.
  facets = {
    nodes: [
      { value: 'mediaconvert-submit', count: 1 },
      { value: 'ffmpeg', count: 3 },
    ],
    origins: [
      { value: 'tenant', count: 1 },
      { value: 'system', count: 3 },
    ],
    tags: [
      { value: 'proxy', count: 2 },
      { value: 'hd', count: 1 },
    ],
  },
  platformAdmin = false,
}: {
  items?: NodePreset[];
  degraded?: boolean;
  facets?: PresetFacets | undefined;
  platformAdmin?: boolean;
} = {}) {
  hasScope.mockImplementation((scope: string) => platformAdmin && scope.startsWith('platform'));
  libraryQuery.mockReturnValue({
    data: {
      pages: [
        {
          data: { items, pagination: { nextCursor: null, hasMore: false, pageSize: 100 } },
          ...(degraded
            ? { meta: { summary: { degraded: true, reason: 'SEARCH_UNAVAILABLE' } } }
            : {}),
        },
      ],
      pageParams: [undefined],
    },
  });
  facetsQuery.mockReturnValue({ data: facets });
  return render(<PresetManagementPage />);
}

/** The most recent `useDataGrid` options object. */
function latestGridOptions() {
  const calls = gridOptions.mock.calls;
  return calls[calls.length - 1][0] as {
    getRowId: (row: NodePreset) => string;
    initialSorting: Array<{ id: string; desc: boolean }>;
    onRowClick: (row: NodePreset) => void;
    rowActions: Array<{
      id: string;
      isHidden?: (row: NodePreset) => boolean;
      onAction: (row: NodePreset) => void;
    }>;
    bulkActions: Array<{ id: string; onAction: (ids: string[]) => void }>;
    initialColumnVisibility: Record<string, boolean>;
    persistViewState?: boolean;
    infiniteScroll?: boolean;
    virtualizationThreshold?: number;
    features: Record<string, unknown>;
  };
}

/** The filters object the library hook last received. */
function latestFilters() {
  const calls = libraryQuery.mock.calls;
  return calls[calls.length - 1][0] as Record<string, unknown>;
}

/** Accessible-name matcher for a facet option: the label, with or without a count. */
function optionName(label: string): RegExp {
  return new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(, \\d+)?$`);
}

/** Open a filter axis popover and toggle one of its options. */
async function toggleFilterOption(
  user: ReturnType<typeof userEvent.setup>,
  axis: string,
  option: string
) {
  await user.click(screen.getByRole('button', { name: new RegExp(axis) }));
  await user.click(await screen.findByRole('checkbox', { name: optionName(option) }));
}

beforeEach(() => {
  vi.clearAllMocks();
  searchParams.current = {};
});

describe('server-side filtering (the client-side-filter defect)', () => {
  it('sends the search term as a server param instead of filtering in memory', async () => {
    const user = userEvent.setup();
    setup();

    await user.type(
      screen.getByRole('textbox', { name: 'PRESETS.MANAGEMENT.FILTER_SEARCH' }),
      'ladder'
    );

    await waitFor(() => expect(latestFilters().search).toBe('ladder'));
  });

  it('omits an empty search rather than sending a blank param', () => {
    setup();
    expect(latestFilters().search).toBeUndefined();
  });

  it('defaults to the caller-scoped slice', () => {
    setup();
    expect(latestFilters().scope).toBe('mine');
  });

  it('sends the origin filter as a server param', async () => {
    const user = userEvent.setup();
    setup();

    await toggleFilterOption(user, 'PRESETS.MANAGEMENT.COLUMN_ORIGIN', 'PRESETS.ORIGIN.SYSTEM');

    await waitFor(() => expect(latestFilters().origin).toEqual(['system']));
  });

  it('sends every selected node id — the axis is a real multi-select', async () => {
    const user = userEvent.setup();
    setup();

    // Used to keep only the last click (`values.slice(-1)`) because the route read
    // `nodeId` as a single value, which made a checkbox list behave like a radio
    // group: ticking a second node silently unticked the first.
    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.COLUMN_NODE/ }));
    await user.click(await screen.findByRole('checkbox', { name: optionName('ffmpeg') }));
    await user.click(screen.getByRole('checkbox', { name: optionName('mediaconvert-submit') }));

    await waitFor(() => expect(latestFilters().nodeId).toEqual(['ffmpeg', 'mediaconvert-submit']));
  });

  it('omits the node axis entirely when nothing is ticked', () => {
    setup();
    expect(latestFilters().nodeId).toBeUndefined();
  });

  it('sends tags as a server param', async () => {
    const user = userEvent.setup();
    setup();

    await toggleFilterOption(user, 'PRESETS.MANAGEMENT.COLUMN_TAGS', 'proxy');

    await waitFor(() => expect(latestFilters().tags).toEqual(['proxy']));
  });

  it('forwards the grid sort selection as sort_by / sort_order', () => {
    setup();
    expect(latestFilters().sortBy).toBe('updated_at');
    expect(latestFilters().sortOrder).toBe('desc');
  });

  it('omits includeDeprecated until it is asked for', () => {
    setup();
    expect(latestFilters().includeDeprecated).toBeUndefined();
  });
});

describe('filter axes come from the server facets', () => {
  it('offers the facet node values, not just what is on the page', async () => {
    const user = userEvent.setup();
    // The single loaded row is a mediaconvert preset; `ffmpeg` exists only in the
    // facets, which is the whole reason the endpoint exists.
    setup();

    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.COLUMN_NODE/ }));

    expect(await screen.findByRole('checkbox', { name: 'ffmpeg, 3' })).toBeInTheDocument();
  });

  it('requests facets for the scope being listed, so the axes match the list', () => {
    setup();
    expect(facetsQuery).toHaveBeenCalledWith('mine');
  });

  it('renders the origin axis from the bucket shape the API sends (shared scope)', async () => {
    // Regression: `PRESETS.ORIGIN.${origin.toUpperCase()}` was called on the bucket
    // OBJECT, so the page threw "toUpperCase is not a function". It only surfaced on
    // the shared scope because under `mine` a fresh tenant has no facet values and
    // the code fell through to the hardcoded string fallback.
    const user = userEvent.setup();
    setup({
      facets: {
        nodes: [{ value: 'mediaconvert-submit', count: 4 }],
        origins: [
          { value: 'system', count: 4 },
          { value: 'platform', count: 2 },
        ],
        tags: [],
      },
    });

    // The Library control is a multi-select over the two libraries and starts with
    // "My presets" ticked, so its trigger is named through `FILTERS.AXIS_WITH_COUNT`
    // plus that value. Tick "Shared catalog" and untick "My presets" to read the
    // shared catalog alone.
    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.SCOPE_MINE/ }));
    await user.click(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_SHARED' })
    );
    await user.click(screen.getByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_MINE' }));
    await waitFor(() => expect(facetsQuery).toHaveBeenLastCalledWith('shared'));
    // The popover is modal; dismiss it so the origin trigger is reachable again.
    await user.keyboard('{Escape}');

    await user.click(
      await screen.findByRole('button', { name: /PRESETS\.MANAGEMENT\.COLUMN_ORIGIN/ })
    );
    expect(
      await screen.findByRole('checkbox', { name: 'PRESETS.ORIGIN.SYSTEM, 4' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('checkbox', { name: 'PRESETS.ORIGIN.PLATFORM, 2' })
    ).toBeInTheDocument();
    // Not offered: the facet says no tenant preset is visible in this scope.
    expect(
      screen.queryByRole('checkbox', { name: /PRESETS\.ORIGIN\.TENANT/ })
    ).not.toBeInTheDocument();
  });

  it('falls back to the three known origins when facets are empty (search outage)', async () => {
    const user = userEvent.setup();
    setup({ facets: { nodes: [], origins: [], tags: [] } });

    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.COLUMN_ORIGIN/ }));

    for (const origin of ['SYSTEM', 'PLATFORM', 'TENANT']) {
      expect(
        await screen.findByRole('checkbox', { name: `PRESETS.ORIGIN.${origin}` })
      ).toBeInTheDocument();
    }
  });
});

describe('every filter axis keeps every selection', () => {
  /** Tick two options on one axis and return the filters the grid asked for. */
  async function tickTwo(axis: string, first: string, second: string) {
    const user = userEvent.setup();
    setup();
    await user.click(screen.getByRole('button', { name: new RegExp(axis) }));
    await user.click(await screen.findByRole('checkbox', { name: optionName(first) }));
    await user.click(screen.getByRole('checkbox', { name: optionName(second) }));
    return user;
  }

  // The node axis used to discard all but the last click, so a checkbox list behaved
  // like a radio group. These pin the property for every axis rather than only the
  // one that regressed.
  it('origin keeps both', async () => {
    await tickTwo(
      'PRESETS.MANAGEMENT.COLUMN_ORIGIN',
      'PRESETS.ORIGIN.TENANT',
      'PRESETS.ORIGIN.SYSTEM'
    );
    await waitFor(() => expect(latestFilters().origin).toEqual(['tenant', 'system']));
  });

  it('node type keeps both', async () => {
    await tickTwo('PRESETS.MANAGEMENT.COLUMN_NODE', 'mediaconvert-submit', 'ffmpeg');
    await waitFor(() => expect(latestFilters().nodeId).toEqual(['mediaconvert-submit', 'ffmpeg']));
  });

  it('tags keeps both', async () => {
    await tickTwo('PRESETS.MANAGEMENT.COLUMN_TAGS', 'proxy', 'hd');
    await waitFor(() => expect(latestFilters().tags).toEqual(['proxy', 'hd']));
  });

  it('library keeps both, which the server reads as the whole catalog', async () => {
    const user = userEvent.setup();
    setup();
    // "My presets" starts ticked, so ticking "Shared catalog" is the two-selection
    // case; the pair maps onto the API's single `scope` as `all`.
    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.SCOPE_MINE/ }));
    await user.click(
      await screen.findByRole('checkbox', { name: optionName('PRESETS.MANAGEMENT.SCOPE_SHARED') })
    );
    await waitFor(() => expect(latestFilters().scope).toBe('all'));
  });
});

describe('the Library filter is a multi-select over the two libraries', () => {
  async function openLibrary(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: /PRESETS\.MANAGEMENT\.SCOPE_/ }));
  }

  it('offers exactly My presets and Shared catalog — no third combined option', async () => {
    const user = userEvent.setup();
    setup();
    await openLibrary(user);

    expect(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_MINE' })
    ).toBeChecked();
    expect(
      screen.getByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_SHARED' })
    ).not.toBeChecked();
    expect(
      screen.queryByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_ALL' })
    ).not.toBeInTheDocument();
  });

  it('ticking Shared on top of Mine asks the server for everything (scope=all)', async () => {
    const user = userEvent.setup();
    setup();
    await openLibrary(user);
    await user.click(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_SHARED' })
    );

    await waitFor(() => expect(latestFilters().scope).toBe('all'));
    expect(facetsQuery).toHaveBeenLastCalledWith('all');
  });

  it('unticking everything is "no filter", which is also everything', async () => {
    const user = userEvent.setup();
    setup();
    await openLibrary(user);
    await user.click(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_MINE' })
    );

    // Never collapses to a narrower slice than the reader asked for.
    await waitFor(() => expect(latestFilters().scope).toBe('all'));
  });

  it('removing the Shared chip drops back to My presets', async () => {
    const user = userEvent.setup();
    setup();
    await openLibrary(user);
    await user.click(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.SCOPE_SHARED' })
    );
    await user.keyboard('{Escape}');

    // The chip names the axis and the library it drops; its remove control is the
    // shared `FILTERS.REMOVE_FILTER` button (the key-echoing mock cannot interpolate
    // which one, so scope by the chip's text first).
    const label = await screen.findByText(
      'PRESETS.MANAGEMENT.FILTER_SCOPE: PRESETS.MANAGEMENT.SCOPE_SHARED'
    );
    // Walk up to the chip: the first ancestor that contains a remove button.
    let chip: HTMLElement | null = label;
    while (chip && !chip.querySelector('button')) chip = chip.parentElement;
    const remove = within(chip!).getByRole('button', { name: /FILTERS\.REMOVE_FILTER/ });
    await user.click(remove);
    await waitFor(() => expect(latestFilters().scope).toBe('mine'));
  });
});

describe('degraded mode is stated, not hidden', () => {
  it('shows the notice when a page came from the search-outage fallback', () => {
    setup({ degraded: true });
    expect(screen.getByTestId('preset-library-degraded')).toHaveTextContent(
      'PRESETS.MANAGEMENT.DEGRADED_NOTICE'
    );
  });

  it('shows nothing when search is healthy', () => {
    setup();
    expect(screen.queryByTestId('preset-library-degraded')).not.toBeInTheDocument();
  });
});

describe('row identity', () => {
  it('composes nodeId and presetId', () => {
    setup();
    // Preset ids are unique PER NODE. Keying on presetId alone would collide two
    // different nodes' "web-proxy" into one row — and selection, optimistic swaps
    // and the virtualizer all key off this.
    expect(latestGridOptions().getRowId(preset())).toBe('mediaconvert-submit:web-proxy');
  });
});

describe('row actions respect origin and scope', () => {
  function visibleActions(row: NodePreset): string[] {
    return latestGridOptions()
      .rowActions.filter((action) => !action.isHidden?.(row))
      .map((action) => action.id);
  }

  it('a tenant preset can be edited, upgraded, deprecated and deleted', () => {
    setup();
    // `upgrade` is offered on every plane: a tenant preset is mutable, so its instances
    // can be behind its `revision` exactly as a shared one can be behind a version.
    expect(visibleActions(preset())).toEqual(['edit', 'upgrade', 'deprecate', 'delete']);
  });

  it('a tenant preset offers copy to nobody — copy is the shared-plane escape hatch', () => {
    setup();
    expect(visibleActions(preset())).not.toContain('copy');
  });

  it('a non-admin gets copy and upgrade on a system preset, and nothing else', () => {
    setup();
    // Upgrade is a pipelines-side edit, authorized per pipeline by the pipelines API —
    // it is not platform governance, so it is not admin-gated here.
    expect(
      visibleActions(preset({ origin: 'system', revision: 0, latestVersion: '1.0.0' }))
    ).toEqual(['copy', 'upgrade']);
  });

  it('a platform admin can publish and deprecate a platform preset', () => {
    setup({ platformAdmin: true });
    const actions = visibleActions(preset({ origin: 'platform', latestVersion: '2.0.0' }));
    expect(actions).toContain('publish');
    expect(actions).toContain('deprecate');
    expect(actions).toContain('copy');
  });

  it('a non-admin cannot publish or deprecate a platform preset', () => {
    setup();
    const actions = visibleActions(preset({ origin: 'platform', latestVersion: '2.0.0' }));
    expect(actions).not.toContain('publish');
    expect(actions).not.toContain('deprecate');
  });

  it('a deprecated preset offers undeprecate instead of deprecate', () => {
    setup();
    const actions = visibleActions(preset({ deprecated: true }));
    expect(actions).toContain('undeprecate');
    expect(actions).not.toContain('deprecate');
  });

  it('a tombstoned preset offers restore and never delete', () => {
    setup();
    const actions = visibleActions(preset({ deleted: true }));
    expect(actions).toContain('restore');
    expect(actions).not.toContain('delete');
  });

  it('a platform admin can announce a sunset on a shared preset', () => {
    setup({ platformAdmin: true });
    expect(visibleActions(preset({ origin: 'platform', latestVersion: '2.0.0' }))).toContain(
      'sunset'
    );
    expect(visibleActions(preset({ origin: 'system', latestVersion: '1.0.0' }))).toContain(
      'sunset'
    );
  });

  it('a non-admin is never offered a sunset', () => {
    setup();
    expect(visibleActions(preset({ origin: 'platform', latestVersion: '2.0.0' }))).not.toContain(
      'sunset'
    );
  });

  it('a tenant preset is never offered a sunset, even to a platform admin', () => {
    setup({ platformAdmin: true });
    // The API refuses it outright (400 PRESET_015_SUNSET_NOT_APPLICABLE): a sunset
    // announces to OTHER tenants that a shared preset is going away, which a
    // single-tenant preset cannot do. Offering it would be an action that cannot
    // succeed.
    expect(visibleActions(preset())).not.toContain('sunset');
  });
});

describe('mutations go through the hooks, with the row own nodeId', () => {
  function invoke(id: string, row: NodePreset) {
    const action = latestGridOptions().rowActions.find((candidate) => candidate.id === id);
    if (!action) throw new Error(`no row action ${id}`);
    action.onAction(row);
  }

  it('deprecating a tenant preset sends its expected revision', () => {
    setup();
    invoke('deprecate', preset({ revision: 7 }));

    expect(updateMutate).toHaveBeenCalledWith(
      {
        nodeId: 'mediaconvert-submit',
        presetId: 'web-proxy',
        data: { deprecated: true, expectedRevision: 7 },
      },
      expect.anything()
    );
  });

  it('deprecating a shared preset sends no revision — that plane has none', () => {
    setup({ platformAdmin: true });
    invoke('deprecate', preset({ origin: 'platform', latestVersion: '2.0.0' }));

    expect(updateMutate).toHaveBeenCalledWith(
      { nodeId: 'mediaconvert-submit', presetId: 'web-proxy', data: { deprecated: true } },
      expect.anything()
    );
  });

  it('copy opens the rename dialog rather than copying immediately', async () => {
    setup();
    invoke('copy', preset({ nodeId: 'ffmpeg', origin: 'system', name: 'Web proxy 720p' }));

    // The copy exists to diverge from its source; an unnamed one is
    // indistinguishable from it in the very list the user looks at next. So the
    // action must NOT fire a mutation on click.
    expect(copyMutate).not.toHaveBeenCalled();
    expect(await screen.findByText('PRESETS.MANAGEMENT.COPY_TITLE')).toBeInTheDocument();
  });

  it('sunset opens the dialog rather than writing a date nobody chose', async () => {
    setup({ platformAdmin: true });
    invoke('sunset', preset({ origin: 'platform', latestVersion: '2.0.0' }));

    // A sunset carries a date AND a note explaining what to use instead; a one-click
    // row action could supply neither.
    expect(updateMutate).not.toHaveBeenCalled();
    expect(await screen.findByText('PRESETS.MANAGEMENT.SUNSET_TITLE')).toBeInTheDocument();
  });

  it('upgrade opens the planner rather than writing to pipelines immediately', async () => {
    setup();
    invoke('upgrade', preset({ presetId: 'web-proxy' }));

    // The plan IS the dry run: a bulk write over pipeline definitions has to be
    // confirmable before it happens, not summarised afterwards. The planner is stubbed
    // here — it reads the pipelines API and has its own suite; this asserts the wiring.
    const opened = await screen.findByTestId('preset-upgrade-dialog-stub');
    expect(opened).toHaveTextContent('web-proxy');
  });

  it('restoring carries the row nodeId', () => {
    setup();
    invoke('restore', preset({ deleted: true }));

    expect(restoreMutate).toHaveBeenCalledWith(
      { nodeId: 'mediaconvert-submit', presetId: 'web-proxy' },
      expect.anything()
    );
  });
});

describe('bulk deprecate', () => {
  function runBulk(ids: string[]) {
    const action = latestGridOptions().bulkActions.find((c) => c.id === 'bulk-deprecate');
    if (!action) throw new Error('no bulk-deprecate action');
    action.onAction(ids);
  }

  it('deprecates every eligible selected row', () => {
    setup({
      items: [preset({ presetId: 'a' }), preset({ presetId: 'b' })],
    });

    runBulk(['mediaconvert-submit:a', 'mediaconvert-submit:b']);

    expect(updateMutate).toHaveBeenCalledTimes(2);
  });

  it('skips rows the caller may not deprecate and says so', () => {
    // A non-admin selecting a system preset: the server would 403 every one of
    // these, so a silent no-op would read as "nothing happened, no idea why".
    setup({ items: [preset({ presetId: 'sys', origin: 'system' })] });

    runBulk(['mediaconvert-submit:sys']);

    expect(updateMutate).not.toHaveBeenCalled();
    expect(toastInfo).toHaveBeenCalledWith('PRESETS.MANAGEMENT.BULK_NOTHING_ELIGIBLE');
  });

  it('skips already-deprecated rows', () => {
    setup({ items: [preset({ presetId: 'old', deprecated: true })] });

    runBulk(['mediaconvert-submit:old']);

    expect(updateMutate).not.toHaveBeenCalled();
  });
});

describe('applied chips and clear-all', () => {
  it('clear-all clears the search box too', async () => {
    const user = userEvent.setup();
    setup();
    const box = screen.getByRole('textbox', { name: 'PRESETS.MANAGEMENT.FILTER_SEARCH' });
    await user.type(box, 'ladder');
    await waitFor(() => expect(latestFilters().search).toBe('ladder'));

    // A clear-all that leaves the search populated is the most common way a user
    // concludes the filters are broken.
    await user.click(screen.getByRole('button', { name: /FILTERS\.CLEAR_ALL/ }));

    await waitFor(() => expect(latestFilters().search).toBeUndefined());
    expect(box).toHaveValue('');
  });

  it('shows a removable chip per applied axis', async () => {
    const user = userEvent.setup();
    setup();

    await toggleFilterOption(user, 'PRESETS.MANAGEMENT.COLUMN_ORIGIN', 'PRESETS.ORIGIN.SYSTEM');
    await waitFor(() => expect(latestFilters().origin).toEqual(['system']));

    // Dismiss the popover before querying the page: while it is open RAC marks the
    // rest of the tree `aria-hidden`, so a role query finds nothing outside it.
    await user.keyboard('{Escape}');

    // Fully worded label, so the chip says which axis it drops rather than just
    // echoing the value.
    expect(
      await screen.findByText('PRESETS.MANAGEMENT.COLUMN_ORIGIN: PRESETS.ORIGIN.SYSTEM')
    ).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /FILTERS\.REMOVE_FILTER/ })).not.toHaveLength(0);
  });
});

describe('grid configuration', () => {
  it('is a virtualized, infinite, persisted server grid', () => {
    setup();
    const options = latestGridOptions();
    expect(options.virtualizationThreshold).toBe(0);
    expect(options.infiniteScroll).toBe(true);
    expect(options.persistViewState).toBe(true);
  });

  it('requests a page big enough that the first screen rarely refetches', () => {
    setup();
    const calls = libraryQuery.mock.calls;
    expect((calls[calls.length - 1][1] as { pageSize: number }).pageSize).toBe(100);
  });

  it('hides the opt-in columns by default', () => {
    setup();
    expect(latestGridOptions().initialColumnVisibility).toEqual({
      tags: false,
      createdAt: false,
      // Empty on almost every library, so it is opt-in like the other two: it exists
      // for the case where a catalog owner is working through announcements and wants
      // the dates side by side rather than one drawer at a time.
      sunsetAt: false,
    });
  });

  it('clears the selection when the filters change', async () => {
    const user = userEvent.setup();
    setup();
    selectionClear.mockClear();

    await user.type(screen.getByRole('textbox', { name: 'PRESETS.MANAGEMENT.FILTER_SEARCH' }), 'x');

    // Consumer-owned filters bypass the grid's own reset, so a stale selection
    // would apply to rows that are no longer visible.
    await waitFor(() => expect(selectionClear).toHaveBeenCalled());
  });
});

describe('the deep link from a pipeline provenance chip', () => {
  it('opens the drawer on the linked preset', async () => {
    searchParams.current = { nodeId: 'mediaconvert-submit', presetId: 'web-proxy' };
    setup();

    // The chip's whole promise is "view in preset library" landing on THAT preset.
    // Before this the link only reached the page and the user had to find the row.
    expect(await screen.findByTestId('preset-detail')).toBeInTheDocument();
  });

  it('pre-filters the grid to the linked node, so the row is on the first page', () => {
    searchParams.current = { nodeId: 'ffmpeg', presetId: 'web-proxy' };
    setup();

    expect(latestFilters().nodeId).toEqual(['ffmpeg']);
  });

  it('opens nothing without both halves of the link', () => {
    // A nodeId alone is a filter, not a selection.
    searchParams.current = { nodeId: 'ffmpeg' };
    setup();

    expect(screen.queryByTestId('preset-detail')).not.toBeInTheDocument();
  });

  it('seeds the sort from the URL so a shared link reproduces the order', () => {
    searchParams.current = { sort: '-updatedAt' };
    setup();

    expect(latestGridOptions().initialSorting).toEqual([{ id: 'updatedAt', desc: true }]);
  });

  it('falls back to the default sort when the URL says nothing', () => {
    setup();
    expect(latestGridOptions().initialSorting).toEqual([{ id: 'name', desc: false }]);
  });

  it('writes the sort back to the URL, preserving the deep-link params', () => {
    searchParams.current = { nodeId: 'ffmpeg', presetId: 'web-proxy' };
    setup();

    expect(navigateMock).toHaveBeenCalled();
    const call = navigateMock.mock.calls[navigateMock.mock.calls.length - 1][0] as {
      search: (prev: Record<string, unknown>) => Record<string, unknown>;
      replace?: boolean;
    };
    // `replace` because a sort is not a navigation — otherwise the back button
    // walks through every column the user clicked.
    expect(call.replace).toBe(true);
    // Shallow-merged: dropping nodeId/presetId here would close the drawer the
    // link just opened.
    expect(call.search({ nodeId: 'ffmpeg', presetId: 'web-proxy' })).toEqual({
      nodeId: 'ffmpeg',
      presetId: 'web-proxy',
      sort: 'name',
    });
  });

  it('opens the drawer when a row is clicked', async () => {
    setup();
    latestGridOptions().onRowClick(preset());

    expect(await screen.findByTestId('preset-detail')).toBeInTheDocument();
  });
});

describe('create from scratch', () => {
  it('offers a create action, so the library is not read-only', async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_ACTION' }));

    expect(await screen.findByText('PRESETS.MANAGEMENT.CREATE_TITLE')).toBeInTheDocument();
  });

  it('does not offer the platform scope to a non-admin', async () => {
    const user = userEvent.setup();
    setup();

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_ACTION' }));

    expect(
      screen.queryByRole('checkbox', { name: 'PRESETS.MANAGEMENT.CREATE_AS_PLATFORM' })
    ).not.toBeInTheDocument();
  });

  it('offers the platform scope to a platform admin', async () => {
    const user = userEvent.setup();
    setup({ platformAdmin: true });

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_ACTION' }));

    expect(
      await screen.findByRole('checkbox', { name: 'PRESETS.MANAGEMENT.CREATE_AS_PLATFORM' })
    ).toBeInTheDocument();
  });
});

describe('empty state', () => {
  it('says "no results" when filters are applied', async () => {
    const user = userEvent.setup();
    setup({ items: [] });

    await user.type(
      screen.getByRole('textbox', { name: 'PRESETS.MANAGEMENT.FILTER_SEARCH' }),
      'zzz'
    );

    await waitFor(() => {
      const options = gridOptions.mock.calls[gridOptions.mock.calls.length - 1][0] as {
        stateRenderers: { empty: React.ReactNode };
      };
      render(<>{options.stateRenderers.empty}</>);
      expect(screen.getByText('PRESETS.MANAGEMENT.NO_RESULTS')).toBeInTheDocument();
    });
  });

  it('says "no presets yet" with a next step when nothing is filtered', () => {
    setup({ items: [] });
    const options = gridOptions.mock.calls[gridOptions.mock.calls.length - 1][0] as {
      stateRenderers: { empty: React.ReactNode };
    };
    render(<>{options.stateRenderers.empty}</>);

    expect(screen.getByText('PRESETS.MANAGEMENT.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.getByText('PRESETS.MANAGEMENT.EMPTY_DESCRIPTION')).toBeInTheDocument();
  });
});
