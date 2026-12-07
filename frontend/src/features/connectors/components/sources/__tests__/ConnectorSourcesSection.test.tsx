/**
 * The Sources section of a live-source connector, against a mocked sources API:
 * the list (label, ref, liveness, error, asset link), adding through the search
 * dialog (debounced `q`, cursor paging), removing after a confirmation, and the 15 s
 * re-read while a source is live.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import type { ConnectorSource } from '../../../types';

const get = vi.fn();
const put = vi.fn();
const del = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      put: (...args: unknown[]) => put(...args),
      delete: (...args: unknown[]) => del(...args),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    params,
    ...rest
  }: {
    children: ReactNode;
    to: string;
    params: Record<string, string>;
  }) => (
    <a href={to.replace('$assetId', params.assetId ?? '')} {...rest}>
      {children}
    </a>
  ),
}));

// The source assets the section reads (`GET /assets/{id}`), by id; every read recorded.
const assets: Record<string, unknown> = {};
const assetReads: (string | null | undefined)[] = [];
vi.mock('@/features/assets/api', () => ({
  useAsset: (id: string | null | undefined) => {
    assetReads.push(id);
    return { data: id ? assets[id] : undefined };
  },
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: vi.fn(), error: vi.fn() } };
});

// Search is debounced by the deployment's delay; keep it short here.
vi.mock('@/config/awsConfig', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getUiDebounceMs: () => 50,
}));

import { ConnectorSourcesSection } from '../ConnectorSourcesSection';
import { SOURCES_POLL_MS } from '../../../api/sources';

const LIVE_REF = '0b6b3d2e-0000-4000-8000-00000000000a';
const DONE_REF = '0b6b3d2e-0000-4000-8000-00000000000b';
const FAILED_REF = '0b6b3d2e-0000-4000-8000-00000000000c';
const NEW_REF = '0b6b3d2e-0000-4000-8000-00000000000d';
const NEXT_REF = '0b6b3d2e-0000-4000-8000-00000000000e';
const CUT_REF = '0b6b3d2e-0000-4000-8000-00000000000f';
const OTHER_TENANT_CUT_REF = '0b6b3d2e-0000-4000-8000-000000000010';

const WATCHED: ConnectorSource[] = [
  {
    sourceRef: LIVE_REF,
    label: 'Studio A',
    status: 'watching',
    assetId: 'asset-live',
    liveness: 'live',
    head: '1761203600000000000',
    observedAt: '2026-10-23T10:00:00Z',
    error: null,
  },
  {
    sourceRef: DONE_REF,
    label: 'Yesterday',
    status: 'watching',
    assetId: 'asset-done',
    liveness: 'complete',
    head: '1761100000000000000',
    observedAt: '2026-10-23T09:00:00Z',
    error: null,
  },
  {
    sourceRef: FAILED_REF,
    label: 'Broken feed',
    status: 'watching',
    observedAt: '2026-10-23T10:00:00Z',
    error: { code: 'WAITING_FOR_TAMS_MEDIA', message: 'The source has no segments yet' },
  },
];

/** Route the GETs the section makes. */
function routeGet(watched: () => ConnectorSource[]) {
  return (url: string) => {
    if (url === 'connectors/conn-1/sources') {
      return Promise.resolve({ data: { items: watched() } });
    }
    if (url.startsWith('connectors/conn-1/sources/available')) {
      const params = new URLSearchParams(url.split('?')[1]);
      if (params.get('cursor') === 'page-2') {
        return Promise.resolve({
          data: { items: [{ sourceRef: NEXT_REF, label: 'Studio C' }], nextCursor: null },
        });
      }
      const q = params.get('q') ?? '';
      const all = [
        { sourceRef: LIVE_REF, label: 'Studio A', description: 'Main studio' },
        { sourceRef: NEW_REF, label: 'Studio B', description: 'Second studio' },
        // Sources this deployment created for derived assets: in this tenant, and not.
        {
          sourceRef: CUT_REF,
          label: 'Cut 12:00',
          createdByMediaLake: { assetId: 'asset-cut', originLabel: 'Studio A' },
        },
        {
          sourceRef: OTHER_TENANT_CUT_REF,
          label: 'Cut 13:00',
          createdByMediaLake: { originLabel: 'Studio A' },
        },
      ];
      return Promise.resolve({
        data: {
          items: all.filter((s) => s.label.toLowerCase().includes(q.toLowerCase())),
          nextCursor: q ? null : 'page-2',
        },
      });
    }
    return Promise.reject(new Error(`unexpected GET ${url}`));
  };
}

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorSourcesSection connectorId="conn-1" />
    </QueryClientProvider>
  );
  return client;
}

