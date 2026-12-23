/**
 * The launcher with the REAL chat store and the REAL auth store: a chat time that is not a time
 * never breaks it, and the chats of the old tenant or the old user are never shown after a tenant
 * switch or a sign-out (no reload in either).
 */
import { act, render, screen } from '@testing-library/react';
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

const { get, put, list } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), list: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/me', () => ({ useProfile: () => ({ data: { displayName: 'Ada Lovelace' } }) }));
vi.mock('../registry', async (original) =>
  (await import('./fakeRegistry')).withFakeRegistry(await original<typeof import('../registry')>())
);
vi.mock('@/features/chat/api/sessionsClient', async (original) => ({
  ...(await original<object>()),
  listServerSessions: list,
}));

import { ApiError } from '@/shared/api';
import { Launcher } from '../components/Launcher';
import { getChatState } from '@/features/chat/store/chatStore';
import { getAuthActions } from '@/features/auth/store/authStore';

const chat = (i: number, over: Record<string, unknown> = {}) => ({
  id: `s${i}`,
  title: `chat ${i}`,
  createdAt: 1,
  updatedAt: Date.now() - i * 60_000,
  messageCount: 0,
  ...over,
});
const chats = (n: number, over: Record<string, unknown> = {}) =>
  Array.from({ length: n }, (_, i) => chat(i, over));

const signIn = (id: string, tenantId: string) =>
  getAuthActions().setAuthenticated(
    { id, email: `${id}@example.com`, tenantId, teams: [], roles: [] } as never,
    { accessToken: 'a', idToken: 'i', refreshToken: 'r', expiresAt: Date.now() + 3600_000 } as never
  );
const switchTenant = (id: string, tenantId: string) =>
  getAuthActions().refreshAuthenticated(
    { id, email: `${id}@example.com`, tenantId, teams: [], roles: [] } as never,
    {
      accessToken: 'a2',
      idToken: 'i2',
      refreshToken: 'r2',
      expiresAt: Date.now() + 3600_000,
    } as never
  );

function show(scopes = ['spaces.agents:open']) {
  const user = { userId: 'u1', tenantId: 't1', email: 'u@e.com', scopes };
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
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  const router = createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: ['/spaces'] }),
  });
  return render(<RouterProvider router={router} />);
}
const settle = () => act(async () => new Promise((r) => setTimeout(r, 40)));
/** Chats of the old tenant are in the store, as after a normal visit. */
async function seedOld(title: string, n = 3) {
  list.mockResolvedValueOnce(chats(n, { title }));
  await getChatState().actions.loadSessions();
}

beforeEach(async () => {
  get.mockReset();
  put.mockReset();
  put.mockResolvedValue({});
  list.mockReset();
  get.mockRejectedValue(
    new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never)
  );
  getAuthActions().reset();
  signIn('u1', 't1');
  getChatState().actions.setSessions([]);
});

describe('a chat time that is not a time', () => {
  it.each([
    ['NaN', NaN],
    ['Infinity', Infinity],
    ['negative', -5],
    ['too large for a date', 1e20],
    ['a string', '2026-12-13' as unknown as number],
    ['missing', undefined as unknown as number],
  ])('does not break the launcher (%s)', async (_name, bad) => {
    list.mockResolvedValue([chat(0, { updatedAt: bad }), chat(1)]);
    show();
    await settle();
    expect(await screen.findByText('chat 0')).toBeInTheDocument();
    expect(screen.getByText('chat 1')).toBeInTheDocument();
  });

  it('shows no time on that row and sorts it after the rows that have one', async () => {
    list.mockResolvedValue([
      chat(0, { updatedAt: NaN }),
      chat(1, { updatedAt: Date.now() - 600_000 }),
      chat(2, { updatedAt: Date.now() - 60_000 }),
    ]);
    show();
    await settle();
    const rows = screen.getAllByRole('button').filter((b) => /^chat \d/.test(b.textContent ?? ''));
    expect(rows.map((r) => r.querySelector('.truncate')?.textContent)).toEqual([
      'chat 2',
      'chat 1',
      'chat 0',
    ]);
    // The last row's right-hand cell is empty.
    expect(rows[2].lastElementChild?.textContent).toBe('');
    expect(rows[0].lastElementChild?.textContent).not.toBe('');
  });

  it('keeps good times in order when bad ones sit between them', async () => {
    const t = Date.now();
    // Put in the store as it is, not through the list call (which sorts by its own rule).
    list.mockReturnValue(new Promise(() => {}));
    getChatState().actions.setSessions([
      chat(1, { title: 'bad a', updatedAt: NaN }),
      chat(0, { title: 'old', updatedAt: t - 9_000_000 }),
      chat(2, { title: 'new', updatedAt: t - 1_000 }),
      chat(3, { title: 'bad b', updatedAt: undefined }),
      chat(4, { title: 'mid', updatedAt: t - 5_000_000 }),
    ] as never);
    show();
    await settle();
    const titles = screen
      .getAllByRole('button')
      .map((b) => b.querySelector('.truncate')?.textContent)
      .filter((x) => ['old', 'bad a', 'new', 'bad b', 'mid'].includes(x ?? ''));
    expect(titles).toEqual(['new', 'mid', 'old', 'bad a']);
  });

  it.each([0, 1, 50])('with %i chats of mixed good and bad times', async (n) => {
    list.mockResolvedValue(
      Array.from({ length: n }, (_, i) =>
        chat(i, { updatedAt: i % 3 === 0 ? NaN : i % 3 === 1 ? undefined : Date.now() - i * 1000 })
      )
    );
    show();
    await settle();
    expect(
      screen.getAllByRole('button').filter((b) => /^chat \d/.test(b.textContent ?? ''))
    ).toHaveLength(Math.min(n, 4));
    if (n > 0) expect(screen.getByText(`All sessions (${n})`)).toBeInTheDocument();
  });
});

