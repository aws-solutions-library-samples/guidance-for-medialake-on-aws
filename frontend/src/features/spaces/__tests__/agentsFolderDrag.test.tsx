/**
 * Dragging a conversation row onto a folder (mouse only). jsdom has no geometry, so the drag end
 * handler is called with a made-up event; the real drag is proved in a real browser (the build's
 * hand-over). Here: what the drag is wired with (one mouse sensor, pointer collision, no folder
 * drag), what a drop does, and that drag adds no Tab stop and no screen reader text.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MouseSensor, pointerWithin } from '@dnd-kit/core';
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
  get: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  post: vi.fn(),
  dnd: {
    contexts: [] as Array<Record<string, unknown>>,
    draggable: [] as Array<{ id: string; disabled?: boolean }>,
    droppable: [] as string[],
  },
}));

vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>();
  return {
    ...actual,
    DndContext: (props: Record<string, unknown>) => {
      h.dnd.contexts.push(props);
      return <actual.DndContext {...(props as object)} />;
    },
    useDraggable: (args: { id: string; disabled?: boolean }) => {
      h.dnd.draggable.push({ id: String(args.id), disabled: args.disabled });
      return actual.useDraggable(args);
    },
    useDroppable: (args: { id: string }) => {
      h.dnd.droppable.push(String(args.id));
      return actual.useDroppable(args);
    },
  };
});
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
vi.mock('@/features/spaces/components/ProfileButton', () => ({ ProfileButton: () => null }));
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
import {
  dayDropId,
  folderDropId,
  handleDragEnd,
  type Folder,
} from '@/spaces/agents/src/sessionFolders';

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
const rowEl = (id: string) => document.querySelector<HTMLElement>(`[data-session-row="${id}"]`);
const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });

function renderAgents() {
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: '',
    navigate: vi.fn(),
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

/** The drag end handler the page gave the drag context, called with a made-up event. */
const dragEnd = (sessionId: string, overId: string | null) =>
  act(async () => {
    const context = h.dnd.contexts[h.dnd.contexts.length - 1];
    (context.onDragEnd as (event: unknown) => void)({
      active: { id: sessionId },
      over: overId === null ? null : { id: overId },
    });
  });

beforeEach(() => {
  localStorage.clear();
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  h.sessions = SESSIONS.map((s) => ({ ...s }));
  h.activeId = null;
  h.store = new Map();
  h.puts = [];
  h.dnd.contexts = [];
  h.dnd.draggable = [];
  h.dnd.droppable = [];
  Object.values(h.actions).forEach((fn) => fn.mockClear());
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
    h.puts.push([key, structuredClone(body.value)]);
    h.store.set(key, structuredClone(body.value));
    return { data: {} };
  });
  h.del.mockImplementation(async () => undefined);
});

afterEach(() => {
  __resetShortcutsForTest();
});

describe('the drag end handler', () => {
  it('turns a drop on a folder header or body into a move in, and on the day groups into a move out', () => {
    const drops: unknown[] = [];
    const end = (over: string | null) =>
      handleDragEnd(
        { active: { id: 'x' }, over: over === null ? null : { id: over } },
        (id, drop) => drops.push([id, drop])
      );
    end(folderDropId('head', 'f-1'));
    end(folderDropId('body', 'f-2'));
    end(dayDropId('today'));
    end('somewhere-else');
    end(null);
    expect(drops).toEqual([
      ['x', { kind: 'folder', folderId: 'f-1' }],
      ['x', { kind: 'folder', folderId: 'f-2' }],
      ['x', { kind: 'out' }],
    ]);
  });
});

