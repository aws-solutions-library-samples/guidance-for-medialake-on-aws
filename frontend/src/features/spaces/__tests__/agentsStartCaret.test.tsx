/**
 * The start box keeps its text box (and so its caret) when the chat runtime becomes ready.
 *
 * dev5, right after a deploy: the first message typed on the start screen reached the server
 * with its first 23 characters moved to the end. The runtime turned ready while the person
 * typed, the screen swapped one tree for another, the box was made anew (autoFocus, caret at 0)
 * and the rest of the text went in front of what was typed.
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

const h = vi.hoisted(() => {
  const state = {
    version: 0,
    ready: false,
    listeners: new Set<() => void>(),
    bump() {
      state.version += 1;
      state.listeners.forEach((l) => l());
    },
  };
  return { state };
});

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', async () => {
  const { useSyncExternalStore } = await import('react');
  const useTick = () =>
    useSyncExternalStore(
      (l) => (h.state.listeners.add(l), () => h.state.listeners.delete(l)),
      () => h.state.version
    );
  const actions = {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
    clearActiveSession: vi.fn(),
    setSessions: vi.fn(),
    takePendingPrompt: vi.fn(),
    startConversation: vi.fn(),
  };
  return {
    useChatSessions: () => (useTick(), []),
    useActiveSessionId: () => (useTick(), null),
    useChatActions: () => actions,
    useUnreadSessionIds: () => [],
  };
});
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({ activeSessionId: null, sessions: [], pendingPrompt: null }),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: {
    get: vi.fn(async () => {
      throw Object.assign(new Error('not found'), { status: 404 });
    }),
    put: vi.fn(),
    delete: vi.fn(),
    post: vi.fn(),
  },
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', async () => {
  const { useSyncExternalStore } = await import('react');
  return {
    useChatRuntimeStatus: () => {
      useSyncExternalStore(
        (l) => (h.state.listeners.add(l), () => h.state.listeners.delete(l)),
        () => h.state.version
      );
      return { ready: h.state.ready };
    },
  };
});
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation" />,
}));

import AgentsSpace from '@/spaces/agents/src/index';

const SOURCE = join(
  dirname(fileURLToPath(import.meta.url)),
  '../../../../../extensions/spaces/agents/1.0.0'
);
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));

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

beforeEach(() => {
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  h.state.ready = false;
});

describe('the start box while the chat runtime becomes ready', () => {
  it('keeps the same text box, so the caret and what was typed stay put', async () => {
    renderAgents();
    const before = screen.getByRole('textbox');
    await userEvent.type(before, 'Search the library for ');
    act(() => {
      h.state.ready = true;
      h.state.bump();
    });
    const after = screen.getByRole('textbox');
    expect(after).toBe(before);
    await userEvent.type(after, 'qa-seed assets');
    expect(after).toHaveValue('Search the library for qa-seed assets');
  });
});
