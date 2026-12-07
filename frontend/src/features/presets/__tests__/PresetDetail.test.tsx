/**
 * `PresetDetail` — the drawer a library row opens.
 *
 * The behaviours worth pinning are the ones that distinguish the three planes from
 * each other, because getting them wrong shows a number or a tab that means nothing
 * on that plane:
 *
 * - a tenant preset has a `revision` and NO version history; a shared one has
 *   published versions and no revision;
 * - the versions tab is HIDDEN for a tenant preset rather than shown empty — an
 *   empty "Versions" tab reads as "the history failed to load";
 * - `partial` changes what the same configuration JSON means, so it is stated in
 *   words next to it, not just as a badge.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { formatDate, formatDateTime } from '@/shared/utils/format';
import type { NodePreset, NodePresetVersion } from '@/features/workflow-canvas/api/presetTypes';

const mockT = (key: string, options?: Record<string, unknown>) =>
  key
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));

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

const presetQuery = vi.fn();
const versionsQuery = vi.fn();
// `Link` needs a live router; the "used by" href is asserted as a prop instead.
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    search,
    children,
  }: {
    to: string;
    search?: Record<string, unknown>;
    children: React.ReactNode;
  }) => (
    <a href={to} data-search={JSON.stringify(search)}>
      {children}
    </a>
  ),
}));
vi.mock('@/features/workflow-canvas/api/presetHooks', () => ({
  usePreset: (nodeId: string, presetId: string | null) => presetQuery(nodeId, presetId),
  usePresetVersions: (nodeId: string, presetId: string | null) => versionsQuery(nodeId, presetId),
}));

// The usage count reads the PIPELINES list, which would need a QueryClient here. Mocked
// at the feature's own hook rather than at another feature's api module.
const usageQuery = vi.fn();
vi.mock('../usePresetUsage', () => ({
  usePresetUsage: (...args: unknown[]) => usageQuery(...args),
}));

import { PresetDetail } from '../PresetDetail';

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
    tags: ['proxy'],
    partial: false,
    configuration: { codec: 'H_264' },
    revision: 4,
    latestVersion: null,
    copiedFrom: null,
    deprecated: false,
    createdBy: 'user-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

function version(over: Partial<NodePresetVersion> = {}): NodePresetVersion {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    version: '1.1.0',
    origin: 'platform',
    partial: false,
    configuration: {},
    createdAt: '2026-01-05T00:00:00Z',
    createdBy: 'platform-admin',
    ...over,
  };
}

function setup({
  data,
  isError = false,
  versions = [],
  versionsState = {},
  initialPreset,
  usage = { count: 0, atLeast: false, isLoading: false, isError: false },
}: {
  data?: NodePreset;
  isError?: boolean;
  versions?: NodePresetVersion[];
  versionsState?: { isLoading?: boolean; isError?: boolean };
  initialPreset?: NodePreset;
  usage?: { count: number; atLeast: boolean; isLoading: boolean; isError: boolean };
} = {}) {
  presetQuery.mockReturnValue({ data, isError, isFetching: false, refetch: vi.fn() });
  usageQuery.mockReturnValue(usage);
  versionsQuery.mockReturnValue({
    data: versions,
    isLoading: versionsState.isLoading ?? false,
    isError: versionsState.isError ?? false,
  });
  return render(
    <PresetDetail nodeId="mediaconvert-submit" presetId="web-proxy" initialPreset={initialPreset} />
  );
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('loading and failure', () => {
  it('spins while there is nothing to show', () => {
    setup();
    expect(screen.getByTestId('preset-detail-loading')).toBeInTheDocument();
  });

  it('renders the clicked row immediately, so opening is not a spinner on known data', () => {
    setup({ initialPreset: preset({ name: 'From the grid' }) });
    expect(screen.getByText('From the grid')).toBeInTheDocument();
    expect(screen.queryByTestId('preset-detail-loading')).not.toBeInTheDocument();
  });

  it('reports a failed read when there is no row to fall back on', () => {
    setup({ isError: true });
    expect(screen.getByRole('alert')).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_ERROR');
  });

  it('prefers the fetched record over the clicked row', () => {
    // The fetched record is the only source of `deleted`, so it has to win.
    setup({ initialPreset: preset({ name: 'Stale' }), data: preset({ name: 'Fresh' }) });
    expect(screen.getByText('Fresh')).toBeInTheDocument();
    expect(screen.queryByText('Stale')).not.toBeInTheDocument();
  });
});

describe('the two version concepts are not conflated', () => {
  it('a tenant preset reports its revision', () => {
    setup({ data: preset({ revision: 4 }) });
    // mockT echoes the key; the point is WHICH key the tenant plane renders.
    expect(screen.getByText('PRESETS.PROVENANCE.REVISION')).toBeInTheDocument();
    expect(screen.queryByText('PRESETS.PROVENANCE.VERSION')).not.toBeInTheDocument();
  });

  it('a shared preset reports its published SemVer', () => {
    setup({ data: preset({ origin: 'platform', latestVersion: '2.1.0', revision: 0 }) });
    expect(screen.getByText('PRESETS.PROVENANCE.VERSION')).toBeInTheDocument();
    expect(screen.queryByText('PRESETS.PROVENANCE.REVISION')).not.toBeInTheDocument();
  });

  it('shows the applicability range and the authored-against version separately', () => {
    // A preset pinned to 2.0.0 is invisible in a 3.x picker; from the grid that
    // looks like a bug, so both fields are on the overview.
    setup({ data: preset({ nodeVersionRange: '>=2.0.0 <3.0.0', targetNodeVersion: '2.2.0' }) });
    expect(screen.getByText('>=2.0.0 <3.0.0')).toBeInTheDocument();
    expect(screen.getByText('2.2.0')).toBeInTheDocument();
  });
});

describe('merge semantics are stated in words', () => {
  it('says a partial preset overlays', () => {
    setup({ data: preset({ partial: true }) });
    expect(screen.getByText('PRESETS.MANAGEMENT.DETAIL_MERGE_PARTIAL')).toBeInTheDocument();
  });

  it('says a full preset replaces', () => {
    setup({ data: preset({ partial: false }) });
    expect(screen.getByText('PRESETS.MANAGEMENT.DETAIL_MERGE_FULL')).toBeInTheDocument();
  });
});

describe('provenance', () => {
  it('names what a copy diverged from', () => {
    setup({
      data: preset({
        copiedFrom: { origin: 'platform', presetId: 'shared-proxy', version: '1.2.0' },
      }),
    });
    expect(screen.getByText(/shared-proxy/)).toBeInTheDocument();
    expect(screen.getByText(/1\.2\.0/)).toBeInTheDocument();
  });

  it('omits the row entirely for an original', () => {
    setup({ data: preset({ copiedFrom: null }) });
    expect(screen.queryByText('PRESETS.MANAGEMENT.DETAIL_COPIED_FROM')).not.toBeInTheDocument();
  });

  it('marks a tombstone, which is reachable here by deep link', () => {
    // The whole reason delete is a soft delete: a pipeline's provenance chip can
    // still name its source.
    setup({ data: preset({ deleted: true }) });
    expect(screen.getByText('PRESETS.MANAGEMENT.DELETED_BADGE')).toBeInTheDocument();
  });
});

describe('the versions tab', () => {
  it('is hidden for a tenant preset, which has no version history', () => {
    setup({ data: preset({ origin: 'tenant' }) });
    expect(screen.queryByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_VERSIONS' })).toBeNull();
  });

  it('is not even fetched for a tenant preset', () => {
    setup({ data: preset({ origin: 'tenant' }) });
    // Passing null keeps the query disabled rather than firing a request whose
    // answer is always an empty list.
    expect(versionsQuery).toHaveBeenCalledWith('mediaconvert-submit', null);
  });

  it('is shown for a shared preset', () => {
    setup({ data: preset({ origin: 'system', latestVersion: '1.0.0' }) });
    expect(
      screen.getByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_VERSIONS' })
    ).toBeInTheDocument();
  });

  it('lists published versions and marks the latest', async () => {
    const user = userEvent.setup();
    setup({
      data: preset({ origin: 'platform', latestVersion: '1.1.0' }),
      versions: [version({ version: '1.1.0' }), version({ version: '1.0.0' })],
    });

    await user.click(screen.getByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_VERSIONS' }));

    const list = await screen.findByTestId('preset-detail-versions');
    // mockT echoes keys, so both rows render the same VERSION key — assert the
    // count and the latest marker rather than the formatted strings.
    expect(list.querySelectorAll('li')).toHaveLength(2);
    expect(list).toHaveTextContent('PRESETS.MANAGEMENT.VERSION_LATEST');
  });

  it('distinguishes an empty history from a failed one', async () => {
    const user = userEvent.setup();
    setup({ data: preset({ origin: 'platform', latestVersion: null }), versions: [] });

    await user.click(screen.getByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_VERSIONS' }));

    expect(await screen.findByText('PRESETS.MANAGEMENT.VERSIONS_EMPTY')).toBeInTheDocument();
  });

  it('says so when the history fails to load', async () => {
    const user = userEvent.setup();
    setup({
      data: preset({ origin: 'platform', latestVersion: '1.0.0' }),
      versionsState: { isError: true },
    });

    await user.click(screen.getByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_VERSIONS' }));

    expect(await screen.findByText('PRESETS.MANAGEMENT.VERSIONS_ERROR')).toBeInTheDocument();
  });
});

describe('the configuration tab', () => {
  it('shows the resolved configuration', async () => {
    const user = userEvent.setup();
    setup({ data: preset({ configuration: { codec: 'H_264', bitrate: 4000 } }) });

    await user.click(screen.getByRole('tab', { name: 'PRESETS.MANAGEMENT.TAB_CONFIGURATION' }));

    const pre = await screen.findByTestId('preset-detail-configuration');
    expect(pre).toHaveTextContent('"codec": "H_264"');
    expect(pre).toHaveTextContent('"bitrate": 4000');
  });
});

describe('used by', () => {
  /** The drawer has exactly one link — the "used by" one. */
  const usedByLink = () => screen.getByRole('link');

  it('links to the pipelines list filtered to this preset', () => {
    // A KNOWN non-zero count: a zero renders as plain text with nothing to link to.
    setup({
      data: preset({ presetId: 'web-proxy', origin: 'tenant' }),
      usage: { count: 1, atLeast: false, isLoading: false, isError: false },
    });

    expect(usedByLink()).toHaveAttribute('href', '/workflows/pipelines');
    // The `presetId@origin` pair, not the bare id: a tenant copy shares its id with
    // the system preset it came from, so a bare id would answer for both.
    expect(JSON.parse(usedByLink().getAttribute('data-search') ?? '{}')).toEqual({
      usesPreset: 'web-proxy@tenant',
    });
  });

  it('carries the shared origin for a system preset', () => {
    setup({
      data: preset({ presetId: 'archive', origin: 'system', latestVersion: '1.0.0' }),
      usage: { count: 1, atLeast: false, isLoading: false, isError: false },
    });

    expect(JSON.parse(usedByLink().getAttribute('data-search') ?? '{}')).toEqual({
      usesPreset: 'archive@system',
    });
  });

  it('asks for the usage of THIS preset, and only once there is one', () => {
    setup({ data: preset({ presetId: 'web-proxy', origin: 'tenant' }) });

    const [subject, enabled] = usageQuery.mock.calls[usageQuery.mock.calls.length - 1];
    expect(subject).toMatchObject({ presetId: 'web-proxy', origin: 'tenant' });
    expect(enabled).toBe(true);
  });

  it('does not query usage while the preset is still loading', () => {
    setup();
    // The hook cannot be called conditionally, so it is called with a stand-in and
    // DISABLED — a query keyed on an empty preset id would be a wasted request whose
    // answer means nothing.
    const [, enabled] = usageQuery.mock.calls[usageQuery.mock.calls.length - 1];
    expect(enabled).toBe(false);
  });

  it('states the count once it is known', () => {
    setup({
      data: preset(),
      usage: { count: 3, atLeast: false, isLoading: false, isError: false },
    });

    // The count turns the link from an invitation into an answer; the exhaustive
    // "which ones?" is still one click away, which is why this stays a link.
    expect(usedByLink()).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT');
  });

  it('marks the count as a floor when the page cap was hit', () => {
    setup({
      data: preset(),
      usage: { count: 50, atLeast: true, isLoading: false, isError: false },
    });

    expect(usedByLink()).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT_AT_LEAST');
  });

  it('says plainly that nothing uses it, without a link to an empty list', () => {
    setup({
      data: preset(),
      usage: { count: 0, atLeast: false, isLoading: false, isError: false },
    });

    // A known zero is an answer, not an invitation: linking it would send the reader
    // to an empty pipelines list to learn what the row already told them.
    const unused = screen.getByTestId('preset-detail-unused');
    expect(unused).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_USED_BY_COUNT');
    expect(unused.closest('a')).toBeNull();
    expect(screen.queryByRole('link', { name: /DETAIL_USED_BY/ })).not.toBeInTheDocument();
  });

  it('falls back to the invitation while the count is pending', () => {
    setup({ data: preset(), usage: { count: 0, atLeast: false, isLoading: true, isError: false } });

    expect(usedByLink()).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_USED_BY_LINK');
  });

  it('falls back to the invitation rather than asserting a count it could not read', () => {
    setup({ data: preset(), usage: { count: 0, atLeast: false, isLoading: false, isError: true } });

    // "0 pipelines use this" is the most reassuring thing this row could say, and the
    // one thing a failed read must never say.
    expect(usedByLink()).toHaveTextContent('PRESETS.MANAGEMENT.DETAIL_USED_BY_LINK');
  });
});

