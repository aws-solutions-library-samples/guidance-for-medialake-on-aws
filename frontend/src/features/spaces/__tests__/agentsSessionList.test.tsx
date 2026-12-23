/**
 * The Agents session list: date groups, title search, pins (one Space preference item, pruned
 * when a session is deleted), rename, and the keyboard (one Tab stop, arrows, Enter, F2, Delete).
 * The chat view, the API and the chat store are mocked; the list, the preference hooks and the
 * dialogs are real.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

type Session = { id: string; title: string; updatedAt?: number };

const h = vi.hoisted(() => ({
  sessions: [] as { id: string; title: string; updatedAt?: number }[],
  activeId: null as string | null,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
    renameSession: vi.fn(),
    clearActiveSession: vi.fn(),
  },
  store: new Map<string, unknown>(),
  puts: [] as [string, unknown][],
  deletes: [] as string[],
  failPinsRead: false,
  failPinsWrite: false,
  unread: [] as string[],
  runs: [] as { sessionId: string; status: string }[],
  navigate: vi.fn(),
  get: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  post: vi.fn(),
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', () => ({
  useChatSessions: () => h.sessions,
  useActiveSessionId: () => h.activeId,
  useUnreadSessionIds: () => h.unread,
  useChatActions: () => h.actions,
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation" />,
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: h.get, post: h.post, put: h.put, delete: h.del } };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { error: vi.fn(), success: vi.fn() } };
});

import { ApiError } from '@/shared/api';
import { __resetShortcutsForTest } from '@/hooks/useGlobalShortcuts';
import AgentsSpace from '@/spaces/agents/src/index';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');
const PREF = /^me\/spaces\/agents\/prefs\/(.+)$/;
const apiError = (status: number) =>
  new ApiError({ status, error: { code: 'X', message: 'x' } } as never);

const day = (offset: number, hour = 12) => {
  const d = new Date();
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + offset, hour).getTime();
};
const SESSIONS: Session[] = [
  { id: 'today', title: 'Interviews from today', updatedAt: Date.now() - 5 * 60 * 1000 },
  { id: 'yest', title: 'Election night', updatedAt: day(-1) },
  { id: 'week', title: 'Harbour footage', updatedAt: day(-4) },
  { id: 'old1', title: 'TAMS connector notes', updatedAt: day(-30) },
  { id: 'old2', title: 'Election archive', updatedAt: day(-90) },
];

function renderAgents() {
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: h.activeId ?? '',
    navigate: h.navigate,
    missingScopes: [],
  };
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  h.sessions = SESSIONS.map((s) => ({ ...s }));
  h.activeId = null;
  h.unread = [];
  h.runs = [];
  h.store = new Map();
  h.puts = [];
  h.deletes = [];
  h.failPinsRead = false;
  h.failPinsWrite = false;
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.navigate.mockClear();
  for (const fn of [h.get, h.post, h.put, h.del]) fn.mockReset();
  h.get.mockImplementation(async (path: string) => {
    if (path.startsWith('agents/runs'))
      return { data: { items: h.runs, pagination: { hasMore: false } } };
    const m = PREF.exec(path);
    if (m) {
      const key = decodeURIComponent(m[1]);
      if (key === 'pins' && h.failPinsRead) throw apiError(500);
      if (!h.store.has(key)) throw apiError(404);
      return { data: { key, value: structuredClone(h.store.get(key)) } };
    }
    throw new Error(`unexpected GET ${path}`);
  });
  h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
    const key = decodeURIComponent(PREF.exec(path)![1]);
    if (key === 'pins' && h.failPinsWrite) throw apiError(409);
    h.puts.push([key, structuredClone(body.value)]);
    h.store.set(key, structuredClone(body.value));
    return { data: {} };
  });
  h.del.mockImplementation(async (path: string) => {
    const key = decodeURIComponent(PREF.exec(path)![1]);
    h.deletes.push(key);
    if (!h.store.delete(key)) throw apiError(404);
  });
});

afterEach(() => {
  __resetShortcutsForTest();
});

const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
const rowNames = () =>
  within(nav())
    .queryAllByRole('button')
    .filter((b) => b.hasAttribute('data-session-row'))
    .map((b) => b.querySelector('span span')?.textContent);
const row = (title: string) => within(nav()).getByRole('button', { name: new RegExp(`^${title}`) });
const headings = () =>
  within(nav())
    .queryAllByRole('heading', { level: 3 })
    .map((n) => n.textContent);
const openMenu = async (title: string) =>
  userEvent.click(within(nav()).getByRole('button', { name: `Actions for ${title}` }));
/** Pins are written once the item was read; wait for the list to be ready for them. */
const pinsReady = () =>
  waitFor(() =>
    expect(h.get).toHaveBeenCalledWith(expect.stringContaining('prefs/pins'), expect.anything())
  );