describe('what the drag is wired with', () => {
  it('has one mouse sensor with an 8 px start distance, pointer collision, and no other sensor', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    const context = h.dnd.contexts[h.dnd.contexts.length - 1];
    const sensors = context.sensors as Array<{
      sensor: { prototype: unknown };
      options: { activationConstraint?: { distance?: number } };
    }>;
    expect(sensors).toHaveLength(1);
    expect(sensors[0].sensor.prototype instanceof MouseSensor).toBe(true);
    expect(sensors[0].options.activationConstraint).toEqual({ distance: 8 });
    expect(context.collisionDetection).toBe(pointerWithin);
  });

  it('makes only conversation rows draggable: no folder, and no row while the folders are unreadable', async () => {
    seed([f('f-1', 'Launch', ['week'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    const ids = new Set(h.dnd.draggable.map((d) => d.id));
    expect([...ids].sort()).toEqual(['today', 'week', 'yest']);
    // Once the folders were read every row can be picked up (before that, none can).
    expect(h.dnd.draggable.slice(-3).every((d) => !d.disabled)).toBe(true);
  });

  it('turns drag off when the folders could not be read', async () => {
    h.store.set('folders', 'junk');
    renderAgents();
    await screen.findByText(EN.SESSIONS.FOLDERS_UNREADABLE);
    const last = h.dnd.draggable.slice(-3);
    expect(last.every((d) => d.disabled === true)).toBe(true);
  });

  it('registers each folder\u2019s header and body and the day groups as the places to drop', async () => {
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    const zones = new Set(h.dnd.droppable);
    expect(zones.has(folderDropId('head', 'f-1'))).toBe(true);
    expect(zones.has(folderDropId('body', 'f-1'))).toBe(true);
    expect(zones.has(folderDropId('head', 'f-2'))).toBe(true);
    expect([...zones].some((id) => id.startsWith('days:'))).toBe(true);
  });

  it('adds no Tab stop and no screen reader text or role to a row', async () => {
    seed([f('f-1', 'Launch', ['week'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    const stops = [...document.querySelectorAll<HTMLElement>('[data-nav]')].filter(
      (n) => n.tabIndex === 0
    );
    expect(stops).toHaveLength(1);
    // The whole list: the width button, New, the search box and the one stop of the items.
    const tabbable = [...nav().querySelectorAll<HTMLElement>('button, input, [tabindex]')].filter(
      (n) => n.tabIndex === 0
    );
    expect(tabbable).toHaveLength(4);
    for (const row of document.querySelectorAll('[data-session-row]')) {
      expect(row.getAttribute('aria-describedby')).toBeNull();
      expect(row.getAttribute('aria-roledescription')).toBeNull();
      expect(row.closest('li')?.getAttribute('tabindex')).toBeNull();
      expect(row.closest('li')?.getAttribute('role')).toBeNull();
    }
    expect(document.body.textContent).not.toMatch(/press space|pick up a draggable/i);
  });
});

describe('a drop', () => {
  it('on a folder files the conversation; on the day groups takes it out; elsewhere does nothing', async () => {
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts', ['yest'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await dragEnd('week', folderDropId('head', 'f-1'));
    await waitFor(() =>
      expect(stored()).toEqual([f('f-1', 'Launch', ['week']), f('f-2', 'Cuts', ['yest'])])
    );
    await dragEnd('yest', dayDropId('today'));
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['week']), f('f-2', 'Cuts')]));
    const writes = h.puts.length;
    await dragEnd('today', 'nowhere');
    await dragEnd('today', null);
    expect(h.puts.length).toBe(writes);
  });

  it('on a folded folder files the conversation and leaves the folder folded', async () => {
    seed([f('f-1', 'Launch')]);
    localStorage.setItem('agents-layout:[null,null]', JSON.stringify({ closedFolders: ['f-1'] }));
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await dragEnd('week', folderDropId('head', 'f-1'));
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['week'])]));
    expect(document.querySelector('[data-nav="f:f-1"]')).toHaveAttribute('aria-expanded', 'false');
    expect(JSON.parse(localStorage.getItem('agents-layout:[null,null]')!).closedFolders).toEqual([
      'f-1',
    ]);
  });

  it('gives the stored value the menu gives for the same move', async () => {
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    const first = renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await dragEnd('week', folderDropId('body', 'f-2'));
    await waitFor(() => expect(stored()).toBeDefined());
    await waitFor(() => expect(h.puts).toHaveLength(1));
    const byDrag = structuredClone(stored());
    first.unmount();
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await userEvent.click(
      within(nav()).getByRole('button', { name: 'Actions for Harbour footage' })
    );
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    const picker = await screen.findByRole('dialog', { name: EN.SESSIONS.PICKER_TITLE });
    await userEvent.click(within(picker).getByRole('radio', { name: 'Cuts' }));
    await waitFor(() => expect(h.puts).toHaveLength(2));
    expect(stored()).toEqual(byDrag);
  });

  it('a pinned conversation dropped on a folder stays pinned: pins are not written, its label changes', async () => {
    h.store.set('pins', ['week']);
    seed([f('f-1', 'Launch'), f('f-2', 'Cuts')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await dragEnd('week', folderDropId('head', 'f-1'));
    await waitFor(() => expect(rowEl('week')).toHaveTextContent('in Launch'));
    await dragEnd('week', folderDropId('head', 'f-2'));
    await waitFor(() => expect(rowEl('week')).toHaveTextContent('in Cuts'));
    expect(rowEl('week')!.closest('section')).toHaveAccessibleName(EN.SESSIONS.GROUP_PINNED);
    await dragEnd('week', dayDropId('today'));
    await waitFor(() => expect(rowEl('week')).not.toHaveTextContent(/in (Launch|Cuts)/));
    expect(h.puts.some(([key]) => key === 'pins')).toBe(false);
    expect(h.store.get('pins')).toEqual(['week']);
  });

  it('says what moved in the polite line', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await dragEnd('week', folderDropId('head', 'f-1'));
    await waitFor(() =>
      expect(document.querySelector('[data-move-note]')).toHaveTextContent(
        'Moved conversation "Harbour footage" to Launch.'
      )
    );
  });
});
