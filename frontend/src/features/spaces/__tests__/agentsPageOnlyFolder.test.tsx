/**
 * A conversation that exists in the page only (a launcher tile's new conversation before its
 * first send, or one whose first create failed) has no server row, so Agents neither reads nor
 * writes anything keyed by its id: the results tabs item `tabs:<id>` above all. The chat store is
 * a small stand-in; the API records every call.
 */
import { act, render, screen } from '@testing-library/react';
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
vi.mock('@/shared/api', async (importOriginal) => {
  const orig = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...orig,
    api: {
      get: vi.fn(async (url: string) => {
        h.state.calls.push(`GET ${url}`);
        throw Object.assign(Object.create(orig.ApiError.prototype), { status: 404, message: 'nf' });
      }),
      put: vi.fn(async (url: string, body?: unknown) => {
        h.state.calls.push(`BODY ${JSON.stringify(body)}`);
        h.state.calls.push(`PUT ${url}`);
        return { data: {} };
      }),
      delete: vi.fn(async (url: string) => {
        h.state.calls.push(`DELETE ${url}`);
      }),
      post: vi.fn(),
    },
  };
});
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

const settle = () =>
  act(async () => {
    await new Promise((r) => setTimeout(r, 60));
  });

beforeEach(() => {
  registerSpaceStrings('agents', { en: EN, fr: readLocale('fr') });
  Object.assign(h.state, { sessions: [], activeId: null, localOnly: {}, calls: [] });
  Object.values(h.actions).forEach((fn) => fn.mockClear());
});

describe('break-it-2: Agents, a failed-create (page-only, listed) row', () => {
  it('F1: Move to folder > New folder... writes a folders item that names the id', async () => {
    h.state.sessions = [{ id: 'draftF1', title: 'New Conversation' }];
    h.state.localOnly = { draftF1: 'New Conversation' };
    renderAgents('');
    await settle();
    await userEvent.click(document.querySelector('[data-session-menu="draftF1"]') as HTMLElement);
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.MOVE_TO_FOLDER })
    );
    await settle();
    // The folder picker does not open for a page-only row (it is filed after its first send), so
    // "New folder..." cannot be reached and no folders item is written with its id.
    expect(screen.queryByRole('radio', { name: EN.SESSIONS.NEW_FOLDER_DOTS })).toBeNull();
    expect(h.state.calls.filter((c) => c.startsWith('PUT'))).toEqual([]);
    expect(h.state.calls.filter((c) => c.includes('draftF1'))).toEqual([]);
  });
});
