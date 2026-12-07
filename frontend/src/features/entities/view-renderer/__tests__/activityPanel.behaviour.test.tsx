/**
 * Provenance & activity panel behaviours added by the entity UI stage:
 * deep-link load-around, the caller's own write, diffs, run and batch filters, the live
 * region, and Escape/focus handling. HTTP is mocked; everything else is real.
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { ...actual.api, get: (url: string, options?: unknown) => mockGet(url, options) },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: (_action: string, subject: string) => subject !== 'User' }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));
vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: () => ({ data: undefined }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#x">{children}</a>,
}));

import { EntityActivityPanel } from '../activity/EntityActivityPanel';
import { recordPendingActivity } from '../../api/pendingActivity';

let counter = 0;
function item(overrides: Record<string, unknown> = {}) {
  counter += 1;
  return {
    activityId: `op-${counter}#e1`,
    operationId: `op-${counter}`,
    entityId: 'e1',
    kind: 'relationship.added',
    role: 'primary',
    occurredAt: '2026-11-17T10:00:00.000000Z',
    actor: { type: 'user', id: 'u-me' },
    ...overrides,
  };
}
const page = (items: unknown[], nextCursor: string | null = null) => ({
  data: { items, nextCursor, groupSummaries: {} },
});
const activityCalls = () => mockGet.mock.calls.filter(([url]) => String(url).endsWith('/activity'));
const lastActivityOptions = () => {
  const calls = activityCalls();
  return calls[calls.length - 1]?.[1];
};

function mount(
  props: Partial<Parameters<typeof EntityActivityPanel>[0]> = {},
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
) {
  const view = render(
    <QueryClientProvider client={client}>
      <EntityActivityPanel
        entityId="e1"
        tab="activity"
        onTabChange={vi.fn()}
        onFocusActivity={vi.fn()}
        onClose={vi.fn()}
        {...props}
      />
    </QueryClientProvider>
  );
  return { ...view, client };
}

beforeEach(() => {
  mockGet.mockReset();
  window.localStorage.clear();
  counter = 0;
});

describe('deep-link load-around', () => {
  it('keeps loading older pages until the linked row is found', async () => {
    const target = item({ activityId: 'target#e1' });
    mockGet.mockImplementation(
      (_url: string, options?: { searchParams?: Record<string, string> }) => {
        const cursor = options?.searchParams?.cursor;
        if (!cursor) return Promise.resolve(page([item()], 'c2'));
        if (cursor === 'c2') return Promise.resolve(page([item()], 'c3'));
        return Promise.resolve(page([target], null));
      }
    );
    mount({ focusedActivityId: 'target#e1' });
    await waitFor(() => expect(screen.getAllByTestId('activity-row')).toHaveLength(3));
    expect(screen.queryByTestId('activity-focus-missing')).not.toBeInTheDocument();
    expect(activityCalls()).toHaveLength(3);
  });

  it('says "no longer available" when the whole feed was read and the row is not in it', async () => {
    mockGet.mockImplementation(
      (_url: string, options?: { searchParams?: Record<string, string> }) =>
        Promise.resolve(options?.searchParams?.cursor ? page([item()]) : page([item()], 'c2'))
    );
    mount({ focusedActivityId: 'gone#e1' });
    await waitFor(() =>
      expect(screen.getByTestId('activity-focus-missing')).toHaveAttribute(
        'data-focus-status',
        'unavailable'
      )
    );
    expect(screen.getByTestId('activity-focus-missing')).toHaveTextContent(
      'ACTIVITY.FOCUS_UNAVAILABLE'
    );
  });

  it('says "not shown with these filters" when the row exists but a filter hides it', async () => {
    mockGet.mockImplementation(
      (_url: string, options?: { searchParams?: Record<string, string> }) => {
        const params = options?.searchParams ?? {};
        // Unfiltered feed has the row; the people-only feed does not.
        return Promise.resolve(
          params.actorType ? page([item()]) : page([item(), item({ activityId: 'hidden#e1' })])
        );
      }
    );
    mount({ focusedActivityId: 'hidden#e1' });
    // Unfiltered at first, so the row is simply found.
    await waitFor(() => expect(screen.getAllByTestId('activity-row')).toHaveLength(2));
    await userEvent.click(screen.getByRole('switch'));
    await waitFor(() =>
      expect(screen.getByTestId('activity-focus-missing')).toHaveAttribute(
        'data-focus-status',
        'filtered'
      )
    );
    expect(screen.getByTestId('activity-focus-missing')).toHaveTextContent(
      'ACTIVITY.FOCUS_FILTERED'
    );
  });

  it('with a filter on, a row absent from the unfiltered feed too is "no longer available"', async () => {
    mockGet.mockImplementation(() => Promise.resolve(page([item()])));
    mount({ focusedActivityId: 'gone#e1' });
    await waitFor(() => expect(screen.getByTestId('activity-focus-missing')).toBeInTheDocument());
    await userEvent.click(screen.getByRole('switch'));
    await waitFor(() =>
      expect(screen.getByTestId('activity-focus-missing')).toHaveAttribute(
        'data-focus-status',
        'unavailable'
      )
    );
  });
});

describe("the caller's own write", () => {
  it('appears at once with a syncing marker, then yields to the indexed row', async () => {
    mockGet.mockResolvedValue(
      page([item({ kind: 'entity.created', actor: { type: 'user', id: 'u-x' } })])
    );
    const { client } = mount();
    await screen.findAllByTestId('activity-row');
    act(() => {
      recordPendingActivity(client, 'e1', {
        kind: 'entity.updated',
        actorId: 'u-me',
        changedFields: ['name'],
        fromVersion: 1,
        toVersion: 2,
      });
    });
    await waitFor(() => expect(screen.getAllByTestId('activity-row')).toHaveLength(2));
    const rows = screen.getAllByTestId('activity-row');
    expect(rows[0]).toHaveAttribute('data-pending', 'true');
    expect(within(rows[0]).getByTestId('activity-syncing')).toBeInTheDocument();
    expect(rows[1]).not.toHaveAttribute('data-pending');

    // The projection delivers the real row: the pending one is dropped, not duplicated.
    mockGet.mockResolvedValue(
      page([
        item({
          activityId: 'real#e1',
          kind: 'entity.updated',
          occurredAt: new Date(Date.now() + 1000).toISOString(),
          changedFields: ['name'],
          fromVersion: 1,
          toVersion: 2,
        }),
      ])
    );
    await userEvent.click(screen.getByTestId('activity-refresh'));
    await waitFor(() => expect(screen.getAllByTestId('activity-row')).toHaveLength(1));
    expect(screen.queryByTestId('activity-syncing')).not.toBeInTheDocument();
  });

  it('records the authoritative row as-is (no syncing marker) and dedupes by activityId', async () => {
    const real = item({
      activityId: 'auth#e1',
      kind: 'relationship.removed',
      occurredAt: new Date().toISOString(),
    });
    mockGet.mockResolvedValue(page([]));
    const { client } = mount();
    await screen.findByTestId('activity-empty');
    act(() => {
      recordPendingActivity(client, 'e1', {
        kind: 'relationship.removed',
        actorId: 'u-me',
        authoritative: real as never,
      });
    });
    expect(await screen.findAllByTestId('activity-row')).toHaveLength(1);
    expect(screen.queryByTestId('activity-syncing')).not.toBeInTheDocument();
    mockGet.mockResolvedValue(page([real]));
    await userEvent.click(screen.getByTestId('activity-refresh'));
    await waitFor(() => expect(mockGet.mock.calls.length).toBeGreaterThan(1));
    expect(screen.getAllByTestId('activity-row')).toHaveLength(1);
  });

  it('does not show a pending row that the active filters would hide', async () => {
    mockGet.mockResolvedValue(page([]));
    const { client } = mount();
    await screen.findByTestId('activity-empty');
    await userEvent.click(screen.getByTestId('activity-kind-filter'));
    await userEvent.click(
      await screen.findByRole('option', { name: 'ACTIVITY.FILTER_CATEGORY_FACES' })
    );
    // With a filter on, the empty state says the filters hide everything, and offers to clear them.
    await screen.findByTestId('activity-empty-filtered');
    act(() => {
      recordPendingActivity(client, 'e1', { kind: 'entity.updated', actorId: 'u-me' });
    });
    expect(screen.queryAllByTestId('activity-row')).toHaveLength(0);
  });
});

describe('diffs', () => {
  const update = () =>
    item({ kind: 'entity.updated', changedFields: ['name'], fromVersion: 1, toVersion: 2 });

  it('expands a core update to a labelled before/after diff, not colour only', async () => {
    mockGet.mockImplementation((url: string) =>
      String(url).endsWith('/versions/diff')
        ? Promise.resolve({
            data: {
              entityId: 'e1',
              fromVersion: 1,
              toVersion: 2,
              changes: [
                { field: 'name', change: 'modified', oldValue: 'Ana', newValue: 'Anna' },
                { field: 'aliases', change: 'added', newValue: ['A'] },
                { field: 'x', change: 'removed', oldValue: 1 },
              ],
            },
          })
        : Promise.resolve(page([update()]))
    );
    mount();
    await userEvent.click(await screen.findByTestId('activity-diff-toggle'));
    const diff = await screen.findByTestId('activity-diff');
    expect(diff.textContent).toContain('ACTIVITY.DIFF_CHANGED');
    expect(diff.textContent).toContain('ACTIVITY.DIFF_ADDED');
    expect(diff.textContent).toContain('ACTIVITY.DIFF_REMOVED');
    expect(diff.textContent).toContain('ACTIVITY.DIFF_BEFORE');
    expect(diff.textContent).toContain('Ana');
    expect(diff.textContent).toContain('Anna');
    const call = mockGet.mock.calls.find(([url]) => String(url).endsWith('/versions/diff'));
    expect(call?.[1]).toMatchObject({ searchParams: { from: '1', to: '2' } });
    expect(screen.getByTestId('activity-diff-toggle')).toHaveAttribute('aria-expanded', 'true');
  });

  it('reads the namespace diff for a metadata write, and explains a 403', async () => {
    const { ApiError } = await import('@/shared/api');
    mockGet.mockImplementation((url: string) =>
      String(url).includes('/metadata/')
        ? Promise.reject(
            new ApiError({ status: 403, error: { code: 'FORBIDDEN', message: 'x' } } as never)
          )
        : Promise.resolve(
            page([
              item({
                kind: 'metadata.written',
                namespace: 'entity.interview',
                fromVersion: 3,
                toVersion: 4,
              }),
            ])
          )
    );
    mount();
    await userEvent.click(await screen.findByTestId('activity-diff-toggle'));
    expect(await screen.findByTestId('activity-diff-error')).toHaveTextContent(
      'ACTIVITY.DIFF_FORBIDDEN'
    );
    expect(
      mockGet.mock.calls.some(([url]) =>
        String(url).includes('entities/e1/metadata/entity.interview/diff')
      )
    ).toBe(true);
  });

  it('offers no diff for a row without two distinct versions', async () => {
    mockGet.mockResolvedValue(
      page([
        item({ kind: 'entity.updated', fromVersion: 2, toVersion: 2 }),
        item({ kind: 'entity.created' }),
      ])
    );
    mount();
    await screen.findAllByTestId('activity-row');
    expect(screen.queryByTestId('activity-diff-toggle')).not.toBeInTheDocument();
  });
});

describe('run and batch filters', () => {
  it('sends runId and batchId to the server when applied, and clears them', async () => {
    mockGet.mockResolvedValue(page([item()]));
    mount();
    await screen.findByTestId('activity-row');
    expect(screen.queryByTestId('activity-advanced')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('activity-advanced-toggle'));
    await userEvent.type(screen.getByTestId('activity-run-filter'), ' run-9 ');
    await userEvent.type(screen.getByTestId('activity-batch-filter'), 'b-1{enter}');
    await waitFor(() =>
      expect(lastActivityOptions()).toMatchObject({
        searchParams: { runId: 'run-9', batchId: 'b-1' },
      })
    );
    await userEvent.click(screen.getByTestId('activity-advanced-clear'));
    // The unfiltered feed is cached, so clearing shows it again without a new request.
    await waitFor(() => expect(screen.getByTestId('activity-run-filter')).toHaveValue(''));
    expect(screen.getByTestId('activity-batch-filter')).toHaveValue('');
    expect(screen.getByTestId('activity-advanced-clear')).toBeDisabled();
  });

  it('does not filter on whitespace only', async () => {
    mockGet.mockResolvedValue(page([item()]));
    mount();
    await screen.findByTestId('activity-row');
    await userEvent.click(screen.getByTestId('activity-advanced-toggle'));
    await userEvent.type(screen.getByTestId('activity-run-filter'), '   {enter}');
    const last = lastActivityOptions() as { searchParams: Record<string, string> };
    expect(last.searchParams.runId).toBeUndefined();
  });

  it('"Filter to this run" on a group applies its run id', async () => {
    const run = {
      runId: 'r-77',
      actor: { type: 'service', id: 'node' },
      provenance: { writerRun: { pipeline: { nameAtWrite: 'News' } } },
    };
    mockGet.mockResolvedValue(page([item(run), item(run)]));
    mount();
    await userEvent.click(await screen.findByTestId('activity-filter-run'));
    await waitFor(() =>
      expect(lastActivityOptions()).toMatchObject({ searchParams: { runId: 'r-77' } })
    );
    expect(screen.getByTestId('activity-run-filter')).toHaveValue('r-77');
  });
});

describe('live region', () => {
  it('announces rows new at the head, not older pages', async () => {
    mockGet.mockImplementation(
      (_url: string, options?: { searchParams?: Record<string, string> }) =>
        Promise.resolve(
          options?.searchParams?.cursor
            ? page([item(), item()])
            : page([item({ activityId: 'h1#e1' })], 'c2')
        )
    );
    mount();
    await screen.findAllByTestId('activity-row');
    await userEvent.click(screen.getByTestId('activity-more'));
    await waitFor(() => expect(screen.getAllByTestId('activity-row')).toHaveLength(3));
    expect(screen.getByTestId('activity-live')).toBeEmptyDOMElement();

    // A refresh that brings one genuinely new row at the head is announced.
    mockGet.mockImplementation(
      (_url: string, options?: { searchParams?: Record<string, string> }) =>
        Promise.resolve(
          options?.searchParams?.cursor
            ? page([item(), item()])
            : page([item({ activityId: 'h2#e1' }), item({ activityId: 'h1#e1' })], 'c2')
        )
    );
    await userEvent.click(screen.getByTestId('activity-refresh'));
    await waitFor(() =>
      expect(screen.getByTestId('activity-live').textContent).toContain('ACTIVITY.NEW_ROWS')
    );
    expect(screen.getByTestId('activity-live').textContent).toContain('"count":1');
  });
});

describe('keyboard and focus', () => {
  it('Escape inside the panel closes it', async () => {
    mockGet.mockResolvedValue(page([item()]));
    const onClose = vi.fn();
    mount({ onClose });
    const row = await screen.findByTestId('activity-refresh');
    row.focus();
    fireEvent.keyDown(row, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('Escape pressed outside the panel does not close it', async () => {
    mockGet.mockResolvedValue(page([item()]));
    const onClose = vi.fn();
    mount({ onClose });
    await screen.findByTestId('activity-row');
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });

  it('Escape already handled by an inner control does not close the panel', async () => {
    mockGet.mockResolvedValue(page([item()]));
    const onClose = vi.fn();
    mount({ onClose });
    const select = await screen.findByTestId('activity-kind-filter');
    select.addEventListener('keydown', (e) => e.preventDefault());
    fireEvent.keyDown(select, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });

  it('is a complementary region, not a modal, with an operable, labelled expand control', async () => {
    const run = {
      runId: 'r1',
      actor: { type: 'service', id: 'n' },
      provenance: { writerRun: { pipeline: { nameAtWrite: 'News' } } },
    };
    mockGet.mockResolvedValue(page([item(run), item(run)]));
    mount();
    const region = await screen.findByRole('complementary');
    expect(region).not.toHaveAttribute('aria-modal');
    const group = await screen.findByTestId('activity-group');
    const toggle = within(group).getAllByRole('button')[0];
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    toggle.focus();
    await userEvent.keyboard('{Enter}');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await userEvent.keyboard(' ');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
  });
});