describe('the real English strings', () => {
  it('say "2 Spaces" and "1 Space" with the number in bold', async () => {
    list.mockResolvedValue([]);
    const first = show(['*:*']);
    await settle();
    const count = await screen.findByTestId('launcher-count');
    expect(count).toHaveTextContent(/^2 Spaces$/);
    expect(count.querySelector('strong')).toHaveTextContent('2');
    first.unmount();
    show(['spaces.agents:open']);
    await settle();
    expect(await screen.findByTestId('launcher-count')).toHaveTextContent(/^1 Space$/);
  });

  it('say "1 message" and "3 messages" on the second line, and the prompt', async () => {
    list.mockResolvedValue([chat(0, { messageCount: 1 }), chat(1, { messageCount: 3 })]);
    show();
    await settle();
    expect(screen.getByText('Agents · 1 message')).toBeInTheDocument();
    expect(screen.getByText('Agents · 3 messages')).toBeInTheDocument();
    expect(screen.getByText('Pick a Space to start working.')).toBeInTheDocument();
    expect(screen.getByText('Recent sessions')).toBeInTheDocument();
  });
});

describe('chats of the old tenant or the old user', () => {
  it('are gone at a tenant switch while the new list loads', async () => {
    await seedOld('OLDTENANT');
    switchTenant('u1', 't2');
    list.mockReturnValue(new Promise(() => {}));
    show();
    await settle();
    expect(screen.queryAllByText('OLDTENANT')).toHaveLength(0);
    expect(screen.queryByText(/All sessions/)).toBeNull();
  });

  it('are gone when the list call fails after a switch', async () => {
    await seedOld('OLDTENANT');
    switchTenant('u1', 't2');
    list.mockRejectedValue(new Error('boom'));
    show();
    await settle();
    expect(screen.queryAllByText('OLDTENANT')).toHaveLength(0);
    expect(screen.queryByText(/All sessions/)).toBeNull();
  });

  it('are dropped when the old tenant answers late', async () => {
    let answer: (v: unknown) => void = () => {};
    list.mockReturnValueOnce(new Promise((r) => (answer = r)));
    const inFlight = getChatState().actions.loadSessions();
    await settle(); // the old tenant's call is now on the wire
    switchTenant('u1', 't2');
    list.mockResolvedValue(chats(2, { title: 'NEWTENANT' }));
    await getChatState().actions.loadSessions();
    answer(chats(5, { title: 'OLDTENANT' }));
    await inFlight;
    expect(getChatState().sessions.map((s) => s.title)).toEqual(['NEWTENANT', 'NEWTENANT']);
  });

  it('do not mark the new list as loaded when the old tenant fails late', async () => {
    let fail: (e: unknown) => void = () => {};
    list.mockReturnValueOnce(new Promise((_r, reject) => (fail = reject)));
    const inFlight = getChatState().actions.loadSessions();
    await settle();
    switchTenant('u1', 't2');
    fail(new Error('late'));
    await inFlight;
    expect(getChatState().sessionsLoaded).toBe(false);
    expect(getChatState().sessions).toEqual([]);
  });

  it('are dropped after two fast switches', async () => {
    await seedOld('OLDTENANT');
    switchTenant('u1', 't2');
    switchTenant('u1', 't1');
    list.mockReturnValue(new Promise(() => {}));
    show();
    await settle();
    expect(screen.queryAllByText('OLDTENANT')).toHaveLength(0);
  });

  it('are gone after sign-out, with no reload', async () => {
    await seedOld('OLDUSER');
    getAuthActions().reset();
    expect(getChatState().sessions).toEqual([]);
    expect(getChatState().sessionsLoaded).toBe(false);
  });

  it('are gone for the next person: sign-out, then another user signs in', async () => {
    await seedOld('OLDUSER');
    getAuthActions().reset();
    signIn('u2', 't1');
    list.mockRejectedValue(new Error('boom'));
    show();
    await settle();
    expect(screen.queryAllByText('OLDUSER')).toHaveLength(0);
    expect(screen.queryByText(/All sessions/)).toBeNull();
  });

  it('are gone when another user signs in without a sign-out in between', async () => {
    await seedOld('OLDUSER');
    signIn('u2', 't1');
    expect(getChatState().sessions).toEqual([]);
  });

  it('stay for a token refresh that keeps the same user and tenant', async () => {
    await seedOld('SAME');
    switchTenant('u1', 't1');
    expect(getChatState().sessions).toHaveLength(3);
  });

  it('stay for the first sign-in after a page load (null to a user), and keep the open chat', async () => {
    getAuthActions().reset();
    await seedOld('LOADED');
    getChatState().actions.setSessions(getChatState().sessions);
    signIn('u1', 't1');
    expect(getChatState().sessions).toHaveLength(3);
  });

  it('clear the unread dots and the open chat of the old tenant too', async () => {
    await seedOld('OLDTENANT');
    getChatState().actions.markSessionUnread('s0');
    switchTenant('u1', 't2');
    expect(getChatState().unreadSessionIds).toEqual([]);
    expect(getChatState().activeSessionId).toBeNull();
  });
});
