/**
 * A conversation that exists in the page only (a launcher tile's new conversation before its
 * first send, or one whose first create failed) has no server row, so Agents neither reads nor
 * writes anything keyed by its id: the results tabs item `tabs:<id>` above all. The chat store is
 * a small stand-in; the API records every call.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

type Session = { id: string; title: string };

const h = vi.hoisted(() => {
  const state = {
    sessions: [] as Session[],
    activeId: null as string | null,
    localOnly: {} as Record<string, string>,
    version: 0,
    listeners: new Set<() => void>(),
    calls: [] as string[],
    bump() {
      state.version += 1;
      state.listeners.forEach((l) => l());
    },
  };
  const actions = {
    loadSessions: vi.fn(),
    selectSession: vi.fn((id: string) => {
      state.activeId = id;
      state.bump();
    }),
    closeChat: vi.fn(),
    deleteSession: vi.fn((id: string) => {
      state.sessions = state.sessions.filter((s) => s.id !== id);
      delete state.localOnly[id];
      state.bump();
    }),
    clearActiveSession: vi.fn(() => {
      state.activeId = null;
      state.bump();
    }),
    setSessions: vi.fn(),
    takePendingPrompt: vi.fn(() => null),
    startConversation: vi.fn(async () => false),
  };
  return { state, actions };
});

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', async () => {
  const { useSyncExternalStore } = await import('react');
  const useTick = () =>
    useSyncExternalStore(
      (l) => (h.state.listeners.add(l), () => h.state.listeners.delete(l)),
      () => h.state.version
    );
  return {
    useChatSessions: () => (useTick(), h.state.sessions),
    useActiveSessionId: () => (useTick(), h.state.activeId),
    useChatActions: () => h.actions,
    useUnreadSessionIds: () => [],
  };
});
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({
    activeSessionId: h.state.activeId,
    sessions: h.state.sessions,
    pendingPrompt: null,
    localOnly: h.state.localOnly,
  }),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: {
    get: vi.fn(async (url: string) => {
      h.state.calls.push(`GET ${url}`);
      throw Object.assign(new Error('not found'), { status: 404 });
    }),
    put: vi.fn(async (url: string) => {
      h.state.calls.push(`PUT ${url}`);
      return { data: {} };
    }),
    delete: vi.fn(async (url: string) => {
      h.state.calls.push(`DELETE ${url}`);
    }),
    post: vi.fn(),
  },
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

import AgentsSpace from '@/spaces/agents/src/index';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');

function renderAgents(subpath = '') {
  const navigate = (next: string) => {
    if (next) h.actions.selectSession(next);
  };
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = { id: 'agents', manifest, subpath, navigate, missingScopes: [] };
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

const tabsCalls = (id: string) =>
  h.state.calls.filter(
    (c) => c.includes(encodeURIComponent(`tabs:${id}`)) || c.includes(`tabs:${id}`)
  );
const settle = () =>
  act(async () => {
    await new Promise((r) => setTimeout(r, 60));
  });

beforeEach(() => {
  registerSpaceStrings('agents', { en: EN, fr: readLocale('fr') });
  Object.assign(h.state, { sessions: [], activeId: null, localOnly: {}, calls: [] });
  Object.values(h.actions).forEach((fn) => fn.mockClear());
});

describe('Agents and a conversation that exists in the page only', () => {
  it('control: a conversation the server has reads its results tabs item', async () => {
    h.state.sessions = [{ id: 'real1', title: 'Real' }];
    h.state.activeId = 'real1';
    renderAgents('real1');
    await settle();
    expect(tabsCalls('real1').length).toBeGreaterThan(0);
  });

  it('an untouched one that is still active when Agents opens: no tabs read', async () => {
    h.state.localOnly = { draft1: 'New Conversation' };
    h.state.activeId = 'draft1';
    renderAgents('');
    await settle();
    expect(h.state.calls.filter((c) => c.includes('draft1'))).toEqual([]);
  });

  it('a row whose first create failed: pressing it reads and writes nothing about it', async () => {
    h.state.sessions = [{ id: 'draft2', title: 'New Conversation' }];
    h.state.localOnly = { draft2: 'New Conversation' };
    renderAgents('');
    await userEvent.click(screen.getByRole('button', { name: /^New Conversation/ }));
    await settle();
    expect(h.state.activeId).toBe('draft2');
    expect(h.state.calls.filter((c) => c.includes('draft2'))).toEqual([]);
  });

  it('deleting that row sends no delete for its tabs, pins or folders', async () => {
    h.state.sessions = [{ id: 'draft3', title: 'New Conversation' }];
    h.state.localOnly = { draft3: 'New Conversation' };
    h.state.activeId = 'draft3';
    renderAgents('draft3');
    await settle();
    const menu = () => document.querySelector('[data-session-menu="draft3"]') as HTMLElement;
    await userEvent.click(menu());
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    await waitFor(() => expect(h.actions.deleteSession).toHaveBeenCalledWith('draft3'));
    await settle();
    expect(h.state.calls.filter((c) => c.includes('draft3'))).toEqual([]);
    expect(h.state.calls.filter((c) => c.startsWith('PUT') || c.startsWith('DELETE'))).toEqual([]);
  });

  it('pinning that row writes nothing (it is stored after its first send)', async () => {
    h.state.sessions = [{ id: 'draft5', title: 'New Conversation' }];
    h.state.localOnly = { draft5: 'New Conversation' };
    h.state.activeId = 'draft5';
    renderAgents('draft5');
    await settle();
    await userEvent.click(document.querySelector('[data-session-menu="draft5"]') as HTMLElement);
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.PIN }));
    await settle();
    expect(h.state.calls.filter((c) => c.startsWith('PUT'))).toEqual([]);
    expect(h.state.calls.filter((c) => c.includes('draft5'))).toEqual([]);
  });

  it('after the first send makes it real, its tabs item is read', async () => {
    h.state.sessions = [{ id: 'draft4', title: 'New Conversation' }];
    h.state.localOnly = { draft4: 'New Conversation' };
    h.state.activeId = 'draft4';
    renderAgents('draft4');
    await settle();
    expect(tabsCalls('draft4')).toEqual([]);
    act(() => {
      h.state.localOnly = {};
      h.state.sessions = [{ id: 'draft4', title: 'New Conversation' }];
      h.state.bump();
    });
    await settle();
    expect(tabsCalls('draft4').length).toBeGreaterThan(0);
  });
});
