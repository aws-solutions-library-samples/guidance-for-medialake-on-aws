/**
 * The table's cell-level rules.
 *
 * The cells are rendered directly rather than through a mounted grid: they read
 * only `row.original`, so calling them is enough to assert the rules that actually
 * regress — mono discipline, the labelled em-dash, and the fact that de-emphasis
 * never dims a text node.
 */
import { render, renderHook, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'templates:CATALOG.COLUMNS.NAME': 'Name',
  'templates:CATALOG.COLUMNS.VERSION': 'Version',
  'templates:CATALOG.COLUMNS.CATEGORY': 'Category',
  'templates:CATALOG.COLUMNS.KIND': 'Kind',
  'templates:CATALOG.COLUMNS.CONTENT_TYPE': 'Content type',
  'templates:CATALOG.COLUMNS.INTEGRATIONS': 'Integrations',
  'templates:CATALOG.COLUMNS.PUBLISHED': 'Published',
  'templates:CATALOG.COLUMNS.STATUS': 'Status',
  'templates:CATALOG.NONE': 'none',
  'templates:CATALOG.DOC_TYPE.PACKAGE': 'Package',
  'templates:CATALOG.DOC_TYPE.RESOURCE': 'Resource',
  'templates:CATALOG.BADGE.DEPRECATED': 'Deprecated',
  'templates:CATALOG.BADGE.REGION_RESTRICTED': 'Region restricted',
};

const mockT = (key: string, options?: Record<string, unknown>) =>
  TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;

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
vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

import { buildCatalogColumns, PUBLISHED_SORT_AXIS } from '../components/catalogColumns';
import { useDataGrid } from '@/shared/components/ui/data-grid';
import { CATALOG_INITIAL_COLUMN_VISIBILITY } from '../config/catalogListConfig';
import { deemphasisClasses } from '../config/catalogBadges';
import type { CatalogEntry } from '../types';

/**
 * A complete import summary, for the columns that read one.
 *
 * Spelled out rather than partial: `ImportedEntrySummary` is what the server sends
 * when a tenant HAS an import record, and a fixture missing fields would let a
 * column read `undefined` where the wire guarantees a value.
 */
const IMPORTED_SUMMARY = {
  imported: true,
  liveResourceCount: 4,
  destinations: ['default'],
  lastJobId: 'job-1',
  lastVersion: '1.0.0',
  lastImportedAt: '2026-08-01T10:00:00Z',
  firstImportedAt: '2026-07-01T10:00:00Z',
};

function entry(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'package',
    name: 'Broadcast Review',
    description: 'Reviews broadcast assets.',
    category: 'review',
    tags: ['review'],
    kind: ['pipeline'],
    origin: 'external',
    tenantId: 'SYSTEM',
    publicationState: 'published',
    availabilityState: 'active',
    latestReleaseVersion: '1.2.0',
    ...over,
  };
}

const columns = buildCatalogColumns(mockT);

function renderCell(id: string, row: CatalogEntry) {
  const column = columns.find((c) => c.id === id);
  if (!column?.cell || typeof column.cell !== 'function') {
    throw new Error(`column ${id} has no cell renderer`);
  }
  // The cells depend on `row.original` only, which is why this is sound.
  const cell = column.cell as (ctx: { row: { original: CatalogEntry } }) => React.ReactNode;
  return render(<>{cell({ row: { original: row } })}</>);
}

