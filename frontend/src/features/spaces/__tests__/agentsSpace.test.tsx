/**
 * The Agents Space (extensions/spaces/agents/1.0.0), as the sync step copies it into
 * src/spaces/agents/. Session list on the far left, the existing conversation beside it.
 * The URL below /s/agents/ names the selected session, so returning restores it.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '@/i18n/i18n';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

const chat = vi.hoisted(() => ({
  sessions: [
    { id: 's1', title: 'Interviews from last week' },
    { id: 's2', title: '' },
  ],
  activeId: null as string | null,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    createSession: vi.fn(),
  },
  canUse: true,
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', () => ({
  useChatSessions: () => chat.sessions,
  useActiveSessionId: () => chat.activeId,
  useChatActions: () => chat.actions,
  useUnreadSessionIds: () => [],
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: {
    get: vi.fn(async () => ({ data: { items: [], pagination: { hasMore: false } } })),
    put: vi.fn(),
    delete: vi.fn(),
    post: vi.fn(),
  },
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({
  useCanUseAssistant: () => chat.canUse,
}));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation">conversation</div>,
}));

import AgentsSpace from '@/spaces/agents/src/index';
import { spaceRegistry } from '../registry';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');

function renderAgents(subpath = '') {
  const navigate = vi.fn();
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath,
    navigate,
    missingScopes: [],
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
  return navigate;
}

const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));

beforeEach(() => {
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  chat.activeId = null;
  chat.canUse = true;
  Object.values(chat.actions).forEach((fn) => fn.mockClear());
});

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('Agents Space', () => {
  it('shows the session list on the left and the conversation beside it', () => {
    renderAgents();
    const nav = screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
    expect(nav).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Interviews from last week/ })).toBeInTheDocument();
    // An untitled session gets the "new session" label.
    expect(screen.getByRole('button', { name: /^chat:SESSIONS.NEW/ })).toBeInTheDocument();
    // No conversation chosen: the box that starts one stands where the conversation goes.
    expect(screen.queryByTestId('conversation')).not.toBeInTheDocument();
    expect(screen.getByRole('textbox')).toBeInTheDocument();
    expect(chat.actions.loadSessions).toHaveBeenCalledTimes(1);
    expect(chat.actions.closeChat).toHaveBeenCalledTimes(1);
  });

  it('selecting a session puts its id in the Space URL', async () => {
    const navigate = renderAgents();
    await userEvent.click(screen.getByRole('button', { name: /^Interviews from last week/ }));
    expect(navigate).toHaveBeenCalledWith('s1');
  });

  it('opening the Space at a session URL selects that session', () => {
    renderAgents('s2');
    expect(chat.actions.selectSession).toHaveBeenCalledWith('s2');
  });

  it('marks the active session', () => {
    chat.activeId = 's1';
    renderAgents('s1');
    expect(screen.getByRole('button', { name: /^Interviews from last week/ })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(chat.actions.selectSession).not.toHaveBeenCalled();
  });

  it('a user without the assistant permissions sees a notice, not a broken conversation', () => {
    chat.canUse = false;
    renderAgents();
    expect(screen.getByText(readLocale('en').STATUS.UNAVAILABLE)).toBeInTheDocument();
    expect(screen.queryByTestId('conversation')).toBeNull();
    expect(chat.actions.loadSessions).not.toHaveBeenCalled();
  });

  it('renders its own strings in French', async () => {
    chat.canUse = false;
    renderAgents();
    await act(() => i18n.changeLanguage('fr'));
    expect(screen.getByText(readLocale('fr').STATUS.UNAVAILABLE)).toBeInTheDocument();
    expect(readLocale('fr').STATUS.UNAVAILABLE).not.toBe(readLocale('en').STATUS.UNAVAILABLE);
  });

  it('keeps its own strings in its folder, not in the shell namespace', () => {
    const common = (lang: string) =>
      JSON.parse(readFileSync(join(HERE, `../../../i18n/locales/${lang}/common.json`), 'utf8')) as {
        SPACES: Record<string, string>;
      };
    for (const lang of ['en', 'fr'])
      expect(common(lang).SPACES).not.toHaveProperty('AGENTS_UNAVAILABLE');
  });
});

describe('Agents manifest', () => {
  it('is the source in extensions/ and matches the synced copy byte for byte', () => {
    const copy = join(HERE, '../../../spaces/agents');
    for (const file of [
      'space-manifest.json',
      'src/index.tsx',
      'src/tabRules.ts',
      'src/useSessionTabs.ts',
      'src/ResultsArea.tsx',
      'src/sessionStatus.ts',
      'src/threadHistory.ts',
      'src/useThreadHistory.ts',
      'src/navActions.ts',
      'locales/en.json',
      'locales/fr.json',
    ]) {
      expect(readFileSync(join(copy, file), 'utf8')).toBe(readFileSync(join(SOURCE, file), 'utf8'));
    }
  });

  it('declares exactly these scopes: a wider scope (a wildcard) fails this test', () => {
    // The Space's scopes cap what any user may do inside Agents. A change here widens or
    // narrows that cap for everyone, so it is a reviewed edit of this list, never a side effect.
    const manifest = JSON.parse(readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8'));
    expect(manifest.scopes).toEqual(['agents:read', 'agents:invoke', 'assets:read', 'search:read']);
  });

  it('declares the scopes the assistant needs', () => {
    const manifest = JSON.parse(readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8'));
    expect(manifest.scopes).toEqual(expect.arrayContaining(['agents:read', 'agents:invoke']));
    expect(manifest.id).toBe('agents');
    expect(manifest.example).toBe(false);
  });
});

describe('the build registry', () => {
  it('lists Agents from the synced copy and loads it lazily', async () => {
    expect(spaceRegistry.ids()).toContain('agents');
    const loaded = await spaceRegistry.load('agents');
    expect(loaded.manifest.name).toBe('Agents');
    expect(loaded.Component).toBe(AgentsSpace);
  });
});