const rowFor = (ref: string) =>
  document.querySelector(
    `[data-testid="connector-source-row"][data-source-ref="${ref}"]`
  ) as HTMLElement | null;

beforeEach(() => {
  assetReads.length = 0;
  for (const key of Object.keys(assets)) delete assets[key];
  get.mockImplementation(routeGet(() => WATCHED));
  put.mockResolvedValue({ data: { sourceRef: NEW_REF, label: 'Studio B', status: 'watching' } });
  del.mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  get.mockReset();
  put.mockReset();
  del.mockReset();
});

describe('the watched sources', () => {
  it('lists each source with its label, ref, liveness, error and asset link', async () => {
    renderSection();

    const live = await waitFor(() => {
      const row = rowFor(LIVE_REF);
      expect(row).not.toBeNull();
      return row as HTMLElement;
    });
    expect(within(live).getByText('Studio A')).toBeInTheDocument();
    expect(within(live).getByText(LIVE_REF)).toBeInTheDocument();
    expect(within(live).getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'live');
    expect(within(live).getByTestId('connector-source-asset-link')).toHaveAttribute(
      'href',
      '/assets/asset-live'
    );

    const done = rowFor(DONE_REF) as HTMLElement;
    // A complete source is unmarked, like any asset.
    expect(within(done).queryByTestId('liveness-badge')).toBeNull();

    // Not registered yet: no badge, no asset link, the observation's error instead.
    const failed = rowFor(FAILED_REF) as HTMLElement;
    expect(within(failed).queryByTestId('liveness-badge')).toBeNull();
    expect(within(failed).queryByTestId('connector-source-asset-link')).toBeNull();
    expect(within(failed).getByTestId('connector-source-error')).toHaveTextContent(
      'WAITING_FOR_TAMS_MEDIA: The source has no segments yet'
    );
    expect(within(failed).getByText('CONNECTORS.SOURCES.PENDING')).toBeInTheDocument();
  });

  it("shows each source's lag beside the store's age, its last success and its progress", async () => {
    get.mockImplementation(
      routeGet(() => [
        {
          ...WATCHED[0],
          headLagSeconds: 4.7,
          storeAgeSeconds: 41.7,
          succeededAt: '2026-10-23T10:00:00Z',
          failureCount: 0,
        },
        { ...WATCHED[2], failureCount: 3 },
      ])
    );
    renderSection();

    const live = await waitFor(() => {
      const row = rowFor(LIVE_REF);
      expect(row).not.toBeNull();
      return row as HTMLElement;
    });
    expect(within(live).getByTestId('connector-source-lag')).toHaveTextContent(
      'CONNECTORS.SOURCES.DURATION.SECONDS:{"value":"4.7"}'
    );
    expect(within(live).getByTestId('connector-source-store-age')).toHaveTextContent(
      'CONNECTORS.SOURCES.LAG_STORE_AGE'
    );
    expect(within(live).getByTestId('connector-source-store-age')).toHaveTextContent('42');
    expect(within(live).queryByTestId('connector-source-failures-in-a-row')).toBeNull();

    const failed = rowFor(FAILED_REF) as HTMLElement;
    // No lag to show for a source not yet observed with media.
    expect(within(failed).getByTestId('connector-source-lag')).toHaveTextContent('-');
    expect(within(failed).getByTestId('connector-source-failures-in-a-row')).toHaveTextContent(
      'CONNECTORS.SOURCES.FAILURES_IN_A_ROW:{"count":3}'
    );
  });

  it("reads how far derived assets, analysis and the timeline reached from the source's asset", async () => {
    get.mockImplementation(routeGet(() => [WATCHED[0]!, WATCHED[2]!]));
    Object.assign(assets, {
      'asset-live': {
        assetId: 'asset-live',
        mediaTimeline: {
          start: '1761200000000000000',
          head: '1761203500000000000',
          end: null,
          liveness: 'live',
          windowCursor: '1761203580000000000',
        },
        derivedRanges: [
          { ruleId: 'hourly', from: '1761199200000000000', until: '1761202800000000000' },
          { ruleId: 'daily', from: '1761177600000000000', until: '1761206400000000000' },
        ],
      },
    });
    renderSection();

    const live = await waitFor(() => {
      const row = rowFor(LIVE_REF);
      expect(row).not.toBeNull();
      return row as HTMLElement;
    });
    // The row's cells read the source's own asset (one cached query in the app).
    expect(within(live).getByTestId('connector-source-timeline-until')).toHaveTextContent(
      'CONNECTORS.SOURCES.TIMELINE_UNTIL'
    );
    expect(assetReads).toContain('asset-live');
    expect(within(live).getByTestId('connector-source-published-until')).toHaveTextContent(
      'CONNECTORS.SOURCES.PUBLISHED_UNTIL'
    );
    // The latest until across the rules, and the window cursor, as times.
    const derived = within(live).getByTestId('connector-source-derived-until');
    expect(derived.querySelector('span')?.getAttribute('title')).toBe(
      new Date(1761206400000).toLocaleString()
    );
    const analysed = within(live).getByTestId('connector-source-analysed-until');
    expect(analysed.querySelector('span')?.getAttribute('title')).toBe(
      new Date(1761203580000).toLocaleString()
    );
    // A source with no asset reads nothing and shows no progress.
    const failed = rowFor(FAILED_REF) as HTMLElement;
    expect(within(failed).getByTestId('connector-source-derived-until')).toHaveTextContent('-');
    expect(within(failed).queryByTestId('connector-source-timeline-until')).toBeNull();
    expect(screen.queryByText(/writingCuts/)).toBeNull();
  });

  it('shows where the store still holds media for a source that reports it', async () => {
    const availableFrom = '1761200600000000000';
    get.mockImplementation(routeGet(() => [{ ...WATCHED[0]!, availableFrom }, WATCHED[1]!]));
    renderSection();

    const live = await waitFor(() => {
      const row = rowFor(LIVE_REF);
      expect(row).not.toBeNull();
      return row as HTMLElement;
    });
    expect(within(live).getByTestId('connector-source-available-from')).toHaveTextContent(
      `CONNECTORS.SOURCES.AVAILABLE_FROM:${JSON.stringify({
        time: new Date(1761200600000).toLocaleString(),
      })}`
    );
    const done = rowFor(DONE_REF) as HTMLElement;
    expect(within(done).queryByTestId('connector-source-available-from')).toBeNull();
  });

  it('says so when nothing is watched', async () => {
    get.mockImplementation(routeGet(() => []));
    renderSection();
    expect(await screen.findByText('CONNECTORS.SOURCES.EMPTY')).toBeInTheDocument();
  });

  it('re-reads the list every 15 s while a source is live', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderSection();
    await waitFor(() => expect(rowFor(LIVE_REF)).not.toBeNull());
    const listReads = () =>
      get.mock.calls.filter(([url]) => url === 'connectors/conn-1/sources').length;
    expect(listReads()).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOURCES_POLL_MS);
    });
    await waitFor(() => expect(listReads()).toBe(2));
  });

  it('does not re-read when every source is complete', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    get.mockImplementation(routeGet(() => [WATCHED[1]!]));
    renderSection();
    await waitFor(() => expect(rowFor(DONE_REF)).not.toBeNull());

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SOURCES_POLL_MS * 2);
    });
    expect(get.mock.calls.filter(([url]) => url === 'connectors/conn-1/sources')).toHaveLength(1);
  });
});