describe('column set', () => {
  it('ships the committed columns, tags included', () => {
    // Tags moved from the facet bar into the table alongside content type, kind
    // and category — the four axes are sortable columns now, not dropdowns.
    //
    // The trailing block are fields the listing already carried and nothing
    // rendered: they exist so the column manager can offer them, and they ship
    // hidden (see `CATALOG_INITIAL_COLUMN_VISIBILITY`).
    expect(columns.map((c) => c.id)).toEqual([
      'name',
      'contentType',
      'kind',
      'category',
      'tags',
      'version',
      'published',
      'integrations',
      'configuration',
      'resources',
      'liveResources',
      'importedVersion',
      'lastImported',
      'destinations',
      'status',
    ]);
  });

  it('hides the optional columns by default, integrations among them', () => {
    // Integrations is HIDDEN, not deleted: it answers a real question, and it is
    // still a facet in the filter bar, so the axis stays usable with the column
    // put away. Filtering by integration is the common need; reading it per row
    // is the rare one.
    expect(CATALOG_INITIAL_COLUMN_VISIBILITY).toEqual({
      integrations: false,
      configuration: false,
      resources: false,
      liveResources: false,
      importedVersion: false,
      lastImported: false,
      destinations: false,
    });
  });

  it('only ever hides columns that exist', () => {
    // A stale key here is silent: the map would name a column that is gone and
    // the grid would show the one it was meant to hide.
    const ids = new Set(columns.map((c) => c.id));
    for (const id of Object.keys(CATALOG_INITIAL_COLUMN_VISIBILITY)) {
      expect(ids).toContain(id);
    }
  });

  it('leaves the default view to the columns nobody hid', () => {
    const hidden = new Set<string>(Object.keys(CATALOG_INITIAL_COLUMN_VISIBILITY));
    const visible = columns
      .map((c) => c.id)
      // `id` is optional on the column def type even though every column here sets
      // one — narrowed rather than asserted, so an id-less column fails loudly.
      .filter((id): id is string => typeof id === 'string')
      .filter((id) => !hidden.has(id));
    expect(visible).toEqual([
      'name',
      'contentType',
      'kind',
      'category',
      'tags',
      'version',
      'published',
      'status',
    ]);
  });

  it('declares a server sort axis on exactly the sortable columns', () => {
    // `meta.sortField` is BOTH the axis the page serializes into the query and what
    // makes the column sortable (useDataGrid derives `enableSorting` from it in
    // server mode). One declaration, so the pair can no longer disagree — this
    // previously took a `COLUMN_SORT` map and per-column `enableSorting` flags kept
    // in sync by hand, which is how the executions grid lost `end_time`.
    const axes = columns
      .filter((c) => c.meta?.sortField)
      .map((c) => [c.id, c.meta?.sortField] as const);
    expect(axes).toEqual([
      ['name', 'name'],
      ['contentType', 'content_type'],
      ['kind', 'kind'],
      ['category', 'category'],
      ['tags', 'tags'],
      ['version', 'version'],
      ['published', 'recent'],
    ]);
    // Columns the backend cannot sort simply omit it — no second flag to set.
    // The optional block is all unsortable, and that is a backend constraint
    // rather than an oversight: the server's axes are the closed `CatalogSort`
    // union, so a header offering to sort on `resources` would request an axis
    // the listing does not accept and get the default order back, silently.
    const unsortable = columns.filter((c) => !c.meta?.sortField).map((c) => c.id);
    expect(unsortable).toEqual([
      'integrations',
      'configuration',
      'resources',
      'liveResources',
      'importedVersion',
      'lastImported',
      'destinations',
      'status',
    ]);
  });
});

describe('mono discipline', () => {
  it('sets the version in mono', () => {
    const { container } = renderCell('version', entry());
    expect(container.querySelector('.font-mono')?.textContent).toBe('1.2.0');
  });

  it('does not set the name or description in mono', () => {
    const { container } = renderCell('name', entry());
    expect(container.querySelector('.font-mono')).toBeNull();
    expect(screen.getByText('Broadcast Review')).toBeInTheDocument();
    expect(screen.getByText('Reviews broadcast assets.')).toBeInTheDocument();
  });

  it('does not set the category in mono — it is prose', () => {
    const { container } = renderCell('category', entry());
    expect(container.querySelector('.font-mono')).toBeNull();
  });
});

describe('empty cells', () => {
  it.each([
    ['version', entry({ latestReleaseVersion: null, currentVersion: null })],
    ['category', entry({ category: '' })],
    ['kind', entry({ kind: [] })],
    ['integrations', entry({ requiredIntegrations: [] })],
    ['published', entry()],
    ['status', entry()],
  ])('%s renders an em-dash a screen reader hears as "none"', (id, row) => {
    renderCell(id, row);
    expect(screen.getByText('none')).toBeInTheDocument();
  });
});