describe('groups by day', () => {
  it('lists Today, Yesterday, Previous 7 days, and folds the older ones behind a button', () => {
    renderAgents();
    expect(headings()).toEqual([
      EN.SESSIONS.GROUP_TODAY,
      EN.SESSIONS.GROUP_YESTERDAY,
      EN.SESSIONS.GROUP_WEEK,
    ]);
    expect(rowNames()).toEqual(['Interviews from today', 'Election night', 'Harbour footage']);
    const fold = within(nav()).getByRole('button', { name: 'Show 2 older sessions' });
    expect(fold).toHaveAttribute('aria-expanded', 'false');
  });

  it('never folds the open session away', () => {
    h.activeId = 'old1';
    renderAgents();
    expect(rowNames()).toContain('TAMS connector notes');
    expect(within(nav()).queryByRole('button', { name: /older sessions/ })).toBeNull();
  });

  it('opens and closes the fold', async () => {
    renderAgents();
    await userEvent.click(within(nav()).getByRole('button', { name: 'Show 2 older sessions' }));
    expect(headings()).toContain(EN.SESSIONS.GROUP_OLDER);
    expect(rowNames()).toEqual([
      'Interviews from today',
      'Election night',
      'Harbour footage',
      'TAMS connector notes',
      'Election archive',
    ]);
    await userEvent.click(within(nav()).getByRole('button', { name: EN.SESSIONS.HIDE_OLDER }));
    expect(rowNames()).toHaveLength(3);
  });

  it('shows a list of nothing but older sessions unfolded', () => {
    h.sessions = SESSIONS.slice(3).map((s) => ({ ...s }));
    renderAgents();
    expect(rowNames()).toEqual(['TAMS connector notes', 'Election archive']);
    expect(within(nav()).queryByRole('button', { name: /older sessions/ })).toBeNull();
  });

  it('shows each row\u2019s status dot, word and time, and the unread dot', () => {
    h.unread = ['today'];
    h.runs = [{ sessionId: 'yest', status: 'running' }];
    h.activeId = 'today';
    renderAgents();
    const today = row('Interviews from today');
    expect(today).toHaveAttribute('aria-current', 'page');
    expect(within(today).getByRole('img', { name: EN.STATUS.UNREAD })).toBeInTheDocument();
    expect(today.querySelector('[data-status="idle"]')).not.toBeNull();
    expect(today).toHaveTextContent(`${EN.STATUS.IDLE} \u00b7 `);
  });
});

describe('search', () => {
  it('filters by title in the browser, in every group, and does not fold when searching', async () => {
    renderAgents();
    await userEvent.type(within(nav()).getByRole('searchbox'), 'ELECTION');
    expect(rowNames()).toEqual(['Election night', 'Election archive']);
    expect(headings()).toEqual([EN.SESSIONS.GROUP_YESTERDAY, EN.SESSIONS.GROUP_OLDER]);
    expect(within(nav()).queryByRole('button', { name: /older sessions/ })).toBeNull();
    // No request carries the query.
    expect(h.get.mock.calls.every(([p]) => !String(p).includes('ELECTION'))).toBe(true);
  });

  it('says so when nothing matches, and Esc clears the box', async () => {
    renderAgents();
    const box = within(nav()).getByRole('searchbox');
    await userEvent.type(box, 'zzz');
    expect(within(nav()).getByText(EN.SESSIONS.NO_MATCH)).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    expect(box).toHaveValue('');
    expect(rowNames()).toHaveLength(3);
  });
});

