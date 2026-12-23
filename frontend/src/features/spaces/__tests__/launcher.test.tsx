/**
 * The launcher at `/spaces`: only the Spaces the user can open, the count, the greeting by first
 * name, recent Agents chats for a user who can open Agents, and where each tile goes.
 * The real registry (Agents, Console), the real entry check and the real preference hooks run.
 */
import { act, render, screen, within } from '@testing-library/react';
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
const lang = vi.hoisted(() => ({ value: 'en' }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Shows the key and every value it was given, so a test can read what was filled in.
    t: (k: string, o?: Record<string, unknown>) => (o ? `${k}:${Object.values(o).join('|')}` : k),
    currentLanguage: lang.value,
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
const profile = vi.hoisted(() => ({ data: { displayName: 'Ada Lovelace' } as unknown }));
vi.mock('@/features/me', () => ({ useProfile: () => profile }));
const chat = vi.hoisted(() => ({
  sessions: [] as {
    id: string;
    title: string;
    updatedAt: number;
    messageCount?: number;
    preview?: string;
  }[],
  loadSessions: vi.fn(),
}));
vi.mock('@/features/chat', () => ({
  useChatSessions: () => chat.sessions,
  useChatActions: () => ({ loadSessions: chat.loadSessions }),
}));

vi.mock('../registry', async (original) =>
  (await import('./fakeRegistry')).withFakeRegistry(await original<typeof import('../registry')>())
);

import { ApiError } from '@/shared/api';
import { Launcher } from '../components/Launcher';
import { firstName, greetingKey } from '../greeting';
import { getChatState } from '@/features/chat/store/chatStore';

const LAST = 'me/spaces/shell/prefs/last-space';

function renderLauncher(scopes: string[]) {
  const user: MediaLakeUser = { userId: 'u1', tenantId: 't1', email: 'u@example.com', scopes };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <UserContext.Provider value={user}>
          <Launcher />
        </UserContext.Provider>
      </QueryClientProvider>
    ),
  });
  const anywhere = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([anywhere]),
    history: createMemoryHistory({ initialEntries: ['/spaces'] }),
  });
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  get.mockRejectedValue(
    new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never)
  );
  chat.sessions = [];
  chat.loadSessions.mockReset();
  profile.data = { displayName: 'Ada Lovelace' };
  lang.value = 'en';
});