describe('published column', () => {
  it('renders the publish date as prose, not mono', () => {
    const { container } = renderCell('published', entry({ releasedAt: '2026-08-15T01:00:00Z' }));
    expect(container.querySelector('.font-mono')).toBeNull();
    expect(container.textContent).toContain('2026');
  });

  it('maps to the server recent axis so the header sort is server-side', () => {
    expect(columns.find((c) => c.id === 'published')?.meta?.sortField).toBe(PUBLISHED_SORT_AXIS);
    expect(PUBLISHED_SORT_AXIS).toBe('recent');
  });
});

describe('deprecated de-emphasis', () => {
  it('quiets the name by colour token, never by opacity', () => {
    const { container } = renderCell('name', entry({ publicationState: 'deprecated' }));
    const nameNode = container.querySelector('.text-text-secondary');
    expect(nameNode?.textContent).toBe('Broadcast Review');
    // No text node may be dimmed: secondary at 60% measures 2.48.
    expect(nameNode?.className).not.toMatch(/opacity/);
  });

  it('dims decoration only', () => {
    const { container } = renderCell('kind', entry({ publicationState: 'deprecated' }));
    expect(container.querySelector('.opacity-60')).not.toBeNull();
  });

  it('leaves a region-restricted row at full opacity', () => {
    const { container } = renderCell('kind', entry({ availabilityState: 'region_blocked' }));
    expect(container.querySelector('.opacity-60')).toBeNull();
  });

  it('keeps the two treatments as two mechanisms', () => {
    const treated = deemphasisClasses(entry({ publicationState: 'deprecated' }));
    expect(treated.decoration).toContain('opacity');
    expect(treated.text).not.toContain('opacity');
  });
});

describe('kind overflow', () => {
  it('shows a +N count rather than an unbounded chip run', () => {
    renderCell('kind', entry({ kind: ['pipeline', 'agent', 'prompt', 'schema'] }));
    expect(screen.getByText('+2')).toBeInTheDocument();
  });
});

describe('the optional columns', () => {
  it('totals the per-kind resource counts', () => {
    renderCell('resources', entry({ resourceCounts: { pipeline: 1, prompt: 2, schema: 7 } }));
    expect(screen.getByText('10')).toBeInTheDocument();
  });

  it('says nothing rather than zero when the server sent no counts', () => {
    // A package with no resources would be broken, so rendering 0 for "absent"
    // reports a fault that does not exist. Absent is real on the degraded path.
    renderCell('resources', entry({ resourceCounts: undefined }));
    expect(screen.getByText('none')).toBeInTheDocument();
  });

  it('reads live resources off the import summary, and 0 IS a real answer there', () => {
    // Unlike `resources`, zero is meaningful here: an entry whose imported
    // resources were all deleted genuinely has none live.
    renderCell(
      'liveResources',
      entry({ importedEntry: { ...IMPORTED_SUMMARY, liveResourceCount: 0 } })
    );
    expect(screen.getByText('0')).toBeInTheDocument();
  });

  it('shows the imported version separately from the latest release', () => {
    // The pair is the drift signal — neither column answers it alone.
    const row = entry({
      latestReleaseVersion: '1.2.0',
      importedEntry: { ...IMPORTED_SUMMARY, lastVersion: '1.0.0' },
    });
    renderCell('importedVersion', row);
    expect(screen.getByText('1.0.0')).toBeInTheDocument();
  });

  it('routes the import timestamp through the shared date cell', () => {
    const { container } = renderCell(
      'lastImported',
      entry({ importedEntry: { ...IMPORTED_SUMMARY, lastImportedAt: '2026-02-01T10:00:00Z' } })
    );
    // The shared cell puts the exact moment on hover; the short form is on screen.
    expect(container.querySelector('[title]')).not.toBeNull();
  });

  it('caps the destination chips and counts the overflow', () => {
    renderCell(
      'destinations',
      entry({ importedEntry: { ...IMPORTED_SUMMARY, destinations: ['a', 'b', 'c', 'd'] } })
    );
    expect(screen.getByText('a')).toBeInTheDocument();
    expect(screen.getByText('+1')).toBeInTheDocument();
  });

  it('leaves every import-derived cell empty for an entry never imported', () => {
    // `importedEntry` is absent unless the tenant has a record, which is the
    // common case in a catalog listing.
    for (const id of ['liveResources', 'importedVersion', 'lastImported', 'destinations']) {
      const { unmount } = renderCell(id, entry({ importedEntry: undefined }));
      expect(screen.getByText('none')).toBeInTheDocument();
      unmount();
    }
  });
});