describe('actions', () => {
  it('offers edit only for an editable tenant preset', () => {
    const onEdit = vi.fn();
    presetQuery.mockReturnValue({ data: preset(), isError: false, isFetching: false });
    versionsQuery.mockReturnValue({ data: [], isLoading: false, isError: false });
    render(<PresetDetail nodeId="mediaconvert-submit" presetId="web-proxy" onEdit={onEdit} />);

    expect(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.ACTION_EDIT' })
    ).toBeInTheDocument();
  });

  it('does not offer edit on a tombstone', () => {
    presetQuery.mockReturnValue({
      data: preset({ deleted: true }),
      isError: false,
      isFetching: false,
    });
    versionsQuery.mockReturnValue({ data: [], isLoading: false, isError: false });
    render(<PresetDetail nodeId="mediaconvert-submit" presetId="web-proxy" onEdit={vi.fn()} />);

    expect(screen.queryByRole('button', { name: 'PRESETS.MANAGEMENT.ACTION_EDIT' })).toBeNull();
  });

  it('offers copy only on a shared plane', () => {
    presetQuery.mockReturnValue({
      data: preset({ origin: 'system', latestVersion: '1.0.0' }),
      isError: false,
      isFetching: false,
    });
    versionsQuery.mockReturnValue({ data: [], isLoading: false, isError: false });
    render(<PresetDetail nodeId="mediaconvert-submit" presetId="web-proxy" onCopy={vi.fn()} />);

    expect(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.ACTION_COPY' })
    ).toBeInTheDocument();
  });
});

