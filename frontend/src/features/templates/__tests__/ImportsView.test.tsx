/**
 * The tenant's import history (`?view=imports`).
 *
 * The assertions that matter:
 *
 * - **the summary strip renders the server's numbers verbatim**,
 *   including the used/limit fraction — the test feeds a strip that could not
 *   be derived from the visible rows, so a client-side recount would fail;
 * - **the state filter offers the literal state vocabulary**, all
 *   ten states plus "all";
 * - **timestamps go through the locale-aware helper**, never raw ISO;
 * - **a row opens the job's durable address**;
 * - **the two empty situations get different copy**: nothing ever
 *   imported vs a filter that excludes everything.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'templates:IMPORTS_VIEW.OPEN': 'Open job',
  'templates:IMPORTS_VIEW.ALL_STATES': 'All states',
  'templates:IMPORTS_VIEW.EMPTY_TITLE': 'No imports to show',
  'templates:IMPORTS_VIEW.EMPTY_BODY': 'Nothing has been imported into your tenant yet.',
  'templates:IMPORTS_VIEW.EMPTY_FILTERED': 'No import is in this state.',
  'templates:IMPORTS_VIEW.STATE_FILTER': 'State',
  'templates:IMPORTS_VIEW.TABLE_CAPTION': 'Import history',
  'templates:IMPORTS_VIEW.SUMMARY.RUNNING': 'Running',
  'templates:IMPORTS_VIEW.SUMMARY.AWAITING': 'Awaiting input',
  'templates:IMPORTS_VIEW.SUMMARY.NEEDS_RECOVERY': 'Needs recovery',
  'templates:IMPORTS_VIEW.SUMMARY.CONCURRENCY': 'Import slots',
  'templates:IMPORTS_VIEW.COLUMNS.ENTRY': 'Entry',
  'templates:IMPORTS_VIEW.COLUMNS.STATE': 'State',
  'templates:IMPORTS_VIEW.COLUMNS.PROGRESS': 'Progress',
  'templates:IMPORTS_VIEW.COLUMNS.PERFORMED_BY': 'By',
  'templates:IMPORTS_VIEW.COLUMNS.CREATED': 'Started',
  'templates:IMPORTS_VIEW.COLUMNS.ACTIONS': 'Row actions',
  'templates:IMPORTS_VIEW.PLANE.PACKAGE': 'Package',
  'templates:IMPORTS_VIEW.PLANE.RESOURCE': 'Resource',
  'templates:IMPORTS_VIEW.PLANE.INTERNAL_TEMPLATE': 'Template',
  'templates:IMPORTS_VIEW.PLANE.UNKNOWN': '',
  'common:ACTOR.YOU': 'You',
  'common:ACTOR.SYSTEM': 'System',
  'common:ACTOR.UNKNOWN': 'unknown',
  'templates:JOB.PROGRESS': '{{created}} of {{total}} created',
  'templates:JOB.FAILED_COUNT': '{{amount}} failed',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

const i18nStub = {
  t: mockT,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};

vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));

// Deterministic date formatting: the column must route timestamps through the
// locale-aware helper, and the marker proves which strings did.
vi.mock('@/shared/utils', () => ({
  formatDateTime: (value: unknown) => (value ? `fmt:${String(value)}` : ''),
}));

const importsQuery = vi.fn();
vi.mock('../api/jobs', () => ({
  useImportsList: (state?: string) => importsQuery(state),
}));

// Who is signed in — the only identity the actor column can resolve without a
// permission the reader may not have.
const sessionMock = vi.fn();
vi.mock('@/features/auth/store/authStore', () => ({
  useAuthSession: () => sessionMock(),
}));

import { ImportsView } from '../components/ImportsView';
import type { ImportJobSummary, ImportsListSummary, JobCounts } from '../types';

function counts(over: Partial<JobCounts> = {}): JobCounts {
  return {
    total: 4,
    pending: 0,
    created: 3,
    createdInactive: 0,
    reused: 0,
    failed: 1,
    skipped: 0,
    deleted: 0,
    retainedModifiedSinceImport: 0,
    retainedShared: 0,
    refused: 0,
    notDeletedNeverCreated: 0,
    notDeletedNeverAttempted: 0,
    superseded: 0,
    updated: 0,
    added: 0,
    unchanged: 0,
    skippedKeptMine: 0,
    orphaned: 0,
    conflict: 0,
    removed: 0,
    adopted: 0,
    ...over,
  };
}

function job(over: Partial<ImportJobSummary> = {}): ImportJobSummary {
  return {
    jobId: 'job-1',
    state: 'partial_failed',
    settled: true,
    entry: { plane: 'package', entryId: 'sports-review-suite', version: '1.2.0' },
    counts: counts(),
    availableActions: [],
    warnings: [],
    performedBy: 'user-789',
    createdAt: '2026-07-20T10:00:00Z',
    updatedAt: '2026-07-20T10:05:00Z',
    version: 3,
    ...over,
  };
}

/** A strip the visible rows could NOT produce — proves it renders verbatim. */
const STRIP: ImportsListSummary = {
  running: 7,
  awaitingInput: 2,
  needsRecovery: 5,
  concurrencyUsed: 3,
  concurrencyLimit: 10,
};