describe('the sort headers are actually operable', () => {
  /**
   * Why this exists, when `declares a server sort axis on exactly the sortable
   * columns` already passes.
   *
   * That test checks the DECLARATION — `meta.sortField` is present. This one checks
   * the CONSEQUENCE, by asking a real TanStack table whether the header can sort,
   * and the two came apart in exactly the way you would not notice: `useDataGrid`
   * derives `enableSorting: Boolean(meta.sortField)` in server mode, but TanStack's
   * `getCanSort()` is `enableSorting && table.enableSorting && !!accessorFn`. Five
   * of these columns are display columns with a custom cell and no accessor, so
   * they claimed a sort axis, rendered a sort affordance, and their click handler
   * silently no-opped.
   *
   * A declaration test cannot catch that. Only asking the table can.
   */
  function controllerFor(rows: CatalogEntry[]) {
    return renderHook(() =>
      useDataGrid<CatalogEntry>({
        gridId: 'templates-catalog-test',
        columns,
        getRowId: (entry) => `${entry.docType}:${entry.name}`,
        // Server mode, which is what the page uses and what makes sortability
        // derive from `meta.sortField`.
        server: {
          rows,
          isLoading: false,
          isFetchingNextPage: false,
          hasMore: false,
          isError: false,
          fetchNextPage: () => {},
          refetch: () => {},
        },
        features: { sorting: true },
        'aria-label': 'Catalog',
      })
    );
  }

  it('every column declaring a sort axis can really sort', () => {
    const { result } = controllerFor([entry()]);
    const declared = columns
      .filter((c) => c.meta?.sortField)
      .map((c) => c.id)
      .filter((id): id is string => typeof id === 'string');

    // Not a loose "some of them" — every single one, or the affordance lies.
    expect(declared.length).toBeGreaterThan(0);
    for (const id of declared) {
      expect(result.current.table.getColumn(id)?.getCanSort(), `${id} must be sortable`).toBe(true);
    }
  });

  it('every column WITHOUT a sort axis really cannot sort', () => {
    const { result } = controllerFor([entry()]);
    const undeclared = columns
      .filter((c) => !c.meta?.sortField)
      .map((c) => c.id)
      .filter((id): id is string => typeof id === 'string');

    for (const id of undeclared) {
      expect(result.current.table.getColumn(id)?.getCanSort(), `${id} must NOT be sortable`).toBe(
        false
      );
    }
  });

  it('does not reorder rows locally, whatever the accessors return', () => {
    // The accessors exist only to satisfy `getCanSort`. Server mode sets
    // `manualSorting` and installs no sorted row model, so the rendered order is
    // the server's — if that ever changed, the grid would silently double-sort.
    const rows = [entry({ name: 'Zebra' }), entry({ name: 'Aardvark' })];
    const { result } = controllerFor(rows);
    expect(result.current.rows.map((r) => r.original.name)).toEqual(['Zebra', 'Aardvark']);
  });
});

describe('configuration column', () => {
  it('chips every required variable, in mono and verbatim', () => {
    // A variable name is an author-authored key matched byte-for-byte at import, so it
    // is never prettified into a label.
    const { container } = renderCell(
      'configuration',
      entry({ requiredVariables: ['media2cloud_v6_ingest_bucket_name'] })
    );
    expect(container.textContent).toContain('media2cloud_v6_ingest_bucket_name');
    expect(container.querySelector('.font-mono')).not.toBeNull();
  });

  it('is empty when the entry asks for nothing', () => {
    const { container } = renderCell('configuration', entry({ requiredVariables: [] }));
    expect(container.textContent).not.toContain('media2cloud');
  });

  it('is empty when the field is absent rather than crashing', () => {
    // Roots published before the field existed project no value.
    const { container } = renderCell('configuration', entry({}));
    expect(container).toBeTruthy();
  });
});
