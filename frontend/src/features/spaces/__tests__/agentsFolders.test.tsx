/**
 * Agents folders through the whole Space: the row menu, the picker, the "New folder" row, rename,
 * delete, move up and down, the live line, a refused save, the limit lines, bad saved data.
 * The chat view, the API and the chat store are mocked; the list, the hooks and the dialogs are
 * real. The stored item is a map; every PUT is recorded.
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
  failFoldersWrite: false,
  toastError: vi.fn(),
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
  useUnreadSessionIds: () => [],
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
  return { ...actual, toast: { error: h.toastError, success: vi.fn() } };
});

vi.mock('@/features/spaces/components/ProfileButton', () => ({ ProfileButton: () => null }));

import { ApiError } from '@/shared/api';
import { __resetShortcutsForTest } from '@/hooks/useGlobalShortcuts';
import AgentsSpace from '@/spaces/agents/src/index';
import type { Folder } from '@/spaces/agents/src/sessionFolders';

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
const SESSIONS = [
  { id: 'today', title: 'Interviews from today', updatedAt: Date.now() - 5 * 60 * 1000 },
  { id: 'yest', title: 'Election night', updatedAt: day(-1) },
  { id: 'week', title: 'Harbour footage', updatedAt: day(-4) },
];
const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });
const seed = (folders: Folder[]) => h.store.set('folders', { folders });
const stored = () => (h.store.get('folders') as { folders: Folder[] } | undefined)?.folders;
const folderPuts = () => h.puts.filter(([key]) => key === 'folders');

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
  h.store = new Map();
  h.puts = [];
  h.failFoldersWrite = false;
  h.toastError.mockReset();
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.navigate.mockClear();
  for (const fn of [h.get, h.post, h.put, h.del]) fn.mockReset();
  h.get.mockImplementation(async (path: string) => {
    if (path.startsWith('agents/runs'))
      return { data: { items: [], pagination: { hasMore: false } } };
    const m = PREF.exec(path);
    if (m) {
      const key = decodeURIComponent(m[1]);
      if (!h.store.has(key)) throw apiError(404);
      return { data: { key, value: structuredClone(h.store.get(key)) } };
    }
    throw new Error(`unexpected GET ${path}`);
  });
  h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
    const key = decodeURIComponent(PREF.exec(path)![1]);
    if (key === 'folders' && h.failFoldersWrite) throw apiError(500);
    h.puts.push([key, structuredClone(body.value)]);
    h.store.set(key, structuredClone(body.value));
    return { data: {} };
  });
  h.del.mockImplementation(async (path: string) => {
    const key = decodeURIComponent(PREF.exec(path)![1]);
    if (!h.store.delete(key)) throw apiError(404);
  });
});

afterEach(() => {
  __resetShortcutsForTest();
});

const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
const rowEl = (id: string) => document.querySelector<HTMLElement>(`[data-session-row="${id}"]`);
const headerEl = (id: string) => document.querySelector<HTMLElement>(`[data-nav="f:${id}"]`);
const region = (name: string) => within(nav()).getByRole('region', { name });
const openRowMenu = async (title: string) =>
  userEvent.click(within(nav()).getByRole('button', { name: `Actions for ${title}` }));
const openFolderMenu = async (name: string) =>
  userEvent.click(within(nav()).getByRole('button', { name: `Actions for folder ${name}` }));
const folderListed = async (name: string) =>
  waitFor(() => expect(within(nav()).getByRole('region', { name })).toBeInTheDocument());
const foldersReady = () =>
  waitFor(() =>
    expect(h.get).toHaveBeenCalledWith(expect.stringContaining('prefs/folders'), expect.anything())
  );
const dialog = (name: string) => screen.findByRole('dialog', { name });

describe('move to folder from the row menu', () => {
  it('opens the picker, files the conversation in one write, and the row follows with focus', async () => {
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    renderAgents();
    await folderListed('Launch');
    await openRowMenu('Harbour footage');
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    const box = await dialog(EN.SESSIONS.PICKER_TITLE);
    expect(
      within(box)
        .getAllByRole('radio')
        .map((r) => r.textContent)
    ).toEqual([EN.SESSIONS.PICKER_NO_FOLDER, 'Launch', 'Cuts', EN.SESSIONS.NEW_FOLDER_DOTS]);
    await userEvent.click(within(box).getByRole('radio', { name: 'Launch' }));
    await waitFor(() => expect(folderPuts()).toHaveLength(1));
    expect(stored()).toEqual([f('f-1', 'Launch', ['week']), f('f-2', 'Cuts')]);
    expect(region('Launch').contains(rowEl('week'))).toBe(true);
    await waitFor(() => expect(document.activeElement).toBe(rowEl('week')));
    expect(document.querySelector('[data-move-note]')).toHaveTextContent(
      'Moved conversation "Harbour footage" to Launch.'
    );
  });

  it('Esc leaves the picker and returns focus to the row menu button', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await folderListed('Launch');
    await openRowMenu('Harbour footage');
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    await dialog(EN.SESSIONS.PICKER_TITLE);
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(nav()).getByRole('button', { name: 'Actions for Harbour footage' })
      )
    );
    expect(folderPuts()).toHaveLength(0);
  });

  it('"New folder..." makes the folder and files the conversation in ONE write', async () => {
    seed([f('f-1', 'Launch', ['yest'])]);
    renderAgents();
    await folderListed('Launch');
    await openRowMenu('Harbour footage');
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    const box = await dialog(EN.SESSIONS.PICKER_TITLE);
    await userEvent.click(within(box).getByRole('radio', { name: EN.SESSIONS.NEW_FOLDER_DOTS }));
    const name = await dialog(EN.SESSIONS.NEW_FOLDER);
    await userEvent.type(within(name).getByRole('textbox'), 'Ideas');
    await userEvent.click(
      within(name).getByRole('button', { name: EN.SESSIONS.FOLDER_CREATE_MOVE })
    );
    await waitFor(() => expect(folderPuts()).toHaveLength(1));
    const next = stored()!;
    expect(next.map((x) => [x.name, x.chats])).toEqual([
      ['Ideas', ['week']],
      ['Launch', ['yest']],
    ]);
  });

  it('shows "Remove from folder" only for a filed conversation, and takes it out', async () => {
    seed([f('f-1', 'Launch', ['week'])]);
    renderAgents();
    await folderListed('Launch');
    await openRowMenu('Election night');
    expect(screen.queryByRole('menuitem', { name: EN.SESSIONS.REMOVE_FROM_FOLDER })).toBeNull();
    await userEvent.keyboard('{Escape}');
    await openRowMenu('Harbour footage');
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.REMOVE_FROM_FOLDER })
    );
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch')]));
    expect(region('Launch').contains(rowEl('week'))).toBe(false);
    expect(document.querySelector('[data-move-note]')).toHaveTextContent(
      'Took conversation "Harbour footage" out of its folder.'
    );
  });

  it('offers no move when the folders could not be read, and writes nothing', async () => {
    h.store.set('folders', 'junk');
    renderAgents();
    await screen.findByText(EN.SESSIONS.FOLDERS_UNREADABLE);
    await openRowMenu('Harbour footage');
    const item = await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER });
    expect(item).toHaveAttribute('aria-disabled', 'true');
    expect(folderPuts()).toHaveLength(0);
  });

  it('puts the row back and says so when the save is refused', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await folderListed('Launch');
    h.failFoldersWrite = true;
    await openRowMenu('Harbour footage');
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    const box = await dialog(EN.SESSIONS.PICKER_TITLE);
    await userEvent.click(within(box).getByRole('radio', { name: 'Launch' }));
    await waitFor(() => expect(h.toastError).toHaveBeenCalledWith(EN.SESSIONS.FOLDERS_FAILED));
    expect(stored()).toEqual([f('f-1', 'Launch')]);
    await waitFor(() => expect(region('Launch').contains(rowEl('week'))).toBe(false));
    expect(rowEl('week')).not.toBeNull();
  });
});

describe('the "New folder" row', () => {
  it('is the only row under Pinned when there are no folders, and is one arrow-key item', async () => {
    renderAgents();
    await foldersReady();
    const row = document.querySelector<HTMLElement>('[data-nav="new"]');
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent(EN.SESSIONS.NEW_FOLDER);
    expect(document.querySelectorAll('[data-folder-header]')).toHaveLength(0);
    // One Tab stop in the whole list.
    expect(
      [...document.querySelectorAll<HTMLElement>('[data-nav]')].filter((n) => n.tabIndex === 0)
    ).toHaveLength(1);
  });

  it('makes a folder at the front with the name Enter saves, and refuses bad names with a line', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await folderListed('Launch');
    await userEvent.click(document.querySelector<HTMLElement>('[data-nav="new"]')!);
    const box = await dialog(EN.SESSIONS.NEW_FOLDER);
    const input = within(box).getByRole('textbox');
    await userEvent.type(input, '   {Enter}');
    expect(within(box).getByText(EN.SESSIONS.FOLDER_NAME_EMPTY)).toBeInTheDocument();
    await userEvent.clear(input);
    await userEvent.type(input, ' launch {Enter}');
    expect(within(box).getByText(EN.SESSIONS.FOLDER_NAME_TAKEN)).toBeInTheDocument();
    await userEvent.clear(input);
    await userEvent.type(input, 'x'.repeat(41));
    await userEvent.keyboard('{Enter}');
    expect(within(box).getByText(EN.SESSIONS.FOLDER_NAME_LONG)).toBeInTheDocument();
    expect(folderPuts()).toHaveLength(0);
    await userEvent.clear(input);
    await userEvent.type(input, '  Interview   cuts {Enter}');
    await waitFor(() => expect(folderPuts()).toHaveLength(1));
    expect(stored()!.map((x) => x.name)).toEqual(['Interview cuts', 'Launch']);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(headerEl(stored()![0].id)));
  });

  it('is not shown while searching, and Right on it does nothing', async () => {
    renderAgents();
    await foldersReady();
    const row = document.querySelector<HTMLElement>('[data-nav="new"]')!;
    await act(async () => row.focus());
    await userEvent.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(row);
    await userEvent.type(within(nav()).getByRole('searchbox'), 'harbour');
    expect(document.querySelector('[data-nav="new"]')).toBeNull();
  });

  it('says so at 20 folders, and at 250 filed conversations, and removes nothing', async () => {
    seed(Array.from({ length: 20 }, (_, i) => f(`f-${i}`, `Folder ${i}`)));
    const first = renderAgents();
    await screen.findByText('You have 20 folders, the most there can be.');
    expect(stored()).toHaveLength(20);
    first.unmount();
    seed([
      f(
        'f-1',
        'Big',
        Array.from({ length: 250 }, (_, i) => `s${i}`)
      ),
    ]);
    renderAgents();
    await screen.findByText('250 conversations are in folders, the most there can be.');
  });
});

describe('a folder\u2019s menu, rename, move and delete', () => {
  it('Right on a header goes to its menu button and Left comes back', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await folderListed('Launch');
    await act(async () => headerEl('f-1')!.focus());
    await userEvent.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(
      within(nav()).getByRole('button', { name: 'Actions for folder Launch' })
    );
    await userEvent.keyboard('{ArrowLeft}');
    expect(document.activeElement).toBe(headerEl('f-1'));
  });

  it('lists Rename, Move up, Move down, New conversation in this folder, Delete; edges are disabled', async () => {
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    renderAgents();
    await folderListed('Launch');
    await openFolderMenu('Launch');
    const items = await screen.findAllByRole('menuitem');
    expect(items.map((i) => i.textContent)).toEqual([
      EN.SESSIONS.FOLDER_NEW_CONVERSATION,
      EN.SESSIONS.FOLDER_RENAME,
      EN.SESSIONS.FOLDER_MOVE_UP,
      EN.SESSIONS.FOLDER_MOVE_DOWN,
      EN.SESSIONS.FOLDER_DELETE,
    ]);
    expect(screen.getByRole('menuitem', { name: EN.SESSIONS.FOLDER_MOVE_UP })).toHaveAttribute(
      'aria-disabled',
      'true'
    );
    await userEvent.click(screen.getByRole('menuitem', { name: EN.SESSIONS.FOLDER_MOVE_DOWN }));
    await waitFor(() => expect(stored()!.map((x) => x.name)).toEqual(['Cuts', 'Launch']));
    await openFolderMenu('Launch');
    expect(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.FOLDER_MOVE_DOWN })
    ).toHaveAttribute('aria-disabled', 'true');
    await userEvent.click(screen.getByRole('menuitem', { name: EN.SESSIONS.FOLDER_MOVE_UP }));
    await waitFor(() => expect(stored()!.map((x) => x.name)).toEqual(['Launch', 'Cuts']));
  });

  it('renames with F2, refuses another folder\u2019s name, and saves the new one', async () => {
    seed([f('f-1', 'Launch', ['week']), f('f-2', 'Cuts')]);
    renderAgents();
    await folderListed('Launch');
    await act(async () => headerEl('f-1')!.focus());
    await userEvent.keyboard('{F2}');
    const box = await dialog(EN.SESSIONS.FOLDER_RENAME);
    const input = within(box).getByRole('textbox');
    expect(input).toHaveValue('Launch');
    await userEvent.clear(input);
    await userEvent.type(input, 'CUTS{Enter}');
    expect(within(box).getByText(EN.SESSIONS.FOLDER_NAME_TAKEN)).toBeInTheDocument();
    expect(folderPuts()).toHaveLength(0);
    await userEvent.clear(input);
    await userEvent.type(input, 'Launch week{Enter}');
    await waitFor(() =>
      expect(stored()).toEqual([f('f-1', 'Launch week', ['week']), f('f-2', 'Cuts')])
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('asks before deleting a folder, then puts its conversations back in their day groups', async () => {
    seed([f('f-1', 'Launch', ['week', 'yest']), f('f-2', 'Cuts')]);
    localStorage.setItem(
      'agents-layout:[null,null]',
      JSON.stringify({ closedFolders: ['f-1', 'f-2'] })
    );
    renderAgents();
    await folderListed('Launch');
    await act(async () => headerEl('f-1')!.focus());
    await userEvent.keyboard('{Delete}');
    const box = await dialog(EN.SESSIONS.FOLDER_DELETE);
    expect(box).toHaveTextContent('Delete the folder "Launch"?');
    expect(box).toHaveTextContent('Its 2 conversations go back to the list.');
    expect(folderPuts()).toHaveLength(0);
    await userEvent.click(within(box).getByRole('button', { name: EN.SESSIONS.FOLDER_DELETE }));
    await waitFor(() => expect(stored()).toEqual([f('f-2', 'Cuts')]));
    await waitFor(() => expect(rowEl('yest')).not.toBeNull());
    expect(rowEl('week')).not.toBeNull();
    expect(h.actions.deleteSession).not.toHaveBeenCalled();
    // The fold entry of the deleted folder leaves this browser's layout; the other stays.
    expect(JSON.parse(localStorage.getItem('agents-layout:[null,null]')!).closedFolders).toEqual([
      'f-2',
    ]);
  });
});

describe('a phone', () => {
  const realMatchMedia = window.matchMedia;
  beforeEach(() => {
    window.matchMedia = ((query: string) => {
      const max = /max-width:\s*(\d+)px/.exec(query);
      return {
        matches: max ? 390 <= Number(max[1]) : false,
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => false,
      };
    }) as typeof window.matchMedia;
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  it('lists the folders in the drawer, and the picker fills the width and files a conversation', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST }));
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    await within(drawer).findByRole('region', { name: 'Launch' });
    await userEvent.click(
      within(drawer).getByRole('button', { name: 'Actions for Harbour footage' })
    );
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    const picker = await dialog(EN.SESSIONS.PICKER_TITLE);
    await userEvent.click(within(picker).getByRole('radio', { name: 'Launch' }));
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['week'])]));
    // No drag in the drawer: nothing on a row is draggable.
    expect(document.querySelector('[aria-roledescription], [draggable="true"]')).toBeNull();
  });
});

describe('bad saved data', () => {
  it('asks before it starts over, then writes an empty set once', async () => {
    h.store.set('folders', { folders: 'junk' });
    renderAgents();
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.START_OVER }));
    const box = await dialog(EN.SESSIONS.START_OVER_TITLE);
    expect(folderPuts()).toHaveLength(0);
    await userEvent.click(within(box).getByRole('button', { name: EN.SESSIONS.START_OVER }));
    await waitFor(() => expect(folderPuts()).toEqual([['folders', { folders: [] }]]));
    await waitFor(() => expect(screen.queryByText(EN.SESSIONS.FOLDERS_UNREADABLE)).toBeNull());
  });
});