describe('adding a source', () => {
  it('searches the available sources and watches the one picked', async () => {
    const user = userEvent.setup();
    renderSection();
    await waitFor(() => expect(rowFor(LIVE_REF)).not.toBeNull());

    await user.click(screen.getByTestId('add-source-btn'));
    const dialog = await screen.findByRole('dialog');
    // A source already watched is shown as such, not offered again.
    await within(dialog).findByText('Studio B');
    const offered = within(dialog).getAllByTestId('available-source');
    expect(within(offered[0]!).getByText('CONNECTORS.SOURCES.ALREADY_WATCHED')).toBeInTheDocument();

    await user.type(within(dialog).getByTestId('available-sources-search'), 'studio b');
    await waitFor(() =>
      expect(get).toHaveBeenCalledWith('connectors/conn-1/sources/available?q=studio+b&limit=50')
    );
    await waitFor(() => expect(within(dialog).queryByText('Studio A')).toBeNull());

    await user.click(
      within(dialog).getByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Studio B"}',
      })
    );
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${NEW_REF}`, {
        label: 'Studio B',
      })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('shows where the store still holds media on the already-watched row only', async () => {
    const user = userEvent.setup();
    get.mockImplementation(
      routeGet(() => [{ ...WATCHED[0]!, availableFrom: '1761200600000000000' }, WATCHED[1]!])
    );
    renderSection();
    await waitFor(() => expect(rowFor(LIVE_REF)).not.toBeNull());

    await user.click(screen.getByTestId('add-source-btn'));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');
    const offered = within(dialog).getAllByTestId('available-source');
    // Studio A is watched and reports it; Studio B is not watched, so nothing is read.
    expect(within(offered[0]!).getByTestId('connector-source-available-from')).toBeInTheDocument();
    expect(within(offered[1]!).queryByTestId('connector-source-available-from')).toBeNull();
  });

  it('shows a source Media Lake created for a derived asset as a cut, never offered', async () => {
    const user = userEvent.setup();
    renderSection();
    await waitFor(() => expect(rowFor(LIVE_REF)).not.toBeNull());

    await user.click(screen.getByTestId('add-source-btn'));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Cut 12:00');
    const row = (label: string) =>
      within(dialog)
        .getAllByTestId('available-source')
        .find((item) => within(item).queryByText(label))!;

    const cut = row('Cut 12:00');
    expect(cut).toHaveAttribute('aria-disabled', 'true');
    expect(
      within(cut).getByText('CONNECTORS.SOURCES.CREATED_BY_MEDIA_LAKE:{"origin":"Studio A"}')
    ).toBeInTheDocument();
    expect(within(cut).queryByRole('button')).toBeNull();
    expect(
      within(cut).getByRole('link', { name: /CONNECTORS.SOURCES.OPEN_ASSET/ })
    ).toHaveAttribute('href', '/assets/asset-cut');
    // Another tenant's cut: marked the same, with nothing to open.
    const other = row('Cut 13:00');
    expect(within(other).queryByRole('button')).toBeNull();
    expect(within(other).queryByRole('link')).toBeNull();
    // An ordinary source is still offered.
    expect(within(row('Studio B')).getByRole('button')).toBeInTheDocument();
  });

  it('pages through the available sources with the cursor', async () => {
    const user = userEvent.setup();
    renderSection();
    await waitFor(() => expect(rowFor(LIVE_REF)).not.toBeNull());
    await user.click(screen.getByTestId('add-source-btn'));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');

    await user.click(within(dialog).getByRole('button', { name: 'CONNECTORS.SOURCES.LOAD_MORE' }));
    expect(await within(dialog).findByText('Studio C')).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('connectors/conn-1/sources/available?cursor=page-2&limit=50');
    expect(
      within(dialog).queryByRole('button', { name: 'CONNECTORS.SOURCES.LOAD_MORE' })
    ).toBeNull();
  });
});

describe('removing a source', () => {
  it('asks first, then stops watching it', async () => {
    const user = userEvent.setup();
    let watched = WATCHED;
    get.mockImplementation(routeGet(() => watched));
    del.mockImplementation(async () => {
      watched = WATCHED.filter((s) => s.sourceRef !== DONE_REF);
    });
    renderSection();
    await waitFor(() => expect(rowFor(DONE_REF)).not.toBeNull());

    await user.click(
      within(rowFor(DONE_REF)!).getByRole('button', {
        name: 'CONNECTORS.SOURCES.REMOVE_ARIA:{"label":"Yesterday"}',
      })
    );
    // Nothing is removed until it is confirmed.
    const dialog = await screen.findByRole('dialog');
    expect(del).not.toHaveBeenCalled();
    expect(
      within(dialog).getByText('CONNECTORS.SOURCES.REMOVE_DESC:{"label":"Yesterday"}')
    ).toBeInTheDocument();

    await user.click(within(dialog).getByTestId('confirm-remove-source'));
    await waitFor(() => expect(del).toHaveBeenCalledWith(`connectors/conn-1/sources/${DONE_REF}`));
    await waitFor(() => expect(rowFor(DONE_REF)).toBeNull());
    expect(rowFor(LIVE_REF)).not.toBeNull();
  });

  it('keeps the source when the removal is cancelled', async () => {
    const user = userEvent.setup();
    renderSection();
    await waitFor(() => expect(rowFor(DONE_REF)).not.toBeNull());

    await user.click(
      within(rowFor(DONE_REF)!).getByRole('button', {
        name: 'CONNECTORS.SOURCES.REMOVE_ARIA:{"label":"Yesterday"}',
      })
    );
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'common:ACTIONS.CANCEL' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(del).not.toHaveBeenCalled();
    expect(rowFor(DONE_REF)).not.toBeNull();
  });
});
