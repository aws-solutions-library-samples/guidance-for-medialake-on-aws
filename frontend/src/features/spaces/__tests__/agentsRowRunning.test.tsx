/**
 * The open session's row follows the composer: Stop shown means the row reads Running at once,
 * Send shown means the server answers again. Only a raise, and it never sticks.
 */
import { act, cleanup, render, waitFor } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '@/i18n/i18n';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

const ctl = vi.hoisted(() => ({
  sessions: [
    { id: 's1', title: 'First', messageCount: 2 },
    { id: 's2', title: 'Second', messageCount: 2 },
  ] as Array<{ id: string; title: string; messageCount: number }>,
  activeId: 's1' as string | null,
  composerRunning: false,
  runs: [] as Array<{ sessionId: string; status: string }>,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    createSession: vi.fn(),
  },
}));
const get = vi.hoisted(() => vi.fn());

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', () => ({
  useChatSessions: () => ctl.sessions,
  useActiveSessionId: () => ctl.activeId,
  useChatActions: () => ctl.actions,
  useUnreadSessionIds: () => [],
}));
vi.mock('@assistant-ui/react', () => ({
  // The composer's own flag: the same `thread.isRunning` the Send/Stop pair reads.
  useAuiState: (select: (s: unknown) => unknown) =>
    select({ thread: { isRunning: ctl.composerRunning, messages: [] } }),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get, put: vi.fn(), delete: vi.fn(), post: vi.fn() },
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
// Stop's cancel answered: the test fires the listener the Space registered.
const stopped = vi.hoisted(() => ({ listeners: new Set<(id: string) => void>() }));
vi.mock('@/features/chat/runtime/turnController', () => ({
  onRunStopped: (listener: (id: string) => void) => {
    stopped.listeners.add(listener);
    return () => stopped.listeners.delete(listener);
  },
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation">conversation</div>,
}));

import AgentsSpace from '@/spaces/agents/src/index';
import { rowStatus } from '@/spaces/agents/src/sessionStatus';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));

const manifest = JSON.parse(
  readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
) as SpaceManifest;
const value: SpaceContextValue = {
  id: 'agents',
  manifest,
  subpath: 's1',
  navigate: vi.fn(),
  missingScopes: [],
};