describe('pins', () => {
  it('pins from the row menu into ONE item, lists the session first under Pinned, and unpins', async () => {
    renderAgents();
    await pinsReady();
    await openMenu('Harbour footage');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.PIN }));
    await waitFor(() => expect(h.puts).toEqual([['pins', ['week']]]));
    await waitFor(() => expect(headings()[0]).toBe(EN.SESSIONS.GROUP_PINNED));
    expect(rowNames()[0]).toBe('Harbour footage');

    await openMenu('Harbour footage');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.UNPIN }));
    await waitFor(() => expect(h.puts[1]).toEqual(['pins', []]));
    await waitFor(() => expect(headings()).not.toContain(EN.SESSIONS.GROUP_PINNED));
  });

  it('pins an older session without opening the fold: it joins Pinned', async () => {
    h.store.set('pins', ['old1']);
    renderAgents();
    await waitFor(() => expect(headings()[0]).toBe(EN.SESSIONS.GROUP_PINNED));
    expect(rowNames()[0]).toBe('TAMS connector notes');
  });

  it('offers no pinning, and writes nothing, when the pin item could not be read', async () => {
    h.failPinsRead = true;
    renderAgents();
    await waitFor(() => expect(h.get).toHaveBeenCalled());
    await openMenu('Harbour footage');
    const item = await screen.findByRole('menuitem', { name: EN.SESSIONS.PIN });
    await waitFor(() => expect(item).toHaveAttribute('aria-disabled', 'true'));
    await userEvent.click(item);
    expect(h.puts).toEqual([]);
  });

  it('keeps the pins as they were when the server refuses the write', async () => {
    h.store.set('pins', ['yest']);
    h.failPinsWrite = true;
    renderAgents();
    await waitFor(() => expect(headings()[0]).toBe(EN.SESSIONS.GROUP_PINNED));
    await openMenu('Harbour footage');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.PIN }));
    await act(async () => {});
    expect(h.store.get('pins')).toEqual(['yest']);
    expect(rowNames()[0]).toBe('Election night');
    expect(rowNames()).not.toContain(undefined);
  });

  it('does not count pins of sessions that no longer exist toward the cap, and drops them', async () => {
    h.store.set(
      'pins',
      Array.from({ length: 50 }, (_, i) => `gone${i}`)
    );
    renderAgents();
    await pinsReady();
    await openMenu('Harbour footage');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.PIN }));
    await waitFor(() => expect(h.puts).toEqual([['pins', ['week']]]));
  });

  it('removes a deleted session from the pin item, and its tab item, and asks first', async () => {
    h.store.set('pins', ['yest', 'week']);
    h.store.set('tabs:yest', { closed: [], order: [], active: null, extra: [], refined: {} });
    renderAgents();
    await waitFor(() => expect(headings()[0]).toBe(EN.SESSIONS.GROUP_PINNED));
    await openMenu('Election night');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.actions.deleteSession).not.toHaveBeenCalled();
    expect(h.puts).toEqual([]);
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.actions.deleteSession).toHaveBeenCalledWith('yest');
    await waitFor(() => expect(h.puts).toEqual([['pins', ['week']]]));
    await waitFor(() => expect(h.deletes).toContain('tabs:yest'));
  });

  it('writes no pin item when the deleted session was not pinned', async () => {
    h.store.set('pins', ['week']);
    renderAgents();
    await waitFor(() => expect(headings()[0]).toBe(EN.SESSIONS.GROUP_PINNED));
    await openMenu('Election night');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    await waitFor(() => expect(h.actions.deleteSession).toHaveBeenCalledWith('yest'));
    await act(async () => {});
    expect(h.puts).toEqual([]);
  });

  it('removes the id of a deleted session from this browser\u2019s closed-panel list', async () => {
    localStorage.setItem(
      'agents-layout:[null,null]',
      JSON.stringify({ closedResults: ['yest', 'week'] })
    );
    renderAgents();
    await openMenu('Election night');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(JSON.parse(localStorage.getItem('agents-layout:[null,null]')!).closedResults).toEqual([
      'week',
    ]);
  });
});

describe('rename', () => {
  it('renames from the menu: trims, calls the store once, and saves nothing for an unchanged or empty name', async () => {
    renderAgents();
    await openMenu('Election night');
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.RENAME }));
    const field = await screen.findByRole('textbox', { name: EN.SESSIONS.RENAME_LABEL });
    expect(field).toHaveValue('Election night');
    await userEvent.clear(field);
    expect(screen.getByRole('button', { name: EN.SESSIONS.RENAME_ACTION })).toBeDisabled();
    await userEvent.type(field, '  Council vote  ');
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.RENAME_ACTION }));
    expect(h.actions.renameSession).toHaveBeenCalledTimes(1);
    expect(h.actions.renameSession).toHaveBeenCalledWith('yest', 'Council vote');
    await waitFor(() =>
      expect(screen.queryByRole('textbox', { name: EN.SESSIONS.RENAME_LABEL })).toBeNull()
    );

    h.actions.renameSession.mockClear();
    row('Election night').focus();
    await userEvent.keyboard('{F2}');
    await screen.findByRole('textbox', { name: EN.SESSIONS.RENAME_LABEL });
    await userEvent.keyboard('{Enter}');
    expect(h.actions.renameSession).not.toHaveBeenCalled();
  });

  it('renames the open session from its title bar menu', async () => {
    h.activeId = 'yest';
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.MORE }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.RENAME }));
    const field = await screen.findByRole('textbox', { name: EN.SESSIONS.RENAME_LABEL });
    await userEvent.type(field, ' 2');
    await userEvent.keyboard('{Enter}');
    expect(h.actions.renameSession).toHaveBeenCalledWith('yest', 'Election night 2');
  });
});

