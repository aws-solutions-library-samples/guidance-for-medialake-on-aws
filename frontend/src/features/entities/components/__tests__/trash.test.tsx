/**
 * Trash view and lifecycle banner, against a mocked HTTP layer.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockConfirm = vi.fn();
const mockPrompt = vi.fn();
const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
let granted = new Set<string>(['restore', 'purge', 'list']);

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string, options?: unknown) => mockGet(url, options),
      post: (url: string, body?: unknown) => mockPost(url, body),
    },
  };
});

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: mockToast };
});

vi.mock('@/shared/components/feedback', () => ({
  confirm: (o: unknown) => mockConfirm(o),
  prompt: (o: unknown) => mockPrompt(o),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: (action: string) => granted.has(action) }),
}));

vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: (options?: { enabled?: boolean }) => ({
    data:
      options?.enabled === false
        ? undefined
        : {
            data: {
              items: [{ userId: 'u-maria', givenName: 'Maria', familyName: 'Ruiz', email: 'm@x' }],
            },
          },
  }),
}));

vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#x">{children}</a>,
}));

import { ApiError } from '@/shared/api';
import { EntityLifecycleBanner } from '../EntityLifecycleBanner';
import { EntityTrashView } from '../EntityTrashView';

const DAY = 86_400_000;
const inDays = (n: number) => new Date(Date.now() + n * DAY).toISOString();

function trashed(id: string, name: string, purgeInDays: number, status = 'deleted') {
  return {
    entityId: id,
    entityTypeId: 'person',
    name,
    status,
    deletedAt: '2026-11-01T00:00:00Z',
    deletedBy: id === 'a' ? 'u-maria' : 'u-gone',
    purgeAt: inDays(purgeInDays),
  };
}

function wrap(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function renderTrash(search = '') {
  return wrap(<EntityTrashView entityTypes={[]} search={search} typeLabel={(id) => id} />);
}

beforeEach(() => {
  vi.clearAllMocks();
  granted = new Set(['restore', 'purge', 'list']);
  mockGet.mockResolvedValue({
    data: {
      items: [trashed('a', 'Ana', 10), trashed('b', 'Ben', 1), trashed('c', 'Cal', 5, 'purging')],
      nextCursor: null,
    },
  });
});

describe('EntityTrashView', () => {
  it('lists Trash with the purge cue and disables an entry being deleted', async () => {
    renderTrash();
    const rows = await screen.findAllByTestId('trash-row');
    expect(rows).toHaveLength(3);
    // Soonest purge first, whatever order the server answered in: Ben (1d), Cal (5d), Ana (10d).
    expect(rows.map((r) => within(r).getByRole('link').textContent)).toEqual(['Ben', 'Cal', 'Ana']);
    expect(within(rows[0]).getByTestId('trash-purge-soon')).toHaveTextContent('TRASH.PURGES_SOON');
    expect(rows[1]).toHaveTextContent('TRASH.DELETING');
    expect(within(rows[1]).getByRole('checkbox')).toBeDisabled();
    expect(within(rows[2]).getByTestId('trash-deleted-by')).toHaveTextContent('Maria Ruiz');
    expect(within(rows[0]).getByTestId('trash-deleted-by')).toHaveTextContent(
      'ACTIVITY.ACTOR_FORMER_USER'
    );
  });

  it('scrolls the table sideways rather than clipping columns on a narrow screen', async () => {
    // At phone width the last columns ran off the edge with nothing to scroll them into view.
    renderTrash();
    await screen.findAllByTestId('trash-row');
    expect(screen.getByRole('table').parentElement).toHaveClass('overflow-x-auto');
  });

  it('names the deleter in general terms for a caller who may not list users', async () => {
    granted = new Set(['restore']);
    renderTrash();
    const rows = await screen.findAllByTestId('trash-row');
    for (const row of rows) {
      expect(within(row).getByTestId('trash-deleted-by')).toHaveTextContent(
        'ACTIVITY.ACTOR_PERSON'
      );
    }
  });

  it('draws Delete permanently as an outline until something is selected', async () => {
    renderTrash();
    await screen.findAllByTestId('trash-row');
    const button = screen.getByTestId('trash-purge');
    expect(button).toBeDisabled();
    expect(button.className).not.toContain('bg-danger');
    await userEvent.click(screen.getAllByRole('checkbox')[1]);
    expect(screen.getByTestId('trash-purge').className).toContain('bg-danger');
  });

  it('restores the selection and names the entities that failed', async () => {
    mockPost.mockImplementation((url: string) =>
      url.includes('/b/')
        ? Promise.reject(
            new ApiError({ status: 409, error: { code: 'NOT_IN_TRASH', message: 'x' } } as never)
          )
        : Promise.resolve({ data: {} })
    );
    renderTrash();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'TRASH.SELECT_ALL' }));
    await userEvent.click(screen.getByTestId('trash-restore'));
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
    expect(mockPost.mock.calls.map((c) => c[0])).toEqual([
      'entities/b/restore',
      'entities/a/restore',
    ]);
    expect(mockToast.success).toHaveBeenCalled();
    // The failure stays on screen, naming the entity and the cause (a toast alone would vanish).
    const failures = screen.getByTestId('trash-failures');
    expect(failures).toHaveAttribute('role', 'alert');
    expect(within(failures).getAllByTestId('trash-failure')).toHaveLength(1);
    expect(failures).toHaveTextContent('Ben');
    expect(failures).toHaveTextContent('NOT_IN_TRASH');
  });

  it('deletes one permanently only after the name is typed', async () => {
    mockPrompt.mockResolvedValueOnce('wrong');
    renderTrash();
    const [first] = await screen.findAllByTestId('trash-row');
    await userEvent.click(within(first).getByRole('checkbox'));
    await userEvent.click(screen.getByTestId('trash-purge'));
    await waitFor(() => expect(mockToast.error).toHaveBeenCalled());
    expect(mockPost).not.toHaveBeenCalled();

    // The first row is the soonest to purge: Ben.
    mockPrompt.mockResolvedValueOnce('Ben');
    mockPost.mockResolvedValue({ data: {} });
    await userEvent.click(screen.getByTestId('trash-purge'));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith('entities/b/purge', undefined));
  });

  it('empties Trash after a preview, and reports TRASH_CHANGED', async () => {
    mockConfirm.mockResolvedValue(true);
    mockPost.mockImplementation((url: string) =>
      url.endsWith('/preview')
        ? Promise.resolve({ data: { count: 2, token: 'tok', expiresAt: 0 } })
        : Promise.reject(
            new ApiError({ status: 409, error: { code: 'TRASH_CHANGED', message: 'x' } } as never)
          )
    );
    renderTrash();
    await userEvent.click(await screen.findByTestId('trash-empty'));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entities/trash/empty', { token: 'tok' })
    );
    expect(mockConfirm.mock.calls[0][0].message).toContain('"count":2');
    expect(mockConfirm.mock.calls[0][0].message).toContain('asOf');
    expect(mockToast.error).toHaveBeenCalledWith('TRASH.EMPTY_CHANGED');
  });

  it('hides permanent deletion without entities:purge', async () => {
    granted = new Set(['restore']);
    renderTrash();
    await screen.findAllByTestId('trash-row');
    expect(screen.queryByTestId('trash-purge')).not.toBeInTheDocument();
    expect(screen.queryByTestId('trash-empty')).not.toBeInTheDocument();
  });

  it('says Trash is empty', async () => {
    mockGet.mockResolvedValue({ data: { items: [], nextCursor: null } });
    renderTrash();
    expect(await screen.findByTestId('trash-empty-state')).toHaveTextContent('TRASH.EMPTY');
  });
});

describe('EntityLifecycleBanner', () => {
  const entity = (overrides: Record<string, unknown>) =>
    ({ id: 'e1', name: 'Ana', status: 'active', ...overrides }) as never;

  it('shows nothing for a live entity', () => {
    const { container } = wrap(<EntityLifecycleBanner entity={entity({})} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows Trash with Restore for a caller who may restore', async () => {
    mockPost.mockResolvedValue({ data: {} });
    wrap(<EntityLifecycleBanner entity={entity({ status: 'deleted', purgeAt: inDays(4) })} />);
    expect(screen.getByTestId('entity-banner-trashed')).toHaveTextContent('TRASH.BANNER');
    await userEvent.click(screen.getByText('TRASH.RESTORE'));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith('entities/e1/restore', undefined));
  });

  it('links a merged entity to its survivor', async () => {
    mockGet.mockResolvedValue({ data: { entityId: 'e9', name: 'Survivor' } });
    wrap(<EntityLifecycleBanner entity={entity({ lifecycleState: 'merged', mergedInto: 'e9' })} />);
    expect(await screen.findByText('Survivor')).toBeInTheDocument();
  });
});

describe('EntityTrashView — details', () => {
  it('flags purges under three days even when the rounded-up display reads three', async () => {
    mockGet.mockResolvedValue({
      data: {
        items: [trashed('a', 'Ana', 2.1), trashed('b', 'Ben', 3.5)],
        nextCursor: null,
      },
    });
    renderTrash();
    const rows = await screen.findAllByTestId('trash-row');
    expect(within(rows[0]).getByTestId('trash-purge-soon')).toHaveTextContent(
      'TRASH.PURGES_SOON:{"count":3}'
    );
    expect(within(rows[1]).queryByTestId('trash-purge-soon')).not.toBeInTheDocument();
    expect(rows[1]).toHaveTextContent('TRASH.PURGES_IN');
  });

  it('empty-trash confirmation names the time of the preview, not a purge date', async () => {
    mockConfirm.mockResolvedValue(false);
    mockPost.mockResolvedValue({
      data: {
        count: 4,
        token: 'tok',
        expiresAt: 0,
        asOf: '2020-03-04T08:30:00Z',
        latestPurgeAt: '2099-12-18T04:10:00Z',
      },
    });
    renderTrash();
    await userEvent.click(await screen.findByTestId('trash-empty'));
    await waitFor(() => expect(mockConfirm).toHaveBeenCalled());
    const message = mockConfirm.mock.calls[0][0].message as string;
    expect(message).toContain('"count":4');
    expect(message).toContain('2020');
    expect(message).not.toContain('2099');
    expect(mockPost).toHaveBeenCalledTimes(1); // preview only; declined, so nothing emptied
  });

  it('empty-trash falls back to now when the preview names no time', async () => {
    mockConfirm.mockResolvedValue(false);
    mockPost.mockResolvedValue({ data: { count: 4, token: 'tok', expiresAt: 0 } });
    renderTrash();
    await userEvent.click(await screen.findByTestId('trash-empty'));
    await waitFor(() => expect(mockConfirm).toHaveBeenCalled());
    const message = mockConfirm.mock.calls[0][0].message as string;
    expect(message).toContain(String(new Date().getFullYear()));
  });

  it('searches names on the server and does not filter loaded rows by name', async () => {
    renderTrash('  ben ');
    await screen.findAllByTestId('trash-row');
    const [url, options] = mockGet.mock.calls[0];
    expect(url).toBe('entities/trash');
    expect((options as { searchParams: Record<string, string> }).searchParams.q).toBe('ben');
    // The server's answer is shown whole: no client name filter hides Ana or Cal.
    expect(screen.getAllByTestId('trash-row')).toHaveLength(3);
  });

  it('sends no q for a blank search', async () => {
    renderTrash('   ');
    await screen.findAllByTestId('trash-row');
    const options = mockGet.mock.calls[0][1] as { searchParams: Record<string, string> };
    expect(options.searchParams).not.toHaveProperty('q');
  });

  it('debounces typing into one request per pause', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = (search: string) => (
      <QueryClientProvider client={client}>
        <EntityTrashView entityTypes={[]} search={search} typeLabel={(id) => id} />
      </QueryClientProvider>
    );
    const trashQueries = () =>
      mockGet.mock.calls
        .filter((c) => c[0] === 'entities/trash')
        .map((c) => (c[1] as { searchParams: Record<string, string> }).searchParams.q);
    const { rerender } = render(view(''));
    await screen.findAllByTestId('trash-row');
    expect(trashQueries()).toEqual([undefined]);
    rerender(view('b'));
    rerender(view('be'));
    rerender(view('ben'));
    await waitFor(() => expect(trashQueries()).toEqual([undefined, 'ben']), { timeout: 2000 });
  });

  it('empty-trash with nothing to empty confirms nothing', async () => {
    mockPost.mockResolvedValue({ data: { count: 0, token: null, expiresAt: 0 } });
    renderTrash();
    await userEvent.click(await screen.findByTestId('trash-empty'));
    await waitFor(() => expect(mockToast.success).toHaveBeenCalledWith('TRASH.EMPTY'));
    expect(mockConfirm).not.toHaveBeenCalled();
  });

  it('a failed empty-trash preview says so and asks nothing', async () => {
    mockPost.mockRejectedValue(new Error('503'));
    renderTrash();
    await userEvent.click(await screen.findByTestId('trash-empty'));
    await waitFor(() => expect(mockToast.error).toHaveBeenCalledWith('TRASH.EMPTY_FAILED'));
    expect(mockConfirm).not.toHaveBeenCalled();
  });

  it('several permanent deletions need the count typed, and a wrong count deletes nothing', async () => {
    mockPrompt.mockResolvedValueOnce('3');
    renderTrash();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'TRASH.SELECT_ALL' }));
    // Cal is purging, so only Ana and Ben are selectable: two.
    await userEvent.click(screen.getByTestId('trash-purge'));
    await waitFor(() => expect(mockToast.error).toHaveBeenCalledWith('TRASH.PURGE_COUNT_MISMATCH'));
    expect(mockPost).not.toHaveBeenCalled();
    const asked = mockPrompt.mock.calls[0][0];
    expect(asked.message).toContain('Ben, Ana');
    expect(asked.placeholder).toBe('TRASH.PURGE_COUNT_PLACEHOLDER');
    expect(asked.tone).toBe('danger');

    mockPrompt.mockResolvedValueOnce('2');
    mockPost.mockResolvedValue({ data: {} });
    await userEvent.click(screen.getByTestId('trash-purge'));
    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(2));
    expect(mockPost.mock.calls.map((c) => c[0])).toEqual(['entities/b/purge', 'entities/a/purge']);
  });

  it('cancelling the count prompt deletes nothing', async () => {
    mockPrompt.mockResolvedValueOnce(null);
    renderTrash();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'TRASH.SELECT_ALL' }));
    await userEvent.click(screen.getByTestId('trash-purge'));
    await waitFor(() => expect(mockPrompt).toHaveBeenCalled());
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('lists a failed permanent delete inline and keeps it selected', async () => {
    mockPrompt.mockResolvedValueOnce('2');
    mockPost.mockImplementation((url: string) =>
      url.includes('/a/')
        ? Promise.reject(
            new ApiError({ status: 500, error: { code: 'BOOM', message: 'x' } } as never)
          )
        : Promise.resolve({ data: {} })
    );
    renderTrash();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'TRASH.SELECT_ALL' }));
    await userEvent.click(screen.getByTestId('trash-purge'));
    const failures = await screen.findByTestId('trash-failures');
    expect(failures).toHaveTextContent('Ana');
    expect(failures).not.toHaveTextContent('Ben');
    expect(screen.getByRole('checkbox', { name: 'TRASH.SELECT_ONE:{"name":"Ana"}' })).toBeChecked();
    await userEvent.click(within(failures).getByText('TRASH.DISMISS'));
    expect(screen.queryByTestId('trash-failures')).not.toBeInTheDocument();
  });

  describe('stuck purge', () => {
    const stuckRow = () => ({
      data: {
        items: [trashed('c', 'Cal', 5, 'purging')],
        nextCursor: null,
      },
    });
    const job = (updatedAt: string) => ({
      data: {
        entityId: 'c',
        reason: 'permanent_delete',
        status: 'in_progress',
        completedSteps: ['faces', 'evidence'],
        stepCounts: {},
        updatedAt,
      },
    });
    const route = (purge: unknown) =>
      mockGet.mockImplementation((url: string) =>
        url === 'entities/c/purge' ? Promise.resolve(purge) : Promise.resolve(stuckRow())
      );

    it('shows admins the job id and the step count when no checkpoint for an hour', async () => {
      route(job(new Date(Date.now() - 2 * 3600_000).toISOString()));
      renderTrash();
      const notice = await screen.findByTestId('trash-purge-stalled');
      expect(notice).toHaveTextContent('TRASH.PURGE_STALLED');
      expect(notice).toHaveTextContent('"id":"c"');
      expect(notice).toHaveTextContent('"done":2');
    });

    it('shows nothing extra for a purge that is still checkpointing', async () => {
      route(job(new Date().toISOString()));
      renderTrash();
      await screen.findByTestId('trash-row');
      await waitFor(() =>
        expect(mockGet.mock.calls.some(([u]) => u === 'entities/c/purge')).toBe(true)
      );
      expect(screen.queryByTestId('trash-purge-stalled')).not.toBeInTheDocument();
    });

    it('does not read the purge job, or show a notice, for someone without entities:purge', async () => {
      granted = new Set(['restore']);
      route(job(new Date(Date.now() - 2 * 3600_000).toISOString()));
      renderTrash();
      const row = await screen.findByTestId('trash-row');
      expect(row).toHaveTextContent('TRASH.DELETING');
      expect(mockGet.mock.calls.some(([u]) => u === 'entities/c/purge')).toBe(false);
      expect(screen.queryByTestId('trash-purge-stalled')).not.toBeInTheDocument();
    });
  });
});

describe('EntityLifecycleBanner — wording', () => {
  it('says "In trash · purges on {date}" via the TRASH.BANNER key with the purge date', () => {
    const when = inDays(4);
    wrap(
      <EntityLifecycleBanner
        entity={{ id: 'e1', name: 'Ana', status: 'deleted', purgeAt: when } as never}
      />
    );
    const banner = screen.getByTestId('entity-banner-trashed');
    expect(banner).toHaveTextContent('TRASH.BANNER');
    expect(banner.textContent).not.toContain('TRASH.BANNER_NO_DATE');
  });

  it('falls back to plain "In trash" with no purge date', () => {
    wrap(<EntityLifecycleBanner entity={{ id: 'e1', name: 'Ana', status: 'deleted' } as never} />);
    expect(screen.getByTestId('entity-banner-trashed')).toHaveTextContent('TRASH.BANNER_NO_DATE');
  });
});
