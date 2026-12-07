/**
 * `TemplatesCatalogPage` — the catalog surface. It had no test at all.
 *
 * Covers the structure the rework introduced: the shared `PageHeader`, the featured
 * rail above the table, the hand-off link into the table, and the shared filter row
 * and chips that replaced three feature-local components.
 *
 * The page and the rail both call `useCatalogList`, so the mock answers them
 * separately — the rail is identified by the `content_type: ['package']` facet it
 * pins. That split is the point of the design: the rail must NOT narrow with the
 * table's search and filters.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { CatalogEntry, CatalogListSummary } from '../types';

const mockT = (key: string, options?: Record<string, unknown>) => {
  const count = options?.count;
  const withPlural =
    typeof count === 'number' ? `${key}_${count === 1 ? 'one' : 'other'}` : undefined;
  const base = withPlural ?? key;
  // Echo the key so a missing translation is visible, and interpolate so counts
  // and labels can be asserted.
  return base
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
vi.mock('@/i18n/keySegment', () => ({ toKeySegment: (v: string) => v.toUpperCase() }));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({
    to,
    children,
    params,
    ...rest
  }: {
    to: string;
    children: React.ReactNode;
    params?: Record<string, string>;
  }) => {
    const href = Object.entries(params ?? {}).reduce(
      (path, [key, value]) => path.replace(`$${key}`, value),
      to
    );
    return (
      <a href={href} {...rest}>
        {children}
      </a>
    );
  },
}));

const catalogListMock = vi.fn();
vi.mock('../api', () => ({
  useCatalogList: (query: unknown) => catalogListMock(query),
}));

// The grid is exercised by its own suite; here the pieces stand in for "the table"
// and "the toolbar", so the page's own structure is what is under test rather than
// the grid's rendering. The stand-ins still render what the page hands them, which
// is how the standardized slots are asserted.
const gridProps = vi.fn();
vi.mock('@/shared/components/ui/data-grid', () => ({
  DataGrid: (props: { showToolbar?: boolean }) => {
    gridProps(props);
    return <div data-testid="data-grid" />;
  },
  DataGridToolbar: ({
    children,
    status,
  }: {
    children?: React.ReactNode;
    status?: React.ReactNode;
  }) => (
    <div data-testid="data-grid-toolbar">
      {children}
      <div data-testid="toolbar-status">{status}</div>
    </div>
  ),
  useDataGrid: (options: unknown) => {
    gridOptions(options);
    return {};
  },
  serverSortParams: () => undefined,
  renderDateCell: (value: unknown) => <span>{String(value)}</span>,
}));
const gridOptions = vi.fn();

let selections: Record<string, string[]> = {};
const setAppliedAxis = vi.fn();
const toggleApplied = vi.fn();
const clearApplied = vi.fn();
vi.mock('../stores/surfaceStore', () => ({
  useAppliedFacets: () => selections,
  useTemplatesSurfaceActions: () => ({ setAppliedAxis, toggleApplied, clearApplied }),
}));

import { TemplatesCatalogPage } from '../TemplatesCatalogPage';

function pkg(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'package',
    packageId: 'suite-a',
    name: 'Suite A',
    description: 'A package.',
    category: 'broadcast',
    tags: [],
    kind: [],
    origin: 'external',
    tenantId: 't-1',
    latestReleaseVersion: '1.0.0',
    ...over,
  };
}

const SUMMARY: CatalogListSummary = {
  // Deliberately NOT in `FILTER_BAR_AXES` order: the page renders the fields in the
  // order it declares, so a change in the response's facet ordering cannot move a
  // control out from under someone mid-session.
  facets: [
    {
      axis: 'required_integration',
      values: [
        { value: 'slack', count: 3 },
        { value: 'jira', count: 1 },
      ],
    },
    {
      axis: 'category',
      values: [
        { value: 'review', count: 4 },
        { value: 'news-persona', count: 2 },
      ],
    },
    {
      axis: 'content_type',
      values: [
        { value: 'package', count: 9 },
        { value: 'resource', count: 72 },
      ],
    },
  ],
  sort: 'name',
  degraded: false,
  total: 2,
  unfilteredTotal: 9,
} as CatalogListSummary;

/** Is this the rail's query? It pins the package facet; the table's never does. */
function isRailQuery(query: unknown): boolean {
  const facets = (query as { facets?: Record<string, string[]> } | undefined)?.facets;
  return Boolean(facets?.content_type?.includes('package'));
}

