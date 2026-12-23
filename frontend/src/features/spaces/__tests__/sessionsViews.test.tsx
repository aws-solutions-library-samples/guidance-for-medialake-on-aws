/**
 * The one sessions list on the two screens that read it: the launcher's "Recent sessions" and
 * the "All sessions" view at `/spaces?view=sessions`. Places come from the shell's `where:` items;
 * chats from the chat store. The real registry stub, entry check, preference hooks and router run.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) => (o ? `${k}:${Object.values(o).join('|')}` : k),
    currentLanguage: 'en',
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/me', () => ({ useProfile: () => ({ data: { displayName: 'Ada' } }) }));
const chat = vi.hoisted(() => ({
  sessions: [] as { id: string; title: string; updatedAt: number; preview?: string }[],
  loadSessions: vi.fn(),
}));
vi.mock('@/features/chat', () => ({
  useChatSessions: () => chat.sessions,
  useChatActions: () => ({ loadSessions: chat.loadSessions }),
}));
vi.mock('../registry', () => {
  const m = (id: string, name: string, accent: string, icon: string) => ({
    id,
    name,
    accent,
    icon,
    tagline: `${name} tagline`,
    description: 'd',
    version: '1.0.0',
    entry: 'src/index.tsx',
    scopes: [],
    handles: [],
    example: false,
  });
  const all: Record<string, ReturnType<typeof m>> = {
    agents: m('agents', 'Agents', 'violet', 'MessagesSquare'),
    console: m('console', 'Console', 'slate', 'LayoutDashboard'),
    library: m('library', 'Library', 'teal', 'Library'),
  };
  return {
    spaceRegistry: {
      ids: () => Object.keys(all).sort(),
      has: (id: string) => id in all,
      manifest: async (id: string) => all[id],
    },
  };
});

import { ApiError } from '@/shared/api';
import { Launcher } from '../components/Launcher';
import { placeKey } from '../places';

const LAST = 'me/spaces/shell/prefs/last-space';
const NOW = Date.now();
const place = (over: Record<string, unknown> = {}) => ({
  path: '/s/library/search',
  search: '?q=harbor',
  title: 'Library · Search · “harbor”',
  at: NOW - 60_000,
  ...over,
});
const row = (spaceId: string, value: unknown) => ({ key: placeKey(spaceId), value });

let stored: { key: string; value: unknown }[] = [];
let listFails = false;

function renderAt(path: string, scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={client}>
        <UserContext.Provider value={user}>
          <Launcher />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const anywhere = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([anywhere]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

const missing = () =>
  new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  stored = [];
  listFails = false;
  chat.sessions = [];
  chat.loadSessions.mockReset();
  get.mockImplementation(async (path: string) => {
    if (path.startsWith('me/spaces/shell/prefs?')) {
      if (listFails) throw new Error('offline');
      return { data: { items: stored, pagination: { hasMore: false, nextCursor: null } } };
    }
    throw missing();
  });
});

const ALL = ['*:*'];
const rowsIn = () =>
  within(screen.getByRole('navigation', { name: 'SPACES.RECENT_SESSIONS' })).getAllByRole('button');
const titlesIn = (rows: HTMLElement[]) =>
  rows.map((r) => r.querySelector('.truncate')?.textContent);

describe('the launcher shows one row per place, with a readable title', () => {
  it('lists a place beside chats, newest first, with the Space name on the second line', async () => {
    stored = [
      row('library', place()),
      row(
        'console',
        place({ path: '/assets/a1', search: '', title: 'Console · Assets', at: NOW - 120_000 })
      ),
    ];
    chat.sessions = [{ id: 'c1', title: 'A chat', updatedAt: NOW - 90_000 }];
    renderAt('/spaces', ALL);
    await screen.findByText('Library');
    await waitFor(() => expect(rowsIn()).toHaveLength(3));
    expect(titlesIn(rowsIn())).toEqual([
      'Library · Search · “harbor”',
      'A chat',
      'Console · Assets',
    ]);
    expect(rowsIn()[0]).toHaveTextContent('SPACES.SESSION_META_PLAIN:Library');
    expect(rowsIn()[0].style.getPropertyValue('--tile-color')).toContain('--tile-teal');
  });

  it('falls back to the Space name when a stored title is empty', async () => {
    stored = [row('library', place({ title: '' }))];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(titlesIn(rowsIn())).toEqual(['Library']);
  });

  it('a user with no Agents still sees places, and no chat is loaded for them', async () => {
    stored = [row('library', place())];
    chat.sessions = [{ id: 'c1', title: 'A chat', updatedAt: NOW }];
    renderAt('/spaces', ['spaces.library:open', 'spaces.console:open']);
    await screen.findByText('Library');
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(screen.queryByText('A chat')).toBeNull();
    expect(chat.loadSessions).not.toHaveBeenCalled();
  });

  it('shows no sessions part for a user with no place and no chat', async () => {
    renderAt('/spaces', ALL);
    await screen.findByText('Library');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(screen.queryByRole('navigation')).toBeNull();
  });

  it('shows the section for a user with only a place', async () => {
    stored = [row('console', place({ path: '/search', search: '', title: 'Console · Search' }))];
    renderAt('/spaces', ['spaces.console:open']);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
  });

  it('rule 11: chats cannot push every place off the four rows', async () => {
    stored = [row('library', place({ at: NOW - 900_000 }))];
    chat.sessions = Array.from({ length: 8 }, (_, i) => ({
      id: `c${i}`,
      title: `Chat ${i}`,
      updatedAt: NOW - i * 1000,
    }));
    renderAt('/spaces', ALL);
    await screen.findByText('Library');
    await waitFor(() => expect(rowsIn()).toHaveLength(4));
    expect(titlesIn(rowsIn())).toEqual([
      'Chat 0',
      'Chat 1',
      'Chat 2',
      'Library · Search · “harbor”',
    ]);
  });

  it('names the merged count in the link, and the link opens the all-sessions address', async () => {
    stored = [row('library', place())];
    chat.sessions = [
      { id: 'c1', title: 'One', updatedAt: NOW - 1000 },
      { id: 'c2', title: 'Two', updatedAt: NOW - 2000 },
    ];
    const router = renderAt('/spaces', ALL);
    const link = await screen.findByRole('link', { name: 'SPACES.ALL_SESSIONS:3' });
    expect(link).toHaveAttribute('href', '/spaces?view=sessions');
    await act(async () => link.click());
    expect(router.state.location.pathname).toBe('/spaces');
    expect(router.state.location.search).toEqual({ view: 'sessions' });
  });
});

describe('rule 13: a row resumes, a tile opens the start page', () => {
  it('a click on a place lands on the same address, query included, and remembers the Space', async () => {
    stored = [row('library', place({ search: '?q=harbor&sort=-date&page=2' }))];
    const router = renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    await act(async () => rowsIn()[0].click());
    expect(router.state.location.pathname).toBe('/s/library/search');
    expect(router.state.location.searchStr).toBe('?q=harbor&sort=-date&page=2');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'library' });
  });

  it('a click on a Console place lands on its root address', async () => {
    stored = [
      row('console', place({ path: '/assets/a1', search: '?tab=info', title: 'Console · Assets' })),
    ];
    const router = renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    await act(async () => rowsIn()[0].click());
    expect(router.state.location.pathname).toBe('/assets/a1');
    expect(router.state.location.searchStr).toBe('?tab=info');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'console' });
  });

  it('a search for data: opens', async () => {
    stored = [row('library', place({ search: '?q=data:text/html,x' }))];
    const router = renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    await act(async () => rowsIn()[0].click());
    expect(router.state.location.pathname).toBe('/s/library/search');
    expect(router.state.location.search).toEqual({ q: 'data:text/html,x' });
  });

  it("a click on an Agents chat row lands on the chat's address", async () => {
    chat.sessions = [{ id: 'chat-9', title: 'Nine', updatedAt: NOW }];
    const router = renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    await act(async () => rowsIn()[0].click());
    expect(router.state.location.pathname).toBe('/s/agents/chat-9');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'agents' });
  });

  it("a tile still opens the Space's start page, with no place", async () => {
    stored = [row('library', place())];
    const router = renderAt('/spaces', ALL);
    await act(async () => (await screen.findByText('Library tagline')).click());
    expect(router.state.location.pathname).toMatch(/^\/s\/library\/?$/);
    expect(router.state.location.searchStr).toBe('');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'library' });
  });
});

describe('rule 7, 9 and 10: rows that are skipped or hidden', () => {
  it('an Agents place at a listed chat shows once', async () => {
    stored = [row('agents', place({ path: '/s/agents/chat-9', search: '', title: 'Agents' }))];
    chat.sessions = [{ id: 'chat-9', title: 'Nine', updatedAt: NOW - 5000 }];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(titlesIn(rowsIn())).toEqual(['Nine']);
  });

  it('skips a wrong-shape row, a row of another Space and a forged path, and keeps the good one', async () => {
    stored = [
      row('library', 'junk'),
      row('console', place({ path: '/s/library/search' })),
      row('agents', place({ path: 'https://evil.example/s/agents/x', search: '' })),
      row('library', place({ title: 'Good one' })),
    ];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(titlesIn(rowsIn())).toEqual(['Good one']);
  });

  it('draws a title with markup as text', async () => {
    stored = [row('library', place({ title: '<img src=x onerror="alert(1)"><b>bold</b>' }))];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(rowsIn()[0].querySelector('img, b')).toBeNull();
    expect(titlesIn(rowsIn())[0]).toBe('<img src=x onerror="alert(1)"><b>bold</b>');
  });

  it('hides a place of a Space the user cannot open', async () => {
    stored = [
      row('library', place()),
      row('console', place({ path: '/search', search: '', title: 'Console · Search' })),
    ];
    renderAt('/spaces', ['spaces.console:open']);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(titlesIn(rowsIn())).toEqual(['Console · Search']);
  });

  it('hides a place older than 90 days', async () => {
    stored = [
      row('library', place({ at: NOW - 91 * 24 * 3600_000 })),
      row('console', place({ path: '/search', search: '', title: 'New' })),
    ];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
    expect(titlesIn(rowsIn())).toEqual(['New']);
  });

  it('keeps the chats when the places cannot be read', async () => {
    listFails = true;
    chat.sessions = [{ id: 'c1', title: 'A chat', updatedAt: NOW }];
    renderAt('/spaces', ALL);
    await waitFor(() => expect(rowsIn()).toHaveLength(1));
  });
});

describe('All sessions at /spaces?view=sessions', () => {
  const nine = () =>
    Array.from({ length: 9 }, (_, i) => ({
      id: `c${i}`,
      title: `Chat ${i}`,
      updatedAt: NOW - i * 1000,
    }));
  const allRows = () =>
    within(screen.getByRole('navigation', { name: 'SPACES.ALL_SESSIONS_TITLE' })).getAllByRole(
      'button'
    );

  it('lists every session with no cap, and no tiles', async () => {
    stored = [
      row('library', place()),
      row('console', place({ path: '/search', search: '', title: 'Console · Search' })),
    ];
    chat.sessions = nine();
    renderAt('/spaces?view=sessions', ALL);
    await waitFor(() => expect(allRows()).toHaveLength(11));
    expect(screen.getByTestId('all-sessions')).toBeInTheDocument();
    expect(screen.queryByTestId('launcher-panel')).toBeNull();
    expect(screen.queryByText('Library tagline')).toBeNull();
  });

  it('a row there lands on the same address too', async () => {
    stored = [row('library', place())];
    const router = renderAt('/spaces?view=sessions', ALL);
    await waitFor(() => expect(allRows()).toHaveLength(1));
    await act(async () => allRows()[0].click());
    expect(router.state.location.pathname).toBe('/s/library/search');
    expect(router.state.location.searchStr).toBe('?q=harbor');
  });

  it('says so when the saved places cannot be read, and still lists the chats', async () => {
    listFails = true;
    chat.sessions = nine();
    renderAt('/spaces?view=sessions', ALL);
    expect(await screen.findByRole('alert')).toHaveTextContent('SPACES.SESSIONS_FAILED');
    expect(allRows()).toHaveLength(9);
  });

  it('says there is nothing yet, and not an error, when there are no sessions', async () => {
    renderAt('/spaces?view=sessions', ALL);
    expect(await screen.findByText('SPACES.SESSIONS_EMPTY')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('has a way back to the launcher', async () => {
    const router = renderAt('/spaces?view=sessions', ALL);
    await act(async () =>
      (await screen.findByRole('link', { name: 'SPACES.BACK_TO_SPACES' })).click()
    );
    expect(router.state.location.search).toEqual({});
    expect(await screen.findByTestId('launcher-panel')).toBeInTheDocument();
  });

  it('shows the launcher for any other value of view', async () => {
    renderAt('/spaces?view=other', ALL);
    expect(await screen.findByTestId('launcher-panel')).toBeInTheDocument();
  });
});