describe('keyboard', () => {
  it('is one Tab stop: the open row, the others and the menu buttons are out of the Tab order', () => {
    h.activeId = 'week';
    renderAgents();
    const rows = within(nav())
      .getAllByRole('button')
      .filter((b) => b.hasAttribute('data-session-row'));
    expect(
      rows.filter((r) => r.tabIndex === 0).map((r) => r.getAttribute('data-session-row'))
    ).toEqual(['week']);
    const menus = within(nav()).getAllByRole('button', { name: /^Actions for/ });
    expect(menus.every((m) => m.tabIndex === -1)).toBe(true);
  });

  it('starts at the first row when no session is open, and Tab from the search box lands on it', async () => {
    renderAgents();
    await userEvent.click(within(nav()).getByRole('searchbox'));
    await userEvent.tab();
    expect(row('Interviews from today')).toHaveFocus();
    await userEvent.tab();
    expect(row('Interviews from today')).not.toHaveFocus();
    expect(within(nav()).getByRole('button', { name: /^Show 2 older/ })).toHaveFocus();
  });

  it('moves with Up, Down, Home and End, and opens with Enter', async () => {
    renderAgents();
    row('Interviews from today').focus();
    await userEvent.keyboard('{ArrowDown}');
    expect(row('Election night')).toHaveFocus();
    await userEvent.keyboard('{ArrowDown}{ArrowDown}');
    expect(row('Harbour footage')).toHaveFocus();
    await userEvent.keyboard('{ArrowUp}');
    expect(row('Election night')).toHaveFocus();
    await userEvent.keyboard('{End}');
    expect(row('Harbour footage')).toHaveFocus();
    await userEvent.keyboard('{Home}');
    // The "New folder" row is the first item of the list now, above the day groups.
    expect(document.querySelector('[data-nav="new"]')).toHaveFocus();
    await userEvent.keyboard('{ArrowDown}');
    expect(row('Interviews from today')).toHaveFocus();
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(h.navigate).toHaveBeenCalledWith('yest');
  });

  it('Delete asks to delete the focused row; Right goes to its menu button and Left comes back', async () => {
    renderAgents();
    row('Election night').focus();
    await userEvent.keyboard('{ArrowRight}');
    const menu = within(nav()).getByRole('button', { name: 'Actions for Election night' });
    expect(menu).toHaveFocus();
    await userEvent.keyboard('{ArrowLeft}');
    expect(row('Election night')).toHaveFocus();
    await userEvent.keyboard('{Delete}');
    expect(await screen.findByText(EN.SESSIONS.DELETE_CONFIRM)).toBeInTheDocument();
    expect(h.actions.deleteSession).not.toHaveBeenCalled();
  });

  it('the menu opens from the keyboard on its button', async () => {
    renderAgents();
    row('Election night').focus();
    await userEvent.keyboard('{ArrowRight}{Enter}');
    expect(await screen.findByRole('menuitem', { name: EN.SESSIONS.RENAME })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: EN.SESSIONS.PIN })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION })).toBeInTheDocument();
  });
});

describe('the rail', () => {
  it('lists every session as a tile, older ones too, with the status as a badge and the title as its name', async () => {
    localStorage.setItem('agents-layout:[null,null]', JSON.stringify({ rail: true }));
    h.runs = [{ sessionId: 'yest', status: 'running' }];
    renderAgents();
    const tiles = within(nav())
      .getAllByRole('button')
      .filter((b) => b.hasAttribute('data-session-row'));
    expect(tiles.map((t) => t.getAttribute('aria-label'))).toEqual([
      'Interviews from today',
      'Election night',
      'Harbour footage',
      'TAMS connector notes',
      'Election archive',
    ]);
    await waitFor(() =>
      expect(within(tiles[1]).getByRole('img', { name: EN.STATUS.RUNNING })).toBeInTheDocument()
    );
    // One Tab stop here too.
    expect(tiles.filter((t) => t.tabIndex === 0)).toHaveLength(1);
  });
});