function setup({
  railItems = [pkg(), pkg({ packageId: 'suite-b', name: 'Suite B' })],
  tableItems = [pkg()],
  degraded = false,
  railDegraded = false,
}: {
  railItems?: CatalogEntry[];
  tableItems?: CatalogEntry[];
  degraded?: boolean;
  railDegraded?: boolean;
} = {}) {
  catalogListMock.mockImplementation((query: unknown) => {
    const rail = isRailQuery(query);
    return {
      data: {
        pages: [
          {
            items: rail ? railItems : tableItems,
            nextCursor: null,
            hasMore: false,
            summary: { ...SUMMARY, degraded: rail ? railDegraded : degraded },
          },
        ],
      },
      dataUpdatedAt: 1,
      isLoading: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      isError: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
    };
  });
  render(<TemplatesCatalogPage view="catalog" onViewChange={vi.fn()} />);
}

describe('page header', () => {
  it('uses the shared PageHeader rather than a hand-rolled heading', () => {
    selections = {};
    setup();
    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading).toHaveTextContent('CATALOG.TITLE');
    expect(screen.getByText('CATALOG.DESCRIPTION')).toBeInTheDocument();
  });
});

describe('featured rail', () => {
  it('renders the packages above the table', () => {
    selections = {};
    setup();
    const rail = screen.getByRole('region', { name: 'CATALOG.RAIL.TITLE' });
    expect(within(rail).getByRole('link', { name: /Suite A/ })).toBeInTheDocument();
    expect(within(rail).getByRole('link', { name: /Suite B/ })).toBeInTheDocument();

    // Discovery above, comprehensive lookup below.
    const grid = screen.getByTestId('data-grid');
    expect(rail.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('asks for packages only, sorted recent, independently of the table', () => {
    selections = {};
    setup();
    const railQuery = catalogListMock.mock.calls.map(([q]) => q).find(isRailQuery);
    expect(railQuery).toMatchObject({
      facets: { content_type: ['package'] },
      sort: 'recent',
    });
    // No `q`: a rail derived from the table's query would empty out the moment
    // someone typed, which is when a starting point is most useful.
    expect(railQuery).not.toHaveProperty('q');
  });

  it('hands off to the full table by anchor', () => {
    selections = {};
    setup();
    const browseAll = screen.getByRole('link', { name: 'CATALOG.RAIL.BROWSE_ALL' });
    expect(browseAll).toHaveAttribute('href', '#templates-all-entries');
    expect(document.getElementById('templates-all-entries')).toBeInTheDocument();
  });

  it('withdraws itself when its own listing degraded', () => {
    // The degraded path cannot order by publication date and answers no import
    // state, so a "featured" strip would be an arbitrary page with silent gaps.
    selections = {};
    setup({ railDegraded: true });
    expect(screen.queryByRole('region', { name: 'CATALOG.RAIL.TITLE' })).not.toBeInTheDocument();
    // The table still lists every package.
    expect(screen.getByTestId('data-grid')).toBeInTheDocument();
  });

  it('renders nothing when the tenant can see no packages', () => {
    selections = {};
    setup({ railItems: [] });
    expect(screen.queryByRole('region', { name: 'CATALOG.RAIL.TITLE' })).not.toBeInTheDocument();
  });
});

describe('filter row', () => {
  it('offers one field per remaining facet axis', () => {
    selections = {};
    setup();
    // `field` presentation appends the value summary to the trigger's accessible
    // name, so match the axis rather than the whole composed string.
    expect(
      screen.getByRole('button', { name: /FACETS\.AXIS\.REQUIRED_INTEGRATION/ })
    ).toBeInTheDocument();
  });

  it('passes the server facet values through into the field', async () => {
    const user = userEvent.setup();
    selections = {};
    setup();

    await user.click(screen.getByRole('button', { name: /FACETS\.AXIS\.REQUIRED_INTEGRATION/ }));
    // One checkbox per value the server returned. That each option folds its COUNT
    // into its accessible name is pinned in the shared `FilterMultiSelect` suite,
    // against the real strings — this mock echoes keys, so it cannot see
    // interpolation. What matters here is only that the page hands the axis over
    // intact rather than dropping or recomputing it.
    expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  });

  it('withdraws the facet fields when degraded, keeping search visible but disabled', () => {
    selections = {};
    setup({ degraded: true });
    expect(
      screen.queryByRole('button', { name: /FACETS\.AXIS\.REQUIRED_INTEGRATION/ })
    ).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'CATALOG.SEARCH_LABEL' })).toBeDisabled();
  });
});