function mount(items: ImportJobSummary[] = [job()], summary: ImportsListSummary = STRIP) {
  importsQuery.mockReturnValue({
    data: { pages: [{ items, summary, nextCursor: null }], pageParams: [undefined] },
    isLoading: false,
    isFetchingNextPage: false,
    hasNextPage: false,
    isError: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
  });
  return render(<ImportsView />);
}

beforeEach(() => {
  navigateMock.mockClear();
  importsQuery.mockClear();
  sessionMock.mockReturnValue({ user: null });
  window.localStorage.clear();
});

describe('the tenant-wide summary strip', () => {
  it('renders the four server-computed numbers verbatim, including used/limit', () => {
    // One visible row; the strip says 7 running. Only a verbatim render agrees.
    mount();
    const strip = screen.getByText('Running').closest('dl') as HTMLElement;
    expect(within(strip).getByText('7')).toBeInTheDocument();
    expect(within(strip).getByText('2')).toBeInTheDocument();
    expect(within(strip).getByText('5')).toBeInTheDocument();
    expect(within(strip).getByText('3/10')).toBeInTheDocument();
    expect(within(strip).getByText('Awaiting input')).toBeInTheDocument();
    expect(within(strip).getByText('Needs recovery')).toBeInTheDocument();
    expect(within(strip).getByText('Import slots')).toBeInTheDocument();
  });
});

describe('rows', () => {
  it('shows the entry ref in mono with its plane, the literal state, and progress', () => {
    const { container } = mount();
    expect(screen.getByText('sports-review-suite@1.2.0')).toBeInTheDocument();
    const mono = [...container.querySelectorAll('.font-mono')].map((el) => el.textContent);
    expect(mono).toContain('sports-review-suite@1.2.0');
    expect(screen.getByText('Package')).toBeInTheDocument();
    // The literal state name, not a friendly synonym.
    expect(screen.getByText('partial_failed')).toBeInTheDocument();
    expect(screen.getByText('3 of 4 created')).toBeInTheDocument();
    expect(screen.getByText('1 failed')).toBeInTheDocument();
    expect(screen.getByText('user-789')).toBeInTheDocument();
  });

  it('localizes the started timestamp — never raw ISO', () => {
    mount();
    expect(screen.getByText('fmt:2026-07-20T10:00:00Z')).toBeInTheDocument();
    expect(screen.queryByText('2026-07-20T10:00:00Z')).not.toBeInTheDocument();
  });

  it('opens the job’s durable address on row click', async () => {
    mount();
    await userEvent.click(screen.getByText('sports-review-suite@1.2.0'));
    expect(navigateMock).toHaveBeenCalledWith(
      expect.objectContaining({
        to: '/workflows/templates/imports/$jobId',
        params: { jobId: 'job-1' },
      })
    );
  });
});