describe('what the launcher lists', () => {
  it('shows a tile for every Space the user can open, and the count', async () => {
    renderLauncher(['*:*']);
    expect(await screen.findByText('Agents')).toBeInTheDocument();
    expect(await screen.findByText('Console')).toBeInTheDocument();
    expect(screen.getByTestId('launcher-count')).toHaveTextContent('SPACES.SPACE_COUNT:2');
  });

  it('shows only the Spaces the user can open', async () => {
    renderLauncher(['spaces.console:open']);
    expect(await screen.findByText('Console')).toBeInTheDocument();
    expect(screen.queryByText('Agents')).toBeNull();
    expect(screen.getByTestId('launcher-count')).toHaveTextContent('SPACES.SPACE_COUNT:1');
    expect(screen.queryByText('SPACES.EMPTY_TITLE')).toBeNull();
  });

  it("does not list a Space on another Space's entry permission", async () => {
    renderLauncher(['spaces.library:open', 'spaces.agents-two:open', 'platform.*:*']);
    await act(async () => new Promise((resolve) => setTimeout(resolve, 100)));
    expect(screen.queryByText('Agents')).toBeNull();
    expect(screen.queryByText('Console')).toBeNull();
    expect(screen.queryByTestId('launcher-count')).toBeNull();
    // Same screen as `/` shows: "no Spaces assigned", not an empty launcher.
    expect(screen.getByText('SPACES.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.getByText('SPACES.EMPTY_BODY')).toBeInTheDocument();
  });

  it('a user with no scopes at all sees the no-Spaces screen, not a launcher', async () => {
    renderLauncher([]);
    expect(await screen.findByText('SPACES.EMPTY_TITLE')).toBeInTheDocument();
    expect(screen.queryByTestId('launcher')).toBeNull();
  });

  it('draws each tile in its tile colour with its short line', async () => {
    renderLauncher(['*:*']);
    const agents = (await screen.findByText('Agents')).closest('button')!;
    expect(agents).toHaveAttribute('data-accent', 'violet');
    expect(within(agents).getByText('Ask, find and act in chat')).toBeInTheDocument();
    expect((await screen.findByText('Console')).closest('button')).toHaveAttribute(
      'data-accent',
      'slate'
    );
  });
});

describe('the greeting', () => {
  it('names the user by first name', async () => {
    renderLauncher(['*:*']);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent(/, Ada$/);
  });

  it('greets without a name when the profile has none', async () => {
    profile.data = undefined;
    renderLauncher(['*:*']);
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading.textContent).toMatch(/^SPACES\.GREETING_(MORNING|AFTERNOON|EVENING)$/);
  });

  it.each([
    [0, 'GREETING_MORNING'],
    [11, 'GREETING_MORNING'],
    [12, 'GREETING_AFTERNOON'],
    [17, 'GREETING_AFTERNOON'],
    [18, 'GREETING_EVENING'],
    [23, 'GREETING_EVENING'],
  ])('at hour %i the key is %s', (hour, key) => {
    expect(greetingKey(hour)).toBe(key);
  });

  it.each([
    ['Ada Lovelace', 'Ada'],
    ['  Ada  ', 'Ada'],
    ['Ada', 'Ada'],
    ['', ''],
    [undefined, ''],
  ])('first name of %j is %j', (full, first) => {
    expect(firstName(full)).toBe(first);
  });
});

describe('recent Agents chats', () => {
  const sessions = [
    { id: 'old', title: 'Old chat', updatedAt: 1 },
    { id: 'new', title: 'New chat', updatedAt: 3 },
    { id: 'mid', title: '', updatedAt: 2 },
  ];

  it('lists them, newest first, for a user who can open Agents', async () => {
    chat.sessions = sessions;
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    const rows = within(screen.getByRole('navigation')).getAllByRole('button');
    expect(rows.map((r) => r.querySelector('.truncate')?.textContent)).toEqual([
      'New chat',
      'SPACES.SESSION_UNTITLED',
      'Old chat',
    ]);
    expect(chat.loadSessions).toHaveBeenCalled();
  });

  it('shows none, and does not load them, for a user who cannot open Agents', async () => {
    chat.sessions = sessions;
    renderLauncher(['spaces.console:open']);
    await screen.findByText('Console');
    expect(screen.queryByText('Old chat')).toBeNull();
    expect(screen.queryByText('SPACES.RECENT_SESSIONS')).toBeNull();
    expect(chat.loadSessions).not.toHaveBeenCalled();
  });

  it('caps the list at four', async () => {
    chat.sessions = Array.from({ length: 9 }, (_, i) => ({
      id: `s${i}`,
      title: `Chat ${i}`,
      updatedAt: i,
    }));
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    expect(within(screen.getByRole('navigation')).getAllByRole('button')).toHaveLength(4);
  });

  it('opens the chat in Agents', async () => {
    chat.sessions = sessions;
    const router = renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    await act(async () => screen.getByText('New chat').click());
    expect(router.state.location.pathname).toBe('/s/agents/new');
  });
});

describe('the look: one panel, a centred greeting, tiles, four rows', () => {
  it('says the prompt and the bold number of Spaces under the greeting', async () => {
    renderLauncher(['*:*']);
    const count = await screen.findByTestId('launcher-count');
    expect(count.querySelector('strong')).toHaveTextContent('2');
    expect(count).toHaveTextContent('SPACES.SPACE_COUNT:2');
    expect(screen.getByText('SPACES.LAUNCHER_PROMPT')).toBeInTheDocument();
  });

  it('has no waiting, due or locked parts, which nothing real backs', async () => {
    renderLauncher(['*:*']);
    await screen.findByText('Agents');
    expect(screen.queryByText(/waiting|due|request access/i)).toBeNull();
  });

  it('puts the tiles in one panel, centred under the bar, with room for the floating buttons', async () => {
    renderLauncher(['*:*']);
    const panel = await screen.findByTestId('launcher-panel');
    expect(within(panel).getByRole('list')).toBeInTheDocument();
    await screen.findByText('Console');
    expect(within(panel).getAllByRole('button')).toHaveLength(2);
    const root = screen.getByTestId('launcher').className;
    // Centred when it fits, from the top and scrolling when it does not (auto margins fall to 0).
    expect(root).toContain('my-auto');
    expect(root).toContain('py-[4.5rem]');
    expect(root).toContain('lg:py-6');
    expect(root).not.toMatch(/(^|\s)(pt|mt)-/);
  });

  it('shows no sessions part at all with 0 chats', async () => {
    chat.sessions = [];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    expect(screen.queryByRole('navigation')).toBeNull();
    expect(screen.queryByText('SPACES.RECENT_SESSIONS')).toBeNull();
  });

  it('names the merged count in the link to the all-sessions view', async () => {
    chat.sessions = Array.from({ length: 9 }, (_, i) => ({
      id: `s${i}`,
      title: 'c',
      updatedAt: i + 1,
    }));
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    const link = screen.getByRole('link', { name: 'SPACES.ALL_SESSIONS:9' });
    expect(link).toHaveAttribute('href', '/spaces?view=sessions');
  });

  it('second line: the preview cut to one line, else the message count, else only the Space', async () => {
    chat.sessions = [
      { id: 'p', title: 'P', updatedAt: 4, preview: '  hello \n  world ', messageCount: 3 },
      { id: 'c', title: 'C', updatedAt: 3, messageCount: 3 },
      { id: 'z', title: 'Z', updatedAt: 2, messageCount: 0 },
    ];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    expect(
      screen.getByText('SPACES.SESSION_META_PREVIEW:Agents|hello world', {
        normalizer: (text) => text,
      })
    ).toBeInTheDocument();
    expect(screen.getByText('SPACES.SESSION_META_COUNT:Agents|3')).toBeInTheDocument();
    expect(screen.getByText('SPACES.SESSION_META_PLAIN:Agents')).toBeInTheDocument();
  });

  it('shows a short time on each row and no status chip', async () => {
    chat.sessions = [{ id: 'p', title: 'P', updatedAt: Date.now() - 2 * 3600_000 }];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    const row = within(screen.getByRole('navigation')).getByRole('button');
    expect(row).toHaveTextContent(/2/);
    expect(row.querySelectorAll('span').length).toBeLessThanOrEqual(6);
  });

  it('keeps a long title on one line (cut, not wrapped)', async () => {
    chat.sessions = [{ id: 'l', title: 'x'.repeat(300), updatedAt: 1 }];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    expect(screen.getByText('x'.repeat(300))).toHaveClass('truncate');
  });
});

describe('names and details a reader or a colour depends on', () => {
  it('names the list of tiles', async () => {
    renderLauncher(['*:*']);
    await screen.findByText('Agents');
    expect(screen.getByRole('list', { name: 'SPACES.TILES_LABEL' })).toBeInTheDocument();
  });

  it('names the list of recent chats, and hides the clock icon from readers', async () => {
    chat.sessions = [{ id: 'a', title: 'A', updatedAt: Date.now() }];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    expect(screen.getByRole('navigation', { name: 'SPACES.RECENT_SESSIONS' })).toBeInTheDocument();
    const clock = screen.getByRole('heading', { level: 2 }).querySelector('svg');
    expect(clock).toHaveAttribute('aria-hidden', 'true');
  });

  it("draws each row's icon in the Agents colour", async () => {
    chat.sessions = [{ id: 'a', title: 'A', updatedAt: Date.now() }];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    const row = within(screen.getByRole('navigation')).getByRole('button');
    expect(row.style.getPropertyValue('--tile-color')).toContain('--tile-violet');
  });

  it("writes the row's time in the user's language", async () => {
    lang.value = 'fr';
    chat.sessions = [{ id: 'a', title: 'A', updatedAt: Date.now() - 2 * 3600_000 }];
    renderLauncher(['spaces.agents:open']);
    await screen.findByText('Agents');
    const row = within(screen.getByRole('navigation')).getByRole('button');
    expect(row).toHaveTextContent(/il y a 2/);
  });
});

describe('where a tile goes', () => {
  it("Console's tile opens /, and makes Console the last-used Space", async () => {
    const router = renderLauncher(['*:*']);
    await act(async () => (await screen.findByText('Console')).click());
    expect(router.state.location.pathname).toBe('/');
    expect(put).toHaveBeenCalledWith(LAST, { value: 'console' });
  });

  it("Agents' tile opens /s/agents/, and makes Agents the last-used Space", async () => {
    const router = renderLauncher(['*:*']);
    await act(async () => (await screen.findByText('Agents')).click());
    expect(router.state.location.pathname).toMatch(/^\/s\/agents\/?$/);
    expect(put).toHaveBeenCalledWith(LAST, { value: 'agents' });
  });

  it('a tile press marks a launch of that Space, so its chat starts new', async () => {
    renderLauncher(['*:*']);
    await act(async () => (await screen.findByText('Console')).click());
    expect(getChatState().launchSpaceId).toBe('console');
  });

  it('reaching the launcher drops a mark an earlier press left', async () => {
    getChatState().actions.markLaunch('agents');
    renderLauncher(['*:*']);
    await screen.findByText('Agents');
    expect(getChatState().launchSpaceId).toBeNull();
  });

  it('a session row is a resume, not a launch', async () => {
    chat.sessions = [{ id: 'a', title: 'Resume me', updatedAt: Date.now() }];
    renderLauncher(['spaces.agents:open']);
    await act(async () => (await screen.findByText('Resume me')).click());
    expect(getChatState().launchSpaceId).toBeNull();
  });

  it('a session row pressed after a tile press drops the mark', async () => {
    chat.sessions = [{ id: 'a', title: 'Resume me', updatedAt: Date.now() }];
    getChatState().actions.markLaunch('agents');
    renderLauncher(['spaces.agents:open']);
    await act(async () => (await screen.findByText('Resume me')).click());
    expect(getChatState().launchSpaceId).toBeNull();
  });
});