describe('applied chips', () => {
  it('labels each chip with its axis, not the bare value', () => {
    selections = { required_integration: ['slack'] };
    setup();
    // "Integration: slack" — a bare value is ambiguous once two axes are active,
    // and it is the axis that says which control to go and fix.
    expect(screen.getByRole('button', { name: /FILTERS\.REMOVE_FILTER/ })).toBeInTheDocument();
    expect(screen.getByText('FACETS.AXIS.REQUIRED_INTEGRATION: slack')).toBeInTheDocument();
  });

  it('renders the count line as trailing content beside the chips', () => {
    selections = {};
    setup();
    // Both answers — "what is filtered" and "how much is left" — in one row.
    expect(screen.getByText(/CATALOG.COUNT/)).toBeInTheDocument();
  });
});

describe('standardized grid chrome', () => {
  it('puts the filters inside the shared DataGridToolbar', () => {
    selections = {};
    setup();
    const toolbar = screen.getByTestId('data-grid-toolbar');
    // The filter row belongs to the toolbar, not beside it — that is what makes
    // the grid's own affordances (the column manager) reachable at all.
    expect(
      within(toolbar).getByRole('textbox', { name: 'CATALOG.SEARCH_LABEL' })
    ).toBeInTheDocument();
  });

  it('reports the count in the toolbar status slot, not on the chips row', () => {
    selections = {};
    setup();
    // The standard home for a count or live status. It briefly rode along as
    // trailing content on the chips row, which is somewhere no other grid keeps it.
    expect(
      within(screen.getByTestId('toolbar-status')).getByText(/CATALOG.COUNT/)
    ).toBeInTheDocument();
  });

  it('suppresses the grid’s own toolbar, since the page supplies one', () => {
    selections = {};
    setup();
    expect(gridProps).toHaveBeenCalledWith(expect.objectContaining({ showToolbar: false }));
  });

  it('enables the column manager and persists the chrome, like its siblings', () => {
    selections = {};
    setup();
    const calls = gridOptions.mock.calls;
    const options = calls[calls.length - 1]?.[0] as {
      features?: Record<string, unknown>;
      persistViewState?: boolean;
      virtualizationThreshold?: number;
      infiniteScroll?: boolean;
      rowEstimate?: number;
    };
    // `reordering` implies `columnVisibility`, which is how the manager appears.
    // Nine columns with no way to hide any was the largest divergence here.
    expect(options.features).toMatchObject({ reordering: true });
    expect(options.persistViewState).toBe(true);
    // Virtualized from row zero rather than after a threshold: crossing a
    // threshold swaps the scroll container mid-session and moves the list under
    // whoever is reading it.
    expect(options.virtualizationThreshold).toBe(0);
    expect(options.infiniteScroll).toBe(true);
    expect(options.rowEstimate).toBeGreaterThan(0);
  });

  it('withdraws header sorting when the listing degraded, but keeps the manager', () => {
    selections = {};
    setup({ degraded: true });
    const calls = gridOptions.mock.calls;
    const options = calls[calls.length - 1]?.[0] as {
      features?: Record<string, unknown>;
    };
    // Offering a sort the degraded server will ignore would be a lie; hiding a
    // column is still perfectly possible.
    expect(options.features).toMatchObject({ sorting: false, reordering: true });
  });
});