function Tree({ client }: { client: QueryClient }) {
  return (
    <QueryClientProvider client={client}>
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

let client: QueryClient;
let view: ReturnType<typeof render>;
const mount = () => {
  view = render(<Tree client={client} />);
};
/** Re-render after a test changed the mocked composer flag or session. */
const redraw = () => act(() => view.rerender(<Tree client={client} />));
/** What each row shows: session title to its dot status. */
const dots = () =>
  Object.fromEntries(
    [...document.querySelectorAll('[data-status]')].map((dot) => [
      (dot.closest('.group')?.textContent ?? '').replace(
        /(Running|Idle|Failed|Needs input|En cours|Inactive).*/,
        ''
      ),
      dot.getAttribute('data-status'),
    ])
  );
const rowText = (title: string) =>
  [...document.querySelectorAll('.group')].find((r) => r.textContent?.startsWith(title))
    ?.textContent ?? '';

beforeEach(() => {
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  ctl.activeId = 's1';
  ctl.composerRunning = false;
  ctl.runs = [];
  ctl.sessions = [
    { id: 's1', title: 'First', messageCount: 2 },
    { id: 's2', title: 'Second', messageCount: 2 },
  ];
  get.mockImplementation(async (url: string) =>
    String(url).startsWith('agents/runs')
      ? { data: { items: ctl.runs, pagination: { hasMore: false } } }
      : { data: { items: [], pagination: { hasMore: false } } }
  );
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

afterEach(async () => {
  cleanup();
  await i18n.changeLanguage('en');
  get.mockReset();
});

const runsCalls = () => get.mock.calls.filter(([u]) => String(u).startsWith('agents/runs')).length;

describe('rowStatus', () => {
  it('the composer flag only raises: it gives running, and with it down the server answer stands', () => {
    expect(rowStatus('idle', true)).toBe('running');
    expect(rowStatus('failed', true)).toBe('running');
    expect(rowStatus('needs-input', true)).toBe('running');
    expect(rowStatus('failed', false)).toBe('failed');
    expect(rowStatus('needs-input', false)).toBe('needs-input');
    expect(rowStatus('idle', false)).toBe('idle');
  });
});

describe('the open session row follows the composer', () => {
  it('reads Running at once when the composer shows Stop, with the server saying nothing yet', async () => {
    mount();
    await waitFor(() => expect(runsCalls()).toBeGreaterThan(0));
    expect(dots().First).toBe('idle');
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running');
    expect(rowText('First')).toContain('Running');
    expect(dots().Second).toBe('idle'); // the flag is the open session's only
  });

  it('leaves Running when the composer goes back to Send, and reads the server at once', async () => {
    ctl.runs = [{ sessionId: 's1', status: 'completed' }];
    mount();
    await waitFor(() => expect(runsCalls()).toBeGreaterThan(0));
    ctl.composerRunning = true;
    await redraw();
    const before = runsCalls();
    ctl.composerRunning = false;
    await redraw();
    expect(dots().First).toBe('idle');
    await waitFor(() => expect(runsCalls()).toBeGreaterThan(before));
  });

  it("Stop's cancel answered: the statuses are read again at once, so cancelled shows", async () => {
    ctl.runs = [{ sessionId: 's1', status: 'running' }];
    mount();
    await waitFor(() => expect(dots().First).toBe('running'));
    // The composer dropped and its read came back before the cancel did: still running.
    ctl.runs = [{ sessionId: 's1', status: 'cancelled' }];
    const before = runsCalls();
    expect(stopped.listeners.size).toBe(1);
    act(() => stopped.listeners.forEach((l) => l('s1')));
    await waitFor(() => expect(runsCalls()).toBeGreaterThan(before));
    await waitFor(() => expect(dots().First).toBe('idle'));
  });

  it('leaving Agents removes its Stop listener', () => {
    mount();
    expect(stopped.listeners.size).toBe(1);
    view.unmount();
    expect(stopped.listeners.size).toBe(0);
  });

  it('a run that ended failed shows Failed, not Idle, once the composer is back to Send', async () => {
    ctl.runs = [{ sessionId: 's1', status: 'failed' }];
    mount();
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running'); // the new run, not the old failure
    ctl.composerRunning = false;
    await redraw();
    await waitFor(() => expect(dots().First).toBe('failed'));
  });

  it('a run waiting for the person shows Needs input once the composer is back to Send', async () => {
    ctl.runs = [{ sessionId: 's1', status: 'awaiting-input' }];
    mount();
    ctl.composerRunning = true;
    await redraw();
    ctl.composerRunning = false;
    await redraw();
    await waitFor(() => expect(dots().First).toBe('needs-input'));
  });

  it('a send that never reaches the server (flag up, then down, no run) goes back to Idle', async () => {
    mount();
    ctl.composerRunning = true;
    await redraw();
    ctl.composerRunning = false;
    await redraw();
    await waitFor(() => expect(dots().First).toBe('idle'));
  });

  it('Stop pressed: the flag drops and the row follows the server (cancelled is idle)', async () => {
    ctl.runs = [{ sessionId: 's1', status: 'cancelled' }];
    mount();
    ctl.composerRunning = true;
    await redraw();
    ctl.composerRunning = false;
    await redraw();
    await waitFor(() => expect(dots().First).toBe('idle'));
  });

  it('a second send right after the first ends raises the row again', async () => {
    mount();
    ctl.composerRunning = true;
    await redraw();
    ctl.composerRunning = false;
    await redraw();
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running');
  });

  it('only the open session is raised: another session shows what the server says', async () => {
    ctl.runs = [{ sessionId: 's2', status: 'running' }];
    mount();
    ctl.composerRunning = true;
    await redraw();
    await waitFor(() => expect(dots().Second).toBe('running')); // from the server
    expect(dots().First).toBe('running'); // from the composer
    ctl.composerRunning = false;
    await redraw();
    expect(dots().Second).toBe('running'); // still the server's
    await waitFor(() => expect(dots().First).toBe('idle'));
  });

  it('opening another session mid-run clears the flag, so the first row does not stick', async () => {
    mount();
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running');
    ctl.activeId = 's2';
    ctl.composerRunning = false; // the other session's own composer
    await redraw();
    expect(dots().First).toBe('idle');
    expect(dots().Second).toBe('idle');
    // back to the first one: its composer is still going, and it shows again
    ctl.activeId = 's1';
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running');
  });

  it('a session that is not in the list (another tenant, or deleted) shows no flag', async () => {
    mount();
    ctl.composerRunning = true;
    ctl.sessions = [{ id: 's2', title: 'Second', messageCount: 2 }];
    ctl.activeId = 's1';
    await redraw();
    expect(dots().First).toBeUndefined();
    expect(dots().Second).toBe('idle');
  });

  it('closing the open session mid-run (New conversation, delete) drops the flag', async () => {
    mount();
    ctl.composerRunning = true;
    await redraw();
    expect(dots().First).toBe('running');
    ctl.activeId = null; // the conversation is gone; the thread (and its reporter) unmount
    await redraw();
    expect(dots().First).toBe('idle');
  });

  it('leaving Agents (unmount) while running leaves nothing behind', async () => {
    mount();
    ctl.composerRunning = true;
    await redraw();
    view.unmount();
    ctl.composerRunning = false;
    mount();
    await waitFor(() => expect(dots().First).toBe('idle'));
  });

  it('shows the French word while raised', async () => {
    await i18n.changeLanguage('fr');
    mount();
    ctl.composerRunning = true;
    await redraw();
    expect(rowText('First')).toContain(readLocale('fr').STATUS.RUNNING);
  });

  it('a first message in a new session: the row appears after the flag, and shows Running', async () => {
    ctl.sessions = [];
    ctl.activeId = null;
    mount();
    ctl.sessions = [{ id: 'n1', title: '', messageCount: 1 }];
    ctl.activeId = 'n1';
    ctl.composerRunning = true;
    value.subpath = 'n1';
    await redraw();
    value.subpath = 's1';
    expect(
      [...document.querySelectorAll('[data-status]')].map((d) => d.getAttribute('data-status'))
    ).toEqual(['running']);
  });
});
