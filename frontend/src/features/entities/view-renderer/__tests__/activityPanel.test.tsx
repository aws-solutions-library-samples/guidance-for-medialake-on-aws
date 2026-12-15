/**
 * The Provenance & activity panel, against a mocked HTTP layer.
 *
 * What matters: rows read as sentences with the actor first; restricted related
 * objects are counted placeholders; a pipeline run collapses; `503
 * ACTIVITY_UNAVAILABLE` is an inline error with Retry; People only filters on the
 * server; a linked row that is not loaded says so; and a closed panel reads nothing.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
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

import { ApiError } from '@/shared/api';
import { EntityActivityPanel } from '../activity/EntityActivityPanel';

function item(overrides: Record<string, unknown> = {}) {
  return {
    activityId: `op-${Math.random()}#e1`,
    operationId: 'op',
    entityId: 'e1',
    kind: 'relationship.added',
    role: 'primary',
    occurredAt: '2026-11-17T10:00:00.000000Z',
    actor: { type: 'user', id: 'u-me' },
    ...overrides,
  };
}

function page(items: unknown[], nextCursor: string | null = null) {
  return { data: { items, nextCursor, groupSummaries: {} } };
}

function renderPanel(props: Partial<Parameters<typeof EntityActivityPanel>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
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
}

beforeEach(() => {
  mockGet.mockReset();
  window.localStorage.clear();
});

describe('EntityActivityPanel', () => {
  it('reads nothing while closed', () => {
    renderPanel({ tab: null });
    expect(mockGet).not.toHaveBeenCalled();
    expect(screen.queryByTestId('activity-tab')).not.toBeInTheDocument();
  });

  it('renders the actor first and counts restricted placeholders', async () => {
    mockGet.mockResolvedValue(
      page([
        item({
          details: { relationshipType: 'interviewee' },
          related: [
            { kind: 'entity', id: 'e2', name: 'Finance Minister' },
            { kind: 'entity', placeholder: true },
            { kind: 'asset', placeholder: true },
          ],
        }),
      ])
    );
    renderPanel();
    const rowEl = await screen.findByTestId('activity-row');
    expect(rowEl.textContent).toContain('ACTIVITY.ACTOR_YOU');
    expect(rowEl.textContent).toContain('ACTIVITY.KIND_RELATIONSHIP_ADDED');
    expect(rowEl.textContent).toContain('Finance Minister');
    expect(rowEl.textContent).toContain('ACTIVITY.RESTRICTED_ENTITY');
    expect(rowEl.textContent).toContain('ACTIVITY.RESTRICTED_ASSET');
    expect(screen.getByRole('complementary')).toBeInTheDocument();
  });

  it('reads a row as two lines: who as a caption, what as the line, the time last', async () => {
    mockGet.mockResolvedValue(page([item({ details: { relationshipType: 'interviewee' } })]));
    renderPanel();
    const rowEl = await screen.findByTestId('activity-row');
    const action = within(rowEl).getByTestId('activity-row-action');
    const actor = within(rowEl).getByText('ACTIVITY.ACTOR_YOU');
    const time = rowEl.querySelector('time')!;

    // What changed is its own element, so it is not buried after a bold actor run.
    expect(action.textContent).toContain('ACTIVITY.KIND_RELATIONSHIP_ADDED');
    expect(action).not.toContainElement(actor);
    expect(action).not.toContainElement(time);
    // The actor is a caption, not the heaviest text in the row.
    expect(actor.className.split(' ')).not.toContain('font-semibold');
    expect(actor.className.split(' ')).not.toContain('font-bold');
    // Still one sentence in reading order: who, what, when.
    const text = rowEl.textContent ?? '';
    expect(text.indexOf('ACTIVITY.ACTOR_YOU')).toBeLessThan(
      text.indexOf('ACTIVITY.KIND_RELATIONSHIP_ADDED')
    );
    expect(actor.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(action.compareDocumentPosition(time) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('names the entity the panel is about', async () => {
    mockGet.mockResolvedValue(page([item()]));
    renderPanel({ entity: { id: 'e1', name: 'Reza Izad' } as never });
    await screen.findByTestId('activity-row');
    expect(within(screen.getByRole('complementary')).getByText('Reza Izad')).toBeInTheDocument();
  });

  it('collapses a pipeline run into one line', async () => {
    const run = {
      runId: 'r1',
      actor: { type: 'service', id: 'pipeline-node' },
      provenance: { writerRun: { pipeline: { nameAtWrite: 'News' } } },
    };
    mockGet.mockResolvedValue(page([item(run), item(run), item(run)]));
    renderPanel();
    const group = await screen.findByTestId('activity-group');
    expect(group.textContent).toContain('ACTIVITY.GROUP_SUMMARY');
    expect(screen.queryAllByTestId('activity-row')).toHaveLength(0);
    await userEvent.click(within(group).getByRole('button', { expanded: false }));
    expect(screen.getAllByTestId('activity-row')).toHaveLength(3);
  });

  it('shows ACTIVITY_UNAVAILABLE inline with a Retry', async () => {
    mockGet.mockRejectedValueOnce(
      new ApiError({
        status: 503,
        error: { code: 'ACTIVITY_UNAVAILABLE', message: 'down' },
      } as never)
    );
    renderPanel();
    expect(await screen.findByTestId('activity-error')).toHaveTextContent('ACTIVITY.UNAVAILABLE');
    mockGet.mockResolvedValue(page([item()]));
    await userEvent.click(screen.getByText('ACTIVITY.RETRY'));
    expect(await screen.findByTestId('activity-row')).toBeInTheDocument();
  });

  it('asks the server for people only', async () => {
    mockGet.mockResolvedValue(page([item()]));
    renderPanel();
    await screen.findByTestId('activity-row');
    await userEvent.click(screen.getByRole('switch'));
    await waitFor(() =>
      expect(mockGet.mock.calls[mockGet.mock.calls.length - 1]?.[1]).toMatchObject({
        searchParams: { actorType: 'user' },
      })
    );
  });

  it('says when the linked row is further back than the search went', async () => {
    mockGet.mockResolvedValue(page([item()], 'more'));
    renderPanel({ focusedActivityId: 'op-elsewhere#e1' });
    await waitFor(
      () =>
        expect(screen.getByTestId('activity-focus-missing')).toHaveTextContent(
          'ACTIVITY.FOCUS_TOO_FAR'
        ),
      { timeout: 4000 }
    );
    // Bounded: 20 pages (the bound), never an endless crawl.
    expect(
      mockGet.mock.calls.filter(([url]) => String(url).endsWith('/activity')).length
    ).toBeLessThanOrEqual(20);
  });

  it('shows the origin empty state for an entity created without provenance', async () => {
    renderPanel({
      tab: 'origin',
      entity: { id: 'e1', provenance: null } as never,
    });
    expect(await screen.findByTestId('origin-empty')).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalled();
  });
});