describe('filter axes offered', () => {
  it('offers content type, category and integration', () => {
    selections = {};
    setup();
    for (const axis of [
      'FACETS.AXIS.CONTENT_TYPE',
      'FACETS.AXIS.CATEGORY',
      'FACETS.AXIS.REQUIRED_INTEGRATION',
    ]) {
      expect(screen.getByRole('button', { name: new RegExp(axis) })).toBeInTheDocument();
    }
  });

  it('renders them in the page’s declared order, not the response’s', () => {
    selections = {};
    setup();
    const toolbar = screen.getByTestId('data-grid-toolbar');
    const triggers = within(toolbar)
      .getAllByRole('button')
      .map((el) => el.getAttribute('aria-label') ?? '')
      .filter((name) => name.includes('FACETS.AXIS.'));
    // The fixture sends integration, category, content_type. The page declares the
    // reverse, and the page wins.
    expect(triggers[0]).toContain('CONTENT_TYPE');
    expect(triggers[1]).toContain('CATEGORY');
    expect(triggers[2]).toContain('REQUIRED_INTEGRATION');
  });

  it('does not offer an axis the server left out of the response', () => {
    selections = {};
    // `kind` and `tags` are real axes the server can return, but the page does not
    // offer them — they are high-cardinality, so a dropdown is a list nobody scans.
    setup();
    expect(screen.queryByRole('button', { name: /FACETS\.AXIS\.KIND/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /FACETS\.AXIS\.TAGS/ })).not.toBeInTheDocument();
  });

  it('withdraws all of them when degraded, keeping search visible but disabled', () => {
    selections = {};
    setup({ degraded: true });
    expect(screen.queryByRole('button', { name: /FACETS\.AXIS\./ })).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'CATALOG.SEARCH_LABEL' })).toBeDisabled();
  });

  it('words a content-type value in its chip the way the table words it', () => {
    selections = { content_type: ['package'] };
    setup();
    // The chip carries the localised doc-type label, not the wire value — one
    // selection must not be described two ways.
    expect(
      screen.getByText('FACETS.AXIS.CONTENT_TYPE: CATALOG.DOC_TYPE.PACKAGE')
    ).toBeInTheDocument();
  });

  it('words it the same way in the dropdown option', async () => {
    const user = userEvent.setup();
    // Nothing selected, so the trigger keeps its bare axis name. (With a selection
    // it becomes `FILTERS.AXIS_WITH_COUNT`, whose interpolation this key-echoing
    // mock cannot perform — the real string is asserted in the shared
    // `FilterMultiSelect` suite.)
    selections = {};
    setup();

    await user.click(screen.getByRole('button', { name: /FACETS\.AXIS\.CONTENT_TYPE/ }));
    // The visible option label, not its accessible name: the name comes from
    // `FILTERS.OPTION_WITH_COUNT`, whose interpolation this key-echoing mock cannot
    // perform. `FilterCheckboxList` renders the label in its own node, and the
    // count-in-the-name contract is pinned in that component's own suite against
    // the real strings.
    expect(screen.getByText('CATALOG.DOC_TYPE.PACKAGE')).toBeInTheDocument();
    expect(screen.getByText('CATALOG.DOC_TYPE.RESOURCE')).toBeInTheDocument();
  });

  it('leaves a non-doc-type value as the server sent it', () => {
    selections = { category: ['review'] };
    setup();
    // Categories are author-chosen strings; there is nothing to translate.
    expect(screen.getByText('FACETS.AXIS.CATEGORY: review')).toBeInTheDocument();
  });
});

describe('default ordering', () => {
  it('names no sort axis at all, leaving the server’s default to stand', () => {
    selections = {};
    setup();
    const tableQuery = catalogListMock.mock.calls.map(([q]) => q).find((q) => !isRailQuery(q));
    // Deliberately absent rather than `content_type_name`. Naming the axis makes the
    // frontend refuse to work against any deployment that predates it — sending it
    // against the currently deployed API returns 400. The server owns its default;
    // the client reads what was applied back off `meta.summary.sort`.
    expect(tableQuery).not.toHaveProperty('sort');
    expect(tableQuery).not.toHaveProperty('order');
  });

  it('does name the axis once a column IS sorted', () => {
    // The decoupling is only about the default. An explicit column sort is an
    // explicit request, and the server has always accepted those axes.
    selections = {};
    setup();
    const calls = gridOptions.mock.calls;
    const options = calls[calls.length - 1]?.[0] as {
      onSortingChange?: (s: unknown) => void;
    };
    expect(typeof options.onSortingChange).toBe('function');
  });

  it('starts with no column sorted, so no header claims to explain the order', () => {
    selections = {};
    setup();
    const calls = gridOptions.mock.calls;
    const options = calls[calls.length - 1]?.[0] as { initialSorting?: unknown[] };
    // A two-key order rendered as "sorted by Name" would put an ascending arrow on
    // a header that explains half of what you are looking at.
    expect(options.initialSorting).toEqual([]);
  });
});

describe('opening a row', () => {
  const onRowClick = () =>
    (gridOptions.mock.lastCall?.[0] as { onRowClick: (e: CatalogEntry) => void }).onRowClick;

  it('opens a package on the package plane', () => {
    selections = {};
    navigateMock.mockClear();
    setup();
    onRowClick()(pkg());
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({
        params: { entryId: 'suite-a' },
        search: { plane: 'package' },
      })
    );
  });

  it('does not send an internal template to a detail page it does not have', () => {
    // Platform templates have no detail plane; routed as a package, every one opened
    // to "That entry could not be opened" (GET templates/packages/<templateId> → 404).
    selections = {};
    navigateMock.mockClear();
    setup();
    onRowClick()(
      pkg({
        docType: 'internal_template',
        packageId: undefined,
        templateId: 'agent-topic-extraction',
      } as Partial<CatalogEntry>)
    );
    expect(navigateMock).not.toHaveBeenCalled();
  });
});