describe('sunset announcement', () => {
  const future = new Date(Date.now() + 90 * 24 * 3600 * 1000).toISOString();
  const past = new Date(Date.now() - 90 * 24 * 3600 * 1000).toISOString();

  it('says nothing at all when there is no announcement', () => {
    setup({ data: preset() });
    // An always-on "Sunset: —" row would put a withdrawal notice in front of every
    // reader of every healthy preset.
    expect(screen.queryByTestId('preset-detail-sunset')).not.toBeInTheDocument();
    expect(screen.queryByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).not.toBeInTheDocument();
  });

  it('shows the date and the note when one is announced', () => {
    setup({
      data: preset({
        origin: 'platform',
        sunsetAt: future,
        sunsetNote: 'Superseded by web-proxy-1080p',
      }),
    });

    // Rendered as a localized DATE through the shared formatter, never the wire ISO
    // string — a sunset is "goes away on the 30th", and a reader should not have to
    // parse a UTC timestamp to find out which 30th.
    const sunset = screen.getByTestId('preset-detail-sunset');
    expect(sunset).toHaveTextContent(formatDate(future));
    expect(sunset).not.toHaveTextContent(future);
    expect(screen.getByText('Superseded by web-proxy-1080p')).toBeInTheDocument();
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).toBeInTheDocument();
  });

  it('distinguishes an elapsed date from an upcoming one', () => {
    setup({ data: preset({ origin: 'platform', sunsetAt: past }) });

    // The date passing does NOT withdraw the preset — nothing runs on a schedule —
    // so "past its stated support date, still selectable" needs its own reading.
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_ELAPSED_BADGE')).toBeInTheDocument();
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_ELAPSED_HINT')).toBeInTheDocument();
  });

  it('shows both badges when a preset is deprecated AND has a date', () => {
    setup({ data: preset({ origin: 'platform', deprecated: true, sunsetAt: future }) });

    // In the drawer there is room for both, and "withdrawn, and support formally
    // ends on the 1st" is two facts a reader deciding whether to migrate needs.
    expect(screen.getByText('PRESETS.MANAGEMENT.DEPRECATED_BADGE')).toBeInTheDocument();
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).toBeInTheDocument();
  });
});

describe('timestamps go through the centralized formatter', () => {
  it('renders Updated as a localized date-time, never the raw ISO string', () => {
    setup({ data: preset({ updatedAt: '2026-09-11T12:52:54.408282Z' }) });

    const row = screen.getByText('PRESETS.MANAGEMENT.COLUMN_UPDATED').closest('div')!;
    // Every timestamp on the wire is UTC ISO-8601; the drawer used to print it verbatim.
    expect(row).toHaveTextContent(formatDateTime('2026-09-11T12:52:54.408282Z'));
    expect(row).not.toHaveTextContent('2026-09-11T12:52:54.408282Z');
    // The exact moment survives on the element for tooltips and assistive tech.
    expect(row.querySelector('time')).toHaveAttribute('dateTime', '2026-09-11T12:52:54.408282Z');
  });
});