describe('who ran the import', () => {
  it('says "You" for the signed-in user rather than showing their id', () => {
    sessionMock.mockReturnValue({ user: { id: 'user-789' } });
    mount();
    expect(screen.getByText('You')).toBeInTheDocument();
    expect(screen.queryByText('user-789')).not.toBeInTheDocument();
  });

  it('says "System" for a deploy-time hydration job', () => {
    // On a fresh tenant the very first row is one of these, and it read
    // `system-installer` — an internal string in a column of people.
    mount([job({ systemActor: true, performedBy: 'system-installer' })]);
    expect(screen.getByText('System')).toBeInTheDocument();
    expect(screen.queryByText('system-installer')).not.toBeInTheDocument();
  });

  it('recognises the hydration actor id even without the server flag', () => {
    // A row written before `systemActor` was in the summary.
    mount([job({ performedBy: 'system-installer' })]);
    expect(screen.getByText('System')).toBeInTheDocument();
  });

  it('falls back to another person’s id, in mono so it reads as an identifier', () => {
    // Naming other people needs a directory read gated on `users:list`, which an
    // Editor does not have — trading an opaque id for an empty one on exactly the
    // accounts that read this list most is not an improvement.
    sessionMock.mockReturnValue({ user: { id: 'user-me' } });
    const { container } = mount();
    const cell = screen.getByText('user-789');
    expect(cell.className).toContain('font-mono');
    expect(container).toBeTruthy();
  });

  it('renders the empty cell when there is no actor at all', () => {
    mount([job({ performedBy: '' })]);
    expect(screen.queryByText('You')).not.toBeInTheDocument();
    expect(screen.queryByText('System')).not.toBeInTheDocument();
  });
});

describe('the state filter', () => {
  it('offers all ten literal states plus "all", and re-queries on selection', async () => {
    mount();
    await userEvent.click(screen.getByRole('button', { name: /State/ }));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getByText('All states')).toBeInTheDocument();
    for (const state of [
      'pending',
      'validating',
      'awaiting_bindings',
      'in_progress',
      'completed',
      'partial_failed',
      'failed',
      'cancelled',
      'rolled_back',
      'partial_rolled_back',
    ]) {
      expect(within(listbox).getByText(state)).toBeInTheDocument();
    }

    await userEvent.click(within(listbox).getByText('awaiting_bindings'));
    // The filter is the server's, not a client-side row filter.
    expect(importsQuery).toHaveBeenLastCalledWith('awaiting_bindings');
  });
});

describe('empty situations', () => {
  it('says nothing has been imported when unfiltered', () => {
    mount([]);
    expect(screen.getByText('No imports to show')).toBeInTheDocument();
    expect(screen.getByText('Nothing has been imported into your tenant yet.')).toBeInTheDocument();
  });

  it('blames the filter, not the tenant, when a state filter excludes everything', async () => {
    mount();
    await userEvent.click(screen.getByRole('button', { name: /State/ }));
    const listbox = await screen.findByRole('listbox');

    importsQuery.mockReturnValue({
      data: { pages: [{ items: [], summary: STRIP, nextCursor: null }], pageParams: [undefined] },
      isLoading: false,
      isFetchingNextPage: false,
      hasNextPage: false,
      isError: false,
      fetchNextPage: vi.fn(),
      refetch: vi.fn(),
    });
    await userEvent.click(within(listbox).getByText('rolled_back'));

    expect(screen.getByText('No import is in this state.')).toBeInTheDocument();
  });
});

describe('an uninstall row', () => {
  it('is labelled as an uninstall and counts the update axis, not creations', () => {
    mount([
      job({
        kind: 'uninstall',
        counts: counts({ total: 2, created: 0, failed: 0, removed: 1, orphaned: 1 }),
      }),
    ]);
    expect(screen.getByText('templates:IMPORTS_VIEW.KIND.UNINSTALL')).toBeInTheDocument();
    // An uninstall creates nothing; "0 of 2 created" would read as a failure.
    expect(screen.queryByText('0 of 2 created')).not.toBeInTheDocument();
    expect(screen.getByText('templates:JOB.PROGRESS_UPDATE')).toBeInTheDocument();
  });
});
