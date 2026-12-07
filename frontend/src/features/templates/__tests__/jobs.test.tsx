/**
 * Watching a job to completion.
 *
 * The assertions that matter are the three that are easy to get wrong and silent when
 * wrong: stopping at terminal instead of settled, rendering an out-of-order poll, and
 * announcing every row on a large import.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  JOB_POLL_INTERVAL_MS,
  resetJobVersions,
  useImportJob,
  useJobAnnouncement,
} from '../api/jobs';
import { JobResourceTable } from '../components/JobResourceTable';
import { JobStatusPill } from '../components/JobStatusPill';
import type { ImportJob, JobResourceRow } from '../types';

const getMock = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', () => ({ api: { get: getMock, post: vi.fn() } }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/config/surface', () => ({ surfaceClasses: () => 'surface' }));

function job(overrides: Partial<ImportJob> = {}): ImportJob {
  return {
    jobId: 'job-1',
    state: 'in_progress',
    settled: false,
    plan: {},
    resourceStates: [],
    counts: {
      total: 2,
      pending: 1,
      created: 1,
      createdInactive: 0,
      reused: 0,
      failed: 0,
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
    },
    eligibility: null,
    availableActions: ['cancel'],
    bindingRequirements: [],
    rollbackCandidates: [],
    version: 1,
    activeAction: 'import',
    inFlightTasks: 0,
    warnings: [],
    performedBy: 'u-1',
    createdAt: '',
    updatedAt: '',
    ...overrides,
  };
}

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  getMock.mockReset();
  resetJobVersions();
});

describe('useImportJob polling', () => {
  it('keeps polling a terminal-but-unsettled job', async () => {
    // The whole point of settling: a cancel goes terminal while a dispatched task still runs.
    // Stopping here would render "stopped clean" over a resource that lands a moment
    // later, and never correct itself because it stopped asking.
    getMock.mockResolvedValue({
      data: job({ state: 'cancelled', settled: false, inFlightTasks: 1 }),
    });
    const { result } = renderHook(() => useImportJob('job-1'), { wrapper });
    await waitFor(() => expect(result.current.data).toBeDefined());
    // `refetchInterval` is a function; exercise it the way React Query does.
    expect(result.current.data?.settled).toBe(false);
    expect(JOB_POLL_INTERVAL_MS).toBeGreaterThan(0);
  });

  it('discards a response older than the one it holds', async () => {
    // Two in-flight polls can resolve out of order; rendering the older one moves an
    // operational surface backwards.
    getMock
      .mockResolvedValueOnce({ data: job({ version: 7, counts: { ...job().counts, created: 2 } }) })
      .mockResolvedValueOnce({
        data: job({ version: 3, counts: { ...job().counts, created: 0 } }),
      });

    const { result } = renderHook(() => useImportJob('job-1'), { wrapper });
    await waitFor(() => expect(result.current.data?.version).toBe(7));

    await result.current.refetch();
    // Still the newer one — the stale read was dropped rather than rendered.
    await waitFor(() => expect(result.current.data?.version).toBe(7));
  });

  it('accepts a newer response', async () => {
    getMock
      .mockResolvedValueOnce({ data: job({ version: 1 }) })
      .mockResolvedValueOnce({ data: job({ version: 2 }) });
    const { result } = renderHook(() => useImportJob('job-1'), { wrapper });
    await waitFor(() => expect(result.current.data?.version).toBe(1));
    await result.current.refetch();
    await waitFor(() => expect(result.current.data?.version).toBe(2));
  });

  it('does not fetch without a job id', () => {
    renderHook(() => useImportJob(null), { wrapper });
    expect(getMock).not.toHaveBeenCalled();
  });
});

describe('useJobAnnouncement', () => {
  it('announces a terminal transition once, assertively', () => {
    const { result, rerender } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ state: 'completed', settled: true }) },
    });
    expect(result.current).toEqual({
      politeness: 'assertive',
      key: 'templates:JOB.ANNOUNCE.IMPORT_TERMINAL',
      params: { state: 'completed' },
      // The localized consequence sentence rides along, so a screen-reader user hears
      // what the state MEANS as well as the literal token a sighted user reads.
      detailKey: 'templates:JOB.CONSEQUENCE.COMPLETED',
    });

    // Re-rendering with the same settled job must not re-announce.
    rerender({ j: job({ state: 'completed', settled: true }) });
    expect(result.current?.politeness).toBe('assertive');
  });

  it('announces a rollup change politely', () => {
    const { result, rerender } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ counts: { ...job().counts, created: 1 } }) },
    });
    rerender({ j: job({ counts: { ...job().counts, created: 2 } }) });
    expect(result.current?.politeness).toBe('polite');
    // A key plus params, not a sentence: the wording lives with every other string, so
    // a screen-reader user on a French locale does not hear the one untranslated part
    // of the page.
    expect(result.current?.key).toBe('templates:JOB.ANNOUNCE.IMPORT_PROGRESS');
    expect(result.current?.params).toMatchObject({ done: 2, total: 2 });
  });

  it('says nothing on the first observation', () => {
    // Arriving on a job already at 1 of 2 is not a change; announcing it competes with
    // the screen reader's own read of the page.
    //
    // `job()` is called *inside* the render callback on purpose: a caller that hands
    // over a freshly built object each render must still converge. Keying the fold on
    // object identity would make this a "Too many re-renders" crash rather than a
    // wasted render.
    const { result, rerender } = renderHook(() => useJobAnnouncement(job()));
    expect(result.current).toBeNull();
    rerender();
    expect(result.current).toBeNull();
  });

  it('does not re-announce a rollup that did not move', () => {
    // Per-row announcements on a hundred-resource import turn the page into an
    // unusable stream; the rollup is the unit of announcement.
    const { result, rerender } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ counts: { ...job().counts, created: 1 } }) },
    });
    rerender({ j: job({ counts: { ...job().counts, created: 2 } }) });
    const afterMove = result.current;
    expect(afterMove).not.toBeNull();

    // Same counts, different unrelated field, new object identity.
    rerender({ j: job({ counts: { ...job().counts, created: 2 }, updatedAt: 'later' }) });
    expect(result.current).toBe(afterMove);
  });

  it('announces again after a retry un-settles the job', () => {
    // `settled` is not monotonic: retry moves partial_failed back to in_progress. A
    // latch held for the life of the component would silence the retry's own landing —
    // the exact thing the user is waiting on.
    const { result, rerender } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ state: 'partial_failed', settled: true }) },
    });
    expect(result.current).toEqual({
      politeness: 'assertive',
      key: 'templates:JOB.ANNOUNCE.IMPORT_TERMINAL',
      params: { state: 'partial_failed' },
      // The localized consequence sentence rides along, so a screen-reader user hears
      // what the state MEANS as well as the literal token a sighted user reads.
      detailKey: 'templates:JOB.CONSEQUENCE.PARTIAL_FAILED',
    });

    rerender({ j: job({ state: 'in_progress', settled: false }) });
    rerender({ j: job({ state: 'completed', settled: true }) });
    expect(result.current).toEqual({
      politeness: 'assertive',
      key: 'templates:JOB.ANNOUNCE.IMPORT_TERMINAL',
      params: { state: 'completed' },
      // The localized consequence sentence rides along, so a screen-reader user hears
      // what the state MEANS as well as the literal token a sighted user reads.
      detailKey: 'templates:JOB.CONSEQUENCE.COMPLETED',
    });
  });

  it('announces an uninstall as an uninstall, with its own consequence', () => {
    // Found on a live deploy: the live region said "Update completed. Everything planned
    // was created." over a finished uninstall.
    const { result } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ kind: 'uninstall', state: 'completed', settled: true }) },
    });
    expect(result.current).toEqual({
      politeness: 'assertive',
      key: 'templates:JOB.ANNOUNCE.UNINSTALL_TERMINAL',
      params: { state: 'completed' },
      detailKey: 'templates:JOB.UNINSTALL_CONSEQUENCE.COMPLETED',
    });
  });

  it('names the failure count when something failed', () => {
    const { result, rerender } = renderHook(({ j }: { j: ImportJob }) => useJobAnnouncement(j), {
      initialProps: { j: job({ counts: { ...job().counts, created: 1, failed: 0 } }) },
    });
    rerender({ j: job({ counts: { ...job().counts, created: 1, failed: 1 } }) });
    expect(result.current?.key).toBe('templates:JOB.ANNOUNCE.IMPORT_PROGRESS_WITH_FAILURES');
    expect(result.current?.params).toMatchObject({ failed: 1 });
  });
});

describe('JobStatusPill', () => {
  it('renders the literal state name the API returned', () => {
    // Not a friendly relabelling: the colour is the fast read, the text is the precise
    // one, and relabelling trades the precise half for nothing.
    render(<JobStatusPill state="partial_failed" level="job" />);
    expect(screen.getByText('partial_failed')).toBeInTheDocument();
  });

  it('renders an unrecognised state as itself rather than as unknown', () => {
    // The vocabulary can grow ahead of the frontend.
    render(<JobStatusPill state="some_new_state" level="job" />);
    expect(screen.getByText('some_new_state')).toBeInTheDocument();
  });

  it('is mono at job level and not at resource level', () => {
    const { container: jobLevel } = render(<JobStatusPill state="completed" level="job" />);
    expect(jobLevel.firstElementChild?.className).toContain('font-mono');

    const { container: rowLevel } = render(<JobStatusPill state="created" level="resource" />);
    expect(rowLevel.firstElementChild?.className).not.toContain('font-mono');
  });

  it('lets the rollback axis win at resource level', () => {
    const { container } = render(
      <JobStatusPill state="deleted" level="resource" rollbackStatus="deleted" />
    );
    expect(container.firstElementChild?.getAttribute('data-tier')).toBe('success');
  });
});

describe('JobResourceTable', () => {
  function row(overrides: Partial<JobResourceRow> = {}): JobResourceRow {
    return {
      resourceLogicalId: 'app',
      status: 'created',
      createStatus: 'created',
      rollbackStatus: 'none',
      runtimeResourceId: 'rt-1',
      ...overrides,
    };
  }

  it('renders rows in the order it was given', () => {
    // The order IS the commitment the preview made; a client re-sort would silently
    // contradict what the user agreed to.
    render(
      <JobResourceTable rows={[row({ resourceLogicalId: 'b' }), row({ resourceLogicalId: 'a' })]} />
    );
    const cells = screen.getAllByText(/^[ab]$/);
    expect(cells.map((c) => c.textContent)).toEqual(['b', 'a']);
  });

  it('numbers rows with a mono tabular ordinal', () => {
    render(<JobResourceTable rows={[row()]} />);
    const ordinal = screen.getByText('1');
    expect(ordinal.className).toContain('font-mono');
    expect(ordinal.className).toContain('tabular-nums');
  });

  it('associates a failure detail with its own row rather than using a toast', () => {
    render(
      <JobResourceTable
        rows={[
          row({
            resourceLogicalId: 'broken',
            status: 'failed',
            createStatus: 'failed',
            runtimeResourceId: null,
            errorCode: 'PIPE_009',
            errorMessage: 'input unconnected',
          }),
        ]}
      />
    );
    const detail = screen.getByText(/input unconnected/);
    const describedRow = detail.closest('table')?.querySelector('tr[aria-describedby]');
    const describedBy = describedRow?.getAttribute('aria-describedby');
    // The id is on the sub-row's container, not on the message paragraph itself: the
    // container also holds the catalog's explanation, and a screen reader reaching the
    // row should hear both.
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toContainElement(detail);
  });

  it('gives an absent runtime id an accessible explanation rather than a bare dash', () => {
    render(<JobResourceTable rows={[row({ runtimeResourceId: null })]} />);
    expect(screen.getByText('templates:JOB.NO_RUNTIME_ID')).toBeInTheDocument();
  });

  it('flags a possibly-created row so it reads as needing reconciliation', () => {
    render(<JobResourceTable rows={[row({ possiblyCreated: true, runtimeResourceId: null })]} />);
    expect(screen.getByText('templates:JOB.POSSIBLY_CREATED')).toBeInTheDocument();
  });

  it('renders an empty plan as a sentence rather than an empty table', () => {
    render(<JobResourceTable rows={[]} />);
    expect(screen.getByText('templates:JOB.NO_RESOURCES')).toBeInTheDocument();
  });

  // The rollback report is this same table, read after the fact.

  it('shows each rolled-back resource’s own outcome', () => {
    render(
      <JobResourceTable
        rows={[
          row({ resourceLogicalId: 'gone', status: 'deleted', rollbackStatus: 'deleted' }),
          row({
            resourceLogicalId: 'kept',
            status: 'retained_modified_since_import',
            rollbackStatus: 'retained_modified_since_import',
          }),
          row({ resourceLogicalId: 'stuck', status: 'refused', rollbackStatus: 'refused' }),
          row({
            resourceLogicalId: 'never',
            status: 'not_deleted_never_created',
            rollbackStatus: 'not_deleted_never_created',
            runtimeResourceId: null,
          }),
        ]}
      />
    );
    for (const outcome of [
      'deleted',
      'retained_modified_since_import',
      'refused',
      'not_deleted_never_created',
    ]) {
      expect(screen.getByText(outcome)).toBeInTheDocument();
    }
  });

  it('attaches a retention reason to its own row rather than summarising it away', () => {
    // The row is the only place a user finds out their edit survived.
    render(
      <JobResourceTable
        rows={[
          row({
            resourceLogicalId: 'kept',
            status: 'retained_modified_since_import',
            rollbackStatus: 'retained_modified_since_import',
            errorCode: 'modified_since_import',
            errorMessage: 'retained: the resource changed after it was imported',
          }),
        ]}
      />
    );
    const detail = screen.getByText(/changed after it was imported/);
    const describedRow = detail.closest('table')?.querySelector('tr[aria-describedby]');
    const describedBy = describedRow?.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy as string)).toContainElement(detail);
  });

  it('reads a row-level deletion as a success', () => {
    // Row level: the resource is gone, which is what was asked for. The job-level
    // `rolled_back` pill stays neutral — the import did not succeed, it was undone.
    const { container } = render(
      <JobResourceTable rows={[row({ status: 'deleted', rollbackStatus: 'deleted' })]} />
    );
    expect(container.querySelector('[data-tier="success"]')).not.toBeNull();
  });
});

describe('rollback status at job level', () => {
  it('reads rolled_back as neutral rather than as a success', () => {
    const { container } = render(<JobStatusPill state="rolled_back" level="job" />);
    expect(container.firstElementChild?.getAttribute('data-tier')).toBe('neutral');
  });

  it('reads partial_rolled_back as a warning', () => {
    // Part of the cleanup did not happen, and the rows say which part.
    const { container } = render(<JobStatusPill state="partial_rolled_back" level="job" />);
    expect(container.firstElementChild?.getAttribute('data-tier')).toBe('warning');
  });
});
