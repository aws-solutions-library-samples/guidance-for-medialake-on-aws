import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const get = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args), post: vi.fn(), delete: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...rest }: { children: ReactNode }) => (
    <a data-testid={(rest as { 'data-testid'?: string })['data-testid']}>{children}</a>
  ),
}));
vi.mock('@/features/asset-bin/store', () => ({
  useAssetBinActions: () => ({ showActivity: vi.fn() }),
}));

import { DownloadsActivity } from '../components/DownloadsActivity';
import { ACTIVITY_WINDOW_MS, activityJobs, isRunning } from '../utils/activity';
import { activityJobFromUrl } from '../hooks/useActivityDeepLink';
import type { DownloadJob } from '../types';

const NOW = Date.parse('2026-11-03T12:00:00Z');
const iso = (msAgo: number) => new Date(NOW - msAgo).toISOString();
const job = (id: string, state: DownloadJob['state'], msAgo: number): DownloadJob =>
  ({
    jobId: id,
    name: `Job ${id}`,
    kind: 'zip',
    state,
    isActive: ['queued', 'hashing', 'assembling', 'restoring', 'restore_required'].includes(state),
    fileCount: 2,
    totalBytes: 10,
    createdAt: iso(msAgo),
    updatedAt: iso(msAgo),
  }) as DownloadJob;

function wrapper(scopes: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ability = createAbilityFor(createUser({ scopes }));
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

describe('activityJobs', () => {
  it('keeps every active job and settled jobs from the last day, in order', () => {
    const jobs = [
      job('fresh', 'ready', 60_000),
      job('old-running', 'restoring', 3 * ACTIVITY_WINDOW_MS),
      job('old-done', 'ready', ACTIVITY_WINDOW_MS + 1),
    ];
    expect(activityJobs(jobs, NOW).map((j) => j.jobId)).toEqual(['fresh', 'old-running']);
  });

  it('puts a focused job older than the window at the top', () => {
    const focus = job('linked', 'ready', 5 * ACTIVITY_WINDOW_MS);
    expect(activityJobs([job('a', 'ready', 1)], NOW, focus).map((j) => j.jobId)).toEqual([
      'linked',
      'a',
    ]);
    expect(activityJobs([focus], NOW, focus)).toHaveLength(1);
  });
});

describe('isRunning', () => {
  it('counts working jobs but not one waiting on the user to choose a restore', () => {
    expect(isRunning(job('a', 'assembling', 0))).toBe(true);
    expect(isRunning(job('b', 'restoring', 0))).toBe(true);
    expect(isRunning(job('c', 'restore_required', 0))).toBe(false);
    expect(isRunning(job('d', 'ready', 0))).toBe(false);
  });
});

describe('activityJobFromUrl', () => {
  it('recognises activity links from the bridge and ignores everything else', () => {
    expect(activityJobFromUrl('/?activity=job-9')).toBe('job-9');
    expect(activityJobFromUrl('/assets/a1?activity=j%2F1')).toBe('j/1');
    expect(activityJobFromUrl('/me?download=job-9')).toBeNull();
    expect(activityJobFromUrl('/assets/a1')).toBeNull();
  });
});

describe('DownloadsActivity', () => {
  beforeEach(() => {
    get.mockReset();
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('lists recent jobs, rings the focused one and links to the full history', async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve({
        data:
          url === 'downloads'
            ? { items: [job('a', 'assembling', 1_000), job('b', 'ready', 2 * ACTIVITY_WINDOW_MS)] }
            : job('b', 'ready', 2 * ACTIVITY_WINDOW_MS),
      })
    );
    render(<DownloadsActivity focusJobId="b" now={() => NOW} />, {
      wrapper: wrapper(['assets:download']),
    });
    const view = await screen.findByTestId('activity-view');
    expect(await within(view).findByTestId('download-job-b')).toHaveAttribute(
      'aria-current',
      'true'
    );
    expect(within(view).getByTestId('download-job-a')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('activity-full-history')).toBeInTheDocument();
  });

  it('shows the empty state when nothing is recent', async () => {
    get.mockResolvedValue({ data: { items: [job('x', 'ready', 2 * ACTIVITY_WINDOW_MS)] } });
    render(<DownloadsActivity now={() => NOW} />, { wrapper: wrapper(['assets:download']) });
    expect(await screen.findByTestId('activity-empty')).toBeInTheDocument();
  });

  it('asks nothing of the API without assets:download', () => {
    render(<DownloadsActivity now={() => NOW} />, { wrapper: wrapper(['assets:read']) });
    expect(screen.getByTestId('activity-forbidden')).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });
});
